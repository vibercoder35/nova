# SPDX-License-Identifier: GPL-2.0-only
"""The engine the NOVA Webcam app talks to: JSON lines on stdin/stdout, one object per line, UTF-8.

App -> engine   {"t":"start","res":"1920x1080","test":false,"hud":false,"virtual":true}   {"t":"stop"}
                {"t":"help"}   {"t":"env"}   {"t":"quit"}
Engine -> app   hello  env  status  started  warn  error  stopped  stats  frame  help  done

stdout carries only the protocol (everything else, including what the libraries print, goes to stderr)."""
from __future__ import annotations

import base64
import io
import json
import queue
import re
import sys
import threading
import time

PREVIEW_MS = 33                  # up to 30 preview frames a second; the outputs do not depend on it
PREVIEW_MAX = (640, 360)         # fallback cap for non-JPEG sources (raw/yuyv)


class Wire:
    """The protocol channel: the real stdout, written under a lock. sys.stdout itself is pointed at stderr."""

    def __init__(self, out):
        self.out = out
        self.lock = threading.Lock()

    def send(self, **msg):
        line = json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
        with self.lock:
            self._write(line)

    def try_send(self, **msg) -> bool:
        """Like send(), but never waits for the lock: a preview frame is dropped when the channel is busy with a
        control message (done, stopped, error) instead of blocking it."""
        line = json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
        if not self.lock.acquire(blocking=False):
            return False
        try:
            return self._write(line)
        finally:
            self.lock.release()

    def _write(self, line: str) -> bool:
        try:
            self.out.write(line + "\n")
            self.out.flush()
            return True
        except (OSError, ValueError):
            return False


def environment(core, checks, helptext) -> dict:
    """What the app shows before Start (never opens the camera)."""
    osn = helptext.os_name()
    plan = core.plan_outputs()
    usb = "unknown"
    if osn == "linux":
        usb = checks.usb_status()[0]
    if plan.primary == "v4l2":
        virtual = "Virtual webcam ready (%s): choose \"GX80 Webcam\" in your video app." % plan.device
    elif plan.primary == "pyvirtualcam":
        virtual = "Output: OBS Virtual Camera (OBS Studio must be installed): choose \"OBS Virtual Camera\" in your video app."
    else:
        virtual = "No virtual camera: %s." % plan.why_no_primary
    cam = {"absent": "Camera not connected.",
           "no_permission": "Camera connected, but no USB permission (see Set up).",
           "ok": "Camera connected."}.get(usb, "")
    return {"os": osn, "virtual": plan.primary or "none", "virtual_text": virtual, "usb": usb, "usb_text": cam,
            "ready": " ".join(x for x in (virtual, cam, "Press Start.") if x)}


def _url_port(url: str, default: int) -> int:
    """The port of an http://HOST:PORT/ URL (the stream server may use 8081..8089 when 8080 is busy)."""
    m = re.match(r"^https?://(?:\[[^\]]+\]|[^/:]+):(\d+)", url or "")
    return int(m.group(1)) if m else default


def help_message(core, checks, helptext, url: str | None) -> dict:
    osn = helptext.os_name()
    lb = checks.find_loopback() if osn == "linux" else None
    url = url or helptext.stream_url()
    text = helptext.setup_guide(distro=checks.distro() if osn == "linux" else "other",
                                loopback_loaded=bool(lb and lb.module_loaded),
                                have_pyvirtualcam=checks.pyvirtualcam_module() is not None,
                                port=_url_port(url, helptext.STREAM_PORT))
    actions = []
    if osn == "linux":
        actions.append({"label": "Copy the load command", "kind": "copy", "value": helptext.MODPROBE})
        sudo = "\n".join(l.strip() for l in helptext.udev_help().splitlines() if l.strip().startswith("sudo"))
        actions.append({"label": "Copy the USB permission commands", "kind": "copy", "value": sudo})
    else:
        actions.append({"label": "Open obsproject.com", "kind": "url", "value": helptext.OBS_URL})
        actions.append({"label": "Copy the stream address", "kind": "copy", "value": url})
        if osn == "windows":
            actions.append({"label": "Open Zadig (USB driver)", "kind": "url", "value": helptext.ZADIG_URL})
    return {"title": "Set up", "text": text, "actions": actions}


