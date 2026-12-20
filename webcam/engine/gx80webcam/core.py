# SPDX-License-Identifier: GPL-2.0-only
"""Non-GUI core of GX80 Webcam: engine thread, outputs, preview conversion. Testable headless.

Data path (worker threads, never the Tk thread):
    gx80cam source --(Frame jpeg)--> Engine worker --latest frame--> OutputPump thread --> outputs
                                           \\--> latest JPEG kept for the GUI preview (decoded by the GUI at ~12 fps)
The pump only ever holds the newest frame, so a slow output (e.g. JPEG->YUYV at 1080p) drops frames instead of
slowing the USB reader.
"""
from __future__ import annotations

import io
import queue
import sys
import threading
import time
from dataclasses import dataclass

from . import checks, helptext, paths

gx80cam = paths.import_engine()


# ------------------------------------------------------------------------------------------- resolutions
def resolutions() -> list[str]:
    """Menu entries, in the engine's order (gx80cam.USB_SIZES)."""
    return list(gx80cam.USB_SIZES)


def default_resolution() -> str:
    return gx80cam.USB_SIZE_DEFAULT


def parse_res(res: str) -> tuple[int, int]:
    """'WxH' -> (w, h) for the test source and v4l2-sized sinks. Raises ValueError with a readable message for a
    malformed size or one that is not a positive even width and height (gx80cam's own limits). An invalid size used
    to reach argparse as SystemExit(2), whose error text was just "2"."""
    try:
        w, h = res.lower().split("x")
        w, h = int(w), int(h)
    except (AttributeError, ValueError):
        raise ValueError("resolution must be WxH (got %r)" % (res,)) from None
    if w <= 0 or h <= 0 or w & 1 or h & 1:
        raise ValueError("resolution must have a positive even width and height (got %r)" % (res,))
    return w, h


def engine_args(res: str, test: bool = False, fps: float = 30, hud: bool = True):
    """gx80cam options object for the given resolution (test=True: synthetic TestSource of that size).
    hud=True: turn the experimental camera HUD on in the picture; False: off."""
    if test:
        w, h = parse_res(res)
        argv = ["--source", "test", "--width", str(w), "--height", str(h), "--fps", str(fps)]
    else:
        argv = ["--source", "usb", "--start", "mjpeg", "--res", res, "--stop-on-exit", "--hud", "on" if hud else "off"]
    return gx80cam.build_parser().parse_args(argv)


# ------------------------------------------------------------------------------------------- sources
def _close_libusb(u) -> None:
    """Release a LibUsb left behind by a UsbSource whose __init__ failed (gx80cam does not clean up then).
    LibUsb.close() releases the interface when claimed and always closes the handle and context."""
    if u is None:
        return
    try:
        u.close()
    except Exception:
        pass


def open_source(args):
    """Like gx80cam.make_source, but a failing USB start does not leak the open libusb handle (which would make
    the next Start fail with 'claim_interface'), so that a second Start works in the same process."""
    if args.source != "usb":
        return gx80cam.make_source(args)
    paths.install_usbshim()
    src = gx80cam.UsbSource.__new__(gx80cam.UsbSource)
    try:
        src.__init__(args)
    except BaseException:
        _close_libusb(getattr(src, "u", None))
        raise
    return src


class Interrupted(Exception):
    pass


def make_interruptible(src, stop: threading.Event) -> None:
    """gx80cam's Ring.frames() loops internally while no new frame arrives, so a stop request could wait forever.
    Wrap the ring's header read (called on every poll) to raise once when stop is set; close() then works normally."""
    ring = getattr(src, "ring", None)
    if ring is None:
        return
    orig = ring.hdr
    ring_stop = getattr(ring, "stop", None)
    state = {"armed": True}

    def hdr():
        # Do not interrupt once the ring's own stop flag is set: close() sets it and then reads the final header
        # for its diagnostic, while the reader loop ends through that flag anyway.
        if state["armed"] and stop.is_set() and not (ring_stop is not None and ring_stop.is_set()):
            state["armed"] = False
            raise Interrupted()
        return orig()
    ring.hdr = hdr


# ------------------------------------------------------------------------------------------- outputs
class Output:
    name = "output"
    label = ""

    def write(self, fr):
        raise NotImplementedError

    def close(self):
        pass


