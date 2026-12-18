"""Offline unit tests for NOVA Webcam that do not need numpy or Pillow.

Covers the output pump (frame-level errors, sink failures, close vs. a live writer), the v4l2 partial-write loop,
start-up stop handling in gx80cam, the preview channel (non-blocking sends, no lost wake-up) and the engine's
shutdown wait. The Pillow-dependent tests live in test_webcam.py and test_protocol.py.
"""
from __future__ import annotations

import io
import json
import queue
import socket
import sys
import tempfile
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


class TestPreviewLoop(unittest.TestCase):
    class Target:
        def __init__(self, frame_seq=0, frame=None):
            self.frame_seq, self.frame = frame_seq, frame
            self.stop_evt, self.done = threading.Event(), threading.Event()
            self.waits = []

        @property
        def running(self):
            return not self.done.is_set()

        def wait_frame(self, last_wake, timeout=0.1):
            self.waits.append(last_wake)
            if self.frame_seq != last_wake:
                return self.frame_seq
            self.stop_evt.wait(timeout)
            return self.frame_seq

        def snapshot(self):
            return self.frame, 0, 0.0, None

    class Img:
        width, height = 16, 9

        def save(self, buf, fmt, **kw):
            buf.write(b"jpg")

    def test_idle_preview_does_not_busy_spin_before_the_first_frame(self):
        target = self.Target(frame_seq=0, frame=None)
        buf, wire = io.StringIO(), web_engine.Wire(io.StringIO())
        th = threading.Thread(target=web_engine._preview_loop, args=(target, wire, core),
                              kwargs={"interval": 1})
        th.start()
        time.sleep(0.25)
        target.done.set()
        target.stop_evt.set()
        th.join(1.0)
        self.assertFalse(th.is_alive())
        self.assertLess(len(target.waits), 10)
        self.assertGreaterEqual(len(target.waits), 1)

    def test_repeated_source_frame_does_not_busy_spin_when_frame_seq_differs(self):
        target = self.Target(frame_seq=100, frame=frame(seq=5))
        out = io.StringIO()
        wire = web_engine.Wire(out)
        with mock.patch.object(core, "preview_image", return_value=self.Img()):
            th = threading.Thread(target=web_engine._preview_loop, args=(target, wire, core),
                                  kwargs={"interval": 0})
            th.start()
            time.sleep(0.25)
            target.done.set()
            target.stop_evt.set()
            th.join(1.0)
        self.assertFalse(th.is_alive())
        self.assertLess(len(target.waits), 20)
        msgs = [json.loads(l) for l in out.getvalue().splitlines() if l.strip()]
        self.assertEqual([m["t"] for m in msgs], ["frame"])
        self.assertIn("jpg", msgs[0])
        self.assertGreater(len(msgs[0]["jpg"]), 0)


class TestEngineBadResolution(unittest.TestCase):
    def test_malformed_resolution_emits_error_and_stopped(self):
        ev = queue.Queue()
        eng = core.Engine("not-a-size", test=True, plan=core.OutputPlan(None, http=False), events=ev)
        eng.start()
        self.assertTrue(eng.stop(5.0))
        events = drain(ev)
        kinds = [k for k, _ in events]
        self.assertIn("error", kinds)
        self.assertEqual(kinds[-1], "stopped")
        self.assertTrue(any(k == "error" and p.text for k, p in events if k == "error"))


class TestCommandFiltering(unittest.TestCase):
    def test_null_and_non_object_commands_do_not_quit_or_crash(self):
        out = io.StringIO()
        cmds = io.StringIO('null\n[]\n"str"\n42\n{"t":"help"}\n')
        with mock.patch.object(web_engine, "environment", return_value={}), \
                mock.patch.object(web_engine, "help_message", return_value={"title": "t", "text": "x", "actions": []}):
            code = web_engine.run(argv_in=cmds, out=out)
        msgs = [json.loads(l) for l in out.getvalue().splitlines() if l.strip()]
        kinds = [m["t"] for m in msgs]
        self.assertEqual(code, 0)
        self.assertIn("help", kinds)
        self.assertEqual(kinds[-1], "done")


