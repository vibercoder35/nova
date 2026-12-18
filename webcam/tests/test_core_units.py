"""Offline unit tests for NOVA Webcam that do not need numpy or Pillow.

Covers the output pump (frame-level errors, sink failures, close vs. a live writer), the v4l2 partial-write loop,
start-up stop handling in gx80cam, the preview channel (non-blocking sends, no lost wake-up) and the engine's
shutdown wait. The Pillow-dependent tests live in test_webcam.py and test_protocol.py.
"""
from __future__ import annotations

import io
import json
import queue
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parent.parent / "engine"
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(APP))
sys.dont_write_bytecode = True

from gx80webcam import core, helptext  # noqa: E402
from gx80webcam import engine as web_engine  # noqa: E402

gx80cam = core.gx80cam


def frame(seq=1, data=b"\xff\xd8\xff\xd9"):
    return gx80cam.Frame("jpeg", 16, 16, data, seq)


def drain(q):
    out = []
    try:
        while True:
            out.append(q.get_nowait())
    except queue.Empty:
        return out


def wait_for(cond, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.01)
    return False


class FakeOut(core.Output):
    name = "fake"

    def __init__(self):
        self.frames, self.closes = [], 0

    def write(self, fr):
        self.frames.append(fr)

    def close(self):
        self.closes += 1


class TestOutputPump(unittest.TestCase):
    def test_frame_error_skips_one_frame_and_keeps_the_output(self):
        class Flaky(core.Output):
            name = "flaky"

            def __init__(self):
                self.seq, self.closes = [], 0

            def write(self, fr):
                if fr.seq == 1:
                    raise core.FrameError("bad frame")
                self.seq.append(fr.seq)

            def close(self):
                self.closes += 1
        warns, flaky, good = [], Flaky(), FakeOut()
        pump = core.OutputPump([flaky, good], on_warn=warns.append)
        for i in (1, 2, 3):
            pump.put(frame(i))
            time.sleep(0.03)
        self.assertTrue(wait_for(lambda: flaky.seq == [2, 3] and len(good.frames) >= 3))
        self.assertTrue(pump.close(2.0))
        self.assertEqual(flaky.seq, [2, 3])
        self.assertEqual(flaky.closes, 1)
        self.assertEqual(good.closes, 1)
        self.assertEqual(warns, [])

    def test_sink_failure_still_drops_the_output_with_a_warning(self):
        class Bad(core.Output):
            name = "bad"
            label = "bad sink"

            def __init__(self):
                self.closes = 0

            def write(self, fr):
                raise OSError("device gone")

            def close(self):
                self.closes += 1
        warns, bad, good = [], Bad(), FakeOut()
        pump = core.OutputPump([bad, good], on_warn=warns.append)
        pump.put(frame(1))
        self.assertTrue(wait_for(lambda: len(good.frames) == 1 and warns))
        self.assertEqual(bad.closes, 1)
        self.assertTrue(pump.close(2.0))
        self.assertEqual(len(warns), 1)
        self.assertIn("device gone", warns[0])
        self.assertEqual(bad.closes, 1)                   # dropped once, not closed again by close()

    def test_persistent_frame_error_eventually_drops_the_output(self):
        class AlwaysBad(core.Output):
            name = "cam"
            label = "virtual cam"

            def __init__(self):
                self.calls, self.closes = 0, 0

            def write(self, fr):
                self.calls += 1
                raise core.FrameError("closed")

            def close(self):
                self.closes += 1
        warns, bad, good = [], AlwaysBad(), FakeOut()
        pump = core.OutputPump([bad, good], on_warn=warns.append)
        pump.FRAME_ERROR_LIMIT = 3
        for i in range(1, 6):
            pump.put(frame(i))
            time.sleep(0.03)
        self.assertTrue(wait_for(lambda: len(good.frames) >= 5 and warns))
        self.assertEqual(bad.calls, 3)                    # dropped on the third failure in a row
        self.assertEqual(bad.closes, 1)
        self.assertEqual(len(warns), 1)
        self.assertIn("virtual cam", warns[0])
        self.assertIn("3 frames", warns[0])
        self.assertTrue(pump.close(2.0))
        self.assertEqual(bad.closes, 1)                   # dropped once, not closed again by close()

    def test_frame_error_counter_resets_after_a_good_frame(self):
        class Flaky(core.Output):
            name = "flaky"

            def __init__(self):
                self.ok, self.closes = [], 0

            def write(self, fr):
                if fr.seq % 2:
                    raise core.FrameError("bad")
                self.ok.append(fr.seq)

            def close(self):
                self.closes += 1
        warns, flaky = [], Flaky()
        pump = core.OutputPump([flaky], on_warn=warns.append)
        pump.FRAME_ERROR_LIMIT = 2
        for i in range(1, 7):
            pump.put(frame(i))
            time.sleep(0.03)
        self.assertTrue(wait_for(lambda: flaky.ok == [2, 4, 6]))
        self.assertEqual(warns, [])
        self.assertTrue(pump.close(2.0))
        self.assertEqual(flaky.closes, 1)

    def test_close_does_not_close_an_output_under_a_live_writer(self):
        class Blocked(core.Output):
            name = "blocked"

            def __init__(self):
                self.entered, self.release, self.closes = threading.Event(), threading.Event(), 0

            def write(self, fr):
                self.entered.set()
                self.release.wait(5.0)

            def close(self):
                self.closes += 1
        out = Blocked()
        pump = core.OutputPump([out])
        pump.put(frame(1))
        self.assertTrue(out.entered.wait(2.0))
        self.assertFalse(pump.close(0.05))               # still writing: do NOT close its outputs from here
        self.assertEqual(out.closes, 0)
        out.release.set()
        self.assertTrue(pump.close(2.0))                 # the worker closes its outputs when it stops
        self.assertEqual(out.closes, 1)
        self.assertTrue(pump.close(0.5))                 # idempotent
        self.assertEqual(out.closes, 1)

    def test_put_after_close_is_ignored(self):
        out = FakeOut()
        pump = core.OutputPump([out])
        self.assertTrue(pump.close(2.0))
        pump.put(frame(1))
        time.sleep(0.03)
        self.assertEqual(out.frames, [])
        self.assertEqual(out.closes, 1)