class FrameError(Exception):
    """One frame could not be decoded or handed to this output now. The output itself is still usable:
    OutputPump skips that output for this frame and keeps it for the next one."""


class V4L2Output(Output):
    name = "v4l2"

    def __init__(self, dev: str, w: int, h: int):
        self.sink = gx80cam.V4L2Sink(dev, w, h, mjpeg=False)
        self.label = "virtual webcam %s" % dev

    def write(self, fr):
        try:
            self.sink.write(fr)
        except gx80cam.FrameDataError as e:
            raise FrameError(str(e)) from e

    def close(self):
        self.sink.close()


_SIMPLEJPEG = None


def _get_simplejpeg():
    global _SIMPLEJPEG
    if _SIMPLEJPEG is None:
        try:
            import simplejpeg
            _SIMPLEJPEG = simplejpeg
        except ImportError:
            _SIMPLEJPEG = False
    return _SIMPLEJPEG or None


def jpeg_to_rgb(data: bytes, w: int, h: int):
    """JPEG -> h x w x 3 uint8 numpy array (for pyvirtualcam)."""
    sj = _get_simplejpeg()
    if sj is not None:
        arr = sj.decode_jpeg(data, colorspace="RGB", fastdct=True, fastupsample=True)
        if arr.shape[1] == w and arr.shape[0] == h:
            return arr
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im.draft("RGB", (w, h))
    im = im.convert("RGB")
    if im.size != (w, h):
        im = im.resize((w, h), Image.BILINEAR)
    return np.asarray(im)


class VirtualCamOutput(Output):
    """pyvirtualcam -> OBS Virtual Camera (Windows, macOS with OBS 30+ and pyvirtualcam >= 0.14)."""
    name = "pyvirtualcam"

    def __init__(self, w: int, h: int, fps: float = 30, backend: str | None = None, module=None):
        pvc = module or checks.pyvirtualcam_module()
        if pvc is None:
            raise RuntimeError("pyvirtualcam is not installed")
        if backend is None and sys.platform in ("win32", "darwin"):
            backend = "obs"
        self.w, self.h = w, h
        self.cam = pvc.Camera(width=w, height=h, fps=fps, fmt=pvc.PixelFormat.RGB, backend=backend)
        self.label = "camera '%s'" % getattr(self.cam, "device", "OBS Virtual Camera")

    def write(self, fr):
        if fr.fmt != "jpeg":
            raise FrameError("unexpected frame format %s" % fr.fmt)
        try:
            rgb = jpeg_to_rgb(fr.data, self.w, self.h)
        except Exception as e:                     # bad / truncated JPEG: a frame problem, not a dead output
            raise FrameError("cannot decode the frame: %s" % e) from e
        try:
            self.cam.send(rgb)
        except Exception as e:                     # a transient send failure (e.g. OBS restarting) skips one frame
            raise FrameError("could not send the frame: %s" % e) from e

    def close(self):
        self.cam.close()


class HttpOutput(Output):
    name = "http"

    def __init__(self, port: int = helptext.STREAM_PORT, tries: int = 10):
        last = None
        for p in range(port, port + tries):
            try:
                self.sink = gx80cam.HttpMjpegSink(p, helptext.STREAM_HOST)
                self.port = self.sink.srv.server_address[1]
                self.url = helptext.stream_url(self.port)
                self.label = "stream %s" % self.url
                return
            except OSError as e:
                last = e
        raise OSError("no free port in %d..%d: %s" % (port, port + tries - 1, last))

    def write(self, fr):
        try:
            self.sink.write(fr)
        except gx80cam.FrameDataError as e:
            raise FrameError(str(e)) from e

    def close(self):
        self.sink.close()


@dataclass
class OutputPlan:
    """Which outputs to open once the first frame's size is known."""
    primary: str | None              # 'v4l2' | 'pyvirtualcam' | None
    device: str | None = None        # v4l2 device
    http: bool = True
    http_port: int = helptext.STREAM_PORT
    why_no_primary: str = ""         # shown to the user when primary is None