def run(argv_in=None, out=None) -> int:
    real_out = out or sys.stdout
    saved, sys.stdout = sys.stdout, sys.stderr  # stray prints must never corrupt the protocol
    try:
        return _run(argv_in, real_out)
    finally:
        sys.stdout = saved


def _run(argv_in, real_out) -> int:
    wire = Wire(real_out)

    from . import __version__, checks, core, helptext
    wire.send(t="hello", version=__version__, protocol=1, os=helptext.os_name(), resolutions=core.resolutions(),
              default=core.default_resolution())
    wire.send(t="env", **environment(core, checks, helptext))

    cmds: "queue.Queue[dict | None]" = queue.Queue()

    def read_stdin():
        for line in (sys.stdin if argv_in is None else argv_in):
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                cmds.put(msg)                  # ignore non-objects (null, arrays, numbers): never quit or crash on them
        cmds.put(None)                         # stdin closed: the app is gone

    threading.Thread(target=read_stdin, name="stdin", daemon=True).start()

    events: queue.Queue = queue.Queue()
    eng = None
    next_stats = 0.0
    quit_now = False

    def preview_thread(target):
        _preview_loop(target, wire, core)

    def handle_event(kind, payload):
        if kind == "started":
            wire.send(t="started", outputs=payload["outputs"], url=payload.get("url"))
        elif kind == "error":
            wire.send(t="error", kind=payload.kind, title=payload.title, text=payload.text)
        elif kind == "stopped":
            wire.send(t="stopped")
        else:
            wire.send(t=kind, text=payload)

    while not quit_now:
        try:
            cmd = cmds.get(timeout=0.05)
        except queue.Empty:
            cmd = {}
        if cmd is None:
            quit_now = True
            cmd = {"t": "stop"}
        elif not isinstance(cmd, dict):
            continue
        t = cmd.get("t")
        if t == "start":
            if eng and eng.running:
                wire.send(t="warn", text="The previous camera stream or webcam output is still stopping. "
                                         "Wait a moment, then press Start again.")
                wire.send(t="stopped")        # no start happened: the app returns to idle and keeps the warning
            else:
                res = cmd.get("res") or core.default_resolution()
                eng = core.Engine(res, test=bool(cmd.get("test")), events=events, hud=bool(cmd.get("hud")),
                                  want_virtual=bool(cmd.get("virtual", True)))
                try:
                    eng.start()
                except Exception as e:
                    wire.send(t="warn", text=str(e))
                    wire.send(t="stopped")    # the start failed: never leave the app waiting for 'started'
                else:
                    threading.Thread(target=preview_thread, args=(eng,), name="gx80-preview", daemon=True).start()
        elif t == "stop" and eng and eng.running:
            eng.stop_evt.set()                 # the worker reports 'stopped'
            wire.send(t="status", text="Stopping...")
        elif t == "help":
            wire.send(t="help", **help_message(core, checks, helptext, eng.url if eng else None))
        elif t == "env":
            wire.send(t="env", **environment(core, checks, helptext))
        elif t == "quit":
            quit_now = True
            if eng and eng.running:
                eng.stop_evt.set()
        try:
            while True:
                handle_event(*events.get_nowait())
        except queue.Empty:
            pass
        if eng and eng.running:
            now = time.time()
            _, n, fps, size = eng.snapshot()
            if size and now >= next_stats:
                next_stats = now + 0.5
                wire.send(t="stats", w=size[0], h=size[1], fps=round(fps, 1), frames=n)
    if eng and eng.thread is not None:
        # Total wait stays below the app's quit wait (EngineClient.Quit, 12 s) so the engine can still report and exit
        # cleanly instead of being killed while the camera stream is being stopped.
        stopped = eng.stop(timeout=6.0)        # closes the source: the camera-side stream stops
        if not stopped:
            wire.send(t="status", text="Waiting for the camera stream to stop...")
            stopped = eng.stop(timeout=4.0)
        if not stopped:
            wire.send(t="status", text="The camera stream did not stop in time; it stops when the camera does.")
        try:
            while True:
                handle_event(*events.get_nowait())
        except queue.Empty:
            pass
    wire.send(t="done")
    return 0


