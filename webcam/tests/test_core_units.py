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
import struct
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

from gx80webcam import checks, core, helptext, paths  # noqa: E402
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

    def test_system_exit_from_an_output_drops_only_that_output(self):
        class Exiting(core.Output):
            name = "exiting"
            label = "exiting sink"

            def __init__(self):
                self.closes = 0

            def write(self, fr):
                raise SystemExit("this needs numpy")

            def close(self):
                self.closes += 1
        warns, bad, good = [], Exiting(), FakeOut()
        pump = core.OutputPump([bad, good], on_warn=warns.append)
        pump.put(frame(1))
        self.assertTrue(wait_for(lambda: len(good.frames) == 1 and warns))
        self.assertEqual(bad.closes, 1)
        self.assertEqual(len(warns), 1)
        self.assertIn("exiting sink", warns[0])
        self.assertIn("needs numpy", warns[0])
        self.assertTrue(pump.close(2.0))
        self.assertEqual(bad.closes, 1)
        self.assertEqual(good.closes, 1)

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

    def test_system_exit_from_preview_image_does_not_kill_the_preview_thread(self):
        target = self.Target(frame_seq=1, frame=frame(seq=5))
        wire = web_engine.Wire(io.StringIO())
        unhandled = []
        old_hook = threading.excepthook
        threading.excepthook = lambda a: unhandled.append(a.exc_type)
        try:
            with mock.patch.object(core, "preview_image", side_effect=SystemExit("needs numpy")):
                th = threading.Thread(target=web_engine._preview_loop, args=(target, wire, core),
                                      kwargs={"interval": 1}, daemon=True)
                th.start()
                time.sleep(0.3)
                self.assertTrue(th.is_alive())
                self.assertEqual(unhandled, [])
                target.done.set()
                target.stop_evt.set()
                th.join(1.0)
        finally:
            threading.excepthook = old_hook
        self.assertFalse(th.is_alive())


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

    def test_odd_or_zero_resolution_gives_a_clear_message(self):
        for res in ("0x0", "320x241", "1920x1079"):
            with self.subTest(res=res):
                ev = queue.Queue()
                eng = core.Engine(res, test=True, plan=core.OutputPlan(None, http=False), events=ev)
                eng.start()
                self.assertTrue(eng.stop(5.0))
                errs = [p for k, p in drain(ev) if k == "error"]
                self.assertEqual(len(errs), 1)
                self.assertIn("positive even", errs[0].text)
                self.assertNotEqual(errs[0].text.strip(), "2")
        self.assertEqual(core.parse_res("320X240"), (320, 240))
        for bad in ("abc", "320x", "0x240", "320x241", "320x240x1", "-2x2", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    core.parse_res(bad)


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

    def test_run_restores_stdout_and_empty_argv_does_not_read_stdin(self):
        class NoStdin:
            def __iter__(self):
                raise AssertionError("an explicit empty argv_in must not read stdin")
        saved, out = sys.stdout, io.StringIO()
        with mock.patch.object(sys, "stdin", NoStdin()):
            code = web_engine.run(argv_in=[], out=out)
        self.assertEqual(code, 0)
        self.assertIs(sys.stdout, saved)
        msgs = [json.loads(l) for l in out.getvalue().splitlines() if l.strip()]
        self.assertEqual(msgs[-1]["t"], "done")


class TestUsbClose(unittest.TestCase):
    def make_source(self, alive):
        class FakeThread:
            def __init__(self, alive):
                self.alive, self.joins, self.release = alive, [], threading.Event()
                if not alive:
                    self.release.set()

            def join(self, timeout=None):
                self.joins.append(timeout)
                if timeout is None:
                    self.release.wait(5.0)
                    if self.release.is_set():
                        self.alive = False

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
        src.pool = None
        src.started, src.stop_on_exit = False, False
        return src

    def test_close_defers_usb_cleanup_until_reader_stops(self):
        src = self.make_source(alive=True)
        src.close()
        self.assertEqual(src.th.joins[0], 6)
        self.assertEqual(src.th.joins.count(6), 1)
        self.assertTrue(src.close_pending)
        self.assertFalse(src.u.closed)
        self.assertEqual(src.ring.hdr_calls, 0)
        self.assertEqual(src.ring.commands, [])
        self.assertTrue(src.ring.stop.is_set())
        src.close()                                   # a second close while pending does not touch USB
        self.assertFalse(src.u.closed)
        src.th.release.set()                          # the watcher's join(None) now finishes
        self.assertTrue(wait_for(lambda: src.u.closed))
        self.assertFalse(src.close_pending)
        self.assertEqual(src.ring.hdr_calls, 1)

    def test_close_finishes_when_reader_already_exited(self):
        src = self.make_source(alive=False)
        src.close()
        self.assertEqual(src.th.joins, [6])
        self.assertTrue(src.u.closed)
        self.assertEqual(src.ring.hdr_calls, 1)

    def test_interruptible_ring_ignores_stop_evt_once_ring_stop_is_set(self):
        class Ring:
            def __init__(self):
                self.stop = threading.Event()

            def hdr(self):
                return "hdr"
        src = type("S", (), {})()
        src.ring = Ring()
        stop = threading.Event()
        core.make_interruptible(src, stop)
        stop.set()
        src.ring.stop.set()                         # close(): the reader loop ends through its own flag
        self.assertEqual(src.ring.hdr(), "hdr")    # the final header read in _finish_close still works
        src.ring.stop.clear()
        with self.assertRaises(core.Interrupted):
            src.ring.hdr()

    def test_close_still_logs_the_final_header_when_stop_evt_is_set(self):
        src = self.make_source(alive=False)
        stop = threading.Event()
        stop.set()
        core.make_interruptible(src, stop)
        logs = []
        with mock.patch.object(gx80cam, "log", side_effect=lambda *a: logs.append(" ".join(map(str, a)))):
            src.close()
        self.assertTrue(src.u.closed)
        self.assertTrue(any("final: diag | diag2" in s for s in logs), logs)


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

    def test_probe_region_parse_error_closes_the_sink_too(self):
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.q, src.it, src.closed = None, iter([frame(1)]), False

        def close_src():
            src.closed = True
        src.close = close_src

        class Sink:
            def __init__(self):
                self.closed = False

            def write(self, fr):
                pass

            def close(self):
                self.closed = True
        sink = Sink()
        with mock.patch.object(gx80cam, "make_source", return_value=src), \
                mock.patch.object(gx80cam, "make_sink", return_value=sink), \
                mock.patch.object(gx80cam, "log"):
            code = gx80cam.main(["--source", "usb", "--start", "mjpeg", "--sink", "null",
                                 "--probe", "label", "--regions", "bad"])
        self.assertEqual(code, 2)
        self.assertTrue(sink.closed)
        self.assertTrue(src.closed)

    def test_selftest_missing_module_gives_a_clean_error(self):
        with mock.patch.object(gx80cam, "log") as lg:
            code = gx80cam.main(["--selftest"])
        self.assertEqual(code, 2)
        self.assertTrue(any("gx80cam_selftest" in str(c) for c in lg.call_args_list))

    def test_self_check_prints_the_problem_when_the_test_picture_fails(self):
        problem = helptext.Problem("no_frame", "No test picture", "the camera gave no picture")

        class FakeEngine:
            def __init__(self, res, test=False, plan=None, events=None, **kw):
                self.frames, self.events, self.thread = 0, events, None

            def start(self):
                self.events.put(("error", problem))
                self.events.put(("stopped", None))

            def stop(self, timeout=5.0):
                return True

        out = io.StringIO()
        with mock.patch.object(core, "Engine", FakeEngine), mock.patch.object(sys, "stdout", out), \
                mock.patch.object(checks, "find_loopback", return_value=checks.LoopbackStatus(False, [], False)), \
                mock.patch.object(checks, "usb_status", return_value=("absent", None)), \
                mock.patch.object(paths, "install_usbshim", return_value="/fake/libusb.so"):
            code = web_engine.self_check()
        self.assertEqual(code, 1)
        self.assertIn("No test picture", out.getvalue())
        self.assertIn("the camera gave no picture", out.getvalue())
        self.assertIn("FAILED", out.getvalue())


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
            self.url, self.events, self.kw = None, events, kw
            self.stop_evt = threading.Event()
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
        self.assertIs(eng.kw.get("want_virtual"), True)
        self.assertEqual(eng.stop_calls, [6.0])
        self.assertEqual(msgs[-1]["t"], "done")

    def test_start_passes_virtual_option_to_engine(self):
        self.FakeEngine.stop_results = []
        self.FakeEngine.instances = []
        out = io.StringIO()
        cmds = io.StringIO('{"t":"start","res":"320x240","test":true,"virtual":false}\n{"t":"quit"}\n')
        with mock.patch.object(core, "Engine", self.FakeEngine):
            code = web_engine.run(argv_in=cmds, out=out)
        self.assertEqual(code, 0)
        self.assertIs(self.FakeEngine.instances[0].kw.get("want_virtual"), False)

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

    def test_start_while_running_warns_and_reports_stopped(self):
        self.FakeEngine.stop_results = [True]
        self.FakeEngine.instances = []
        out = io.StringIO()
        cmds = io.StringIO('{"t":"start","res":"320x240","test":true}\n'
                           '{"t":"start","res":"320x240","test":true}\n{"t":"quit"}\n')
        with mock.patch.object(core, "Engine", self.FakeEngine):
            code = web_engine.run(argv_in=cmds, out=out)
        msgs = [json.loads(l) for l in out.getvalue().splitlines() if l.strip()]
        self.assertEqual(code, 0)
        warn = next(i for i, m in enumerate(msgs) if m["t"] == "warn")
        self.assertIn("still stopping", msgs[warn]["text"])
        self.assertEqual(msgs[warn + 1]["t"], "stopped")
        self.assertEqual(len(self.FakeEngine.instances), 1)     # the second start did not create an engine
        self.assertEqual(msgs[-1]["t"], "done")

    def test_start_exception_warns_and_reports_stopped(self):
        class BadEngine(self.FakeEngine):
            def start(self):
                raise RuntimeError("cannot start")
        self.FakeEngine.stop_results = []
        self.FakeEngine.instances = []
        out = io.StringIO()
        cmds = io.StringIO('{"t":"start","res":"320x240","test":true}\n{"t":"quit"}\n')
        with mock.patch.object(core, "Engine", BadEngine):
            code = web_engine.run(argv_in=cmds, out=out)
        msgs = [json.loads(l) for l in out.getvalue().splitlines() if l.strip()]
        self.assertEqual(code, 0)
        warn = next(i for i, m in enumerate(msgs) if m["t"] == "warn")
        self.assertEqual(msgs[warn]["text"], "cannot start")
        self.assertEqual(msgs[warn + 1]["t"], "stopped")
        self.assertEqual(msgs[-1]["t"], "done")


class TestHelpText(unittest.TestCase):
    def test_no_frame_and_missing_new_nova_are_explained(self):
        p = helptext.explain(gx80cam.UsbError('no frame for 5 s (source LCD obj 0x1 | state 1 produced 0 | x)'),
                             during_stream=True)
        self.assertEqual(p.kind, 'no_frame')
        self.assertIn('no picture', p.title.lower())
        self.assertIn('recording mode', p.text.replace('\n', ' '))
        p = helptext.explain(gx80cam.UsbError('no 1920x1080 frame (state 1, last_err 0, encoder frames 0; a; b)'))
        self.assertEqual(p.kind, 'no_frame')
        p = helptext.explain(SystemExit('the webcam needs NOVA b24 or newer (usbcam v6)'))
        self.assertEqual(p.kind, 'no_nova')
        self.assertIn('Update NOVA', p.text)
        self.assertNotIn('b24', p.text)

    def test_camera_side_stop_errors_are_not_reported_as_cable_loss(self):
        cases = ((-10, 'left the webcam mode'), (-12, 'could not keep up'), (-4, 'recording mode'),
                 (-5, 'plain live view'), (-7, 'sending frames'), (-8, 'hd output'), (-9, 'hdmi output changed'))
        for code, want in cases:
            with self.subTest(code=code):
                e = gx80cam.UsbError('camera stopped the stream: error %d (x)' % code)
                p = helptext.explain(e, during_stream=True)
                self.assertEqual(p.kind, 'cam_stopped')
                self.assertIn(want, p.title.lower())
                self.assertNotIn('check the cable and that the camera is still on', p.text.lower())
        p = helptext.explain(gx80cam.UsbError('camera stopped the stream: error state'), during_stream=True)
        self.assertEqual(p.kind, 'cam_stopped')
        self.assertEqual(helptext.explain(gx80cam.UsbError('bulk IN ep 0x82: rc -4'), during_stream=True).kind,
                         'lost')

    def test_udev_help_fallback_has_a_copyable_command(self):
        with mock.patch.object(helptext.paths, 'udev_rule', return_value=None):
            txt = helptext.udev_help()
        self.assertIn("sudo cp '/path/to/60-gx80-service.rules' /etc/udev/rules.d/", txt)
        self.assertIn('in the NOVA Installer folder', txt)
        self.assertNotIn('sudo cp \'60-gx80-service.rules (', txt)

    def test_help_message_uses_the_running_stream_port(self):
        self.assertEqual(web_engine._url_port('http://127.0.0.1:8087/', 8080), 8087)
        self.assertEqual(web_engine._url_port('http://[::1]:9000/', 8080), 9000)
        self.assertEqual(web_engine._url_port(None, 8080), 8080)
        with mock.patch.object(helptext, 'os_name', return_value='linux'):
            msg = web_engine.help_message(core, checks, helptext, 'http://127.0.0.1:8083/')
        self.assertIn('http://127.0.0.1:8083/', msg['text'])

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

    def test_busy_start_error_says_the_camera_is_busy(self):
        for code in (-1, -2):
            with self.subTest(code=code):
                p = helptext.explain(SystemExit("camera refused start: error %d (x)" % code), "1920x1080")
                self.assertEqual((p.kind, p.offer_res), ("refused", None))
                self.assertIn("busy", p.title.lower())
        for code in (-3, -10, -11, -12, -21):
            with self.subTest(code=code):
                p = helptext.explain(SystemExit("camera refused start: error %d (x)" % code), "1920x1080")
                self.assertNotIn("busy", p.title.lower())
                self.assertIn("1920x1080", p.text)

    def test_zadig_help_names_the_real_guide_file(self):
        self.assertIn("docs/webcam.md", helptext.zadig_help())
        self.assertNotIn("WEBCAM.md", helptext.zadig_help())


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

    def test_bind_failure_closes_the_socket(self):
        created = []

        class Sock:
            def __init__(self):
                self.closed = False
                created.append(self)

            def setsockopt(self, *a):
                pass

            def bind(self, addr):
                raise OSError("address already in use")

            def close(self):
                self.closed = True
        with mock.patch.object(gx80cam.socket, "socket", lambda *a: Sock()):
            with self.assertRaises(OSError):
                gx80cam.WifiSource()
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].closed)

    def test_no_datagrams_times_out_with_a_clear_error(self):
        src = self.make()
        src.IDLE_TIMEOUT = 0.05
        t0 = time.monotonic()
        with self.assertRaises(OSError) as cm:
            next(src)
        self.assertIn("Wi-Fi live view data", str(cm.exception))
        self.assertLess(time.monotonic() - t0, 1.0)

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
                seen["reader"] = args.reader_thread
                self.ring = types.SimpleNamespace(hdr=lambda: types.SimpleNamespace(state=0, last_err=0))

            def close(self):
                seen["closed"] = True
        with mock.patch.object(gx80cam, "UsbSource", FakeSrc):
            with self.assertRaises(gx80cam.UsbError):
                gx80cam.capwin_scan(types.SimpleNamespace(stop_on_exit=False))
        self.assertTrue(seen.get("stop"))
        self.assertIs(seen.get("reader"), False)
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