def plan_outputs(platform: str | None = None, loopback=None, pvc=None, want_virtual: bool = True) -> OutputPlan:
    osn = helptext.os_name(platform)
    if not want_virtual:
        return OutputPlan(None, why_no_primary="virtual camera switched off")
    if osn == "linux":
        lb = loopback if loopback is not None else checks.find_loopback()
        if lb.device and lb.writable:
            return OutputPlan("v4l2", lb.device)
        if lb.device:
            return OutputPlan(None, why_no_primary="no write permission for %s (add yourself to the 'video' group: "
                                                   "sudo usermod -aG video $USER, then log in again)" % lb.device)
        return OutputPlan(None, why_no_primary="v4l2loopback not set up (see Set up)")
    mod = pvc if pvc is not None else checks.pyvirtualcam_module()
    if mod is not None:
        return OutputPlan("pyvirtualcam")
    return OutputPlan(None, why_no_primary="pyvirtualcam not installed: use the OBS route (see Set up)")


def open_outputs(plan: OutputPlan, w: int, h: int, fps: float = 30, factories=None):
    """-> (list of outputs, list of warning strings). A failing output is skipped with a warning."""
    f = {"v4l2": lambda: V4L2Output(plan.device, w, h),
         "pyvirtualcam": lambda: VirtualCamOutput(w, h, fps),
         "http": lambda: HttpOutput(plan.http_port)}
    f.update(factories or {})
    outs, warns = [], []
    if plan.primary:
        try:
            outs.append(f[plan.primary]())
        except Exception as e:
            warns.append(primary_failure_text(plan.primary, e))
    elif plan.why_no_primary and plan.why_no_primary != "virtual camera switched off":
        warns.append("No virtual camera: " + plan.why_no_primary)
    if plan.http:
        try:
            outs.append(f["http"]())
        except Exception as e:
            warns.append("Stream server not started: %s" % e)
    return outs, warns


def primary_failure_text(kind: str, e: Exception) -> str:
    if kind == "pyvirtualcam":
        return ("OBS Virtual Camera not available (%s). Install OBS Studio, start and stop its virtual camera once, "
                "and make sure OBS is not running its virtual camera now. See Set up." % e)
    if kind == "v4l2":
        return ("Cannot use the virtual webcam (%s). If an app is using it at another size, close that app and "
                "press Start again." % e)
    return "%s failed: %s" % (kind, e)


class OutputPump:
    """Own thread; writes the newest frame to all outputs, dropping older ones if the outputs are slow."""

    FRAME_ERROR_LIMIT = 30     # consecutive FrameErrors before an output is treated as broken and dropped

    def __init__(self, outputs, on_warn=None):
        self.outputs = list(outputs)
        self.on_warn = on_warn or (lambda s: None)
        self.cond = threading.Condition()
        self.frame, self.done = None, False
        self.written = self.dropped = 0
        self.frame_fails: dict = {}          # id(output) -> consecutive FrameErrors
        self.t = threading.Thread(target=self._run, name="gx80-output", daemon=True)
        self.t.start()

    def put(self, fr):
        with self.cond:
            if self.done:
                return
            if self.frame is not None:
                self.dropped += 1
            self.frame = fr
            self.cond.notify()

    def _run(self):
        try:
            while True:
                with self.cond:
                    self.cond.wait_for(lambda: self.frame is not None or self.done)
                    if self.done:
                        return
                    fr, self.frame = self.frame, None
                for o in list(self.outputs):
                    try:
                        o.write(fr)
                        self.frame_fails[id(o)] = 0
                    except FrameError as e:
                        # A bad or skipped frame keeps the output for the next one. But an output that fails on every
                        # frame (e.g. a virtual camera that was closed) must not stay listed as working silently.
                        k = self.frame_fails.get(id(o), 0) + 1
                        self.frame_fails[id(o)] = k
                        if k < self.FRAME_ERROR_LIMIT:
                            continue
                        self._drop(o, "%s failed on %d frames in a row: %s" % (o.label or o.name, k, e))
                    except (Exception, SystemExit) as e:   # SystemExit: e.g. a picture helper's missing-library exit
                        self._drop(o, "%s stopped: %s" % (o.label or o.name, e))
                self.written += 1
        finally:
            # The worker closes its outputs only after it has stopped writing, so a slow write can never race a
            # close from another thread. close() only sets done and waits.
            with self.cond:
                outs, self.outputs = self.outputs, []
            for o in outs:
                try:
                    o.close()
                except Exception:
                    pass

    def _drop(self, o, warning: str) -> None:
        """Remove a broken output, warn once, and close it (called from the pump thread only)."""
        with self.cond:
            removed = o in self.outputs
            if removed:
                self.outputs.remove(o)
        self.frame_fails.pop(id(o), None)
        if not removed:
            return
        self.on_warn(warning)
        try:
            o.close()
        except Exception:
            pass

    def close(self, timeout: float = 3.0) -> bool:
        """Ask the worker to finish; returns True when it has stopped (and closed its outputs). Safe to call twice.
        If the worker is stuck inside a slow write, this returns False and leaves the outputs to the worker."""
        with self.cond:
            self.done = True
            self.cond.notify_all()
        self.t.join(timeout)
        return not self.t.is_alive()