class TestUsbClose(unittest.TestCase):
    def make_source(self, alive):
        class FakeThread:
            def __init__(self, alive):
                self.alive, self.joins = alive, []

            def join(self, timeout=None):
                self.joins.append(timeout)

            def is_alive(self):
                return self.alive

        class FakeRing:
            def __init__(self):
                self.stop = threading.Event()
                self.hdr_calls, self.commands = 0, []

            def hdr(self):
                self.hdr_calls += 1
                return types.SimpleNamespace(diag=lambda: "diag", diag2=lambda: "diag2")

            def command(self, n):
                self.commands.append(n)

        class FakeU:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.ring, src.th, src.u = FakeRing(), FakeThread(alive), FakeU()
        src.pool = src.ppool = None
        src.started, src.stop_on_exit = False, False
        return src

    def test_close_leaves_usb_untouched_when_reader_does_not_stop(self):
        src = self.make_source(alive=True)
        src.close()
        self.assertEqual(src.th.joins, [6])
        self.assertFalse(src.u.closed)
        self.assertEqual(src.ring.hdr_calls, 0)
        self.assertEqual(src.ring.commands, [])
        self.assertTrue(src.ring.stop.is_set())
        src.th.alive = False
        src.close()
        self.assertTrue(src.u.closed)
        self.assertEqual(src.ring.hdr_calls, 1)

    def test_close_finishes_when_reader_already_exited(self):
        src = self.make_source(alive=False)
        src.close()
        self.assertEqual(src.th.joins, [6])
        self.assertTrue(src.u.closed)
        self.assertEqual(src.ring.hdr_calls, 1)


class TestHudPoolBounds(unittest.TestCase):
    class Future:
        def __init__(self):
            self.callbacks = []

        def add_done_callback(self, cb):
            self.callbacks.append(cb)

        def finish(self):
            for cb in list(self.callbacks):
                cb(self)

    class Pool:
        def __init__(self):
            self.submitted = []

        def submit(self, fn, *args):
            fut = TestHudPoolBounds.Future()
            self.submitted.append((fn, args, fut))
            return fut

    def make_source(self):
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.hud, src.pool, src.stats = object(), self.Pool(), {}
        src._hud_ensure_state()
        return src

    def test_hud_frame_submissions_are_capped(self):
        src = self.make_source()
        limit = src.HUD_FRAME_LIMIT
        futs = [src._hud_frame_submit(frame(i)) for i in range(limit + 2)]
        self.assertEqual(len(src.pool.submitted), limit)
        self.assertTrue(all(f is not None for f in futs[:limit]))
        self.assertTrue(all(f is None for f in futs[limit:]))
        self.assertEqual(src.stats.get("hud_dropped"), 2)
        src.pool.submitted[0][2].finish()
        self.assertIsNotNone(src._hud_frame_submit(frame(99)))
        self.assertEqual(len(src.pool.submitted), limit + 1)

    def test_osd_updates_are_coalesced_to_latest_pending(self):
        src = self.make_source()
        calls = []
        self.assertTrue(src._hud_osd_submit(lambda: calls.append(1)))
        self.assertTrue(src._hud_osd_submit(lambda: calls.append(2)))
        self.assertTrue(src._hud_osd_submit(lambda: calls.append(3)))
        self.assertEqual(len(src.pool.submitted), 1)
        fn, args, _ = src.pool.submitted[0]
        fn(*args)
        self.assertEqual(calls, [1, 3])
        self.assertFalse(src._hud_osd_running)
        self.assertIsNone(src._hud_osd_next)


class TestCliSinkCleanup(unittest.TestCase):
    def test_sink_creation_failure_closes_the_source(self):
        class FakeSrc:
            def __init__(self):
                self.closed = False

            def __next__(self):
                return frame(1, b"\xff\xd8\xff\xd9")

            def close(self):
                self.closed = True

        src = FakeSrc()
        with mock.patch.object(gx80cam, "make_source", return_value=src), \
                mock.patch.object(gx80cam, "make_sink", side_effect=OSError("sink failed")):
            code = gx80cam.main(["--source", "test", "--sink", "null"])
        self.assertEqual(code, 2)
        self.assertTrue(src.closed)

    def test_selftest_missing_module_gives_a_clean_error(self):
        with mock.patch.object(gx80cam, "log") as lg:
            code = gx80cam.main(["--selftest"])
        self.assertEqual(code, 2)
        self.assertTrue(any("gx80cam_selftest" in str(c) for c in lg.call_args_list))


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