class TestV4L2Writes(unittest.TestCase):
    def sink(self, mjpeg=True):
        s = gx80cam.V4L2Sink.__new__(gx80cam.V4L2Sink)
        s.fd, s.mjpeg, s.w, s.h, s.limited, s.swap, s.raw_limited = 7, mjpeg, 4, 4, True, False, False
        return s

    def test_write_all_loops_short_writes_and_eintr(self):
        sent, calls = bytearray(), {"n": 0}

        def fake_write(fd, view):
            calls["n"] += 1
            if calls["n"] == 1:
                n = 1
            elif calls["n"] == 2:
                raise InterruptedError()
            else:
                n = min(3, len(view))
            sent.extend(bytes(view[:n]))
            return n
        payload = b"abcdef"
        with mock.patch.object(gx80cam.os, "write", side_effect=fake_write):
            gx80cam._write_all(7, payload)
        self.assertEqual(bytes(sent), payload)
        self.assertEqual(calls["n"], 4)

    def test_write_all_rejects_a_zero_write(self):
        with mock.patch.object(gx80cam.os, "write", return_value=0):
            with self.assertRaises(OSError):
                gx80cam._write_all(7, b"abc")

    def test_v4l2_mjpeg_sink_writes_the_whole_frame(self):
        sink, sent = self.sink(mjpeg=True), bytearray()

        def fake_write(fd, view):
            n = min(2, len(view))
            sent.extend(bytes(view[:n]))
            return n
        with mock.patch.object(gx80cam.os, "write", side_effect=fake_write):
            sink.write(frame(1, b"abcdef"))
        self.assertEqual(bytes(sent), b"abcdef")

    def test_conversion_error_is_a_frame_data_error(self):
        sink = self.sink(mjpeg=False)
        with mock.patch.object(gx80cam, "jpeg_to_yuyv", side_effect=ValueError("bad jpeg")):
            with self.assertRaises(gx80cam.FrameDataError):
                sink.write(frame(1))
        with self.assertRaises(gx80cam.FrameDataError):
            sink.write(gx80cam.Frame("weird", 4, 4, b"x", 1))

    def test_v4l2_output_maps_frame_data_error_to_frame_error(self):
        out = core.V4L2Output.__new__(core.V4L2Output)

        class Sink:
            def write(self, fr):
                raise gx80cam.FrameDataError("bad frame")
        out.sink = Sink()
        with self.assertRaises(core.FrameError):
            out.write(frame(1))


