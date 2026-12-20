"""Offline tests for NOVA Webcam (engine). Never touches the real camera: only gx80cam's `test` source, fakes and mocks.

Run (needs numpy and Pillow):  python -m unittest discover -s webcam/tests -v
"""
from __future__ import annotations

import http.client
import io
import os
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

try:                                                    # the test picture source needs both (see requirements-lock.txt)
    import numpy  # noqa: F401
    import PIL  # noqa: F401
except ImportError as _e:
    raise unittest.SkipTest("NOVA Webcam tests need numpy and Pillow: %s" % _e)

APP = Path(__file__).resolve().parent.parent / "engine"
sys.path.insert(0, str(APP))
sys.dont_write_bytecode = True

from gx80webcam import checks, core, helptext, paths  # noqa: E402

gx80cam = core.gx80cam
WORK = Path(tempfile.gettempdir()) / "nova_webcam_tests"


def tmpdir():
    WORK.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=WORK, prefix="webcam_test_")


class FakeOut(core.Output):
    name = "fake"

    def __init__(self, delay=0.0):
        self.frames, self.closed, self.delay = [], False, delay

    def write(self, fr):
        if self.delay:
            time.sleep(self.delay)
        self.frames.append(fr)

    def close(self):
        self.closed = True


def drain(q):
    out = []
    try:
        while True:
            out.append(q.get_nowait())
    except queue.Empty:
        return out


def wait_for(cond, timeout=10.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


class TestEngineImport(unittest.TestCase):
    def test_engine_is_the_real_module(self):
        self.assertEqual(Path(gx80cam.__file__).resolve(), (paths.ENGINE_DIR / "gx80cam.py").resolve())

    def test_resolutions_from_engine(self):
        self.assertEqual(core.resolutions(), list(gx80cam.USB_SIZES))
        self.assertEqual(core.default_resolution(), gx80cam.USB_SIZE_DEFAULT)
        self.assertIn(core.default_resolution(), core.resolutions())

    def test_engine_args(self):
        a = core.engine_args("1920x1080")
        self.assertEqual((a.source, a.start, a.res, a.stop_on_exit), ("usb", "mjpeg", "1920x1080", True))
        self.assertEqual(a.hud, "on")
        self.assertEqual(core.engine_args("1920x1080", hud=False).hud, "off")
        t = core.engine_args("320x240", test=True)
        self.assertEqual((t.source, t.width, t.height), ("test", 320, 240))


class TestEngineThread(unittest.TestCase):
    def test_start_stop_frames_reach_sink(self):
        fake = FakeOut()
        plan = core.OutputPlan("fake", http=False)
        ev = queue.Queue()
        eng = core.Engine("320x240", test=True, plan=plan, events=ev, factories={"fake": lambda: fake})
        eng.start()
        self.assertTrue(wait_for(lambda: len(fake.frames) >= 5))
        self.assertTrue(eng.running)
        fr, n, fps, size = eng.snapshot()
        self.assertEqual(size, (320, 240))
        self.assertEqual(fr.fmt, "jpeg")
        self.assertTrue(eng.stop(5))
        self.assertFalse(eng.running)
        self.assertTrue(fake.closed)
        kinds = [k for k, _ in drain(ev)]
        self.assertIn("started", kinds)
        self.assertEqual(kinds[-1], "stopped")
        self.assertNotIn("error", kinds)

    def test_source_closed_on_stop(self):
        closed = threading.Event()
        real = gx80cam.make_source

        def opener(args):
            src = real(args)
            orig = src.close
            src.close = lambda: (closed.set(), orig())
            return src
        eng = core.Engine("320x240", test=True, plan=core.OutputPlan(None, http=False), opener=opener)
        eng.start()
        self.assertTrue(wait_for(lambda: eng.frames >= 2))
        eng.stop(5)
        self.assertTrue(closed.is_set())

    def test_missing_primary_is_a_warning_not_an_error(self):
        ev = queue.Queue()
        plan = core.OutputPlan(None, http=False, why_no_primary="v4l2loopback not set up")
        eng = core.Engine("320x240", test=True, plan=plan, events=ev)
        eng.start()
        self.assertTrue(wait_for(lambda: eng.frames >= 2))
        eng.stop(5)
        evs = drain(ev)
        self.assertTrue(any(k == "warn" and "v4l2loopback" in p for k, p in evs))

    def test_refused_start_has_no_offer(self):
        ev = queue.Queue()
        with mock.patch.object(gx80cam, "make_source",
                               side_effect=SystemExit("camera refused start: error -3 (see usbcam.h UCAM_E_*)")):
            eng = core.Engine("1920x1080", test=True, plan=core.OutputPlan(None, http=False), events=ev)
            eng.start()
            self.assertTrue(eng.stop(5))
        evs = drain(ev)
        errs = [p for k, p in evs if k == "error"]
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0].kind, "refused")
        self.assertIsNone(errs[0].offer_res)                 # b25: 1080p only
        self.assertEqual(evs[-1][0], "stopped")

    def test_output_failure_mid_stream_is_dropped(self):
        class Bad(core.Output):
            name = "bad"

            def write(self, fr):
                raise OSError("device gone")
        ev = queue.Queue()
        eng = core.Engine("320x240", test=True, plan=core.OutputPlan("bad", http=False), events=ev,
                          factories={"bad": Bad})
        eng.start()
        self.assertTrue(wait_for(lambda: eng.frames >= 3))
        eng.stop(5)
        self.assertTrue(any(k == "warn" and "device gone" in p for k, p in drain(ev)))