JPEG_OK = b"\xff\xd8\xff\xda\x00\x02abc\xff\xd9"


class TestMjpegFileSourceLoop(unittest.TestCase):
    def source(self, data, name="a.mjpg"):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = Path(d.name) / name
        path.write_bytes(data)
        src = gx80cam.MjpegFileSource(str(path), fps=0, loop=True)
        self.addCleanup(src.close)
        return src

    def test_empty_file_with_loop_ends_instead_of_spinning(self):
        src = self.source(b"")
        t0 = time.monotonic()
        with self.assertRaises(StopIteration):
            next(src)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_file_without_jpegs_with_loop_ends_instead_of_spinning(self):
        src = self.source(b"no jpeg in this file at all")
        t0 = time.monotonic()
        with self.assertRaises(StopIteration):
            next(src)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_file_with_jpeg_loops(self):
        src = self.source(JPEG_OK)
        self.assertEqual(next(src).data, JPEG_OK)
        self.assertEqual(next(src).data, JPEG_OK)
        self.assertEqual(next(src).seq, 3)

    def test_seek_failure_ends_the_loop(self):
        src = self.source(JPEG_OK)
        src.close()

        class NotSeekable:
            def __init__(self):
                self.chunks = [JPEG_OK]
                self.closed = False

            def read1(self, n):
                return self.chunks.pop(0) if self.chunks else b""

            def seek(self, pos):
                raise OSError("not seekable")

            def close(self):
                self.closed = True
        fake = NotSeekable()
        src.f = fake
        self.assertEqual(next(src).data, JPEG_OK)
        with self.assertRaises(StopIteration):
            next(src)


