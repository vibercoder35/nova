"""The engine protocol the native app speaks (gx80inst/engine.py): run the real installation against the simulated camera
in a subprocess, answer every question like a user would, and check what comes out on stdout."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts the installer dir on sys.path)
from gx80inst import EXIT_ABORTED, InstallerError
from gx80inst.engine import EngineUI

INSTALLER = Path(helpers.__file__).resolve().parent.parent


def run_engine(answers, extra_args=(), cancel_at=None, timeout=120):
    """Start `engine --demo`, answer prompts with `answers(msg) -> value`, return (messages, exit code, stderr)."""
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GX80_DATADIR=tmp, GX80_STATEDIR=str(Path(tmp) / "state"),
                   GX80_WORKDIR=str(Path(tmp) / "work"), PYTHONDONTWRITEBYTECODE="1")
        cmd = [sys.executable, "-W", "ignore", "-m", "gx80inst", "--log-dir", str(Path(tmp) / "logs"),
               "engine", "--demo", *extra_args]
        p = subprocess.Popen(cmd, cwd=str(INSTALLER), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        msgs, bad = [], []
        try:
            for line in p.stdout:
                try:
                    m = json.loads(line)
                except ValueError:
                    bad.append(line)
                    continue
                msgs.append(m)
                if m["t"] == "prompt":
                    if cancel_at is not None and sum(1 for x in msgs if x["t"] == "prompt") >= cancel_at:
                        p.stdin.write(json.dumps({"t": "cancel"}) + "\n")
                    else:
                        p.stdin.write(json.dumps({"t": "reply", "id": m["id"], "value": answers(m)}) + "\n")
                    p.stdin.flush()
                if m["t"] == "done":
                    break
            p.stdin.close()
            p.wait(timeout=timeout)
            err = p.stderr.read()
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            for stream in (p.stdin, p.stdout, p.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
        return msgs, bad, p.returncode, err


def user(m):
    kind = m["kind"]
    return {"screen": "primary", "continue": True, "yesno": True, "wait": "", "update": "", "word": m.get("word", ""),
            "file": "", "text": "1", "choice": 0, "select": 0}[kind]


class TestEngineProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.msgs, cls.bad, cls.code, cls.err = run_engine(user)

    def test_stdout_is_only_protocol(self):
        self.assertEqual(self.bad, [], "non-JSON lines on stdout would corrupt the protocol")
        self.assertEqual(self.msgs[0]["t"], "hello")
        self.assertEqual(self.msgs[0]["protocol"], 1)

    def test_full_installation_in_demo(self):
        done = self.msgs[-1]
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["code"], 0, done)
        self.assertEqual(self.code, 0)
        self.assertTrue(done["next"], "the final screen needs next steps")

    def test_stages_advance_in_order(self):
        phases = [m for m in self.msgs if m["t"] == "phases"]
        names = phases[0]["names"]
        self.assertEqual(names, ["Connect", "Back up", "Update 1", "Update 2", "Finish"])
        idx = [m["index"] for m in phases]
        self.assertEqual(idx[0], 0)
        self.assertEqual(sorted(set(idx)), list(range(len(names))), "every stage is reached")
        self.assertEqual(idx, sorted(idx), "stages never go backwards")

    def test_screens_are_structured(self):
        screens = [m for m in self.msgs if m["t"] == "prompt" and m["kind"] == "screen"]
        self.assertGreaterEqual(len(screens), 10)
        for m in screens:
            self.assertTrue(m["headline"], m)
            self.assertIn(m["style"], ("normal", "warn", "danger"))
            self.assertTrue(m["button"])
        keys = [m["key"] for m in screens]
        for needed in ("risk", "connect", "card-in", "prepare-1", "playback-1", "confirm-1", "update-1", "final"):
            self.assertIn(needed, keys)

    def test_update_confirmation_needs_a_tick(self):
        confirm = next(m for m in self.msgs if m["t"] == "prompt" and m.get("key") == "confirm-1")
        self.assertTrue(confirm["checkbox"], "the irreversible step must ask for an explicit confirmation")
        self.assertEqual(confirm["style"], "danger")
        update = next(m for m in self.msgs if m["t"] == "prompt" and m.get("key") == "update-1")
        self.assertTrue(update["lock"], "the window must not be closable while the camera rewrites its firmware")

    def test_the_card_is_always_chosen_from_a_list(self):
        picks = [m for m in self.msgs if m["t"] == "prompt" and m["kind"] == "select"]
        self.assertTrue(picks, "the user must pick the SD card from a drop-down list")
        for m in picks:
            self.assertEqual(m["key"], "card-pick")
            self.assertGreaterEqual(len(m["options"]), 2, "the demo shows a second disk that must not be taken by mistake")
            self.assertEqual(m["button"], "Use this card")
            self.assertTrue(m["secondary"])

    def test_camera_facts_are_reported(self):
        facts = [m for m in self.msgs if m["t"] == "facts"]
        self.assertTrue(facts)
        self.assertEqual(dict(map(tuple, facts[0]["items"]))["Firmware"], "1.2")

    def test_demo_writes_no_state_or_backup_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, GX80_DATADIR=tmp, GX80_STATEDIR=str(Path(tmp) / "state"),
                       GX80_BACKUPDIR=str(Path(tmp) / "backups"),
                       GX80_WORKDIR=str(Path(tmp) / "work"), PYTHONDONTWRITEBYTECODE="1")
            cmd = [sys.executable, "-W", "ignore", "-m", "gx80inst", "--log-dir", str(Path(tmp) / "logs"),
                   "engine", "--demo"]
            p = subprocess.Popen(cmd, cwd=str(INSTALLER), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
            try:
                for line in p.stdout:
                    m = json.loads(line)
                    if m["t"] == "prompt":
                        p.stdin.write(json.dumps({"t": "reply", "id": m["id"], "value": user(m)}) + "\n")
                        p.stdin.flush()
                    if m["t"] == "done":
                        break
                p.stdin.close()
                p.wait(timeout=120)
                stderr = p.stderr.read()
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
                for stream in (p.stdin, p.stdout, p.stderr):
                    try:
                        stream.close()
                    except OSError:
                        pass
            self.assertEqual(p.returncode, 0, stderr)
            self.assertFalse((Path(tmp) / "state").exists(), "demo created state files: " +
                             str(list(Path(tmp).glob("state/**"))))
            self.assertFalse((Path(tmp) / "backups").exists(), "demo created backup files")
            self.assertFalse((Path(tmp) / "work").exists(), "demo created work files")
            self.assertFalse((Path(tmp) / "logs").exists(), "demo created log files: " +
                             str(list(Path(tmp).glob("logs/**"))))


class TestEngineEncoding(unittest.TestCase):
    """The protocol must not depend on the console's code page (Windows: cp1252 would garble the ellipsis and
    accented file names)."""

    def test_output_is_utf8_even_with_a_legacy_console_encoding(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, GX80_DATADIR=tmp, GX80_STATEDIR=str(Path(tmp) / "s"), GX80_WORKDIR=str(Path(tmp) / "w"),
                       PYTHONIOENCODING="cp1252", PYTHONUTF8="0", PYTHONDONTWRITEBYTECODE="1")
            cmd = [sys.executable, "-W", "ignore", "-X", "utf8=0", "-m", "gx80inst", "--log-dir", str(Path(tmp) / "l"),
                   "engine", "--demo"]
            p = subprocess.Popen(cmd, cwd=str(INSTALLER), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
            raw = []
            try:
                for line in p.stdout:
                    raw.append(line)
                    m = json.loads(line.decode("utf-8"))               # must be valid UTF-8, not cp1252
                    if m["t"] == "prompt":
                        answer = "primary" if m["kind"] == "screen" else (0 if m["kind"] == "select" else "")
                        p.stdin.write((json.dumps({"t": "reply", "id": m["id"], "value": answer}) + "\n").encode("utf-8"))
                        p.stdin.flush()
                    if m["t"] == "working":
                        break
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
                for stream in (p.stdin, p.stdout, p.stderr):
                    try:
                        stream.close()
                    except OSError:
                        pass
            text = b"".join(raw).decode("utf-8")
            self.assertIn("\u2026", text, "the ellipsis must arrive as UTF-8")
            self.assertNotIn(b"\r\n", b"".join(raw), "plain newlines")


class TestEngineUninstall(unittest.TestCase):
    """Remove NOVA through the engine protocol (demo camera starting as installed)."""

    def test_uninstall_runs_to_stock(self):
        msgs, bad, code, _ = run_engine(user, extra_args=("--mode", "uninstall", "--simulate", "installed"))
        self.assertEqual(bad, [])
        done = msgs[-1]
        self.assertEqual(done["code"], 0, done)
        self.assertIn("back to Panasonic firmware", done["result"])
        keys = [m.get("key") for m in msgs if m["t"] == "prompt" and m["kind"] == "screen"]
        for needed in ("uninstall-risk", "uninstall-confirm", "uninstall-after"):
            self.assertIn(needed, keys)
        names = [m for m in msgs if m["t"] == "phases"][0]["names"]
        self.assertEqual(names, ["Connect", "Prepare card", "Remove", "Finish"])

    def test_uninstall_on_a_stock_camera_changes_nothing(self):
        msgs, bad, code, _ = run_engine(user, extra_args=("--mode", "uninstall", "--simulate", "stock"))
        self.assertEqual(msgs[-1]["code"], 0)
        self.assertIn("already has Panasonic", msgs[-1]["result"])
        self.assertNotIn("uninstall-confirm", [m.get("key") for m in msgs if m["t"] == "prompt"])

    def test_the_first_screen_offers_install_or_remove(self):
        # no --mode: the engine asks; answer 'secondary' (Remove) and reach the uninstall path
        def choose_remove(m):
            if m.get("key") == "mode":
                return "secondary"
            return user(m)
        msgs, bad, code, _ = run_engine(choose_remove, extra_args=("--simulate", "installed"))
        self.assertEqual(msgs[-1]["code"], 0)
        self.assertIn("back to Panasonic", msgs[-1]["result"])
        mode = next(m for m in msgs if m["t"] == "prompt" and m.get("key") == "mode")
        self.assertEqual(mode["button"], "Install NOVA")
        self.assertIn("Remove NOVA", mode["secondary"])


class TestEngineStops(unittest.TestCase):
    def test_declining_the_risk_screen_stops_cleanly(self):
        msgs, bad, code, _ = run_engine(lambda m: "secondary" if m.get("key") == "risk" else user(m))
        self.assertEqual(bad, [])
        done = msgs[-1]
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["code"], 5)                        # EXIT_ABORTED
        self.assertEqual(code, 5)
        self.assertFalse([m for m in msgs if m["t"] == "step"], "nothing may start after declining")

    def test_cancel_stops_at_the_next_question(self):
        msgs, bad, code, _ = run_engine(user, cancel_at=3)
        self.assertEqual(bad, [])
        self.assertEqual(msgs[-1]["t"], "done")
        self.assertEqual(msgs[-1]["code"], 5)

    def test_declining_the_update_confirmation_writes_nothing(self):
        msgs, bad, code, _ = run_engine(lambda m: "secondary" if str(m.get("key", "")).startswith("confirm") else user(m))
        done = msgs[-1]
        self.assertEqual(done["code"], 5)
        self.assertIn("Nothing was written", done["result"])
        self.assertIn("SD card was prepared", done["result"], "the message must be truthful: the card was prepared")
        self.assertFalse([m for m in msgs if m["t"] == "prompt" and str(m.get("key", "")).startswith("update-")],
                         "the update screen must not appear after declining")


class EngineWire:
    """Stand-in stdout for EngineUI: records lines and can simulate a closed app pipe."""

    def __init__(self):
        self.lines, self.broken = [], False

    def write(self, s):
        if self.broken:
            raise BrokenPipeError("pipe closed")
        self.lines.append(s)
        return len(s)

    def flush(self):
        if self.broken:
            raise BrokenPipeError("pipe closed")


class TestEngineUI(unittest.TestCase):
    """The question/answer path without a subprocess: a broken pipe or a cancel must never leave a prompt hanging."""

    def make_ui(self):
        wire = EngineWire()
        return EngineUI(None, out=wire), wire

    @staticmethod
    def in_thread(fn):
        out = {}

        def run():
            try:
                out["value"] = fn()
            except BaseException as e:          # the test inspects what was raised
                out["error"] = e
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t, out

    def wait_for_prompt(self, wire, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if wire.lines:
                return json.loads(wire.lines[-1])
            time.sleep(0.01)
        self.fail("no prompt was written")

    def test_broken_pipe_during_a_prompt_aborts_instead_of_hanging(self):
        ui, wire = self.make_ui()
        wire.broken = True
        t, out = self.in_thread(lambda: ui.ask_yes("Continue?"))
        t.join(2.0)
        self.assertFalse(t.is_alive(), "ask_yes hung on a broken pipe")
        self.assertIsInstance(out.get("error"), InstallerError)
        self.assertEqual(out["error"].code, EXIT_ABORTED)

    def test_failed_send_between_prompts_is_remembered(self):
        ui, wire = self.make_ui()
        wire.broken = True
        ui.send({"t": "say", "text": "hello"})
        self.assertTrue(ui.cancelled)
        t, out = self.in_thread(lambda: ui.ask_yes("Continue?"))
        t.join(2.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(out["error"].code, EXIT_ABORTED)

    def test_cancel_while_waiting_for_an_answer(self):
        ui, wire = self.make_ui()
        t, out = self.in_thread(lambda: ui.ask_yes("Continue?"))
        self.wait_for_prompt(wire)
        ui.deliver({"t": "cancel"})
        t.join(2.0)
        self.assertFalse(t.is_alive(), "cancel did not wake the waiting prompt")
        self.assertEqual(out["error"].code, EXIT_ABORTED)

    def test_cancel_before_the_first_question(self):
        ui, wire = self.make_ui()
        ui.cancel()
        with self.assertRaises(InstallerError) as cm:
            ui.ask_yes("Continue?")
        self.assertEqual(cm.exception.code, EXIT_ABORTED)
        self.assertEqual(wire.lines, [])

    def test_reply_must_match_the_current_prompt(self):
        ui, wire = self.make_ui()
        t, out = self.in_thread(lambda: ui.ask_yes("Continue?"))
        prompt = self.wait_for_prompt(wire)
        ui.deliver({"t": "reply", "id": "p999", "value": True})      # belongs to no prompt
        time.sleep(0.1)
        self.assertTrue(t.is_alive(), "a reply for another prompt must not be accepted")
        ui.deliver({"t": "reply", "id": prompt["id"], "value": True})
        t.join(2.0)
        self.assertFalse(t.is_alive())
        self.assertIs(out.get("value"), True)


if __name__ == "__main__":
    unittest.main()