class TestUsbHelpers(unittest.TestCase):
    def test_open_source_releases_handle_on_failure(self):
        class FakeU:
            closed = False

            def close(self):
                FakeU.closed = True

        class FakeUsbSource:
            def __init__(self, args):
                self.u = FakeU()
                self.u.h = 1234
                self.u.iface = 0
                raise SystemExit("camera refused start: error -3")
        with mock.patch.object(gx80cam, "UsbSource", FakeUsbSource), mock.patch.object(paths, "install_usbshim"):
            with self.assertRaises(SystemExit):
                core.open_source(core.engine_args("1920x1080"))
        self.assertTrue(FakeU.closed)

    def test_close_libusb_after_failed_claim(self):
        calls = []

        class L:
            def libusb_close(self, h):
                calls.append(("close", h))

        class U:                                            # like LibUsb: iface is None when no interface was claimed
            def __init__(self):
                self.L, self.h, self.iface = L(), 99, None

            def close(self):
                if self.h:
                    self.L.libusb_close(self.h)
                    self.h = None
                calls.append(("u.close",))
        core._close_libusb(U())
        self.assertEqual(calls, [("close", 99), ("u.close",)])

    def test_interruptible_ring(self):
        class Ring:
            n = 0

            def hdr(self):
                Ring.n += 1
                return "hdr"
        src = type("S", (), {})()
        src.ring = Ring()
        stop = threading.Event()
        core.make_interruptible(src, stop)
        self.assertEqual(src.ring.hdr(), "hdr")
        stop.set()
        with self.assertRaises(core.Interrupted):
            src.ring.hdr()
        self.assertEqual(src.ring.hdr(), "hdr")              # close() can still talk to the camera


class TestExplain(unittest.TestCase):
    def test_refused_has_no_offer(self):
        p = helptext.explain(SystemExit("camera refused start: error -1"), "1920x1080")
        self.assertEqual((p.kind, p.offer_res), ("refused", None))

    def test_not_found_windows_mentions_zadig(self):
        e = gx80cam.UsbError("camera 04da:2370 not found (or no permission: udev rule / plugdev)")
        p = helptext.explain(e, platform="win32")
        self.assertEqual(p.kind, "not_found")
        self.assertIn("Zadig", p.text)
        self.assertIn("WinUSB", p.text)

    def test_not_found_linux_permission(self):
        e = gx80cam.UsbError("camera 04da:2370 not found (or no permission: udev rule / plugdev)")
        p = helptext.explain(e, platform="linux", usb_state="no_permission")
        self.assertEqual(p.kind, "no_permission")
        self.assertIn("60-gx80-service.rules", p.text)

    def test_claim_and_nova(self):
        self.assertEqual(helptext.explain(gx80cam.UsbError("claim_interface: libusb -6 (x)")).kind, "claim")
        self.assertEqual(helptext.explain(SystemExit("usbcam header not found in 0x800000..")).kind, "no_nova")
        self.assertEqual(helptext.explain(gx80cam.UsbError("camera did not acknowledge command 1")).kind, "no_ack")
        self.assertEqual(helptext.explain(OSError("libusb-1.0.so.0: cannot open shared object file")).kind,
                         "no_libusb")
        self.assertEqual(helptext.explain(gx80cam.UsbError("bulk IN ep 0x82: rc -4"), during_stream=True).kind,
                         "lost")

    def test_setup_guides(self):
        lin = helptext.setup_guide("linux", distro="arch")
        self.assertIn("sudo pacman -S v4l2loopback-dkms linux-headers", lin)
        self.assertIn(helptext.MODPROBE, lin)
        self.assertIn("modprobe.d", lin)
        self.assertLess(lin.index("pacman"), lin.index("apt install"))
        self.assertIn("apt install v4l2loopback-dkms", helptext.setup_guide("linux", distro="debian"))
        win = helptext.setup_guide("win32", have_pyvirtualcam=True)
        self.assertIn("Zadig", win)
        self.assertIn(helptext.stream_url(), win)
        mac = helptext.setup_guide("darwin")
        self.assertIn("OBS Studio 30", mac)
        self.assertIn("pyvirtualcam", mac)