class TestRingFrames(unittest.TestCase):
    def header(self, **kw):
        d = dict(state=1, last_err=0, seq=0, latest=0, nslots=1, slots=((0, 0, 0, 0),), format=gx80cam.FMT_MJPEG,
                 width=16, height=16, stride=0, slot_size=0x1000, now=0, ok=True)
        d.update(kw)
        ok = d['ok']
        d['ok'] = lambda: ok
        d['diag'] = lambda: 'diag'
        d['diag2'] = lambda: 'diag2'
        return types.SimpleNamespace(**d)

    def ring(self, headers):
        class Tr:
            def __init__(self):
                self.reads = []
            def read(self, a, n):
                self.reads.append((a, n))
                data = b'\xff\xd8\xff\xd9'
                return (data * ((n // len(data)) + 1))[:n]
        ring = gx80cam.Ring(Tr(), 0x800000)
        it = iter(headers)
        ring.hdr = lambda: next(it)
        return ring, ring.tr

    def raw_hdr(self, slot_size=0x1000, slots=((1, 4, 0x1000, 0),), nslots=None, fmt=None, state=1):
        raw = bytearray(512)
        struct.pack_into('<5I2H18I', raw, 0, gx80cam.UCAM_MAGIC, 1, 512, state,
                         gx80cam.FMT_MJPEG if fmt is None else fmt, 16, 16,
                         0, len(slots) if nslots is None else nslots, 0, 1, 0, 0, 0, 0, 0, 0, 0, slot_size,
                         0, 0, 0, 0, 0, 0)
        for i, (seq, ln, addr, tick) in enumerate(slots):
            struct.pack_into('<4I', raw, 0x80 + 16 * i, seq, ln, addr, tick)
        return bytes(raw)

    def test_clean_stop_before_first_frame_ends_iterator(self):
        for state in (0, 2):
            with self.subTest(state=state):
                ring, _ = self.ring([self.header(state=state, last_err=0)])
                self.assertEqual(list(ring.frames()), [])

    def test_error_states_raise_even_before_first_frame(self):
        for state, err, want in ((0, -10, 'error -10'), (2, -4, 'error -4'),
                                 (3, 0, 'error state'), (3, -7, 'error -7'), (4, 0, 'state 4')):
            with self.subTest(state=state, err=err):
                ring, tr = self.ring([self.header(state=state, last_err=err & 0xffffffff)])
                with self.assertRaises(gx80cam.UsbError) as cm:
                    list(ring.frames())
                self.assertIn(want, str(cm.exception))
                self.assertEqual(tr.reads, [])

    def test_clean_stop_after_one_frame_yields_then_ends(self):
        slots = ((7, 4, 0x1000, 0),)
        ring, tr = self.ring([self.header(state=1, seq=7, latest=0, slots=slots),
                              self.header(state=0, seq=7, latest=0, slots=slots)])
        frames = list(ring.frames())
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].seq, 7)
        self.assertEqual(tr.reads, [(0x1000, 4)])

    def test_first_frame_timeout_applies_in_layer_mode(self):
        ring, _ = self.ring([])
        ring.hdr = lambda: self.header(state=1, seq=0, latest=0, slots=((0, 0, 0, 0),))
        with mock.patch.object(gx80cam.time, 'time', side_effect=[0.0, 1.0]):
            with self.assertRaises(gx80cam.UsbError) as cm:
                next(ring.frames(timeout=None, first_timeout=0.05))
        self.assertIn('no frame', str(cm.exception))

    def test_hdr_rejects_oversized_slot_size(self):
        self.assertFalse(gx80cam.Hdr(self.raw_hdr(slot_size=gx80cam.UCAM_MAX_SLOT_SIZE + 1)).ok())
        self.assertTrue(gx80cam.Hdr(self.raw_hdr(slot_size=gx80cam.UCAM_MAX_SLOT_SIZE)).ok())

    def test_hdr_rejects_empty_ring_zero_slot_size_and_unknown_format(self):
        for kw in (dict(nslots=0), dict(nslots=5), dict(fmt=0), dict(fmt=3), dict(slot_size=0)):
            with self.subTest(kw=kw):
                self.assertFalse(gx80cam.Hdr(self.raw_hdr(**kw)).ok())
        for fmt in (gx80cam.FMT_MJPEG, gx80cam.FMT_NV16):
            self.assertTrue(gx80cam.Hdr(self.raw_hdr(fmt=fmt)).ok())

    def test_idle_boot_header_is_identified_but_not_a_running_ring(self):
        # ucam_init() publishes the header with state OFF and format/nslots/slot_size still 0 (usbcam.c)
        raw = self.raw_hdr(state=0, fmt=0, nslots=0, slot_size=0)
        h = gx80cam.Hdr(raw)
        self.assertTrue(h.ident())
        self.assertFalse(h.ok())
        self.assertTrue(gx80cam.Hdr(self.raw_hdr()).ident())
        for off, val in ((0, 0), (4, 2), (8, 256)):     # magic, version, hdr_size
            bad = bytearray(raw)
            struct.pack_into('<I', bad, off, val)
            self.assertFalse(gx80cam.Hdr(bytes(bad)).ident())

    def test_locate_finds_the_idle_header_written_at_boot(self):
        raw = self.raw_hdr(state=0, fmt=0, nslots=0, slot_size=0)
        blk = bytearray(0x10000)
        blk[0x400:0x400 + 512] = raw
        tr = types.SimpleNamespace(read=lambda a, n: bytes(blk))
        self.assertEqual(gx80cam.Ring.locate(tr, lo=0x800000, hi=0x810000), 0x800400)

    def test_slot_length_above_header_slot_size_is_not_read(self):
        ring, tr = self.ring([])
        ring.hdr = lambda: self.header(state=1, seq=1, latest=0, slot_size=0x1000,
                                       slots=((1, 0x2000, 0x1000, 0),))
        sleeps = []

        def fake_sleep(dt):
            sleeps.append(dt)
            if len(sleeps) >= 3:
                ring.stop.set()
        with mock.patch.object(gx80cam.time, 'sleep', side_effect=fake_sleep):
            self.assertEqual(list(ring.frames()), [])
        self.assertEqual(tr.reads, [])
        self.assertGreaterEqual(len(sleeps), 3)

    def test_invalid_slot_length_and_address_are_not_read(self):
        bad_slots = [
            (1, gx80cam.UCAM_MAX_SLOT_SIZE + 1, 0x1000, 0),    # oversized length
            (1, 4, 0x90000000, 0),                              # display-area handle, not group A
            (1, 4, 0x1001, 0),                                  # unaligned address
            (1, 4, 0, 0),                                       # null address
            (1, 0x400, 0x0ffffe00, 0),                          # payload extends past group A (0x10000000)
        ]
        for slot in bad_slots:
            with self.subTest(slot=slot):
                ring, tr = self.ring([])
                ring.hdr = lambda slot=slot: self.header(state=1, seq=1, latest=0, slot_size=0xffffffff,
                                                          slots=(slot,))
                sleeps = []

                def fake_sleep(dt):
                    sleeps.append(dt)
                    if len(sleeps) >= 4:
                        ring.stop.set()
                with mock.patch.object(gx80cam.time, 'sleep', side_effect=fake_sleep):
                    self.assertEqual(list(ring.frames()), [])
                self.assertGreaterEqual(len(sleeps), 4)
                self.assertEqual(tr.reads, [])

    def test_build_cbw_rejects_bad_size_and_address(self):
        with self.assertRaises(ValueError):
            gx80cam.build_cbw_e2(1, 0x1000, 0)
        with self.assertRaises(ValueError):
            gx80cam.build_cbw_e2(1, 0x1000, 1000)
        with self.assertRaises(ValueError):
            gx80cam.build_cbw_e2(1, 0x20000000, 512)


class TestE2Transport(unittest.TestCase):
    DATA = bytes(range(256)) * 2          # 512 bytes

    @staticmethod
    def csw(tag, status=0):
        return b"USBS" + struct.pack("<I", tag) + b"\0" * 4 + bytes([status])

    class FakeUsb:
        def __init__(self, responses):
            self.responses, self.tag, self.resets, self.halts = list(responses), None, 0, []
            self.ins = 0

        def bulk_out(self, ep, data, timeout=1000):
            self.tag = struct.unpack_from("<I", data, 4)[0]

        def bulk_in(self, ep, size, timeout=1000):
            self.ins += 1
            r = self.responses.pop(0)
            return r(self.tag) if callable(r) else r

        def clear_halt(self, ep):
            self.halts.append(ep)

        def reset(self):
            self.resets += 1
            return True

    def transport(self, responses, prefix="auto"):
        usb = self.FakeUsb(responses)
        return usb, gx80cam.E2Transport(usb, chunk=512, prefix=prefix, timeout_ms=10)

    def test_data_then_separate_csw(self):
        usb, tr = self.transport([self.DATA, lambda tag: self.csw(tag)])
        self.assertEqual(tr.read(0x1000, 512), self.DATA)
        self.assertEqual((tr.calls, tr.bytes, usb.resets, usb.ins), (1, 512, 0, 2))

    def test_data_and_csw_in_one_transfer(self):
        usb, tr = self.transport([lambda tag: self.DATA + self.csw(tag)])
        self.assertEqual(tr.read(0x1000, 512), self.DATA)
        self.assertEqual((tr.calls, usb.ins, tr.prefix), (1, 1, "auto"))

    def test_one_byte_prefix_with_csw_in_the_same_transfer(self):
        usb, tr = self.transport([lambda tag: b"\x08" + self.DATA + self.csw(tag)])
        self.assertEqual(tr.read(0x1000, 512), self.DATA)
        self.assertEqual((tr.calls, usb.ins, tr.prefix), (1, 1, "1"))

    def test_one_byte_prefix_then_separate_csw(self):
        usb, tr = self.transport([b"\x08" + self.DATA, lambda tag: self.csw(tag)])
        self.assertEqual(tr.read(0x1000, 512), self.DATA)
        self.assertEqual((tr.calls, usb.ins, tr.prefix), (1, 2, "1"))

    def test_csw_instead_of_data_raises_status_error_without_usb_reset(self):
        usb, tr = self.transport([lambda tag: self.csw(tag, 1), lambda tag: self.csw(tag, 1)])
        with self.assertRaises(gx80cam.UsbStatusError) as cm:
            tr._one(0x1000, 512)
        self.assertIn("CSW instead of data", str(cm.exception))
        self.assertEqual((usb.resets, tr.calls, usb.ins), (0, 0, 2))

    def test_bad_csw_tag_recovers_and_retries(self):
        usb, tr = self.transport([self.DATA, lambda tag: self.csw(tag ^ 1),
                                  self.DATA[::-1], lambda tag: self.csw(tag)])
        with mock.patch.object(gx80cam, "log"):
            got = tr.read(0x1000, 512)
        self.assertEqual(got, self.DATA[::-1])
        self.assertEqual((usb.resets, tr.calls, usb.halts), (1, 1, [0x82, 0x01, 0x82, 0x01]))

    def test_nonzero_csw_status_is_retried_once_without_usb_reset(self):
        usb, tr = self.transport([self.DATA, lambda tag: self.csw(tag, 1),
                                  self.DATA[::-1], lambda tag: self.csw(tag)])
        with mock.patch.object(gx80cam, "log"):
            got = tr.read(0x1000, 512)
        self.assertEqual(got, self.DATA[::-1])
        self.assertEqual((usb.resets, tr.calls, usb.ins), (0, 1, 4))

    def test_persistent_nonzero_csw_status_fails_after_one_retry(self):
        usb, tr = self.transport([self.DATA, lambda tag: self.csw(tag, 2),
                                  self.DATA, lambda tag: self.csw(tag, 2)])
        with self.assertRaises(gx80cam.UsbStatusError) as cm:
            tr.read(0x1000, 512)
        self.assertIn("CSW status 2", str(cm.exception))
        self.assertEqual((usb.resets, tr.calls, usb.ins), (0, 0, 4))

    def test_read_of_zero_bytes_does_not_touch_the_usb_link(self):
        class NoUsb:
            def bulk_out(self, *a, **k):
                raise AssertionError("USB used for a zero-byte read")
        tr = gx80cam.E2Transport(NoUsb(), chunk=512, prefix="auto", timeout_ms=10)
        self.assertEqual(tr.read(0x1234, 0), b"")
        self.assertEqual((tr.calls, tr.bytes), (0, 0))


class TestHudWithoutDependencies(unittest.TestCase):
    def source(self, hud="on", layer=True, hdr=None):
        hdr = hdr or types.SimpleNamespace(cap_wh=0, osd_addr=0x05000000, tvosd_addr=0x05000000, tvosd_slot0=0,
                                           osd_flags=2 | 4, osd_pic_xy=0, osd_pic_wh=(480 << 16) | 720, tvosd_wh=0,
                                           tvosd_stride=0, width=1920, height=1080)
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.args = types.SimpleNamespace(hud=hud, no_keepalive=True, hud_order="abgr", hud_source="auto",
                                         hud_dump="", hud_addr=0)
        src.ring = types.SimpleNamespace(addr=0x800000, hdr=lambda: hdr)
        src.tr = types.SimpleNamespace(read=lambda a, n: b"\0" * n, poke16=lambda a, v: None)
        src.layer, src._ka, src._t_ka, src._t_osd, src._t_lcd, src._tv_t_sample = layer, 0, 0.0, 0.0, -10.0, 0.0
        src.hud = None
        return src, hdr

    def test_hud_without_numpy_stays_off_and_does_not_raise(self):
        src, hdr = self.source()
        with mock.patch.object(gx80cam, "np", None):
            src._tick()
            self.assertIsNone(src.hud)
            self.assertIsNone(src._read_osd_tv_chunk(hdr))
            self.assertIn("Pillow and numpy", src._hud_last_msg)

    def test_hud_without_pillow_stays_off_and_does_not_raise(self):
        src, hdr = self.source(layer=False)
        with mock.patch.object(gx80cam, "np", types.SimpleNamespace()), mock.patch.object(gx80cam, "Image", None):
            src._tick()
        self.assertIsNone(src.hud)

    def test_unexpected_hud_error_is_logged_not_raised(self):
        src, _ = self.source(layer=False)

        def bad_hdr():
            raise RuntimeError("header read boom")
        src.ring.hdr = bad_hdr
        with mock.patch.object(gx80cam, "np", types.SimpleNamespace()), \
                mock.patch.object(gx80cam, "Image", object()):
            src._tick()
        self.assertIn("header read boom", src._hud_last_msg)


class TestEngineOutputCleanup(unittest.TestCase):
    def test_outputs_are_closed_when_the_pump_cannot_start(self):
        out, ev = FakeOut(), queue.Queue()

        class Src:
            closed = False

            def __init__(self):
                self.n = 0

            def __iter__(self):
                return self

            def __next__(self):
                self.n += 1
                return frame(self.n)

            def close(self):
                Src.closed = True

        eng = core.Engine('320x240', test=True, plan=core.OutputPlan('fake', http=False), events=ev,
                          opener=lambda args: Src(), factories={'fake': lambda: out})
        with mock.patch.object(core, 'OutputPump', side_effect=RuntimeError('no threads')):
            eng.start()
            self.assertTrue(wait_for(lambda: not eng.running))
        self.assertEqual(out.closes, 1)
        self.assertTrue(Src.closed)
        kinds = [k for k, _ in drain(ev)]
        self.assertIn('error', kinds)
        self.assertEqual(kinds[-1], 'stopped')

    def test_stuck_output_is_reported_and_blocks_start_until_released(self):
        class Blocking(core.Output):
            name = 'blocking'
            label = 'blocked output'

            def __init__(self):
                self.entered, self.release, self.closes = threading.Event(), threading.Event(), 0

            def write(self, fr):
                self.entered.set()
                self.release.wait(5.0)

            def close(self):
                self.closes += 1

        class FastSrc:
            def __init__(self):
                self.closed, self.n = False, 0

            def __iter__(self):
                return self

            def __next__(self):
                time.sleep(0.01)
                self.n += 1
                return frame(self.n)

            def close(self):
                self.closed = True

        out, src = Blocking(), FastSrc()
        opens = []
        ev = queue.Queue()

        def opener(args):
            opens.append(1)
            return src

        eng = core.Engine('320x240', test=True, plan=core.OutputPlan('blocking', http=False), events=ev,
                          opener=opener, factories={'blocking': lambda: out})
        eng.OUTPUT_CLOSE_TIMEOUT = 0.05
        try:
            eng.start()
            self.assertTrue(out.entered.wait(2.0))
            self.assertFalse(eng.stop(2.0))
            events = drain(ev)
            self.assertTrue(any(k == 'warn' and ('did not stop' in p or 'still open' in p) for k, p in events))
            self.assertEqual(events[-1][0], 'stopped')
            self.assertTrue(eng.running)
            with self.assertRaises(RuntimeError):
                eng.start()
            self.assertEqual(len(opens), 1)
            self.assertEqual(out.closes, 0)
            out.release.set()
            self.assertTrue(wait_for(lambda: not eng.running))
            self.assertEqual(out.closes, 1)
        finally:
            out.release.set()

    def test_pending_usb_cleanup_keeps_engine_running_until_source_closes(self):
        class PendingSrc:
            def __init__(self):
                self.close_pending, self.n = False, 0

            def __iter__(self):
                return self

            def __next__(self):
                time.sleep(0.01)
                self.n += 1
                return frame(self.n)

            def close(self):
                self.close_pending = True

        src, ev = PendingSrc(), queue.Queue()
        eng = core.Engine('320x240', test=True, plan=core.OutputPlan(None, http=False), events=ev,
                          opener=lambda args: src)
        eng.start()
        self.assertTrue(wait_for(lambda: eng.frames >= 2))
        self.assertFalse(eng.stop(2.0))
        events = drain(ev)
        self.assertTrue(any(k == 'warn' and 'USB reader' in p for k, p in events))
        self.assertEqual(events[-1][0], 'stopped')
        self.assertTrue(eng.running)
        with self.assertRaises(RuntimeError):
            eng.start()
        src.close_pending = False
        self.assertTrue(wait_for(lambda: not eng.running))


class TestUsbLeftoverStop(unittest.TestCase):
    def make_args(self):
        return types.SimpleNamespace(start='mjpeg', chunk=512, e2_prefix='auto', hdr=0x800000,
                                     stop_on_exit=False, frame_timeout=5.0)

    def fake_ring_class(self, created):
        class FakeRing:
            def __init__(self, tr, addr):
                self.addr, self.commands, self.stop = addr, [], threading.Event()
                created.append(self)

            def hdr(self):
                return types.SimpleNamespace(state=1, format=gx80cam.FMT_MJPEG, width=16, height=16,
                                             produced=0, last_err=0)

            def command(self, n):
                self.commands.append(n)
                return 0
        return FakeRing

    def test_open_leftover_stop_failure_aborts_before_start_chain(self):
        created = []
        u = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        u.stop_evt, u.u, u.started = None, types.SimpleNamespace(open=lambda: None), False
        u._start_chain = mock.Mock()
        with mock.patch.object(gx80cam, 'Ring', self.fake_ring_class(created)), \
                mock.patch.object(gx80cam.time, 'time', side_effect=[100.0, 200.0]):
            with self.assertRaises(gx80cam.UsbError) as cm:
                u._open(self.make_args())
        self.assertIn('did not stop', str(cm.exception))
        u._start_chain.assert_not_called()
        self.assertEqual(created[0].commands, [3])
        self.assertTrue(u.started)

    def test_constructor_retries_stop_and_closes_usb_on_failure(self):
        created = []

        class FakeU:
            def __init__(self):
                self.opened, self.closed = False, False

            def open(self):
                self.opened = True

            def close(self):
                self.closed = True
        fakeu = FakeU()
        with mock.patch.object(gx80cam, 'LibUsb', lambda: fakeu), \
                mock.patch.object(gx80cam, 'Ring', self.fake_ring_class(created)), \
                mock.patch.object(gx80cam.time, 'time', side_effect=[100.0, 200.0]):
            with self.assertRaises(gx80cam.UsbError):
                gx80cam.UsbSource(self.make_args())
        self.assertTrue(fakeu.opened)
        self.assertTrue(fakeu.closed)
        self.assertEqual(created[0].commands, [3, 3])       # initial stop + constructor cleanup retry


class TestCliCleanupAndErrors(unittest.TestCase):
    def test_run_closes_sink_when_source_close_fails(self):
        class Src:
            def __init__(self):
                self.it = iter([frame(1)])
            def __iter__(self):
                return self
            def __next__(self):
                return next(self.it)
            def close(self):
                raise RuntimeError('source close failed')

        class Sink:
            def __init__(self):
                self.writes, self.closed = 0, False
            def write(self, fr):
                self.writes += 1
            def close(self):
                self.closed = True
        sink = Sink()
        with mock.patch.object(gx80cam, 'log'):
            with self.assertRaisesRegex(RuntimeError, 'source close failed'):
                gx80cam.run(Src(), sink, max_frames=1)
        self.assertEqual(sink.writes, 1)
        self.assertTrue(sink.closed)

    def test_run_preserves_stream_error_when_source_close_also_fails(self):
        class Src:
            def __iter__(self):
                return self
            def __next__(self):
                raise gx80cam.UsbError('stream boom')
            def close(self):
                raise RuntimeError('source close failed')

        class Sink:
            def __init__(self):
                self.closed = False
            def write(self, fr):
                pass
            def close(self):
                self.closed = True
        sink = Sink()
        with mock.patch.object(gx80cam, 'log'):
            with self.assertRaisesRegex(gx80cam.UsbError, 'stream boom'):
                gx80cam.run(Src(), sink)
        self.assertTrue(sink.closed)

    def test_main_reports_oserror_from_source(self):
        logs = []
        with mock.patch.object(gx80cam, 'make_source', side_effect=OSError('libusb missing')), \
                mock.patch.object(gx80cam, 'log', side_effect=lambda *a: logs.append(' '.join(map(str, a)))):
            rc = gx80cam.main(['--source', 'usb'])
        self.assertEqual(rc, 2)
        self.assertTrue(any('libusb missing' in s for s in logs))

    def test_main_reports_sink_write_error_and_closes_both(self):
        class Src:
            def __init__(self):
                self.n, self.closed = 0, False
            def __iter__(self):
                return self
            def __next__(self):
                self.n += 1
                if self.n == 1:
                    return frame(1)
                raise StopIteration
            def close(self):
                self.closed = True

        class Sink:
            def __init__(self):
                self.closed = False
            def write(self, fr):
                raise OSError('write boom')
            def close(self):
                self.closed = True
        src, sink, logs = Src(), Sink(), []
        with mock.patch.object(gx80cam, 'make_source', return_value=src), \
                mock.patch.object(gx80cam, 'make_sink', return_value=sink), \
                mock.patch.object(gx80cam, 'log', side_effect=lambda *a: logs.append(' '.join(map(str, a)))):
            rc = gx80cam.main(['--source', 'test', '--sink', 'null'])
        self.assertEqual(rc, 2)
        self.assertTrue(src.closed)
        self.assertTrue(sink.closed)
        self.assertTrue(any('write boom' in s for s in logs))

    def test_one_shot_usb_commands_close_libusb_when_open_fails(self):
        for argv in (['--stop-stream'], ['--probe', 'label'], ['--r1scan', 'label'], ['--bench', '512']):
            with self.subTest(argv=argv):
                created = []

                class FakeU:
                    def __init__(self):
                        self.closed = False
                        created.append(self)
                    def open(self):
                        raise OSError('no libusb')
                    def close(self):
                        self.closed = True
                logs = []
                with mock.patch.object(gx80cam, 'LibUsb', FakeU), \
                        mock.patch.object(gx80cam, 'log', side_effect=lambda *a: logs.append(' '.join(map(str, a)))):
                    rc = gx80cam.main(argv)
                self.assertEqual(rc, 2)
                self.assertTrue(created and created[0].closed)
                self.assertTrue(any('no libusb' in s for s in logs))


class TestWifiSourceSecurity(unittest.TestCase):
    ADDR = '192.168.54.1'

    @staticmethod
    def udp(idx, more, payload, info=0, ver=0x0100, total=None):
        ln = 32 + len(payload) if total is None else total
        return struct.pack('>HHIB', ln, ver, idx, more) + b'\0' * 21 + struct.pack('>H', info) + payload

    def source(self, packets, ip=ADDR):
        src = gx80cam.WifiSource.__new__(gx80cam.WifiSource)
        src.ip, src.stop, src.alive, src.stop_evt = ip, threading.Event(), True, None
        src.parts, src.info, src.expect, src.n = [], 0, 0, 0

        class Sock:
            def recvfrom(self, n):
                if not packets:
                    src.stop.set()
                    raise socket.timeout()
                return packets.pop(0)
            def close(self):
                pass
        src.sock = Sock()
        return src

    def test_parse_rejects_bad_version_length_and_info(self):
        p = gx80cam.parse_lumix_udp(self.udp(0, 1, b'abc', info=2))
        self.assertEqual(p, (0, 1, b'abc', 2))
        for bad in (b'', b'\0' * 32, self.udp(0, 0, b'x', ver=0x0200),
                    self.udp(0, 0, b'x', total=31), self.udp(0, 0, b'x', total=100),
                    self.udp(0, 0, b'', info=1)):
            with self.subTest(bad=bad[:8]):
                self.assertIsNone(gx80cam.parse_lumix_udp(bad))

    def test_wrong_sender_is_ignored(self):
        payload = b'\xff\xd8ok\xff\xd9'
        packets = [(self.udp(0, 0, payload), ('10.0.0.5', 49199)),
                   (self.udp(0, 0, payload), (self.ADDR, 49199))]
        fr = next(self.source(packets))
        self.assertEqual(fr.data, payload)

    def test_info_block_is_skipped_after_assembly(self):
        payload = b'INFO' + b'\xff\xd8ok\xff\xd9'
        fr = next(self.source([(self.udp(0, 0, payload, info=4), (self.ADDR, 49199))]))
        self.assertEqual(fr.data, b'\xff\xd8ok\xff\xd9')

    def test_fragment_count_and_byte_caps_reset_the_chain(self):
        jpeg = b'\xff\xd8ok\xff\xd9'
        addr = (self.ADDR, 49199)
        src = self.source([
            (self.udp(0, 1, b'a'), addr), (self.udp(1, 1, b'b'), addr),
            (self.udp(2, 1, b'c'), addr), (self.udp(0, 0, jpeg), addr)])
        src.MAX_FRAGMENTS = 2
        self.assertEqual(next(src).data, jpeg)
        src = self.source([
            (self.udp(0, 1, b'abcd'), addr), (self.udp(1, 1, b'abcdef'), addr),
            (self.udp(0, 0, jpeg), addr)])
        src.MAX_FRAME_BYTES = 8
        self.assertEqual(next(src).data, jpeg)


class TestTvHudAddressBounds(unittest.TestCase):
    def test_forced_hud_addr_is_range_checked(self):
        class NoRead:
            def read(self, a, n):
                raise AssertionError('must not read invalid HUD address')
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.tr = NoRead()
        h = types.SimpleNamespace()
        size = 5120 * 720
        for addr in (0x04fff000, 0x07fff000, 0x06014d00):
            with self.subTest(addr=hex(addr)):
                src.args = types.SimpleNamespace(hud_addr=addr)
                self.assertEqual(src._tv_slot0(h, size), 0)
        src.args = types.SimpleNamespace(hud_addr=0x05000000)
        self.assertEqual(src._tv_slot0(h, size), 0x05000000)

    def test_unknown_tv_osd_buffer_is_only_looked_up_twice_a_second(self):
        hdr = types.SimpleNamespace(tvosd_wh=(64 << 16) | 64, tvosd_stride=256, tvosd_addr=0x05000000)
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.args = types.SimpleNamespace(hud_order="abgr", hud="on", hud_addr=0)
        calls = []
        src._tv_slot0 = lambda h, size: calls.append(1) or 0
        src._hud_log = lambda msg: None
        with mock.patch.object(gx80cam, "np", object()), mock.patch.object(gx80cam.time, "time", return_value=1000.0):
            self.assertEqual(src._read_osd_tv_chunk(hdr), "off")
            self.assertIsNone(src._read_osd_tv_chunk(hdr))
        with mock.patch.object(gx80cam, "np", object()), mock.patch.object(gx80cam.time, "time", return_value=1000.6):
            self.assertEqual(src._read_osd_tv_chunk(hdr), "off")
        self.assertEqual(len(calls), 2)


class TestUseRealTv(unittest.TestCase):
    def source(self, cfg):
        raw = struct.pack('<12I', *cfg)
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.tr = types.SimpleNamespace(read=lambda a, n: raw, poke16=lambda a, v: None)
        src.args = types.SimpleNamespace(use_real_tv=True, rec_exp='', budget=0, small=False, no_attach=False,
                                         no_tv_cond=False, no_fallback=False, layer_jpeg=False, tv_hd=False,
                                         force_tv=False, fw_aspect=False, capwin_scan=False, monitor='auto',
                                         hd_timeout=0.01, res='')
        src._check_stop = lambda: None
        src._start = mock.Mock()
        src._await_first_frame = lambda args, tv: True
        src._plan = lambda args, h: [(3, 0, '1920x1080')]
        src.res = '1920x1080'
        return src

    def test_non_1080p_monitors_are_rejected_with_a_clear_message(self):
        for fmt, name in ((2, '1280x720'), (5, '3840x2160')):
            with self.subTest(fmt=fmt):
                cfg = [0] * 12
                cfg[1], cfg[3] = fmt, 3
                src = self.source(cfg)
                with self.assertRaises(SystemExit) as cm:
                    src._start_chain(src.args, types.SimpleNamespace(caps=0))
                self.assertIn(name, str(cm.exception))
                self.assertIn('1920x1080', str(cm.exception))
                self.assertIn('1080p', str(cm.exception))
                src._start.assert_not_called()
        cfg = [0] * 12
        cfg[1], cfg[3] = 9, 3
        src = self.source(cfg)
        with self.assertRaises(SystemExit) as cm:
            src._start_chain(src.args, types.SimpleNamespace(caps=0))
        self.assertIn('format 9', str(cm.exception))

    def test_1080p_monitor_is_accepted(self):
        cfg = [0] * 12
        cfg[1], cfg[3] = 4, 3
        src = self.source(cfg)
        src._start_chain(src.args, types.SimpleNamespace(caps=0))
        self.assertEqual(src.args.res, '1920x1080')
        self.assertTrue(src.args.layer_jpeg)
        src._start.assert_called_once()


class TestCliValidationAndMjpegDirectory(unittest.TestCase):
    def test_invalid_cli_values_are_clean_parser_errors(self):
        cases = (['--fps', '0'], ['--fps', 'nan'], ['--width', '61'], ['--height', '0'],
                 ['--out-width', '-2'], ['--out-width', '33'], ['--chunk', '1000'],
                 ['--seconds', '-1'], ['--frames', '-1'])
        for argv in cases:
            with self.subTest(argv=argv):
                with mock.patch('sys.stderr', new_callable=io.StringIO):
                    with self.assertRaises(SystemExit) as cm:
                        gx80cam.build_parser().parse_args(argv)
                self.assertEqual(cm.exception.code, 2)

    def test_directory_source_deduplicates_glob_matches(self):
        with tempfile.TemporaryDirectory() as d:
            p1, p2 = Path(d) / 'A.JPG', Path(d) / 'a.jpg'
            p1.write_bytes(b'first')
            p2.write_bytes(b'second')
            with mock.patch.object(gx80cam.glob, 'glob', side_effect=[[str(p1)], [str(p2)]]), \
                    mock.patch.object(gx80cam.os.path, 'normcase', side_effect=lambda s: s.lower()):
                src = gx80cam.MjpegFileSource(d, fps=0)
                self.assertEqual(src.files, [str(p1)])
                self.assertEqual(next(src).data, b'first')
                src.close()

    def test_v4l2_constructor_rejects_odd_yuyv_width_before_opening(self):
        with mock.patch.object(gx80cam.os, 'open') as op:
            with self.assertRaises(ValueError):
                gx80cam.V4L2Sink('/dev/video10', 33, 16)
            op.assert_not_called()

    def test_v4l2_sink_rejects_mixed_format_and_mismatched_raw_size(self):
        def sink(**kw):
            s = gx80cam.V4L2Sink.__new__(gx80cam.V4L2Sink)
            s.fd, s.mjpeg, s.w, s.h, s.limited, s.swap, s.raw_limited = 7, False, 4, 4, True, False, False
            for k, v in kw.items():
                setattr(s, k, v)
            return s
        mjpeg = sink(mjpeg=True)
        with mock.patch.object(gx80cam, '_write_all') as write:
            with self.assertRaises(gx80cam.FrameDataError):
                mjpeg.write(gx80cam.Frame('nv16', 4, 4, b'\0' * 32, 1, stride=4))
            write.assert_not_called()
        yuyv = sink()
        with mock.patch.object(gx80cam, '_write_all') as write:
            with self.assertRaises(gx80cam.FrameDataError):
                yuyv.write(gx80cam.Frame('yuyv', 2, 2, b'\0' * 8, 1))
            with self.assertRaises(gx80cam.FrameDataError):
                yuyv.write(gx80cam.Frame('nv16', 2, 2, b'\0' * 8, 1, stride=2))
            write.assert_not_called()
            yuyv.write(gx80cam.Frame('yuyv', 4, 4, b'x' * 32, 1))
            write.assert_called_once()

    def test_make_sink_rejects_mjpeg_with_non_jpeg_source(self):
        args = gx80cam.build_parser().parse_args(['--source', 'test', '--sink', 'v4l2', '--v4l2-mjpeg'])
        first = gx80cam.Frame('yuyv', 4, 4, b'\0' * 32, 1)
        with self.assertRaises(SystemExit) as cm:
            gx80cam.make_sink(args, first)
        self.assertIn('JPEG', str(cm.exception))
        args = gx80cam.build_parser().parse_args(['--source', 'test', '--sink', 'v4l2', '--out-width', '8'])
        with self.assertRaises(SystemExit) as cm:
            gx80cam.make_sink(args, gx80cam.Frame('nv16', 4, 4, b'\0' * 32, 1, stride=4))
        self.assertIn('out-width', str(cm.exception))


class TestParseHttpSink(unittest.TestCase):
    def test_hosts_ports_and_ipv6(self):
        cases = (("http", ("127.0.0.1", 8080)), ("http:9000", ("127.0.0.1", 9000)),
                 ("http:0.0.0.0:9000", ("0.0.0.0", 9000)), ("http:[::1]:9000", ("::1", 9000)),
                 ("http:[::1]", ("::1", 8080)))
        for spec, want in cases:
            with self.subTest(spec=spec):
                self.assertEqual(gx80cam.parse_http_sink(spec), want)

    def test_bad_addresses_are_clean_errors(self):
        for spec in ("http:abc", "http:[::1", "http:[::1]x", "http:70000", "http:1:2:3"):
            with self.subTest(spec=spec):
                with self.assertRaises(SystemExit):
                    gx80cam.parse_http_sink(spec)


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
