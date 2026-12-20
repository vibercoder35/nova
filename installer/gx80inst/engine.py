"""The installer engine for the native app: the same guided installation as `wizard`, but every screen and question
goes over a pipe as JSON lines, so a native front end (the Avalonia app) can show it.

Protocol: UTF-8, one JSON object per line.

engine -> app (stdout)
  {"t":"hello","version":"..","protocol":1}
  {"t":"say","text":"..","level":"info|warn"}          a message (may contain newlines)
  {"t":"raw","text":".."}                               tool output (details pane only)
  {"t":"title","text":".."}                             a section heading
  {"t":"step","n":3,"total":9,"title":".."}             progress through the installation ("total" may be 0 = unknown)
  {"t":"box","lines":[".."]}                            a message to be shown prominently (warnings, disclaimers)
  {"t":"progress","done":N,"total":M}                   determinate progress of a long step (none sent = busy)
  {"t":"phases","names":[..],"index":i}                 the big stages shown to the user and which one is current
  {"t":"working","headline":"..","body":".."}           the engine is busy; say what it is doing in plain words
  {"t":"facts","items":[["Camera","DMC-GX80"],..]}      what was found on the camera (shown as a summary strip)
  {"t":"prompt","id":"p3","kind":K,"text":"..", ...}    the engine waits for {"t":"reply"} with the same id
        kind "continue"  Continue / Cancel                    reply value: true
        kind "yesno"     Yes / No ("default": bool)           reply value: true | false
        kind "wait"      "Done, continue" after a physical action   reply value: ""
        kind "update"    the camera is rewriting its firmware: "finished by itself" / "something else happened"
                          reply value: "" (finished) or the text the user reports
        kind "word"      type exactly "word" to confirm ("what": what it starts)   reply value: the text typed
        kind "text"      a free answer                        reply value: the text
        kind "file"      choose a file ("hint": expected name, "url": where to get it)  reply value: the path, or "" if none
        kind "choice"    pick one of "options"                reply value: the index (0-based), or -1 for none
        kind "select"    a drop-down list with nothing preselected: "headline", "body", "options":[..], "icon",
                          "button" (disabled until an entry is chosen), "secondary" (e.g. "Refresh the list")
                          reply value: the index of the chosen entry, or "refresh" for the secondary button
        kind "screen"    a guided screen: "icon", "headline", "body", "actions":[..] (numbered), "button",
                          "secondary" (label or null), "style" normal|warn|danger (colours; danger = red button),
                          "checkbox" (label or null: the primary button stays disabled until it is ticked),
                          "lock" (true: the app must not be closed while this is shown)
                          reply value: "primary" | "secondary"
  {"t":"done","code":0,"result":"..","next":[".."],"help":[".."],"log":"path"}   the engine exits right after
app -> engine (stdin)
  {"t":"reply","id":"p3","value":..}
  {"t":"cancel"}            stop at the next safe point (never in the middle of a firmware update)
Closing stdin counts as cancel.
"""
from __future__ import annotations

import json
import queue
import re
import sys
import threading
import time
import traceback
from pathlib import Path

from . import EXIT_ABORTED, EXIT_OK, EXIT_START, InstallerError, __version__
from .ui import UI

PROTOCOL = 1
_STEP = re.compile(r"^Step (\d+)(?: of (\d+))?: (.*)$")
_CANCEL = object()


class _NullOut:
    """Console text sink for EngineUI: everything the app sees goes over the wire and into the log file, so the
    inherited UI.say/raw output is discarded without keeping it in memory (a StringIO would grow for the whole run)."""

    def write(self, s: str) -> int:
        return len(s)

    def flush(self) -> None:
        pass