def _preview_loop(target, wire, core_mod, interval=PREVIEW_MS):
    """Send downscaled preview frames until target stops. Wait on the engine's frame counter (frame_seq), but track
    the source frame sequence separately: repeated source frames keep fr.seq, while frame_seq still changes. Mixing
    the two woke immediately on every loop before the first frame and after dropped/repeated frames (busy spin)."""
    c = core_mod
    last_src_seq = -1
    last_wake = -1
    next_t = 0.0
    while target.running and not target.stop_evt.is_set():
        waited = target.wait_frame(last_wake, 0.1)
        if target.stop_evt.is_set():
            break
        if waited == last_wake:
            continue
        last_wake = waited
        now = time.monotonic()
        if now < next_t:
            if target.stop_evt.wait(min(next_t - now, 0.1)):
                break
            continue
        fr, _, _, _ = target.snapshot()
        if fr is None or fr.seq == last_src_seq:
            continue
        last_src_seq = fr.seq
        next_t = now + interval / 1000.0 * 0.85
        try:
            # always downscale (JPEG frames from the camera are 1080p): the app only shows a small preview, so
            # sending 640x360 keeps the pipe free for control messages
            im = c.preview_image(fr, *PREVIEW_MAX)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=75)
            wire.try_send(t="frame", w=im.width, h=im.height,
                          jpg=base64.b64encode(buf.getvalue()).decode("ascii"))
        except (Exception, SystemExit):      # gx80cam's missing-library helper raises SystemExit: keep the thread alive
            pass


def self_check() -> int:
    """Text diagnosis for support questions. Never opens the camera (test picture only)."""
    from . import __version__, checks, core, helptext, paths
    print("NOVA Webcam engine", __version__, "on", sys.platform, "Python", sys.version.split()[0])
    print("engine:", core.gx80cam.__file__)
    print("resolutions:", ", ".join(core.resolutions()), "(default %s)" % core.default_resolution())
    print("libusb:", paths.install_usbshim() or "NOT FOUND")
    if helptext.os_name() == "linux":
        lb = checks.find_loopback()
        print("v4l2loopback: module %s, devices %s, writable %s" % (lb.module_loaded, lb.devices or "none", lb.writable))
        print("camera USB:", "%s %s" % checks.usb_status())
    else:
        print("pyvirtualcam:", getattr(checks.pyvirtualcam_module(), "__version__", None) or "not installed")
        print("OBS installed:", checks.obs_installed())
    plan = core.plan_outputs()
    print("output plan:", plan.primary or "stream only (%s)" % plan.why_no_primary)
    ev = queue.Queue()
    eng = core.Engine("320x240", test=True, plan=core.OutputPlan(None, http_port=0), events=ev)
    eng.start()
    for _ in range(100):
        if eng.frames >= 10:
            break
        time.sleep(0.05)
    ok = eng.frames >= 10
    eng.stop()
    errs = []
    try:
        while True:
            kind, payload = ev.get_nowait()
            if kind == "error":
                errs.append(payload)
    except queue.Empty:
        pass
    for p in errs:
        print("problem:", getattr(p, "title", ""), "-", getattr(p, "text", str(p)))
    print("test picture: %d frames -> %s" % (eng.frames, "OK" if ok else "FAILED"))
    return 0 if ok else 1


def main(argv=None) -> int:
    import argparse
    for s in (sys.stdin, sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", newline="\n") if s is not sys.stdin else s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="gx80webcam")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("engine", help="speak the JSON-lines protocol on stdin/stdout (what the app starts)")
    sub.add_parser("check", help="print a diagnosis and run the test picture; the camera is not opened")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        return self_check()
    if a.cmd == "engine":
        return run()
    ap.print_help()
    return 2