class TestStartupStop(unittest.TestCase):
    def usb_stub(self, ev=None):
        u = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        u.stop_evt = ev
        u.args = types.SimpleNamespace(start="mjpeg")
        return u

    def test_await_first_frame_stops_at_once_when_stop_is_set(self):
        ev = threading.Event()
        u = self.usb_stub(ev)
        u.ring = types.SimpleNamespace(hdr=lambda: types.SimpleNamespace(state=1, produced=0))
        args = types.SimpleNamespace(hd_timeout=5.0, tv_hd=False)
        threading.Timer(0.05, ev.set).start()
        t0 = time.monotonic()
        with self.assertRaises(gx80cam.Stopped):
            u._await_first_frame(args)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_start_checks_stop_before_talking_to_the_camera(self):
        ev = threading.Event()
        ev.set()
        u = self.usb_stub(ev)

        def must_not_be_called(*a):
            raise AssertionError("ring.command called after stop")
        u.ring = types.SimpleNamespace(command=must_not_be_called)
        with self.assertRaises(gx80cam.Stopped):
            u._start(1, 0)

    def test_start_retry_wait_wakes_on_stop(self):
        ev = threading.Event()
        u = self.usb_stub(ev)
        u.ring = types.SimpleNamespace(command=lambda *a: -1)
        threading.Timer(0.05, ev.set).start()
        t0 = time.monotonic()
        with self.assertRaises(gx80cam.Stopped):
            u._start(1, 0)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_engine_passes_stop_evt_to_opener_and_a_stop_is_not_an_error(self):
        captured = {}

        def opener(args):
            captured["stop_evt"] = args.stop_evt
            args.stop_evt.set()
            raise gx80cam.Stopped()
        ev = queue.Queue()
        eng = core.Engine("320x240", test=True, plan=core.OutputPlan(None, http=False), events=ev, opener=opener)
        eng.start()
        self.assertTrue(eng.stop(5.0))
        events = drain(ev)
        self.assertIs(captured["stop_evt"], eng.stop_evt)
        self.assertFalse(any(k == "error" for k, _ in events))
        self.assertEqual(events[-1][0], "stopped")


class TestWireAndPreviewWakeup(unittest.TestCase):
    def test_try_send_skips_when_the_wire_is_busy(self):
        buf = io.StringIO()
        wire = web_engine.Wire(buf)
        self.assertTrue(wire.try_send(t="frame", w=1))
        self.assertEqual(json.loads(buf.getvalue().splitlines()[0])["t"], "frame")
        got = {}
        wire.lock.acquire()
        try:
            def send():
                t0 = time.monotonic()
                got["ok"] = wire.try_send(t="frame", w=2)
                got["dt"] = time.monotonic() - t0
            th = threading.Thread(target=send)
            th.start()
            th.join(1.0)
            self.assertFalse(th.is_alive())
            self.assertFalse(got["ok"])
            self.assertLess(got["dt"], 0.5)
        finally:
            wire.lock.release()
        wire.send(t="status", text="done")               # control messages still go through
        self.assertIn('"status"', buf.getvalue())

    def test_wait_frame_returns_on_new_frame_without_lost_wakeup(self):
        eng = core.Engine("320x240", test=True, plan=core.OutputPlan(None, http=False))
        eng.frame_seq = 3
        self.assertEqual(eng.wait_frame(2, 1.0), 3)     # a new frame is already there: no wait
        got = {}

        def waiter():
            t0 = time.monotonic()
            got["seq"] = eng.wait_frame(3, 2.0)
            got["dt"] = time.monotonic() - t0
        th = threading.Thread(target=waiter)
        th.start()
        time.sleep(0.05)
        with eng.frame_cond:
            eng.frame_seq = 4
            eng.frame_cond.notify_all()
        th.join(1.0)
        self.assertEqual(got.get("seq"), 4)
        self.assertLess(got.get("dt", 9.0), 0.5)