class EngineUI(UI):
    """A UI whose output and questions are JSON lines. Used from the installation thread; answers arrive from the
    reader thread through a queue."""

    def __init__(self, log_path, out=None):
        super().__init__(log_path, out=_NullOut())
        self._wire = out or sys.__stdout__
        self._wlock = threading.Lock()
        self._state_lock = threading.Lock()      # guards _pending and cancelled
        self._replies: "queue.Queue" = queue.Queue()
        self._pending = None            # id of the prompt being asked
        self._seq = 0
        self.cancelled = False
        self.result = ""
        self.next_steps: list = []
        self.last_problem = ""          # the last STOP / ERROR / PROBLEM line: the reason shown if the run fails
        self._progress = None           # (path, total) while a long step writes a file
        self._stop_progress = threading.Event()

    # ------------------------------------------------------------------ wire
    def send(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False)
        failed = False
        with self._wlock:
            try:
                self._wire.write(line + "\n")
                self._wire.flush()
            except (OSError, ValueError):
                failed = True
        if failed:
            self.cancel()                     # the app is gone: wake any prompt that is waiting for an answer

    def deliver(self, msg: dict) -> None:
        """Called by the reader thread for every line received from the app."""
        t = msg.get("t")
        if t == "reply":
            pid = msg.get("id")
            with self._state_lock:
                waiting = pid is not None and pid == self._pending
            if waiting:
                self._replies.put((pid, msg.get("value")))
        elif t == "cancel":
            self.cancel()

    def cancel(self) -> None:
        with self._state_lock:
            self.cancelled = True
            pending = self._pending
        if pending is not None:
            self._replies.put(_CANCEL)

    # ------------------------------------------------------------------ output
    def say(self, msg: str = "") -> None:
        self.log(msg)
        if str(msg).lstrip().startswith(("STOP", "ERROR", "PROBLEM", "UNEXPECTED")):
            self.last_problem = str(msg).strip()
        self.send({"t": "say", "text": str(msg), "level": "warn" if str(msg).startswith("WARNING") else "info"})

    def raw(self, msg: str) -> None:
        self.log(msg)
        self.send({"t": "raw", "text": str(msg)})

    def title(self, msg: str) -> None:
        self.log(msg)
        m = _STEP.match(msg)
        if m:
            self.send({"t": "step", "n": int(m.group(1)), "total": int(m.group(2) or 0), "title": m.group(3)})
        else:
            self.send({"t": "title", "text": msg})

    def warn(self, msg: str) -> None:
        self.say("WARNING: " + msg)

    def box(self, lines) -> None:
        for line in lines:
            self.log(line)
        self.send({"t": "box", "lines": [str(x) for x in lines]})

    def progress_file(self, path, total: int) -> None:
        self._progress = (Path(path), int(total))

    # ------------------------------------------------------------------ prompts
    def _ask_app(self, kind: str, text: str, **extra):
        with self._state_lock:
            if self.cancelled:
                raise InstallerError("Stopped at your request. Nothing more was done.", EXIT_ABORTED)
            self._seq += 1
            pid = f"p{self._seq}"
            self._pending = pid
        self.log(f"? [{kind}] {text}")
        self.send(dict({"t": "prompt", "id": pid, "kind": kind, "text": text}, **extra))
        with self._state_lock:
            if self.cancelled:               # a cancel (or a failed send) raced the prompt: do not wait for a reply
                self._pending = None
                raise InstallerError("Stopped at your request. Nothing more was done.", EXIT_ABORTED)
        while True:
            item = self._replies.get()
            if item is _CANCEL:
                with self._state_lock:
                    self._pending = None
                raise InstallerError("Stopped at your request. Nothing more was done.", EXIT_ABORTED)
            got_pid, value = item
            if got_pid == pid:
                break
        with self._state_lock:
            self._pending = None
        self.log(f"> {value!r}")
        return value

    def ask_yes(self, prompt: str, default: bool = False) -> bool:
        return bool(self._ask_app("yesno", prompt, default=default))

    def require_yes(self, prompt: str) -> None:
        if not self._ask_app("continue", prompt):
            raise InstallerError("Stopped at your request. Nothing more was done.", EXIT_ABORTED)

    def require_word(self, word: str, what: str) -> None:
        ans = str(self._ask_app("word", f"Type {word} to {what}.", word=word, what=what)).strip()
        if ans != word:
            raise InstallerError(f"Stopped: you did not type {word}. Nothing was written for this step.",
                                 EXIT_ABORTED)

    def ask_text(self, prompt: str) -> str:
        return str(self._ask_app("text", prompt) or "").strip()

    def pause(self, prompt: str = "Press Enter when done.") -> None:
        self._ask_app("wait", prompt)

    def wait(self, msg: str) -> str:
        return str(self._ask_app("wait", msg) or "")

    def wait_update(self, msg: str) -> str:
        return str(self._ask_app("update", msg) or "")

    def ask_file(self, prompt: str, hint: str = "", url: str = "") -> str:
        return str(self._ask_app("file", prompt, hint=hint, url=url) or "")

    # ------------------------------------------------------------------ guided screens (only this UI has them: the
    # installation falls back to its text prompts when `screen` is missing)
    def screen(self, key: str, headline: str, text: str = "", actions=(), icon: str = "info", button: str = "Continue",
               secondary=None, style: str = "normal", checkbox=None, lock: bool = False) -> str:
        v = self._ask_app("screen", headline, key=key, headline=headline, body=text, actions=list(actions), icon=icon,
                          button=button, secondary=secondary, style=style, checkbox=checkbox, lock=lock)
        return "primary" if v in ("primary", True) else "secondary"

    def select(self, key: str, headline: str, options, text: str = "", icon: str = "info", button: str = "Continue",
               secondary=None):
        """Pick one entry of a drop-down list (nothing is preselected). Returns its index, or None for the secondary
        button (refresh)."""
        v = self._ask_app("select", headline, key=key, headline=headline, body=text, options=[str(o) for o in options],
                          icon=icon, button=button, secondary=secondary)
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    def working(self, headline: str, text: str = "") -> None:
        self.log(f"... {headline} {text}")
        self._progress = None
        self.send({"t": "working", "headline": headline, "body": text})

    def phases(self, names, index: int) -> None:
        self.send({"t": "phases", "names": list(names), "index": int(index)})

    def facts(self, items) -> None:
        self.send({"t": "facts", "items": [[str(a), str(b)] for a, b in items]})

    def choose(self, prompt: str, options) -> int:
        try:
            return int(self._ask_app("choice", prompt, options=[str(o) for o in options]))
        except (TypeError, ValueError):
            return -1

    # ------------------------------------------------------------------ progress of a file being written
    def start_progress_watch(self) -> None:
        def watch():
            last = None
            while not self._stop_progress.wait(0.7):
                p = self._progress
                if not p:
                    continue
                try:
                    done = p[0].stat().st_size
                except OSError:
                    done = 0
                cur = (done, p[1])
                if cur != last:
                    self.send({"t": "progress", "done": min(done, p[1]), "total": p[1]})
                    last = cur
                if done >= p[1]:
                    self._progress = None
        threading.Thread(target=watch, daemon=True).start()


