"""The JSON-lines protocol the NOVA Webcam app speaks, against a real engine process with the test picture."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

try:                                                    # the test picture source needs both (see requirements-lock.txt)
    import numpy  # noqa: F401
    import PIL  # noqa: F401
except ImportError as _e:
    raise unittest.SkipTest("NOVA Webcam tests need numpy and Pillow: %s" % _e)

ENGINE = Path(__file__).resolve().parent.parent / "engine"


def session(commands, wait=3.0):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    p = subprocess.Popen([sys.executable, "-W", "ignore", "-m", "gx80webcam", "engine"], cwd=str(ENGINE), env=env,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    out = []
    import threading

    def reader():
        for line in p.stdout:
            out.append(line)
    th = threading.Thread(target=reader, daemon=True)
    th.start()
    for c in commands:
        if isinstance(c, (int, float)):
            time.sleep(c)
        else:
            p.stdin.write(json.dumps(c) + "\n")
            p.stdin.flush()
    time.sleep(wait / 10)
    p.stdin.close()
    try:
        p.wait(timeout=15)
    finally:
        if p.poll() is None:
            p.kill()
    th.join(2)
    try:
        p.stdout.close()
    except OSError:
        pass
    return out, [json.loads(l) for l in out if l.strip()], p.returncode


class TestProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw, cls.msgs, cls.code = session(
            [{"t": "start", "res": "1920x1080", "test": True}, 3.5, {"t": "help"}, 0.5, {"t": "stop"}, 1.5, {"t": "quit"}])

    def kinds(self):
        return [m["t"] for m in self.msgs]

    def test_stdout_is_only_protocol(self):
        for l in self.raw:
            json.loads(l)                     # every line is JSON, one object per line
        self.assertEqual(self.kinds()[0], "hello")
        self.assertEqual(self.msgs[0]["protocol"], 1)
        self.assertEqual(self.msgs[0]["resolutions"], ["1920x1080"])

    def test_a_session_runs_to_done(self):
        k = self.kinds()
        for needed in ("env", "status", "started", "stats", "frame", "stopped", "done"):
            self.assertIn(needed, k)
        self.assertLess(k.index("started"), k.index("stopped"))
        self.assertEqual(k[-1], "done")
        self.assertEqual(self.code, 0)

    def test_frames_are_jpeg_and_stats_say_1080p(self):
        fr = next(m for m in self.msgs if m["t"] == "frame")
        data = base64.b64decode(fr["jpg"])
        self.assertEqual(data[:2], b"\xff\xd8")
        self.assertGreater(fr["w"], 0)
        st = [m for m in self.msgs if m["t"] == "stats" and m["fps"] > 0]
        self.assertTrue(st)
        self.assertEqual((st[-1]["w"], st[-1]["h"]), (1920, 1080))

    def test_preview_frames_are_downscaled(self):
        frames = [m for m in self.msgs if m["t"] == "frame"]
        self.assertTrue(frames)
        for m in frames:
            self.assertLessEqual(m["w"], 640)
            self.assertLessEqual(m["h"], 360)
            self.assertLessEqual(len(base64.b64decode(m["jpg"])), 200 * 1024)

    def test_help_has_text_and_actions(self):
        h = next(m for m in self.msgs if m["t"] == "help")
        self.assertIn("webcam", h["text"].lower())
        self.assertTrue(h["actions"])
        for a in h["actions"]:
            self.assertIn(a["kind"], ("copy", "url"))

    def test_closing_stdin_stops_cleanly(self):
        _, msgs, code = session([{"t": "start", "res": "1920x1080", "test": True}, 2.0])
        self.assertEqual(msgs[-1]["t"], "done")
        self.assertIn("stopped", [m["t"] for m in msgs])
        self.assertEqual(code, 0)

    def test_user_texts_do_not_use_internal_names(self):
        for m in self.msgs:
            if m.get("t") == "frame":
                continue
            blob = json.dumps(m)
            self.assertNotIn("b24", blob)
            self.assertNotIn("eveCAM", blob)
            self.assertNotIn("Help / Set up", blob)


if __name__ == "__main__":
    unittest.main()