class TestLoopbackDetection(unittest.TestCase):
    def make_root(self, d, videos, module=True):
        root = Path(d)
        (root / "dev").mkdir()
        for v in videos:
            (root / "dev" / v).touch()
        if module:
            (root / "sys/module/v4l2loopback").mkdir(parents=True)
        return str(root)

    def test_none(self):
        with tmpdir() as d:
            root = self.make_root(d, ["video0", "video1"], module=False)
            q = lambda dev: ("uvcvideo", "Integrated Camera")
            st = checks.find_loopback(root, q, lambda p, m: True)
            self.assertFalse(st.module_loaded)
            self.assertIsNone(st.device)
            self.assertFalse(st.ok)

    def test_loaded_but_no_device(self):
        with tmpdir() as d:
            root = self.make_root(d, ["video0"])
            st = checks.find_loopback(root, lambda dev: ("uvcvideo", "cam"), lambda p, m: True)
            self.assertTrue(st.module_loaded)
            self.assertIsNone(st.device)
            self.assertIn("modprobe -r", helptext.v4l2loopback_help("arch", st.module_loaded))

    def test_prefers_gx80_label(self):
        with tmpdir() as d:
            root = self.make_root(d, ["video0", "video2", "video10"])
            caps = {"video0": ("uvcvideo", "Integrated Camera"), "video2": ("v4l2 loopback", "Dummy video device"),
                    "video10": ("v4l2 loopback", "GX80 Webcam")}
            st = checks.find_loopback(root, lambda dev: caps[os.path.basename(dev)], lambda p, m: True)
            self.assertEqual(os.path.basename(st.device), "video10")
            self.assertEqual(len(st.devices), 2)
            self.assertTrue(st.ok)

    def test_unqueryable_and_not_writable(self):
        with tmpdir() as d:
            root = self.make_root(d, ["video0", "video3"])
            caps = {"video0": None, "video3": ("v4l2 loopback", "Dummy video device 0x0000")}
            st = checks.find_loopback(root, lambda dev: caps[os.path.basename(dev)], lambda p, m: False)
            self.assertEqual(os.path.basename(st.device), "video3")
            self.assertFalse(st.writable)
            plan = core.plan_outputs("linux", loopback=st)
            self.assertIsNone(plan.primary)
            self.assertIn("video", plan.why_no_primary)

    def test_first_writable_device_is_selected_over_a_non_writable_gx80_label(self):
        with tmpdir() as d:
            root = self.make_root(d, ["video2", "video10"])
            caps = {"video2": ("v4l2 loopback", "Dummy video device"), "video10": ("v4l2 loopback", "GX80 Webcam")}
            st = checks.find_loopback(root, lambda dev: caps[os.path.basename(dev)],
                                      lambda p, m: os.path.basename(p) != "video10")
            self.assertEqual(os.path.basename(st.device), "video2")
            self.assertTrue(st.writable)
            self.assertEqual(os.path.basename(st.devices[1][0]), "video10")
            self.assertEqual(core.plan_outputs("linux", loopback=st).device, st.device)

    def test_unreadable_loopback_uses_sysfs_and_shows_permission_help(self):
        with tmpdir() as d:
            root = Path(d)
            (root / "dev").mkdir()
            (root / "dev" / "video10").touch()
            info = root / "sys/class/video4linux/video10"
            info.mkdir(parents=True)
            (info / "name").write_text("GX80 Webcam\n")
            st = checks.find_loopback(str(root), lambda dev: None, lambda p, m: False)
            self.assertEqual(os.path.basename(st.device), "video10")
            self.assertFalse(st.writable)
            plan = core.plan_outputs("linux", loopback=st)
            self.assertIsNone(plan.primary)
            self.assertIn("video", plan.why_no_primary)
            self.assertIn("group", plan.why_no_primary)

    def test_querycap_ioctl_mocked(self):
        def fake_ioctl(fd, req, cap):
            self.assertEqual(req, checks.VIDIOC_QUERYCAP)
            cap.driver, cap.card = b"v4l2 loopback", b"GX80 Webcam"
        with mock.patch("os.open", return_value=99), mock.patch("os.close"), \
                mock.patch("fcntl.ioctl", side_effect=fake_ioctl):
            self.assertEqual(checks.querycap("/dev/video10"), ("v4l2 loopback", "GX80 Webcam"))
        self.assertEqual(checks.VIDIOC_QUERYCAP, gx80cam.VIDIOC_QUERYCAP)

    def test_plan_outputs(self):
        ok = checks.LoopbackStatus(True, [("/dev/video10", "GX80 Webcam")], True)
        p = core.plan_outputs("linux", loopback=ok)
        self.assertEqual((p.primary, p.device, p.http), ("v4l2", "/dev/video10", True))
        self.assertEqual(core.plan_outputs("win32", pvc=object()).primary, "pyvirtualcam")
        with mock.patch.object(checks, "pyvirtualcam_module", return_value=None):
            p = core.plan_outputs("darwin")
        self.assertIsNone(p.primary)
        self.assertIn("pyvirtualcam", p.why_no_primary)
        p = core.plan_outputs("linux", loopback=ok, want_virtual=False)
        self.assertIsNone(p.primary)
        self.assertIn("switched off", p.why_no_primary)