class TestHudFrameErrors(unittest.TestCase):
    def test_blend_error_returns_original_frame_and_counts(self):
        class BadHud:
            def blend(self, data, size):
                raise ValueError("bad jpeg")
        f0, stats = frame(7, b"original"), {}
        out = gx80cam._hud_thread_job(BadHud(), f0, stats)
        self.assertIs(out, f0)
        self.assertEqual(stats.get("hud_errors"), 1)

    def test_future_exception_drops_only_that_frame(self):
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.q, src.layer, src.stats = queue.Queue(), False, {}

        class BadFuture:
            def result(self):
                raise ValueError("blend failed")
        src.q.put(BadFuture())
        src.q.put(frame(3, b"good"))
        got = src.__next__()
        self.assertEqual(got.seq, 3)
        self.assertEqual(src.stats.get("hud_errors"), 1)
        self.assertIs(src.last, got)

    def test_osd_signature_updates_only_after_success(self):
        class Hud:
            fail = True

            def set_osd(self, rgba, size=None):
                if self.fail:
                    raise RuntimeError("osd failed")
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.hud, src._hud_sig = Hud(), 5
        with self.assertRaises(RuntimeError):
            src._hud_apply_osd(None, None, 99)
        self.assertEqual(src._hud_sig, 5)
        src.hud.fail = False
        src._hud_apply_osd(None, None, 99)
        self.assertEqual(src._hud_sig, 99)


class TestRingInvalidSlot(unittest.TestCase):
    def test_invalid_slot_backs_off_instead_of_busy_loop(self):
        class Hdr:
            state, last_err, latest, nslots, seq, now, slot_size = 1, 0, 0, 1, 9, 0, 1000
            slots = [(0, 10, 0x1000, 0)]

            def ok(self):
                return True

            def diag(self):
                return ""

            def diag2(self):
                return ""
        ring = gx80cam.Ring(types.SimpleNamespace(read=lambda a, n: b"\0" * n), 0x800000)
        ring.hdr = lambda: Hdr()
        clock, sleeps = {"t": 0.0}, []

        def fake_sleep(dt):
            sleeps.append(dt)
            clock["t"] += dt
            if len(sleeps) >= 300:
                ring.stop.set()
        with mock.patch.object(gx80cam.time, "time", side_effect=lambda: clock["t"]), \
                mock.patch.object(gx80cam.time, "sleep", side_effect=fake_sleep):
            self.assertEqual(list(ring.frames()), [])
        self.assertGreaterEqual(len(sleeps), 300)
        self.assertTrue(all(dt > 0 for dt in sleeps))
        self.assertIn(0.1, sleeps)


class TestWifiSourceStop(unittest.TestCase):
    def make(self):
        src = gx80cam.WifiSource.__new__(gx80cam.WifiSource)
        src.stop, src.alive, src.stop_evt = threading.Event(), True, None
        src.port, src.base, src.cgi = 49199, "http://x", lambda **kw: ""

        class Sock:
            closed = False

            def recvfrom(self, n):
                time.sleep(0.01)
                raise socket.timeout()

            def close(self):
                self.closed = True
        src.sock = Sock()
        return src

    def test_next_stops_after_close(self):
        src = self.make()
        threading.Timer(0.05, src.stop.set).start()
        t0 = time.monotonic()
        with self.assertRaises(StopIteration):
            next(src)
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_external_stop_event_interrupts_next(self):
        src = self.make()
        ev = threading.Event()
        src.stop_evt = ev
        threading.Timer(0.05, ev.set).start()
        with self.assertRaises(StopIteration):
            next(src)

    def test_close_stops_keepalive_and_closes_socket(self):
        src = self.make()
        src.keep = threading.Thread(target=src._keepalive, args=(10, 0), daemon=True)
        src.keep.start()
        time.sleep(0.05)
        src.close()
        self.assertFalse(src.keep.is_alive())
        self.assertTrue(src.sock.closed)
        self.assertTrue(src.stop.is_set())

    def test_make_source_passes_stop_event(self):
        ev = threading.Event()
        captured = {}

        class W:
            def __init__(self, *a, **kw):
                captured.update(kw)
        args = types.SimpleNamespace(source="wifi:192.168.54.1", udp_port=49199, restream=0.0,
                                     wifi_size="vga", stop_evt=ev)
        with mock.patch.object(gx80cam, "WifiSource", W):
            gx80cam.make_source(args)
        self.assertIs(captured.get("stop_evt"), ev)