# ------------------------------------------------------------------------------------------- engine
class Engine:
    """Runs one capture session in a worker thread. Events go to `events` (a queue.Queue) as (kind, payload):
        ('status', str)  ('started', {'outputs': [...], 'url': str|None})  ('warn', str)
        ('error', helptext.Problem)  ('stopped', None)
    """

    def __init__(self, res: str, test: bool = False, plan: OutputPlan | None = None, events=None,
                 opener=None, factories=None, fps: float = 30, hud: bool = True, want_virtual: bool = True):
        self.res, self.test, self.fps, self.hud = res, test, fps, hud
        self.want_virtual = want_virtual
        self.plan = plan if plan is not None else plan_outputs(want_virtual=want_virtual)
        self.events = events if events is not None else queue.Queue()
        self.opener = opener or open_source
        self.factories = factories
        self.stop_evt = threading.Event()
        self.frame_cond = threading.Condition()
        self.frame_seq = 0
        self.lock = threading.Lock()
        self.latest = None                    # newest Frame (for the preview)
        self.frames, self.fps_now, self.size, self.url = 0, 0.0, None, None
        self.out_written = 0
        self.thread = None
        self.src = None
        self.pump = None                      # active OutputPump (kept while a stuck output thread is still alive)
        self.OUTPUT_CLOSE_TIMEOUT = 3.0

    def _pump_alive(self) -> bool:
        p = self.pump
        t = getattr(p, "t", None) if p is not None else None
        return bool(t is not None and t.is_alive())

    def _src_pending(self) -> bool:
        """True while a UsbSource is still finishing its deferred cleanup after the worker ended."""
        return bool(self.src is not None and getattr(self.src, "close_pending", False))

    # -- control (any thread)
    def start(self):
        if self.running:
            raise RuntimeError("the previous capture session or output is still stopping")
        self.stop_evt.clear()
        self.thread = threading.Thread(target=self._run, name="gx80-engine", daemon=True)
        self.thread.start()

    def stop(self, timeout: float = 5.0) -> bool:
        """Ask the worker to stop and wait; returns True when it has finished and no output is still open."""
        self.stop_evt.set()
        if self.thread is not None:
            self.thread.join(timeout)
            if self.thread.is_alive():
                return False
        return not self._pump_alive() and not self._src_pending()

    @property
    def running(self) -> bool:
        return (self.thread is not None and self.thread.is_alive()) or self._pump_alive() or self._src_pending()

    def snapshot(self):
        with self.lock:
            return self.latest, self.frames, self.fps_now, self.size

    def wait_frame(self, last_seq: int, timeout: float = 0.1) -> int:
        """Wait until frame_seq differs from last_seq (or timeout). No lost wake-up: the check and the wait share
        frame_cond, and every new frame increments frame_seq under it."""
        with self.frame_cond:
            if self.frame_seq == last_seq:
                self.frame_cond.wait(timeout)
            return self.frame_seq

    # -- worker
    def _emit(self, kind, payload=None):
        self.events.put((kind, payload))

    def _run(self):
        try:
            args = engine_args(self.res, self.test, self.fps, self.hud)
            args.stop_evt = self.stop_evt        # lets UsbSource abort its start-up waits at once on stop/quit
            self._emit("status", "Starting the camera stream (%s)..." % self.res)
            src = self.opener(args)
        except (SystemExit, Exception) as e:
            if isinstance(e, getattr(gx80cam, "Stopped", ())) and self.stop_evt.is_set():
                self._emit("stopped")            # stopped during start-up: not an error
                return
            self._emit("error", self._explain(e, False))
            self._emit("stopped")
            return
        self.src = src
        if getattr(src, "note", ""):           # e.g. HD fell back to 640x480, or HDMI in use (gx80cam.UsbSource)
            self._emit("warn", src.note)
        make_interruptible(src, self.stop_evt)
        pump = None
        t_win, n_win = time.time(), 0
        try:
            for fr in src:
                if self.stop_evt.is_set():
                    break
                if pump is None:
                    w, h = fr.w, fr.h
                    if fr.fmt == "jpeg" and not w:
                        w, h = gx80cam.jpeg_dims(fr.data) or parse_res(self.res)
                    outs, warns = open_outputs(self.plan, w, h, self.fps, self.factories)
                    for s in warns:
                        self._emit("warn", s)
                    self.url = next((o.url for o in outs if isinstance(o, HttpOutput)), None)
                    try:
                        pump = OutputPump(outs, on_warn=lambda s: self._emit("warn", s))
                    except Exception:          # e.g. the pump thread could not start: never leak the outputs
                        for o in outs:
                            try:
                                o.close()
                            except Exception:
                                pass
                        raise
                    self.pump = pump
                    self._emit("started", {"outputs": [o.label or o.name for o in outs], "url": self.url})
                pump.put(fr)
                n_win += 1
                now = time.time()
                with self.lock:
                    self.latest = fr
                    self.frames += 1
                    self.size = (fr.w, fr.h)
                    if now - t_win >= 1.0:
                        self.fps_now = n_win / (now - t_win)
                        t_win, n_win = now, 0
                with self.frame_cond:
                    self.frame_seq += 1
                    self.frame_cond.notify_all()
        except Interrupted:
            pass
        except (SystemExit, Exception) as e:
            if not self.stop_evt.is_set():
                self._emit("error", self._explain(e, True))
        finally:
            with self.frame_cond:
                self.frame_cond.notify_all()
            try:
                src.close()                    # stops the camera-side stream (--stop-on-exit)
            except Exception as e:
                self._emit("warn", "Stopping the camera stream failed: %s" % e)
            else:
                if getattr(src, "close_pending", False):
                    self._emit("warn", "The USB reader did not stop in time; the USB connection stays owned "
                                      "until it closes, and a new start is blocked until then.")
            if pump is not None:
                self.out_written = pump.written
                try:
                    closed = pump.close(self.OUTPUT_CLOSE_TIMEOUT)
                except Exception as e:
                    closed = False
                    self._emit("warn", "Stopping the webcam outputs failed: %s" % e)
                else:
                    if not closed:
                        self._emit("warn", "The webcam outputs did not stop within %.1f s; "
                                          "they are still open and a new start is blocked until they close."
                                   % self.OUTPUT_CLOSE_TIMEOUT)
                if closed and self.pump is pump:
                    self.pump = None
            self._emit("stopped")

    def _explain(self, e, during):
        usb_state = checks.usb_status()[0] if not self.test else "unknown"
        return helptext.explain(e, self.res, None, usb_state=usb_state, during_stream=during)   # b25: 1080p only, no retry offer


# ------------------------------------------------------------------------------------------- preview
def preview_image(fr_or_jpeg, max_w: int = 480, max_h: int = 360):
    """Frame (jpeg/yuyv) or JPEG bytes -> small PIL RGB image fitting max_w x max_h (aspect kept). JPEG is
    decoded at reduced scale (draft), so this is cheap even for 1920x1080."""
    from PIL import Image
    if isinstance(fr_or_jpeg, (bytes, bytearray)):
        fmt, data, w, h = "jpeg", bytes(fr_or_jpeg), 0, 0
    else:
        fmt, data, w, h = fr_or_jpeg.fmt, fr_or_jpeg.data, fr_or_jpeg.w, fr_or_jpeg.h
    if fmt == "jpeg":
        im = Image.open(io.BytesIO(data))
        im.draft("RGB", (max_w, max_h))
        im = im.convert("RGB")
    elif fmt == "yuyv":
        im = Image.open(io.BytesIO(gx80cam.yuyv_to_jpeg(data, w, h, 80))).convert("RGB")
    else:
        raise ValueError("no preview for format %s" % fmt)
    im.thumbnail((max_w, max_h), Image.BILINEAR)
    return im