class TestSysChecks(unittest.TestCase):
    def test_usb_status(self):
        with tmpdir() as d:
            root = Path(d)
            dev = root / "sys/bus/usb/devices/1-4"
            dev.mkdir(parents=True)
            for k, v in (("idVendor", "04da"), ("idProduct", "2370"), ("busnum", "1"), ("devnum", "7")):
                (dev / k).write_text(v + "\n")
            other = root / "sys/bus/usb/devices/1-1"
            other.mkdir()
            (other / "idVendor").write_text("1d6b\n")
            (other / "idProduct").write_text("0002\n")
            st, node = checks.usb_status(str(root), access=lambda p, m: False)
            self.assertEqual(st, "no_permission")
            self.assertTrue(node.endswith("dev/bus/usb/001/007"))
            self.assertEqual(checks.usb_status(str(root), access=lambda p, m: True)[0], "ok")
            (dev / "idProduct").write_text("2371\n")
            self.assertEqual(checks.usb_status(str(root))[0], "absent")

    def test_distro(self):
        with tmpdir() as d:
            (Path(d) / "etc").mkdir()
            f = Path(d) / "etc/os-release"
            for txt, want in (('ID=arch\n', "arch"), ('ID=ubuntu\nID_LIKE=debian\n', "debian"),
                              ('ID="fedora"\n', "fedora"), ('ID=linuxmint\nID_LIKE="ubuntu debian"\n', "debian"),
                              ('ID=gentoo\n', "other")):
                f.write_text(txt)
                self.assertEqual(checks.distro(d), want, txt)
            f.unlink()
            self.assertEqual(checks.distro(d), "other")


class TestOutputs(unittest.TestCase):
    def test_disabled_virtual_camera_only_opens_http(self):
        ok = checks.LoopbackStatus(True, [("/dev/video10", "GX80 Webcam")], True)
        plan = core.plan_outputs("linux", loopback=ok, want_virtual=False)
        fake = FakeOut()
        outs, warns = core.open_outputs(plan, 16, 16, factories={"http": lambda: fake})
        self.assertEqual(outs, [fake])
        self.assertEqual(warns, [])

    def frame(self, w=640, h=480):
        src = gx80cam.TestSource(w, h, 1000)
        return next(src)

    def test_http_serves_jpeg_part(self):
        out = core.HttpOutput(0)                       # port 0: any free local port
        try:
            self.assertTrue(out.url.startswith("http://127.0.0.1:"))
            fr = self.frame(320, 240)
            out.write(fr)
            c = http.client.HTTPConnection("127.0.0.1", out.port, timeout=5)
            c.request("GET", "/")
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            self.assertIn("multipart/x-mixed-replace", r.getheader("Content-Type"))
            head = b""
            while b"\r\n\r\n" not in head:
                head += r.read(1)
            self.assertTrue(head.startswith(b"--gx80frame"))
            self.assertIn(b"image/jpeg", head)
            n = int([l for l in head.split(b"\r\n") if l.lower().startswith(b"content-length")][0].split(b":")[1])
            body = r.read(n)
            self.assertEqual(body, fr.data)
            self.assertEqual(body[:2], b"\xff\xd8")
            c.close()
        finally:
            out.close()

    def test_http_port_fallback(self):
        a = core.HttpOutput(0)
        try:
            b = core.HttpOutput(a.port, tries=3)       # first port busy -> next one
            self.assertNotEqual(a.port, b.port)
            b.close()
        finally:
            a.close()

    def test_virtualcam_with_fake_module(self):
        sent = []

        class Cam:
            device = "OBS Virtual Camera"

            def __init__(self, **kw):
                self.kw = kw

            def send(self, a):
                sent.append(a)

            def close(self):
                pass
        mod = type("pvc", (), {"Camera": Cam, "PixelFormat": type("PF", (), {"RGB": "rgb"})})
        out = core.VirtualCamOutput(320, 240, 30, backend="obs", module=mod)
        out.write(self.frame(320, 240))
        self.assertEqual(sent[0].shape, (240, 320, 3))
        self.assertEqual(out.cam.kw["backend"], "obs")
        self.assertIn("OBS", out.label)

    def test_virtualcam_bad_jpeg_is_a_frame_error_not_a_dead_output(self):
        sent = []

        class Cam:
            device = "OBS Virtual Camera"

            def __init__(self, **kw):
                pass

            def send(self, a):
                sent.append(a)

            def close(self):
                pass
        mod = type("pvc", (), {"Camera": Cam, "PixelFormat": type("PF", (), {"RGB": "rgb"})})
        out = core.VirtualCamOutput(320, 240, 30, backend="obs", module=mod)
        bad = gx80cam.Frame("jpeg", 320, 240, b"\xff\xd8\xff\xd9 not a jpeg", 1)
        with self.assertRaises(core.FrameError):
            out.write(bad)
        self.assertEqual(sent, [])
        out.write(self.frame(320, 240))                  # the output is still usable for the next good frame
        self.assertEqual(len(sent), 1)

    def test_pump_keeps_output_after_a_frame_error(self):
        class Flaky(core.Output):
            name = "flaky"

            def __init__(self):
                self.seq, self.closed = [], False

            def write(self, fr):
                if fr.seq == 1:
                    raise core.FrameError("bad frame")
                self.seq.append(fr.seq)

            def close(self):
                self.closed = True
        flaky, good = Flaky(), FakeOut()
        pump = core.OutputPump([flaky, good])
        src = gx80cam.TestSource(64, 48, 1000)
        try:
            for want in (1, 2, 3):
                pump.put(next(src))
                time.sleep(0.05)
        finally:
            pump.close()
        self.assertEqual(flaky.seq, [2, 3])
        self.assertTrue(flaky.closed)
        self.assertGreaterEqual(len(good.frames), 1)

    def test_open_outputs_skips_failing_primary(self):
        def boom():
            raise RuntimeError("'obs' backend: OBS Virtual Camera is not installed in your system.")
        outs, warns = core.open_outputs(core.OutputPlan("pyvirtualcam", http=False), 640, 480,
                                        factories={"pyvirtualcam": boom})
        self.assertEqual(outs, [])
        self.assertIn("OBS", warns[0])

    def test_pump_drops_when_slow(self):
        slow = FakeOut(delay=0.05)
        pump = core.OutputPump([slow])
        fr = self.frame(160, 120)
        for _ in range(20):
            pump.put(fr)
        time.sleep(0.2)
        pump.close()
        self.assertGreater(pump.dropped, 0)
        self.assertLess(len(slow.frames), 20)
        self.assertTrue(slow.closed)

    def test_preview_image(self):
        fr = self.frame(1920, 1080)
        im = core.preview_image(fr, 480, 360)
        self.assertEqual(im.mode, "RGB")
        self.assertLessEqual(im.size[0], 480)
        self.assertLessEqual(im.size[1], 360)
        self.assertAlmostEqual(im.size[0] / im.size[1], 16 / 9, delta=0.05)
        self.assertEqual(core.preview_image(fr.data, 200, 200).size[0], 200)
        y = next(gx80cam.TestSource(64, 48, 1000, "yuyv"))
        self.assertEqual(core.preview_image(y, 32, 32).size, (32, 24))