def run_engine(t, a, fn, help_screen) -> int:
    """Run `fn(t, ui, a)` (the installation) with EngineUI; a reader thread feeds the app's answers."""
    from .ui import default_log_path
    from . import paths
    # The protocol is UTF-8 whatever the console's encoding is (Windows defaults to a legacy code page, which would
    # garble "…" and accented file names), with plain "\n" line ends.
    for stream in (sys.stdin, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    wire = open(sys.__stdout__.fileno(), "w", encoding="utf-8", newline="\n", buffering=1, closefd=False)
    sys.stdout = sys.stderr            # anything printed by the project's USB code must not corrupt the protocol
    demo = bool(getattr(a, "demo", False))
    log_dir = Path(a.log_dir) if getattr(a, "log_dir", None) else paths.log_dir()
    ui = EngineUI(None if demo else default_log_path(log_dir, "engine"), out=wire)
    ui.send({"t": "hello", "version": __version__, "protocol": PROTOCOL})
    log_failed_at_start = bool(getattr(ui, "log_error", None))
    if getattr(ui, "log_error", None):
        ui.send({"t": "say", "text": f"WARNING: the log file could not be opened ({ui.log_error}); continuing "
                                      "without a log file.", "level": "warn"})
    ui.start_progress_watch()

    def reader():
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
                if isinstance(msg, dict):
                    ui.deliver(msg)
            except ValueError:
                ui.log("ignored malformed line from the app: " + line[:200])
        ui.cancel()                                  # stdin closed: the app is gone

    threading.Thread(target=reader, daemon=True).start()
    code = EXIT_OK
    try:
        code = fn(t, ui, a)
    except InstallerError as e:
        ui.say(f"ERROR: {e}")
        code = e.code
    except Exception as e:                           # unexpected: keep the traceback in the log
        ui.log(traceback.format_exc())
        ui.say(f"UNEXPECTED ERROR: {e!r}. Please send the log file.")
        code = EXIT_START
    ui._stop_progress.set()
    if getattr(ui, "log_error", None) and not log_failed_at_start:
        ui.send({"t": "say", "text": f"WARNING: the log file could not be written ({ui.log_error}); "
                                      "the log is incomplete.", "level": "warn"})
    if code == EXIT_OK:
        result = ui.result or "DONE."
    else:                                            # the precise reason beats "see the messages above"
        result = ui.last_problem or ui.result or "NOT DONE: see the details."
    help_lines = [] if code == EXIT_OK else list(help_screen.get(code, help_screen[EXIT_START]))
    ui.send({"t": "done", "code": code, "result": result, "next": list(getattr(ui, "next_steps", []) or []),
             "help": help_lines, "log": str(ui.log_path) if ui.log_path else ""})
    ui.close()
    return code
