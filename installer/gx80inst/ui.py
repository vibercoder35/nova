"""Console output, prompts and the log file. Everything shown or answered is also written to the log."""
from __future__ import annotations

import datetime as _dt
import os
import platform
import sys
import textwrap
from pathlib import Path
from typing import Callable, Optional

from . import EXIT_ABORTED, InstallerError, __version__


class UI:
    def __init__(self, log_path: Optional[Path] = None, input_fn: Callable[[str], str] = input,
                 out=None, width: int = 78):
        self.input_fn = input_fn
        self.out = out or sys.stdout
        self.width = width
        self.log_path = log_path
        self._log = None
        self.log_error: Optional[str] = None
        if log_path is not None:
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                self._log = open(log_path, "a", encoding="utf-8")
            except OSError as e:
                self.log_error = str(e)
                self.log_path = None
                return
            self.log(f"gx80 installer {__version__} | python {sys.version.split()[0]} | "
                     f"{platform.system()} {platform.release()} {platform.machine()} | argv {sys.argv[1:]}")

    # ------------------------------------------------------------------ log
    def log(self, msg: str) -> None:
        if not self._log:
            return
        ts = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            for line in str(msg).splitlines() or [""]:
                self._log.write(f"{ts} {line}\n")
            self._log.flush()
        except OSError as e:
            self.log_error = self.log_error or str(e)
            log, self._log = self._log, None
            try:
                log.close()
            except OSError:
                pass

    def close(self) -> None:
        if self._log:
            log, self._log = self._log, None
            try:
                log.close()
            except OSError as e:
                self.log_error = self.log_error or str(e)

    # ------------------------------------------------------------------ output
    def say(self, msg: str = "") -> None:
        for para in str(msg).split("\n"):
            lines = textwrap.wrap(para, self.width, break_long_words=False, break_on_hyphens=False,
                                  subsequent_indent=" " * (len(para) - len(para.lstrip()))) or [""]
            for line in lines:
                print(line, file=self.out)
        self.out.flush()
        self.log(msg)

    def raw(self, msg: str) -> None:
        """Print without wrapping (tool output)."""
        print(msg, file=self.out)
        self.out.flush()
        self.log(msg)

    def title(self, msg: str) -> None:
        self.say("")
        self.say(msg)
        self.say("-" * min(len(msg), self.width))

    def warn(self, msg: str) -> None:
        self.say("WARNING: " + msg)

    def box(self, lines: list[str]) -> None:
        bar = "=" * self.width
        self.say(bar)
        for line in lines:
            self.say(line)
        self.say(bar)

    # ------------------------------------------------------------------ input
    def _ask(self, prompt: str) -> str:
        try:
            ans = self.input_fn(prompt + " ")
        except EOFError:
            ans = ""
        self.log(f"> {prompt} -> {ans!r}")
        return ans.strip()

    def ask_yes(self, prompt: str, default: bool = False) -> bool:
        hint = "[Y/n]" if default else "[y/N]"
        ans = self._ask(f"{prompt} {hint}").lower()
        if not ans:
            return default
        return ans in ("y", "yes")

    def require_yes(self, prompt: str) -> None:
        if not self.ask_yes(prompt):
            raise InstallerError("Stopped at your request. Nothing more was done.", EXIT_ABORTED)

    def require_word(self, word: str, what: str) -> None:
        """Explicit confirmation for a step that writes to the camera: the user must type `word`."""
        ans = self._ask(f"Type {word} and press Enter to {what} (anything else stops):")
        if ans != word:
            raise InstallerError(f"Stopped: you did not type {word}. Nothing was written for this step.",
                                 EXIT_ABORTED)

    def ask_text(self, prompt: str) -> str:
        return self._ask(prompt)

    def pause(self, prompt: str = "Press Enter when done.") -> None:
        self._ask(prompt)

    # ------------------------------------------------------------------ hooks a graphical front end overrides
    def wait(self, msg: str) -> str:
        """Wait for the user to do something physical (cable, card, battery). Returns the text typed, if any."""
        return self.ask_text(msg + " Then press Enter.")

    def wait_update(self, msg: str) -> str:
        """Wait while the camera rewrites its firmware. Returns "" when it finished normally, otherwise what the
        user reports."""
        return self.ask_text(msg + " Then press Enter.")

    def ask_file(self, prompt: str, hint: str = "", url: str = "") -> str:
        """Ask for the path of a file (the official Panasonic firmware). Returns "" when none is given."""
        return self.ask_text(prompt)

    def progress_file(self, path, total: int) -> None:
        """A long step is writing `path`, which will be `total` bytes long (progress display only)."""


def default_log_path(log_dir: Path, stage: str) -> Path:
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return log_dir / f"gx80-install-{stamp}-{stage}-{os.getpid()}.log"