class TestHudCompositorTiles(unittest.TestCase):
    def test_partial_right_and_bottom_tiles_are_covered(self):
        import numpy as np
        for w, h in ((1920, 1080), (641, 481), (33, 33), (1, 1)):
            with self.subTest(size=(w, h)):
                comp = gx80cam.HudCompositor()
                src = np.zeros((h, w, 4), np.uint8)
                src[h - 1, w - 1, 3] = 255
                if w > 2 and h > 2:
                    src[h - 2, w - 2, 3] = 64
                comp.set_osd(src, (w, h))
                tiles = comp.tiles
                self.assertTrue(tiles)
                covered = np.zeros((h, w), bool)
                for y0, x0, x1, pre, inv in tiles:
                    y1 = y0 + pre.shape[0]
                    self.assertEqual(pre.shape, (y1 - y0, x1 - x0, 3))
                    self.assertEqual(inv.shape, (y1 - y0, x1 - x0, 1))
                    covered[y0:y1, x0:x1] = True
                alpha = src[:, :, 3] > 0
                self.assertTrue(covered[alpha].all())
                self.assertTrue(covered[h - 1, w - 1])
                self.assertTrue(any(y0 + pre.shape[0] == h for y0, x0, x1, pre, inv in tiles))
                f = np.zeros((h, w, 3), np.uint8)
                comp._blend_tiles(f, tiles)                    # must not raise on partial edge tiles

    def test_blend_rounding_keeps_full_scale_and_transparent_pixels(self):
        import numpy as np
        from PIL import Image
        comp = gx80cam.HudCompositor()
        opaque = np.zeros((32, 32, 4), np.uint8)
        opaque[:, :, :3] = 255
        opaque[:, :, 3] = 255
        comp.set_osd(opaque, (32, 32))
        # blend space: RGB with simplejpeg, YCbCr with Pillow (white is luma 255 there, not 255 on every channel)
        want = Image.new('RGB', (1, 1), (255, 255, 255)).convert('RGB' if comp.rgb else 'YCbCr').getpixel((0, 0))
        f = np.zeros((32, 32, 3), np.uint8)
        comp._blend_tiles(f, comp.tiles)
        for c in range(3):                                      # exact /255 rounding: full-scale values stay exact (not -1)
            self.assertTrue((f[:, :, c] == want[c]).all(), 'channel %d: want %d' % (c, want[c]))
        half = np.zeros((32, 32, 4), np.uint8)                  # alpha 1 over black: 255 * 1 / 255 = 1
        half[:, :, :3] = 255
        half[:, :, 3] = 1
        comp.set_osd(half, (32, 32))
        f = np.zeros((32, 32, 3), np.uint8)
        comp._blend_tiles(f, comp.tiles)
        self.assertTrue((f == 1).all())

    def test_blend_output_decodes_and_keeps_transparent_areas(self):
        import numpy as np
        from PIL import Image
        src = next(gx80cam.TestSource(64, 48, 1000))
        osd = np.zeros((48, 64, 4), np.uint8)
        osd[:24, :32] = (255, 0, 0, 255)                        # opaque red top-left quadrant
        for rgb in ([False, True] if gx80cam.HudCompositor().sj is not None else [False]):
            with self.subTest(simplejpeg_rgb=rgb):
                comp = gx80cam.HudCompositor()
                comp.rgb = rgb
                comp.set_osd(osd, (64, 48))
                out = comp.blend(src.data, (64, 48))
                im = Image.open(io.BytesIO(out)).convert("RGB")
                r, g, b = im.getpixel((4, 4))
                self.assertGreater(r, 200)
                self.assertLess(g, 70)
                self.assertLess(b, 70)
                orig = Image.open(io.BytesIO(src.data)).convert("RGB")
                for a, c in zip(orig.getpixel((50, 40)), im.getpixel((50, 40))):
                    self.assertLessEqual(abs(a - c), 4)