class TestCapwinScanStop(unittest.TestCase):
    def test_capwin_scan_enables_stop_on_exit_and_closes(self):
        seen = {}

        class FakeSrc:
            def __init__(self, args):
                seen["stop"] = args.stop_on_exit
                self.ring = types.SimpleNamespace(hdr=lambda: types.SimpleNamespace(state=0, last_err=0))

            def close(self):
                seen["closed"] = True
        with mock.patch.object(gx80cam, "UsbSource", FakeSrc):
            with self.assertRaises(gx80cam.UsbError):
                gx80cam.capwin_scan(types.SimpleNamespace(stop_on_exit=False))
        self.assertTrue(seen.get("stop"))
        self.assertTrue(seen.get("closed"))

    def test_stop_stream_without_header_is_clean_error(self):
        class FakeU:
            closed = False

            def open(self):
                pass

            def close(self):
                self.closed = True
        u, logs = FakeU(), []
        with mock.patch.object(gx80cam, "LibUsb", lambda: u), \
                mock.patch.object(gx80cam, "E2Transport", lambda *a, **k: object()), \
                mock.patch.object(gx80cam.Ring, "locate", return_value=None), \
                mock.patch.object(gx80cam, "log", side_effect=lambda *a: logs.append(" ".join(map(str, a)))):
            rc = gx80cam.main(["--stop-stream"])
        self.assertEqual(rc, 2)
        self.assertTrue(u.closed)
        self.assertTrue(any("not found" in s for s in logs))


class TestDumpPaths(unittest.TestCase):
    def test_dump_dir_is_created(self):
        with tempfile.TemporaryDirectory() as d:
            engine = Path(d) / "engine"
            engine.mkdir()
            with mock.patch.object(gx80cam, "__file__", str(engine / "gx80cam.py")):
                p = gx80cam._dump_path("x.json")
            self.assertEqual(Path(p), Path(d) / "dumps" / "x.json")
            self.assertTrue(Path(p).parent.is_dir())

    def test_unwritable_dump_dir_falls_back_to_temp(self):
        with tempfile.TemporaryDirectory() as d:
            engine, alt = Path(d) / "engine", Path(d) / "alt"
            engine.mkdir()
            alt.mkdir()
            (Path(d) / "dumps").write_text("a file, not a folder")
            with mock.patch.object(gx80cam, "__file__", str(engine / "gx80cam.py")), \
                    mock.patch.object(gx80cam.tempfile, "gettempdir", return_value=str(alt)):
                p = gx80cam._dump_path("x.json")
            self.assertEqual(Path(p), alt / "nova-webcam-dumps" / "x.json")
            self.assertTrue(Path(p).parent.is_dir())


class TestFfmpegSinkClose(unittest.TestCase):
    class Stdin:
        def close(self):
            raise BrokenPipeError()

    class Proc:
        def __init__(self, fail_waits):
            self.stdin, self.fail_waits = TestFfmpegSinkClose.Stdin(), fail_waits
            self.waits, self.terminated, self.killed = [], False, False

        def wait(self, timeout=None):
            self.waits.append(timeout)
            if len(self.waits) <= self.fail_waits:
                raise gx80cam.subprocess.TimeoutExpired("ffmpeg", timeout)
            return 0

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.killed = True

    def test_close_handles_broken_pipe_and_terminates_on_timeout(self):
        sink = gx80cam.FfmpegSink([], 30)
        p = self.Proc(fail_waits=1)
        sink.p = p
        sink.close()
        self.assertIsNone(sink.p)
        self.assertTrue(p.terminated)
        self.assertFalse(p.killed)
        self.assertEqual(p.waits, [10, 2])

    def test_close_kills_when_terminate_times_out(self):
        sink = gx80cam.FfmpegSink([], 30)
        p = self.Proc(fail_waits=2)
        sink.p = p
        sink.close()
        self.assertTrue(p.terminated)
        self.assertTrue(p.killed)
        self.assertEqual(p.waits, [10, 2, 2])


class TestMjpegFileSourceClose(unittest.TestCase):
    def test_file_is_closed_and_close_is_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.mjpg"
            path.write_bytes(b"\xff\xd8\xff\xd9")
            src = gx80cam.MjpegFileSource(str(path))
            f = src.f
            self.assertFalse(f.closed)
            src.close()
            self.assertTrue(f.closed)
            self.assertIsNone(src.f)
            src.close()


class TestHttpOutputClose(unittest.TestCase):
    def test_http_output_close_does_not_server_close_twice(self):
        calls = []

        class Sink:
            closed = 0

            def close(self):
                self.closed += 1
            srv = types.SimpleNamespace(server_close=lambda: calls.append(1))
        out = core.HttpOutput.__new__(core.HttpOutput)
        out.sink = Sink()
        out.close()
        self.assertEqual(out.sink.closed, 1)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