class TestEngineShutdown(unittest.TestCase):
    class FakeEngine:
        stop_results: list = []
        instances: list = []

        def __init__(self, res, test=False, events=None, hud=True, **kw):
            self.url, self.events = None, events
            self.stop_evt, self.frame_evt = threading.Event(), threading.Event()
            self.stop_calls, self._alive = [], True
            self.results = list(TestEngineShutdown.FakeEngine.stop_results)
            self.thread = self
            TestEngineShutdown.FakeEngine.instances.append(self)

        @property
        def running(self):
            return self._alive

        def start(self):
            pass

        def snapshot(self):
            return None, 0, 0.0, None

        def wait_frame(self, last_seq, timeout=0.1):
            self.stop_evt.wait(timeout)
            return last_seq

        def stop(self, timeout=5.0):
            self.stop_calls.append(timeout)
            ok = self.results.pop(0) if self.results else True
            if ok:
                self._alive = False
            return ok

    def run_engine(self, stop_results):
        self.FakeEngine.stop_results = list(stop_results)
        self.FakeEngine.instances = []
        out = io.StringIO()
        cmds = io.StringIO('{"t":"start","res":"320x240","test":true}\n{"t":"quit"}\n')
        with mock.patch.object(core, "Engine", self.FakeEngine):
            code = web_engine.run(argv_in=cmds, out=out)
        msgs = [json.loads(l) for l in out.getvalue().splitlines() if l.strip()]
        return code, msgs, self.FakeEngine.instances[0]

    def test_done_waits_for_the_worker_to_stop(self):
        code, msgs, eng = self.run_engine([True])
        self.assertEqual(code, 0)
        self.assertEqual(eng.stop_calls, [6.0])
        self.assertEqual(msgs[-1]["t"], "done")

    def test_a_slow_stop_waits_again_before_done(self):
        code, msgs, eng = self.run_engine([False, True])
        self.assertEqual(code, 0)
        self.assertEqual(eng.stop_calls, [6.0, 4.0])      # total 10 s, below the app's 12 s quit wait
        self.assertEqual(msgs[-1]["t"], "done")
        self.assertTrue(any(m.get("t") == "status" and "stop" in m.get("text", "").lower() for m in msgs))

    def test_done_is_still_sent_when_the_worker_never_stops(self):
        code, msgs, eng = self.run_engine([False, False])
        self.assertEqual(code, 0)
        self.assertEqual(len(eng.stop_calls), 2)
        self.assertEqual(msgs[-1]["t"], "done")


class TestHelpText(unittest.TestCase):
    def test_oserror_about_libusb_is_no_libusb(self):
        p = helptext.explain(OSError("libusb-1.0.so.0: cannot open shared object file"))
        self.assertEqual(p.kind, "no_libusb")

    def test_libusb_init_in_a_non_oserror_is_not_no_libusb(self):
        p = helptext.explain(RuntimeError("libusb_init failed in a helper"))
        self.assertNotEqual(p.kind, "no_libusb")

    def test_unrelated_file_not_found_is_not_no_libusb(self):
        p = helptext.explain(FileNotFoundError("settings.json not found"))
        self.assertNotEqual(p.kind, "no_libusb")

    def test_oserror_camera_not_found_is_not_no_libusb(self):
        p = helptext.explain(OSError("camera 04da:2370 not found (or no permission: udev rule)"))
        self.assertEqual(p.kind, "not_found")


class TestSingleEngineCopy(unittest.TestCase):
    def test_only_the_canonical_gx80cam_exists(self):
        self.assertTrue((ROOT / "webcam/engine/gx80cam.py").is_file())
        self.assertFalse((ROOT / "tools/webcam/gx80cam.py").exists())


if __name__ == "__main__":
    unittest.main()