class TestJpegHelpers(unittest.TestCase):
    def test_split_skips_garbage_and_app1_thumbnail_eoi(self):
        from PIL import Image
        im = Image.new("RGB", (16, 12), (10, 20, 30))
        b = io.BytesIO()
        im.save(b, "JPEG", quality=80)
        jpeg = b.getvalue()
        thumb = jpeg[:12]                                       # tiny JPEG-like payload with SOI..EOI inside APP1
        payload = b"Exif\x00\x00" + thumb
        fake = b"\xff\xd8\xff\xe1" + struct.pack(">H", 2 + len(payload)) + payload + jpeg[2:]
        self.assertEqual(gx80cam.jpeg_dims(fake), (16, 12))
        buf = bytearray(b"garbage" + fake + jpeg)
        got = list(gx80cam.split_jpegs(buf))
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0], fake)
        self.assertEqual(got[1], jpeg)
        self.assertEqual(buf, b"")

    def test_incomplete_jpeg_is_kept_and_junk_is_dropped(self):
        buf = bytearray(b"\xff\xd8\xff\xda\x00\x02abc")
        self.assertEqual(list(gx80cam.split_jpegs(buf)), [])
        self.assertEqual(bytes(buf), b"\xff\xd8\xff\xda\x00\x02abc")   # kept until the rest arrives
        buf += b"more\xff\xd9"
        self.assertEqual(list(gx80cam.split_jpegs(buf)), [b"\xff\xd8\xff\xda\x00\x02abcmore\xff\xd9"])
        buf = bytearray(b"junk without any marker" * 100)
        self.assertEqual(list(gx80cam.split_jpegs(buf)), [])
        self.assertLessEqual(len(buf), 1)

    def test_jpeg_dims_edge_cases(self):
        self.assertIsNone(gx80cam.jpeg_dims(b""))
        self.assertIsNone(gx80cam.jpeg_dims(b"\xff\xd8"))
        self.assertIsNone(gx80cam.jpeg_dims(b"\xff\xd8\xff\xda\x00\x02\xff\xd9"))   # SOS before any SOF
        from PIL import Image
        im = Image.new("RGB", (33, 17))
        b = io.BytesIO()
        im.save(b, "JPEG")
        self.assertEqual(gx80cam.jpeg_dims(b.getvalue()), (33, 17))


class TestTvHudOrderAndSignature(unittest.TestCase):
    def test_tv_sample_reads_alpha_from_the_configured_byte_order(self):
        hdr = types.SimpleNamespace(tvosd_wh=(64 << 16) | 64, tvosd_stride=256, tvosd_addr=0x05000000)
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.args = types.SimpleNamespace(hud_order="rgba", hud="on")
        src.ring = types.SimpleNamespace(hdr=lambda: hdr)
        src._tv_slot0 = lambda h, size: 0x06000000
        src._tv_t_sample = 0.0
        row = bytes([255, 255, 255, 0]) * 64            # rgba: alpha is byte 3, not byte 0
        src.tr = types.SimpleNamespace(read=lambda a, l: row * (l // 256))
        src._read_osd_tv_chunk(hdr)
        self.assertIsNotNone(getattr(src, "_tv_job", None), "transparent rgba sample must be accepted")

    def test_tv_finish_failure_does_not_remember_the_failed_signature(self):
        class Hud:
            def set_osd(self, rgba, size=None):
                raise RuntimeError("set_osd failed")
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.args = types.SimpleNamespace(hud_order="abgr", hud_dump="")
        src.hud, src._hud_sig, src._tv_smp = Hud(), 42, None
        src._tv_finish(bytes(8 * 8 * 4), (8, 8, 32), 0x05000000, 0, (64, 64))
        self.assertEqual(src._hud_sig, 42)

    def test_hud_source_tv_does_not_fall_back_to_lcd(self):
        hdr = types.SimpleNamespace(osd_flags=0, width=1920, height=1080, cap_wh=0,
                                    osd_addr=0, tvosd_addr=0, tvosd_slot0=0)
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.args = types.SimpleNamespace(hud_order="abgr", hud="on", hud_source="tv",
                                         no_keepalive=True, hud_dump="", hud_addr=0)
        src.layer, src.hud, src._hud_sig = True, object(), None
        src.ring = types.SimpleNamespace(addr=0, hdr=lambda: hdr)
        src.tr = types.SimpleNamespace(poke16=lambda *a: None)
        src._t_ka = src._t_osd = src._t_lcd = 0.0
        src._read_osd = mock.Mock(side_effect=RuntimeError("LCD fallback must not happen"))
        src._read_osd_tv_chunk = mock.Mock(return_value=None)
        src._tick()
        src._read_osd.assert_not_called()


class TestReadOsdBounds(unittest.TestCase):
    def source(self, x, y, w, hh, addr=0x05000000):
        hdr = types.SimpleNamespace(
            osd_flags=2, osd_addr=addr,
            osd_pic_xy=struct.unpack('<I', struct.pack('<hh', x, y))[0],
            osd_pic_wh=(hh << 16) | w)
        src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
        src.args = types.SimpleNamespace(hud='on')
        src.ring = types.SimpleNamespace(hdr=lambda: hdr)
        reads = []

        class Tr:
            def read(self, addr, length):
                reads.append((addr, length))
                return b'\0' * length
        src.tr = Tr()
        return src, reads

    def test_valid_boundary_rectangle_is_used_as_is(self):
        src, reads = self.source(x=560, y=10, w=720, hh=470)   # x+w == 1280, y+hh == 480
        out = src._read_osd()
        self.assertEqual(out.shape, (470, 720, 4))
        self.assertEqual(reads, [(0x05000000 + 5120 * 10, 5120 * 470)])

    def test_right_overflow_falls_back_to_full_rectangle(self):
        src, reads = self.source(x=561, y=10, w=720, hh=470)   # x+w == 1281
        out = src._read_osd()
        self.assertEqual(out.shape, (480, 720, 4))
        self.assertEqual(reads, [(0x05000000, 5120 * 480)])

    def test_bottom_overflow_falls_back_to_full_rectangle(self):
        src, reads = self.source(x=560, y=11, w=720, hh=470)   # y+hh == 481
        out = src._read_osd()
        self.assertEqual(out.shape, (480, 720, 4))
        self.assertEqual(reads, [(0x05000000, 5120 * 480)])

    def test_read_past_the_osd_region_is_rejected_without_a_read(self):
        src, reads = self.source(x=0, y=0, w=720, hh=480, addr=0x05FFF000)
        self.assertIsNone(src._read_osd())
        self.assertEqual(reads, [])

    def test_read_ending_exactly_at_the_region_end_is_allowed(self):
        addr = 0x06000000 - 5120 * 480
        src, reads = self.source(x=0, y=0, w=720, hh=480, addr=addr)
        out = src._read_osd()
        self.assertEqual(out.shape, (480, 720, 4))
        self.assertEqual(reads, [(addr, 5120 * 480)])


class TestYuyvConversions(unittest.TestCase):
    def test_even_dimensions_produce_full_yuyv_frames(self):
        import numpy as np
        fr = next(gx80cam.TestSource(64, 48, 1000))
        out = gx80cam.jpeg_to_yuyv(fr.data, 64, 48)
        self.assertEqual(len(out), 64 * 48 * 2)
        nv = gx80cam.nv16_to_yuyv(bytes(range(16)), 4, 2, 4)
        self.assertEqual(len(nv), 4 * 2 * 2)
        y = np.zeros((4, 4), np.uint8)
        self.assertEqual(len(gx80cam.ycc444_to_yuyv(y, y, y, False)), 4 * 4 * 2)

    def test_odd_widths_and_bad_nv16_inputs_are_rejected(self):
        import numpy as np
        fr = next(gx80cam.TestSource(64, 48, 1000))
        with self.assertRaises(ValueError):
            gx80cam.jpeg_to_yuyv(fr.data, 33, 16)
        y = np.zeros((2, 3), np.uint8)
        with self.assertRaises(ValueError):
            gx80cam.ycc444_to_yuyv(y, y, y, False)
        with self.assertRaises(ValueError):
            gx80cam.nv16_to_yuyv(bytes(16), 3, 2, 4)
        with self.assertRaises(ValueError):
            gx80cam.nv16_to_yuyv(bytes(16), 4, 2, 2)          # stride smaller than width
        with self.assertRaises(ValueError):
            gx80cam.nv16_to_yuyv(bytes(8), 4, 2, 4)           # frame too short
        with self.assertRaises(ValueError):
            gx80cam.yuyv_to_jpeg(bytes(12), 3, 2)             # odd width
        with self.assertRaises(ValueError):
            gx80cam.yuyv_to_jpeg(bytes(8), 4, 2)              # frame too short

    def test_small_test_source_width_does_not_divide_by_zero(self):
        fr = next(gx80cam.TestSource(60, 40, 1000))
        self.assertEqual((fr.w, fr.h), (60, 40))

    def test_cli_accepts_small_even_test_width(self):
        rc = gx80cam.main(['--source', 'test', '--width', '60', '--height', '40',
                           '--sink', 'null', '--frames', '1'])
        self.assertEqual(rc, 0)


class TestHttpHardening(unittest.TestCase):
    def test_idle_or_incomplete_request_times_out_before_handler(self):
        sink = gx80cam.HttpMjpegSink(0, request_timeout=0.2)
        try:
            s = socket.create_connection(('127.0.0.1', sink.srv.server_address[1]), timeout=2)
            s.sendall(b'GET / HTTP/1.1\r\n')               # stop before the blank line
            s.settimeout(2.0)
            t0, data = time.time(), b''
            while True:
                try:
                    chunk = s.recv(4096)
                except socket.timeout:
                    break
                if not chunk:
                    break
                data += chunk
            dt = time.time() - t0
            s.close()
            self.assertLess(dt, 1.5)
            self.assertTrue(data == b'' or data.startswith(b'HTTP/'))
        finally:
            sink.close()

    def test_non_loopback_requires_explicit_allow_and_token(self):
        with self.assertRaises(ValueError):
            gx80cam.HttpMjpegSink(0, '0.0.0.0')
        with self.assertRaises(ValueError):
            gx80cam.HttpMjpegSink(0, '0.0.0.0', allow_external=True)

    def test_loopback_rejects_foreign_host_headers(self):
        sink = gx80cam.HttpMjpegSink(0, request_timeout=2.0)
        try:
            port = sink.srv.server_address[1]
            for host in ('evil.example:1234', '127.0.0.1.evil.example', 'localhost.evil'):
                c = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                c.request('GET', '/', headers={'Host': host})
                self.assertEqual(c.getresponse().status, 403, host)
                c.close()
            for host in ('localhost', 'localhost:%d' % port, '127.0.0.1:%d' % port, '[::1]:%d' % port):
                c = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                c.request('GET', '/', headers={'Host': host})
                self.assertEqual(c.getresponse().status, 200, host)
                c.close()
        finally:
            sink.close()

    def test_token_is_required_and_accepted_as_query_or_header(self):
        sink = gx80cam.HttpMjpegSink(0, token='secret', request_timeout=2.0)
        try:
            port = sink.srv.server_address[1]
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            c.request('GET', '/')
            self.assertEqual(c.getresponse().status, 403)
            c.close()
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            c.request('GET', '/?token=bad')
            self.assertEqual(c.getresponse().status, 403)
            c.close()
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            c.request('GET', '/?token=%C3%A9')            # non-ASCII token must get 403, not disconnect
            self.assertEqual(c.getresponse().status, 403)
            c.close()
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            c.request('GET', '/?token=secret')
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            self.assertIn('multipart/x-mixed-replace', r.getheader('Content-Type'))
            c.close()
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            c.request('GET', '/stream', headers={'X-Gx80-Token': 'secret'})
            self.assertEqual(c.getresponse().status, 200)
            c.close()
        finally:
            sink.close()


class TestV4L2Constructor(unittest.TestCase):
    def test_fd_is_closed_when_ioctl_fails(self):
        if gx80cam.fcntl is None:
            self.skipTest("fcntl not available")
        with mock.patch.object(gx80cam.os, 'open', return_value=77), \
                mock.patch.object(gx80cam.os, 'close') as close, \
                mock.patch.object(gx80cam.fcntl, 'ioctl', side_effect=OSError('bad ioctl')):
            with self.assertRaises(OSError):
                gx80cam.V4L2Sink('/dev/video10', 640, 480)
            close.assert_called_once_with(77)

    def test_non_loopback_device_is_refused_unless_allowed(self):
        if gx80cam.fcntl is None:
            self.skipTest("fcntl not available")

        def fake_ioctl(fd, req, buf):
            if req == gx80cam.VIDIOC_QUERYCAP:
                buf.driver, buf.card = b'uvcvideo', b'USB Camera'
        with mock.patch.object(gx80cam.os, 'open', return_value=77), \
                mock.patch.object(gx80cam.os, 'close') as close, \
                mock.patch.object(gx80cam.fcntl, 'ioctl', side_effect=fake_ioctl):
            with self.assertRaises(OSError) as cm:
                gx80cam.V4L2Sink('/dev/video0', 640, 480)
            self.assertIn('not v4l2loopback', str(cm.exception))
            close.assert_called_once_with(77)
        with mock.patch.object(gx80cam.os, 'open', return_value=77), \
                mock.patch.object(gx80cam.os, 'close') as close, \
                mock.patch.object(gx80cam.fcntl, 'ioctl', side_effect=fake_ioctl):
            sink = gx80cam.V4L2Sink('/dev/video0', 640, 480, allow_non_loopback=True)
            self.assertEqual(sink.fd, 77)
            sink.close()
            close.assert_called_once_with(77)


if __name__ == "__main__":
    unittest.main()
