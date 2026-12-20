#!/usr/bin/env python3
"""gx80cam.py - Panasonic GX80 (firmware v1.2 + NOVA) -> Linux virtual webcam (v4l2loopback).   pass eveCAM, 19 Nov 2026

Sources (pick one with --source):
  test            synthetic colour bars + moving box + counter (no camera needed)
  file:PATH       MJPEG file (concatenated JPEGs), a directory of *.jpg, or '-' / 'pipe' = MJPEG on stdin
  usb             camera over the USB cable (04da:2370 vendor interface): NOVA's usbcam ring, read with the
                  firmware's CBW "E2" bulk memory read (map/webcam.md).
                  1920x1080 only (NOVA b24 or newer: virtual HDMI attach, ~30 fps).
                  --bench measures the E2 read speed (read-only).
  wifi[:IP]       camera's own Wi-Fi remote live view (cam.cgi?mode=startstream + UDP JPEG). No firmware mod
                  needed. UNTESTED WITH A REAL CAMERA (tested only against the built-in protocol simulator).
Sinks (--sink):
  v4l2            write YUYV (or MJPEG with --v4l2-mjpeg) frames straight into a v4l2loopback device (--device)
  ffmpeg          pipe the stream into ffmpeg (default output: -f v4l2 DEVICE; override with --ffmpeg-out)
  file:PATH       store the stream (MJPEG: concatenated JPEGs; raw: frames as received)
  http[:[HOST:]PORT]  MJPEG over HTTP (multipart) - for OBS / OBS Virtual Camera on Windows and macOS
  null            statistics only
Examples:
  sudo modprobe v4l2loopback devices=1 video_nr=10 card_label="GX80" exclusive_caps=1
  ./gx80cam.py --source usb --start mjpeg --sink v4l2 --device /dev/video10
  ./gx80cam.py --source wifi:192.168.54.1 --sink ffmpeg --device /dev/video10
  ./gx80cam.py --source test --sink file:/tmp/t.mjpeg --frames 60
  ./gx80cam.py --selftest                        (optional gx80cam_selftest module; not in release copies)
Python: needs Pillow + numpy for the native v4l2 sink / raw frames / test source (the project venv has both);
the ffmpeg sink works with neither for MJPEG sources.
"""
import argparse, ctypes, ctypes.util, glob, hmac, io, math, os, socket, struct, subprocess, sys, tempfile, threading, time
import urllib.parse, urllib.request, uuid
try:
    import fcntl                                   # Linux/macOS only: needed by the v4l2 sink alone
except ImportError:
    fcntl = None

try:
    import numpy as np
except ImportError:
    np = None
try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


# ------------------------------------------------------------------------------------------------ frames / helpers
class Stopped(Exception):
    """The caller asked to stop while the camera stream was still starting (stop_evt was set)."""


class FrameDataError(Exception):
    """One frame could not be decoded or converted for a sink; the sink itself is still usable."""


class Frame:
    __slots__ = ('fmt', 'w', 'h', 'stride', 'data', 'seq', 't', 'rep', 'age')

    def __init__(self, fmt, w, h, data, seq=0, stride=0, t=None, rep=False):
        self.fmt, self.w, self.h, self.data, self.seq, self.stride, self.rep = fmt, w, h, data, seq, stride, rep
        self.age = None                                  # ms between the camera publishing the frame and its arrival here
        self.t = time.time() if t is None else t


def log(*a):
    print('[gx80cam]', *a, file=sys.stderr, flush=True)


def jpeg_dims(b):
    """(w, h) from the SOFn marker of a baseline/progressive JPEG, or None."""
    if len(b) < 4 or b[0] != 0xff or b[1] != 0xd8:
        return None
    i = 2
    while i + 9 < len(b):
        if b[i] != 0xff:
            i += 1
            continue
        m = b[i + 1]
        if m in (0xd8, 0x01) or 0xd0 <= m <= 0xd7:
            i += 2
            continue
        if m == 0xff:
            i += 1
            continue
        ln = (b[i + 2] << 8) | b[i + 3]
        if m in (0xc0, 0xc1, 0xc2, 0xc3, 0xc9, 0xca, 0xcb):
            return (b[i + 7] << 8) | b[i + 8], (b[i + 5] << 8) | b[i + 6]
        if m == 0xda:
            return None
        i += 2 + ln
    return None


def split_jpegs(buf):
    """Yield complete JPEGs from a bytearray (consumed in place). Scans SOI..EOI; markers inside entropy-coded data
    are byte-stuffed (FF 00) so FF D9 only appears as EOI (thumbnails in APP1 are skipped by walking the headers)."""
    while True:
        s = buf.find(b'\xff\xd8')
        if s < 0:
            del buf[:max(0, len(buf) - 1)]
            return
        if s:
            del buf[:s]
        # walk header segments up to SOS so that an embedded EXIF thumbnail's EOI is not taken for ours
        i = 2
        while i + 4 <= len(buf):
            if buf[i] != 0xff:
                break
            m = buf[i + 1]
            if m == 0xda or m == 0xd9:
                break
            if m == 0xff:
                i += 1
                continue
            i += 2 + ((buf[i + 2] << 8) | buf[i + 3])
        if i + 4 > len(buf):
            return
        e = buf.find(b'\xff\xd9', i)
        if e < 0:
            return
        yield bytes(buf[:e + 2])
        del buf[:e + 2]


def _need(mod, what):
    if mod is None:
        raise SystemExit('this needs %s (use a Python environment with Pillow and numpy, or --sink ffmpeg)' % what)


_LIM_Y = _LIM_C = None


def _limited_luts():
    global _LIM_Y, _LIM_C
    if _LIM_Y is None:
        x = np.arange(256, dtype=np.int32)
        _LIM_Y = (16 + (x * 219 + 127) // 255).astype(np.uint8)
        _LIM_C = (128 + ((x - 128) * 224 + 127) // 255).clip(16, 240).astype(np.uint8)
    return _LIM_Y, _LIM_C


def ycc444_to_yuyv(y, cb, cr, limited=True):
    """full-range planar 4:4:4 (h x w uint8) -> packed YUYV bytes (chroma = mean of each pixel pair)."""
    h, w = y.shape
    if h <= 0 or w <= 0 or w & 1:
        raise ValueError('YUYV needs a positive even width (got %dx%d)' % (w, h))
    y, cb, cr = y, cb.astype(np.uint16), cr.astype(np.uint16)
    u = ((cb[:, 0::2] + cb[:, 1::2] + 1) >> 1).astype(np.uint8)
    v = ((cr[:, 0::2] + cr[:, 1::2] + 1) >> 1).astype(np.uint8)
    if limited:
        ly, lc = _limited_luts()
        y, u, v = ly[y], lc[u], lc[v]
    out = np.empty((h, w * 2), np.uint8)
    out[:, 0::4], out[:, 1::4], out[:, 2::4], out[:, 3::4] = y[:, 0::2], u, y[:, 1::2], v
    return out.tobytes()


def _hud_thread_job(hud, f0, stats=None):
    try:
        data = hud.blend(f0.data, (f0.w, f0.h))
    except Exception as e:                            # a bad frame must not stop the whole stream
        log('HUD blend failed:', e)
        if stats is not None:
            stats['hud_errors'] = stats.get('hud_errors', 0) + 1
        return f0
    x = Frame('jpeg', f0.w, f0.h, data, f0.seq, t=f0.t)
    x.age = f0.age
    return x


class HudCompositor:
    """Camera HUD over JPEG frames at full frame rate. On a HUD update (~2/s) the overlay is scaled to the frame once,
    converted to YCbCr, pre-multiplied and cut into the 32x32 tiles that have any alpha; per frame: libjpeg-turbo
    decode (Pillow keeps YCbCr), uint16 blend of those tiles only, encode. Frames without any visible HUD pixel pass
    through untouched. Decode/encode release the GIL, so blend() runs pipelined in a thread pool (UsbSource)."""
    T = 32

    def __init__(self, quality=88):
        self.quality, self.src, self.key, self.tiles = quality, None, None, []
        self.lock = threading.Lock()
        try:                                             # b38fmt: libjpeg-turbo straight to/from numpy (simplejpeg):
            import simplejpeg                            # ~11 ms decode + ~11 ms encode at 1080p and no Pillow
            self.sj = simplejpeg                         # buffer copies (Pillow path: ~50 ms per frame)
        except ImportError:
            self.sj = None
        self.rgb = self.sj is not None                   # blend space: RGB with simplejpeg, YCbCr with Pillow

    def set_osd(self, rgba, size=None):
        """new HUD picture. With size (the frame size) the overlay is prepared HERE, in the caller's thread, and swapped
        in atomically: frames keep blending with the previous overlay meanwhile (b38fmt: preparing a 1920x1080 overlay
        inside blend() under the lock stalled the frame pipeline at every HUD refresh)"""
        if size is not None:
            with self.lock:
                self.src = rgba
            key, tiles = self._prepare(size)
            with self.lock:
                if self.src is rgba:
                    self.key, self.tiles = key, tiles
            return
        with self.lock:
            self.src, self.key = rgba, None              # re-prepared lazily for the next frame size

    def _prepare(self, size):
        src = self.src
        if src is None or not src[:, :, 3].any():
            return (size, id(src)), []
        ov = Image.fromarray(src, 'RGBA')
        if ov.size != size:
            ov = ov.resize(size, Image.BILINEAR)
        a = np.asarray(ov)[:, :, 3].astype(np.uint16)
        ycc = np.asarray(ov.convert('RGB') if self.rgb else ov.convert('RGB').convert('YCbCr')).astype(np.uint16)
        T, tiles = self.T, []
        h, w = a.shape
        ty_n, tx_n = (h + T - 1) // T, (w + T - 1) // T
        pad = np.zeros((ty_n * T, tx_n * T), np.uint16)   # include partial right/bottom tiles
        pad[:h, :w] = a
        any_t = pad.reshape(ty_n, T, tx_n, T).max(axis=(1, 3)) > 0
        for ty in range(ty_n):                           # merge each tile row into runs: few, wide boxes
            row, tx = any_t[ty], 0
            while tx < row.size:
                if not row[tx]:
                    tx += 1
                    continue
                t1 = tx
                while t1 < row.size and row[t1]:
                    t1 += 1
                y0, y1 = ty * T, min((ty + 1) * T, h)
                x0, x1 = tx * T, min(t1 * T, w)
                al = a[y0:y1, x0:x1, None]
                tiles.append((y0, x0, x1, ycc[y0:y1, x0:x1] * al, 255 - al))
                tx = t1
        return (size, id(src)), tiles

    def _blend_tiles(self, f, tiles):
        T = self.T
        for y0, x0, x1, pre, inv in tiles:
            blk = f[y0:y0 + T, x0:x1]
            t = blk.astype(np.uint16)
            t *= inv
            t += pre
            t += 127
            t //= 255
            blk[...] = t

    def _match_quality(self, f, target):
        """the highest tried encoder quality whose output stays within 5% of the camera's JPEG size (75 if none does)"""
        best = 85
        for q in (95, 92, 90, 88, 85, 80, 75):
            best = q
            if len(self.sj.encode_jpeg(f, quality=q, colorspace='RGB', colorsubsampling='422', fastdct=True)) <= target * 1.05:
                break
        return best

    def blend(self, jpeg, size):
        with self.lock:
            if self.key is None or self.key[0] != size:
                self.key, self.tiles = self._prepare(size)
            tiles = self.tiles
        if not tiles:
            return jpeg
        if self.rgb:
            sj = self.sj
            f = sj.decode_jpeg(jpeg, 'RGB', fastdct=True, fastupsample=True)
            self._blend_tiles(f, tiles)
            if getattr(self, '_q', None) is None:        # output quality matched once to the camera's frame size
                self._q = self._match_quality(f, len(jpeg))
            return sj.encode_jpeg(f, quality=self._q, colorspace='RGB', colorsubsampling='422', fastdct=True)
        im = Image.open(io.BytesIO(jpeg))
        im.draft('YCbCr', im.size)
        f = np.array(im.convert('YCbCr') if im.mode != 'YCbCr' else im)
        self._blend_tiles(f, tiles)
        b = io.BytesIO()
        out = Image.frombuffer('YCbCr', (f.shape[1], f.shape[0]), f, 'raw', 'YCbCr', 0, 1)
        try:                                             # b38fmt: the camera's own quantisation and subsampling, so the
            from PIL import JpegImagePlugin              # output stays near the camera's size (quality 88 gave ~1.3 MB)
            out.save(b, 'JPEG', qtables=im.quantization, subsampling=JpegImagePlugin.get_sampling(im))
        except Exception:
            b = io.BytesIO()
            out.save(b, 'JPEG', quality=self.quality)
        return b.getvalue()


def blend_osd(jpeg, osd_rgba, quality=90):
    """alpha-blend the camera's HUD (RGBA, the LCD picture area) over a JPEG frame, scaled to the frame; returns JPEG"""
    _need(Image, 'Pillow')
    im = Image.open(io.BytesIO(jpeg)).convert('RGB')
    ov = Image.fromarray(osd_rgba, 'RGBA').resize(im.size, Image.BILINEAR)
    im.paste(ov, (0, 0), ov)
    b = io.BytesIO()
    im.save(b, 'JPEG', quality=quality)
    return b.getvalue()


def jpeg_to_yuyv(data, w, h, limited=True):
    _need(Image, 'Pillow'); _need(np, 'numpy')
    if w <= 0 or h <= 0 or w & 1:
        raise ValueError('YUYV output needs a positive even width (got %dx%d)' % (w, h))
    im = Image.open(io.BytesIO(data))
    im.draft('YCbCr', (w, h))
    im = im.convert('YCbCr')
    if im.size != (w, h):
        iw, ih = im.size
        if abs(iw * h - ih * w) * 100 > iw * h:      # other aspect (e.g. 960x720 picture in a 1280x720 output): fit + pad
            k = min(w / iw, h / ih)
            sw, sh = max(2, int(round(iw * k)) & ~1), max(2, int(round(ih * k)) & ~1)
            canvas = Image.new('YCbCr', (w, h), (0, 128, 128))
            canvas.paste(im.resize((sw, sh), Image.BILINEAR), ((w - sw) // 2 & ~1, (h - sh) // 2))
            im = canvas
        else:
            im = im.resize((w, h), Image.BILINEAR)
    a = np.asarray(im)
    return ycc444_to_yuyv(a[:, :, 0], a[:, :, 1], a[:, :, 2], limited)


def nv16_to_yuyv(data, w, h, stride, swap_uv=False, limited=False):
    """camera MONW frame: Y plane (stride x h) then interleaved CbCr plane (stride x h), 4:2:2."""
    _need(np, 'numpy')
    if w <= 0 or h <= 0 or w & 1:
        raise ValueError('YUYV output needs a positive even width (got %dx%d)' % (w, h))
    if stride < w:
        raise ValueError('NV16 stride %d is smaller than width %d' % (stride, w))
    if len(data) < stride * h * 2:
        raise ValueError('NV16 frame is %d bytes, needs %d' % (len(data), stride * h * 2))
    a = np.frombuffer(data, np.uint8, count=stride * h * 2)
    y = a[:stride * h].reshape(h, stride)[:, :w]
    c = a[stride * h:].reshape(h, stride)[:, :w]
    u, v = (c[:, 1::2], c[:, 0::2]) if swap_uv else (c[:, 0::2], c[:, 1::2])
    if limited:
        ly, lc = _limited_luts()
        y, u, v = ly[y], lc[u], lc[v]
    out = np.empty((h, w * 2), np.uint8)
    out[:, 0::4], out[:, 1::4], out[:, 2::4], out[:, 3::4] = y[:, 0::2], u, y[:, 1::2], v
    return out.tobytes()


def yuyv_to_jpeg(data, w, h, q=85):
    _need(Image, 'Pillow'); _need(np, 'numpy')
    if w <= 0 or h <= 0 or w & 1:
        raise ValueError('YUYV needs a positive even width (got %dx%d)' % (w, h))
    if len(data) < w * h * 2:
        raise ValueError('YUYV frame is %d bytes, needs %d' % (len(data), w * h * 2))
    a = np.frombuffer(data, np.uint8, count=w * h * 2).reshape(h, w * 2)
    y = a[:, 0::2]
    u = np.repeat(a[:, 1::4], 2, axis=1)
    v = np.repeat(a[:, 3::4], 2, axis=1)
    im = Image.fromarray(np.dstack([y, u, v]), 'YCbCr')
    b = io.BytesIO()
    im.save(b, 'JPEG', quality=q)
    return b.getvalue()


# ------------------------------------------------------------------------------------------------ sources
class Source:
    def __iter__(self):
        return self

    def close(self):
        pass


class TestSource(Source):
    """colour bars, a moving white box and a frame counter; fmt 'jpeg' (Pillow) or 'yuyv'."""

    def __init__(self, w=640, h=480, fps=30, fmt='jpeg'):
        _need(Image, 'Pillow'); _need(np, 'numpy')
        if w <= 0 or h <= 0 or w & 1:
            raise ValueError('TestSource needs a positive even width (got %dx%d)' % (w, h))
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError('TestSource fps must be positive')
        self.w, self.h, self.fps, self.fmt, self.n, self.t0 = w, h, fps, fmt, 0, time.time()
        bars = [(235, 235, 235), (235, 235, 16), (16, 235, 235), (16, 235, 16), (235, 16, 235), (235, 16, 16), (16, 16, 235), (16, 16, 16)]
        self.base = Image.new('RGB', (w, h))
        d = ImageDraw.Draw(self.base)
        for i, c in enumerate(bars):
            d.rectangle([i * w // 8, 0, (i + 1) * w // 8 - 1, h - 1], fill=c)

    def __next__(self):
        due = self.t0 + self.n / self.fps
        dt = due - time.time()
        if dt > 0:
            time.sleep(dt)
        im = self.base.copy()
        d = ImageDraw.Draw(im)
        bw = min(60, self.w)
        x = (self.n * 7) % max(1, self.w - bw + 1)
        d.rectangle([x, self.h // 2 - 30, x + bw, self.h // 2 + 30], fill=(255, 255, 255))
        d.text((10, 10), 'GX80 test %06d' % self.n, fill=(0, 0, 0))
        self.n += 1
        if self.fmt == 'jpeg':
            b = io.BytesIO()
            im.save(b, 'JPEG', quality=85)
            return Frame('jpeg', self.w, self.h, b.getvalue(), self.n)
        a = np.asarray(im.convert('YCbCr'))
        return Frame('yuyv', self.w, self.h, ycc444_to_yuyv(a[:, :, 0], a[:, :, 1], a[:, :, 2], False), self.n)


class MjpegFileSource(Source):
    def __init__(self, path, fps=30.0, loop=False):
        self.fps, self.loop, self.n, self.t0 = fps, loop, 0, None
        self.files, self.f = None, None
        if path in ('-', 'pipe'):
            self.f = sys.stdin.buffer
            self.fps = 0                                       # a pipe paces itself
        elif os.path.isdir(path):
            matches = sorted(glob.glob(os.path.join(path, '*.jp*g')) + glob.glob(os.path.join(path, '*.JP*G')))
            self.files, seen = [], set()
            for p in matches:                               # case-insensitive filesystems can match both patterns
                key = os.path.normcase(os.path.abspath(p))
                if key not in seen:
                    seen.add(key)
                    self.files.append(p)
            if not self.files:
                raise SystemExit('no JPEG files in ' + path)
            self.fi = 0
        else:
            self.path, self.f = path, open(path, 'rb')
        self.buf, self.q = bytearray(), []
        self._pass_yielded = False

    def _next_jpeg(self):
        if self.files is not None:
            if self.fi >= len(self.files):
                if not self.loop:
                    raise StopIteration
                self.fi = 0
            self.fi += 1
            with open(self.files[self.fi - 1], 'rb') as f:
                return f.read()
        while not self.q:
            chunk = self.f.read1(1 << 16) if hasattr(self.f, 'read1') else self.f.read(1 << 16)
            if not chunk:
                # loop only when this pass produced a frame: an empty or JPEG-less file must end, not spin
                if self.loop and self.f is not sys.stdin.buffer and self._pass_yielded:
                    try:
                        self.f.seek(0)
                    except (OSError, ValueError):
                        raise StopIteration
                    self.buf.clear()
                    self._pass_yielded = False
                    continue
                raise StopIteration
            self.buf += chunk
            self.q.extend(split_jpegs(self.buf))
        self._pass_yielded = True
        return self.q.pop(0)

    def __next__(self):
        j = self._next_jpeg()
        if self.fps:
            if self.t0 is None:
                self.t0 = time.time()
            dt = self.t0 + self.n / self.fps - time.time()
            if dt > 0:
                time.sleep(dt)
        self.n += 1
        d = jpeg_dims(j) or (0, 0)
        return Frame('jpeg', d[0], d[1], j, self.n)

    def close(self):
        f, self.f = getattr(self, 'f', None), None
        if f is not None and f is not sys.stdin.buffer:
            try:
                f.close()
            except OSError:
                pass


# ---------------------------------------------------------------- USB transport (ctypes libusb-1.0, no pyusb needed)
class UsbError(RuntimeError):
    pass


class UsbStatusError(UsbError):
    """The camera answered a command with a failure status (CSW status != 0, or a CSW instead of data).
    This is a device-reported refusal, not a wedged bulk pipe: _one() retries once without resetting the USB link."""


class UsbRefused(SystemExit):
    """the camera refused a start command; .err = UCAM_E_* code (still a SystemExit for the command line)"""
    def __init__(self, err, text):
        SystemExit.__init__(self, text)
        self.err = err


class LibUsb:
    def __init__(self):
        name = ctypes.util.find_library('usb-1.0') or 'libusb-1.0.so.0'
        self.L = ctypes.CDLL(name)
        self.ctx, self.h, self.iface = ctypes.c_void_p(), None, None
        L = self.L
        L.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        L.libusb_open_device_with_vid_pid.restype = ctypes.c_void_p
        L.libusb_open_device_with_vid_pid.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16]
        L.libusb_claim_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
        L.libusb_release_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
        L.libusb_close.argtypes = [ctypes.c_void_p]
        L.libusb_exit.argtypes = [ctypes.c_void_p]
        L.libusb_clear_halt.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
        L.libusb_reset_device.argtypes = [ctypes.c_void_p]
        L.libusb_bulk_transfer.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p, ctypes.c_int,
                                           ctypes.POINTER(ctypes.c_int), ctypes.c_uint]
        L.libusb_control_transfer.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_uint16,
                                              ctypes.c_uint16, ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint]
        if L.libusb_init(ctypes.byref(self.ctx)) < 0:
            raise UsbError('libusb_init failed')

    def reset(self):
        """USB port reset (what unplug/replug does): un-wedges the camera's bulk pipe. Re-opens if the device
        re-enumerated. Returns True when the interface is usable again."""
        rc = self.L.libusb_reset_device(self.h) if self.h else -4
        if rc == 0:
            return True
        log('libusb_reset_device: %d, re-opening' % rc)
        try:
            self.L.libusb_close(self.h)
        except Exception:
            pass
        self.h = None
        t0 = time.time()
        while time.time() - t0 < 10:
            try:
                self.open(self.vid, self.pid, self.iface or 0)
                return True
            except UsbError:
                time.sleep(0.5)
        return False

    def open(self, vid=0x04da, pid=0x2370, iface=0):
        self.vid, self.pid = vid, pid
        self.h = self.L.libusb_open_device_with_vid_pid(self.ctx, vid, pid)
        if not self.h:
            raise UsbError('camera %04x:%04x not found (or no permission: udev rule / plugdev)' % (vid, pid))
        rc = self.L.libusb_claim_interface(self.h, iface)
        if rc < 0:
            self.L.libusb_close(self.h)
            self.h = None
            raise UsbError('claim_interface: libusb %d (is mon.py or another tool still running?)' % rc)
        self.iface = iface

    def bulk_out(self, ep, data, timeout_ms=1000):
        buf = ctypes.create_string_buffer(bytes(data), len(data))
        n = ctypes.c_int()
        rc = self.L.libusb_bulk_transfer(self.h, ep, buf, len(data), ctypes.byref(n), timeout_ms)
        if rc < 0 or n.value != len(data):
            raise UsbError('bulk OUT ep %#x: rc %d, %d/%d bytes' % (ep, rc, n.value, len(data)))

    def bulk_in(self, ep, size, timeout_ms=1000):
        buf = ctypes.create_string_buffer(size)
        n = ctypes.c_int()
        rc = self.L.libusb_bulk_transfer(self.h, ep, buf, size, ctypes.byref(n), timeout_ms)
        if rc < 0 and not (rc == -8 and n.value):                           # -8 = overflow
            raise UsbError('bulk IN ep %#x: rc %d (%d bytes)' % (ep, rc, n.value))
        return buf.raw[:n.value]

    def prepare(self, index):                                               # vendor "prepare" (simple protocol)
        rc = self.L.libusb_control_transfer(self.h, 0x40, 0, 0, index, None, 0, 1500)
        if rc != 0:
            raise UsbError('control transfer: %d' % rc)

    def clear_halt(self, ep):
        self.L.libusb_clear_halt(self.h, ep)

    def close(self):
        if self.h:
            if self.iface is not None:
                self.L.libusb_release_interface(self.h, self.iface)
            self.L.libusb_close(self.h)
            self.h = None
        if self.ctx:
            self.L.libusb_exit(self.ctx)
            self.ctx = None


def build_cbw_e2(tag, addr, nbytes):
    """CBW for postboot5 0x139558a: CDB[0]=0xE2, address CDB[2..5] big-endian, count CDB[7..10] big-endian in
    512-byte units (map/usb-flash-factory.md 2.2, CERTAIN). dCBWDataTransferLength is only echoed (not used)."""
    # never E2-read display buffer handles (0x9xxxxxxx): on b23 such a read hung the camera's USB service task
    if nbytes <= 0 or nbytes % 512:
        raise ValueError('E2 transfer size must be a positive multiple of 512 (got %r)' % nbytes)
    if not 0 <= addr < 0x20000000:
        raise ValueError('E2 address out of range: %#x' % addr)
    cdb = bytes([0xE2, 0]) + addr.to_bytes(4, 'big') + b'\0' + (nbytes // 512).to_bytes(4, 'big') + bytes(5)
    return struct.pack('<4sIIBBB', b'USBC', tag, nbytes, 0x80, 0, 16) + cdb


class E2Transport:
    """Bulk memory read through the firmware's CBW E2 command. CBWs are sent WITHOUT the vendor 'prepare' control
    request: in the vendor personality an OUT armed in sub-state 2 enters state 3, whose completion leads to state 8
    = 'CBW data-IN allowed' (postboot5 0x1360a8a, 0x13608ee, 0x1360b10; LIKELY - first hardware test)."""

    def __init__(self, usb, chunk=65536, prefix='auto', timeout_ms=4000):
        if chunk <= 0 or chunk % 512:
            raise ValueError('E2 chunk must be a positive multiple of 512 (got %r)' % chunk)
        self.u, self.chunk, self.prefix, self.tag, self.to = usb, chunk, prefix, 0x47580000, timeout_ms
        self.bytes = 0
        self.calls = 0
        self.resets = 0

    def recover(self, why):
        """b24 (34 s into a 1080p30 run): a CSW never arrived and the bulk pipe stayed wedged until the cable was
        re-plugged, while the camera kept producing frames. Recovery = clear halts, then a USB port reset."""
        log('USB transfer failed (%s): recovering' % why)
        for ep in (0x82, 0x01):
            self.u.clear_halt(ep)
        if not self.u.reset():
            raise UsbError('USB recovery failed: re-plug the cable')
        for ep in (0x82, 0x01):
            self.u.clear_halt(ep)
        self.resets += 1
        log('USB link recovered (reset %d)' % self.resets)

    def _one(self, addr, n):
        try:
            return self._one_raw(addr, n)
        except UsbStatusError:
            # A device-reported status failure is not a wedged pipe: one immediate retry, no halt clear or port reset.
            return self._one_raw(addr, n)
        except UsbError as e:
            if self.resets >= 50:
                raise
            self.recover(e)
            return self._one_raw(addr, n)

    def _one_raw(self, addr, n):
        gap = time.time() - getattr(self, '_t_last', 0.0)      # b24: never back-to-back CBWs (CSW lost under load)
        if gap < 0.001:
            time.sleep(0.001 - gap)
        try:
            return self._one_raw2(addr, n)
        finally:
            self._t_last = time.time()

    def _one_raw2(self, addr, n):
        self.tag = (self.tag + 1) & 0xffffffff
        self.u.bulk_out(0x01, build_cbw_e2(self.tag, addr, n), self.to)
        extra = 512 if self.prefix in ('auto', '1') else 0
        data = self.u.bulk_in(0x82, n + extra, self.to)
        if len(data) == 13 and data[:4] == b'USBS':
            raise UsbStatusError('E2 %#x+%#x: CSW instead of data (status %d)' % (addr, n, data[12]))
        csw = None
        if len(data) == n + 13 and data[n:n + 4] == b'USBS':                # data and CSW arrived in one transfer (seen on the camera)
            data, csw = data[:n], data[n:]
        elif len(data) == n + 14 and data[n + 1:n + 5] == b'USBS':          # same, with the 1-byte prefix
            data, csw = data[1:n + 1], data[n + 1:]
            self.prefix = '1'
        elif len(data) == n + 1:                                            # 1-byte response-type prefix variant
            data = data[1:]
            self.prefix = '1'
        elif len(data) != n:
            raise UsbError('E2 %#x: got %d bytes, expected %d' % (addr, len(data), n))
        if csw is None:
            csw = self.u.bulk_in(0x82, 512, self.to)
        if len(csw) >= 13 and csw[-13:-9] == b'USBS':
            csw = csw[-13:]
        if len(csw) != 13 or csw[:4] != b'USBS' or struct.unpack_from('<I', csw, 4)[0] != self.tag:
            raise UsbError('E2: bad CSW %r' % csw[:16])
        if csw[12] != 0:
            raise UsbStatusError('E2 %#x+%#x: CSW status %d' % (addr, n, csw[12]))
        self.bytes += n
        self.calls += 1
        return data

    def read(self, addr, n):
        if n <= 0:
            return b''
        out = bytearray()
        a0 = addr & ~511
        end = (addr + n + 511) & ~511
        a = a0
        while a < end:
            k = min(self.chunk, end - a)
            out += self._one(a, k)
            a += k
        return bytes(out[addr - a0:addr - a0 + n])

    def poke16(self, addr, v):
        """simple-protocol opcode 0x76: halfword write at 0x10000000 + 2*idx (uncached alias; postboot5 0x13fd9fc,
        CERTAIN). Used only to write the usbcam command mailbox."""
        assert addr % 2 == 0 and addr < 0x10000000
        p = bytearray(16)
        p[0], p[2], p[3] = 8, 0xff, 0x76
        p[4:8] = (addr >> 1).to_bytes(4, 'little')
        p[8:10] = (v & 0xffff).to_bytes(2, 'little')
        p[14] = sum(p[1:14]) & 0xff
        self.u.prepare(0)
        self.u.bulk_out(0x01, p)
        time.sleep(0.01)
        self.u.prepare(1)
        if self.u.bulk_in(0x82, 1) != b'\x08':
            raise UsbError('poke: unexpected response type')
        self.u.prepare(1)
        r = self.u.bulk_in(0x82, 16)
        if r[:4] != b'\x08\x00\xff\x01' or r[4] != 0:
            raise UsbError('poke not acknowledged: %s' % r.hex())


# ---------------------------------------------------------------- the usbcam ring (protocol defined in usbcam.h)
UCAM_MAGIC = 0x4d435847
UCAM_MAX_SLOT_SIZE = 4 << 20             # hard cap for one slot read (the firmware's largest ring slot is 1 MiB)
# MJPEG output sizes the camera accepts in cmd_arg bits 0..3 (usbcam.h UCAM_SZ_*). Order = menu order for front ends.
USB_SIZES = {'1920x1080': 3}              # the webcam is 1080p only (owner, b25): in-camera JPEG of the genuine HDMI
USB_SIZE_DEFAULT = '1920x1080'             # picture (virtual attach + condition 2, ~30 fps). The classic MONW sizes
USB_HD_CODES = (2, 3, 4, 5)                   # need hdr.caps & CAP_HD; the firmware accepts 1920x1080 only (code 3)
CAP_HD, CAP_V3, CAP_V4, CAP_V6, CAP_SLOT0 = 1, 4, 8, 16, 32
F2_ATTACH = 0x4000                         # cmd_arg bit 31 (usbcam.h UCAM_F2_ATTACH): HDMI manager's own attach
F2_TVCOND = 0x1000                         # cmd_arg bit 29 (usbcam.h UCAM_F2_TVCOND, experiment)
F2_LAYERJPEG = 0x200                       # cmd_arg bit 26 (usbcam.h UCAM_F2_LAYERJPEG, v6)
F2_VFMT = 0x100                            # size-word bit 8 = cmd_arg bit 25 (usbcam.h UCAM_F2_VFMT)
F_FW_ASPECT, F_KEEP_MON, F_FORCE_TV = 0x10, 0x20, 0x80      # usbcam.h UCAM_F_*
UCAM_ERRORS = {-1: 'busy state (already running or stopping)', -2: 'Wi-Fi live view is running on the camera',
               -3: 'firmware callbacks differ (other firmware / other mod)', -4: 'no live-view capture: put the camera in '
               'recording mode', -5: 'only in plain live view (not recording, no menu/playback)', -6: 'configuration '
               'refused (size not supported by this NOVA build?)', -7: 'no frames from the camera (stalled)', -8: 'the TV output did not switch to HD', -9: 'the HDMI output '
               'changed or was unplugged during the stream', -10: 'the camera left the HD mode (menu, playback or mode '
               'dial); start again', -11: 'the PC stopped answering (keep-alive)', -12: 'encodes too slow: stopped before the '
               'camera could hang (use 1920x1080)'}


def usb_flags(code, monitor='auto', fw_aspect=False, force_tv=False):
    """start flags: 'keep' = keep the firmware's 640x480 start and resize the encoder afterwards (experiment);
    'hd' = make the firmware's virtual monitor the requested size"""
    f = (F_FW_ASPECT if fw_aspect else 0) | (F_FORCE_TV if force_tv else 0)
    if code in USB_HD_CODES and (monitor == 'keep' or (monitor == 'auto' and code == 4)):
        f |= F_KEEP_MON
    return f


def usb_size_code(res='', small=False):
    """'WxH' (or '' = default / --small) -> size code for UCAM_CMD_START_MJPEG."""
    if res:
        res = res.lower().replace(' ', '')
        if res not in USB_SIZES:
            raise SystemExit('unknown --res %s (choose from %s)' % (res, ', '.join(USB_SIZES)))
        return USB_SIZES[res]
    if small:
        raise SystemExit('--small (320x240) was removed: the webcam is 1920x1080 only')
    return USB_SIZES[USB_SIZE_DEFAULT]
FMT_MJPEG, FMT_NV16 = 1, 2
ST_NAMES = {0: 'off', 1: 'running', 2: 'stopping', 3: 'error'}


class Hdr:
    def __init__(self, raw):
        (self.magic, self.version, self.hdr_size, self.state, self.format, self.width, self.height, self.stride,
         self.nslots, self.latest, self.seq, self.produced, self.dropped, self.too_big, self.last_err, self.tick,
         self.fw_frames, self.heartbeat, self.slot_size, self.cmd, self.cmd_arg, self.cmd_seq, self.cmd_ack,
         self.cmd_ret, self.budget) = struct.unpack_from('<5I2H18I', raw, 0)
        # usbcam v2 diagnostics (all 0 in older NOVA builds; usbcam.h): capture source and sizes
        (self.src_obj, self.src_info, self.layer_wh, self.layer_handle, self.layer_rect, self.out_wh, self.jpeg_wh,
         self.caps) = struct.unpack_from('<8I', raw, 0x60)
        self.slots = [struct.unpack_from('<4I', raw, 0x80 + 16 * i) for i in range(4)]   # (seq, len, addr, tick)
        # v3 extended diagnostics (0 before v3)
        (self.cap_xy, self.cap_wh, self.l0_xy, self.l_en, self.monw_state, self.monw_trans, self.monw_prohib,
         self.capflags, self.obj150, self.lst_ok, self.lst_fail, self.lst_wh, self.enc_wh, self.mode, self.host_alive,
         self.osd_addr, self.osd_pic_xy, self.osd_pic_wh, self.osd_flags, self.exp, self.tvosd_addr, self.now) = \
            struct.unpack_from('<22I', raw, 0xc0)
        self.st_desc = struct.unpack_from('<8I', raw, 0x118)
        self.st_enc = struct.unpack_from('<4I', raw, 0x138)
        self.st_tick, self.st_posted, self.st_count, self.lay_changes = struct.unpack_from('<4I', raw, 0x148)
        self.tvosd_wh, self.tvosd_stride, self.tvosd_slot0 = struct.unpack_from('<3I', raw, 0x158)   # 0 on older NOVA
        if not self.caps & CAP_SLOT0:                    # 0x160 had other meanings on test cards
            self.tvosd_slot0 = 0

    def diag2(self):
        wh = lambda v: '%dx%d' % (v & 0xffff, v >> 16)
        xy = lambda v: '%d,%d' % (struct.unpack('<hh', struct.pack('<I', v)))
        e = self.last_err - (1 << 32) if self.last_err >= 1 << 31 else self.last_err
        return ('state %d produced %d dropped %d too_big %d last_err %d fw_frames %d | mode %#x enc %s | capture %s at %s, '
                'listener ok %d fail %d last %s | layer0 at %s en %08x | monw state %d trans %d prohib %d | '
                'capflags %08x obj150 %08x' %
                (self.state, self.produced, self.dropped, self.too_big, e, self.fw_frames, self.mode, wh(self.enc_wh),
                 wh(self.cap_wh), xy(self.cap_xy), self.lst_ok, self.lst_fail, wh(self.lst_wh), xy(self.l0_xy),
                 self.l_en, self.monw_state, self.monw_trans, self.monw_prohib, self.capflags, self.obj150)
                + (' | stalls %d (last at %d ms: layer fmt %d Y %08x C %08x stride %d %dx%d; enc on %d run %d out %d jobs %d; '
                   'posted %d) layer changes %d' % (self.st_count, self.st_tick, self.st_desc[0], self.st_desc[2], self.st_desc[4],
                   self.st_desc[5], self.st_desc[7] & 0xffff, self.st_desc[7] >> 16, self.st_enc[0], self.st_enc[1],
                   self.st_enc[2], self.st_enc[3], self.st_posted, self.lay_changes) if self.st_count or self.lay_changes else '')
                + ' | HUD flags %x LCD %08x TV %08x %s stride %d' % (self.osd_flags, self.osd_addr, self.tvosd_addr,
                                                                    wh(self.tvosd_wh), self.tvosd_stride))

    def diag(self):
        wh = lambda v: '%dx%d' % (v & 0xffff, v >> 16)
        src = {0: 'LCD', 1: 'TV'}.get(self.src_info & 0xff, '?')
        return ('source %s obj %#x mode %d%s, layer %s (shown %s), monitor %s, encoder picture %s' %
                (src, self.src_obj, (self.src_info >> 8) & 0xff, ' 16:9' if self.src_info & 0x10000 else '',
                 wh(self.layer_wh), wh(self.layer_rect), wh(self.out_wh), wh(self.jpeg_wh)))

    def ident(self):
        """True for any NOVA usbcam header, also the idle one ucam_init() publishes at boot (format, nslots and
        slot_size are still 0 there). Use it to find the header in memory."""
        return self.magic == UCAM_MAGIC and self.version == 1 and self.hdr_size == 512

    def ok(self):
        """True when the header also describes a usable running ring (Ring.frames)."""
        return (self.ident() and 0 < self.nslots <= 4 and 0 < self.slot_size <= UCAM_MAX_SLOT_SIZE
                and self.format in (FMT_MJPEG, FMT_NV16))


class Ring:
    def __init__(self, tr, hdr_addr):
        self.tr, self.addr = tr, hdr_addr
        self.stop = threading.Event()          # set from another thread: frames() ends (StopIteration) at its next poll

    def hdr(self):
        return Hdr(self.tr.read(self.addr, 512))

    @staticmethod
    def locate(tr, lo=0x800000, hi=0x910000, step=0x10000):
        for a in range(lo, hi, step):
            blk = tr.read(a, step)
            for off in range(0, step, 512):
                if blk[off:off + 4] == b'GXCM' and Hdr(blk[off:off + 512]).ident():
                    return a + off
        return None

    def command(self, cmd, arg=0, timeout=3.0):
        h = self.hdr()
        q = (h.cmd_ack + 1) & 0xffff or 1
        for off, v in ((0x48, cmd), (0x4c, arg)):
            self.tr.poke16(self.addr + off, v & 0xffff)
            self.tr.poke16(self.addr + off + 2, v >> 16)
        self.tr.poke16(self.addr + 0x50, q)
        t0 = time.time()
        while time.time() - t0 < timeout:
            h = self.hdr()
            if h.cmd_ack == q:
                r = h.cmd_ret - (1 << 32) if h.cmd_ret >= 1 << 31 else h.cmd_ret
                return r
            time.sleep(0.05)
        raise UsbError('camera did not acknowledge command %d (is NOVA running ucam_poll?)' % cmd)

    def frames(self, poll_s=0.002, stats=None, timeout=None, tick=None, first_timeout=None):
        """Yield frames. Torn-read check: the header read after a slot read must still show the same seq for it.
        timeout: raise UsbError when no new frame arrives for that many seconds after the first frame
        (None = wait for ever). first_timeout: separate limit while waiting for the first frame (default: timeout).
        A stream that is switched off cleanly ends the iterator; a camera error raises UsbError."""
        last_seq, pend = None, None
        t_new = time.time()
        off = None                                       # host ms - camera ms (minimum seen = freshest mapping)
        while not self.stop.is_set():
            limit = timeout if last_seq is not None else (first_timeout if first_timeout is not None else timeout)
            if limit and time.time() - t_new > limit:
                h = self.hdr()
                raise UsbError('no frame for %.0f s (%s; %s)' % (limit, h.diag(), h.diag2()))
            th = time.time()
            h = self.hdr()
            if not h.ok():
                raise UsbError('usbcam header vanished at %#x' % self.addr)
            if h.now:
                o = th * 1000.0 - h.now
                off = o if off is None or o < off or o - off > 5000 else off
            if pend is not None:
                idx, seq, fr = pend
                if h.slots[idx][0] == seq:
                    yield fr
                    if tick is not None:                 # run keep-alive / HUD right after delivering a frame (~20 ms dead time)
                        tick()
                elif stats is not None:
                    stats['torn'] = stats.get('torn', 0) + 1
                pend = None
            if h.state != 1:
                e = h.last_err - (1 << 32) if h.last_err >= 1 << 31 else h.last_err
                if h.state in (0, 2) and not e:
                    return                               # clean stop (state off/stopping, no error)
                if e:
                    raise UsbError('camera stopped the stream: error %d (%s)' % (e, UCAM_ERRORS.get(e, '?')))
                if h.state == 3:
                    raise UsbError('camera stopped the stream: error state')
                raise UsbError('camera stopped the stream: state %s' % ST_NAMES.get(h.state, h.state))
            if h.latest >= h.nslots or h.seq == last_seq:
                # b24: polling the header every 2 ms while the camera produces nothing (recording pause) wedged its
                # USB service during movie recording: back off to 10 Hz after 0.25 s without a new frame
                idle = time.time() - t_new
                if tick is not None and idle > 0.25:
                    tick()                               # keep-alive stays active while the camera pauses (recording / menus)
                if last_seq is not None and idle > 0.6 and not getattr(self, '_stall_logged', False):
                    self._stall_logged = True            # b38: the header stays readable ~2 s into a stall: log it now
                    log('no new frame for %.1f s: %s | %s' % (idle, h.diag(), h.diag2()))
                time.sleep(0.1 if idle > 0.25 else 0.001)   # low latency: poll tightly while frames flow
                continue
            seq, ln, addr, _ = h.slots[h.latest]
            slot_limit = min(h.slot_size, UCAM_MAX_SLOT_SIZE)   # the firmware never publishes more than slot_size
            if (seq == 0 or seq != h.seq or ln == 0 or ln > slot_limit or addr == 0 or addr % 512
                    or addr >= 0x10000000 or addr + ln > 0x10000000):   # payload must fit group A
                idle = time.time() - t_new
                if tick is not None and idle > 0.25:
                    tick()
                time.sleep(0.1 if idle > 0.25 else 0.001)   # invalid slot: do not hammer the USB header
                continue
            t_new = time.time()
            self.last_frame_t = t_new
            if getattr(self, '_stall_logged', False):
                self._stall_logged = False
                log('frames are back (the camera re-armed its pipeline)')
            data = self.tr.read(addr, ln)
            if stats is not None and last_seq is not None and seq - last_seq > 1:
                stats['skipped'] = stats.get('skipped', 0) + seq - last_seq - 1
            last_seq = seq
            if h.format == FMT_MJPEG:
                # the encoder aspect-fits the captured picture into width x height (0x2fb436): a 4:3 picture in a
                # 16:9 request comes out e.g. 960x720 -> take the size from the JPEG itself
                d = jpeg_dims(data) or (h.width, h.height)
                fr = Frame('jpeg', d[0], d[1], data, seq)
                if off is not None:
                    fr.age = fr.t * 1000.0 - off - h.slots[h.latest][3]
            else:
                fr = Frame('nv16', h.width, h.height, data, seq, stride=h.stride)
            pend = (h.latest, seq, fr)


class UsbSource(Source):
    def __init__(self, args):
        self.args = args
        self.stop_evt = getattr(args, 'stop_evt', None)   # set by the engine: stop/quit during start-up
        self.close_pending = False                        # deferred USB cleanup still runs after close()
        self._close_lock = threading.Lock()
        self._closed = False
        self.u = LibUsb()
        self.started = False
        try:
            self._open(args)
        except BaseException:
            try:
                if getattr(args, 'probe', '') and getattr(self, 'tr', None) is not None and self.started:
                    probe_save(self.tr, args.probe + '_fail')   # display state while the failed stream still runs
            except Exception as e:
                log('probe failed:', e)
            try:
                if self.started:                            # e.g. no HD frame with --no-fallback: stop the camera side
                    self.ring.command(3)
            except Exception as e:
                log('stop after failed start failed:', e)
            self.u.close()                                  # never leak the claimed interface (retry in-process works)
            raise

    def _check_stop(self):
        ev = getattr(self, 'stop_evt', None)
        if ev is not None and ev.is_set():
            raise Stopped()

    def _sleep(self, seconds):
        """Sleep, but wake up at once when a stop is requested (raises Stopped)."""
        ev = getattr(self, 'stop_evt', None)
        if ev is not None:
            if ev.wait(seconds):
                raise Stopped()
        else:
            time.sleep(seconds)

    def _open(self, args):
        self.u.open()
        self.tr = E2Transport(self.u, chunk=args.chunk, prefix=args.e2_prefix)
        a = args.hdr if args.hdr is not None else Ring.locate(self.tr)
        if a is None:
            raise SystemExit('usbcam header not found in 0x800000..0x910000 (is NOVA with usbcam loaded?)')
        self.ring = Ring(self.tr, a)
        h = self.ring.hdr()
        log('usbcam header at %#x: state %s format %d %dx%d produced %d' % (a, ST_NAMES.get(h.state, h.state), h.format,
                                                                         h.width, h.height, h.produced))
        self.started = False
        self.res = '%dx%d' % (h.width, h.height) if h.state == 1 else ''
        self.note = ''                                      # human-readable remark for front ends (fallback etc.)
        self.stats = {}
        self.stop_on_exit = args.stop_on_exit
        if args.start:
            if h.state == 1:                                # a previous run did not stop it: restart with our settings
                log('stream already running (left over): stopping it first')
                self.started = True                         # own the stop: constructor cleanup retries it on failure
                self.ring.command(3)
                t1 = time.time()
                while self.ring.hdr().state != 0 and time.time() - t1 < 4:
                    self._sleep(0.05)
                h = self.ring.hdr()
                if h.state != 0:
                    raise UsbError('leftover camera stream did not stop (state %s); close it on the camera and retry'
                                   % ST_NAMES.get(h.state, h.state))
                self.started = False
            self._start_chain(args, h)
        h = self.ring.hdr()
        self.layer = bool((h.mode >> 8) & (F2_LAYERJPEG >> 8)) and h.state == 1
        # layer mode behaves like an HDMI cable: the camera pauses (recording / playback / menus) instead of stopping;
        # the PC repeats the last frame meanwhile and only gives up on USB loss.  The first-frame timeout still applies
        # so a missing start cannot wait forever; after the first frame a pause is not a timeout.
        self._ka, self._t_ka, self._t_osd = 0, 0.0, 0.0
        ft = getattr(args, 'frame_timeout', 5.0) or None
        self.it = self.ring.frames(stats=self.stats, timeout=None if self.layer else ft, first_timeout=ft,
                                   tick=self._tick if getattr(args, 'reader_thread', True) else None)
        self.q, self.th, self.last, self.hud, self.pool = None, None, None, None, None
        self._hud_ensure_state()
        self._t_new_out = True
        if getattr(args, 'reader_thread', True):           # USB reading never waits for the sink (no skipped frames)
            import queue
            self.q = queue.Queue(maxsize=4)                 # newest frame only (latency); HUD futures: up to 3
            self.th = threading.Thread(target=self._reader, name='gx80-usb-reader', daemon=True)
            self.th.start()

    def _hud_wanted(self, h):
        m = getattr(self.args, 'hud', 'camera')
        return m == 'on' or (m == 'camera' and h.osd_flags & 1)

    TV_SCREEN_V12 = 0x03dc3090                       # TV screen entry (usbcam.h UCAM_FW_TV_SCREEN, firmware v1.2)

    @staticmethod
    def _tv_addr_ok(a, size):
        return bool(a) and 0x05000000 <= a and size > 0 and a + size <= 0x08000000

    def _tv_slot0(self, h, size):
        """the TV OSD record's +0x10 buffer, the only one that is safe to read (b38 exp. 2: E2 reads of the +0x14 buffer
        stalled the encoder feed after ~20 s; +0x10 ran 3 min clean in both flip states). NOVA with CAP_SLOT0 reports
        it (hdr 0x160); older cards (b38fmt): resolved from the v1.2 surface record and accepted only if the camera's
        reported front buffer is one of that record's two buffers (so another firmware layout is never guessed)."""
        force = getattr(self.args, 'hud_addr', 0)
        if force:
            if force == 0x06014d00:                       # known-bad experiment address: stalls the camera
                return 0
            return force if self._tv_addr_ok(force, size) else 0
        if h.tvosd_slot0:
            a = h.tvosd_slot0
        elif getattr(self, '_tv_s0_cache', None) and self._tv_s0_cache[0] == (h.tvosd_wh, h.tvosd_stride) \
                and h.tvosd_addr in self._tv_s0_cache[2]:
            a = self._tv_s0_cache[1]                     # resolved once per surface: no repeated record reads
        else:
            try:
                rec = struct.unpack('<I', self.tr.read(self.TV_SCREEN_V12 + 0x2c, 4))[0]
                if not (0x01000000 <= rec < 0x05000000) or rec & 3:
                    return 0
                b0, b1 = struct.unpack('<2I', self.tr.read(rec + 0x10, 8))
            except UsbError:
                return 0
            if not all(0x15000000 <= b < 0x18000000 for b in (b0, b1)) or h.tvosd_addr not in (b0 & 0x0fffffff, b1 & 0x0fffffff):
                return 0
            a = b0 & 0x0fffffff
            self._tv_s0_cache = ((h.tvosd_wh, h.tvosd_stride), a, (b0 & 0x0fffffff, b1 & 0x0fffffff))
        return a if self._tv_addr_ok(a, size) else 0

    HUD_SAMPLE_ROWS = (24, 60, 100, 140, 300, 540, 780, 940, 990, 1020, 1040, 1060)   # where the HDMI HUD draws

    def _hud_log(self, msg):
        if msg != getattr(self, '_hud_last_msg', None):    # validator decisions, logged when they change
            self._hud_last_msg = msg
            log('HUD: ' + msg)

    HUD_FRAME_LIMIT = 6

    def _hud_ensure_state(self):
        if not hasattr(self, '_hud_lock'):
            self._hud_lock = threading.Lock()
            self._hud_osd_running = False
            self._hud_osd_next = None
            self._hud_frames = 0

    def _hud_osd_submit(self, fn, *args):
        """Queue an overlay update in the HUD pool. One job runs and one newer job waits (older waiters are
        replaced), so HUD refreshes never pile up a backlog in the thread pool."""
        self._hud_ensure_state()
        pool = getattr(self, 'pool', None)
        if pool is None:
            return False
        with self._hud_lock:
            if self._hud_osd_running:
                self._hud_osd_next = (fn, args)
                return True
            self._hud_osd_running = True
        try:
            pool.submit(self._hud_osd_worker, fn, args)
        except Exception as e:
            log('HUD update failed:', e)
            with self._hud_lock:
                self._hud_osd_running = False
            return False
        return True

    def _hud_osd_worker(self, fn, args):
        while True:
            try:
                fn(*args)
            except Exception as e:
                log('HUD update failed:', e)
            with self._hud_lock:
                nxt = self._hud_osd_next
                self._hud_osd_next = None
                if nxt is None:
                    self._hud_osd_running = False
                    return
                fn, args = nxt

    def _hud_frame_submit(self, fr):
        """Submit one HUD frame blend without letting the pool queue grow beyond HUD_FRAME_LIMIT."""
        self._hud_ensure_state()
        pool = getattr(self, 'pool', None)
        if pool is None:
            return None
        with self._hud_lock:
            if self._hud_frames >= self.HUD_FRAME_LIMIT:
                self.stats['hud_dropped'] = self.stats.get('hud_dropped', 0) + 1
                return None
            self._hud_frames += 1
        try:
            fut = pool.submit(_hud_thread_job, self.hud, fr, self.stats)
        except Exception as e:
            log('HUD frame skipped:', e)
            with self._hud_lock:
                self._hud_frames -= 1
            return None
        fut.add_done_callback(self._hud_frame_done)
        return fut

    def _hud_frame_done(self, _fut):
        with self._hud_lock:
            if self._hud_frames > 0:
                self._hud_frames -= 1

    def _hud_apply_osd(self, rgba, size, sig):
        """Apply an OSD update; remember its signature only after the swap succeeds."""
        if size is None:
            self.hud.set_osd(rgba)
        else:
            self.hud.set_osd(rgba, size)
        self._hud_sig = sig

    def _read_osd_tv_chunk(self, h):
        """HDMI HUD = the TV OSD's +0x10 buffer (_tv_slot0), the only one that is safe to read (b38 hardware):
          * every 0.5 s a SAMPLE of 12 rows (~92 KB) is read first: it must look like an OSD (mostly alpha 0 in
            byte 0), otherwise the last good HUD is kept (the UI clears / redraws the buffer now and then); an unchanged
            sample means an unchanged HUD (no full read at all);
          * a full refresh (1080 rows) only when the sample changed (or every 15 s), in 24-line bands (~184 KB);
        returns ('raw', buf, geo, base, reported) when a full surface is ready, else None"""
        if np is None:
            return None
        w, hh, st = (h.tvosd_wh & 0xffff, h.tvosd_wh >> 16, h.tvosd_stride) if h.tvosd_wh else (1280, 720, 5120)
        if not (0 < w <= 1920 and 0 < hh <= 1080 and w * 4 <= st <= 8192):
            return None
        size, now = st * hh, time.time()
        job = getattr(self, '_tv_job', None)
        if job is None:                                   # idle: sample check every 0.5 s
            if now - getattr(self, '_tv_t_sample', 0.0) < 0.5:
                return None
            self._tv_t_sample = now                       # also throttles when the buffer is not known yet
        s0 = self._tv_slot0(h, size) if job is None else job[0]
        if not s0:
            self._hud_log('the TV OSD +0x10 buffer is not known (card without CAP_SLOT0 on another firmware?): HUD off')
            return 'off'
        cands = [s0]
        job = getattr(self, '_tv_job', None)
        if job is None:
            for base in cands:
                rows = [r for r in self.HUD_SAMPLE_ROWS if r < hh]
                smp = b''.join(self.tr.read(base + r * st, w * 4) for r in rows)
                order = self.HUD_ORDERS.get(getattr(self.args, 'hud_order', 'abgr'), self.HUD_ORDERS['abgr'])
                al = np.frombuffer(smp, np.uint8).reshape(-1, 4)[:, order[3]]
                tr0 = float((al == 0).mean()) if al.size else 0.0
                if tr0 < 0.4:                            # momentarily not an OSD (being cleared / redrawn): keep the
                    self._hud_log('buffer %#x momentarily not an OSD (sample %.0f %% transparent): last HUD kept'
                                  % (base, tr0 * 100))   # last good overlay, try again in 0.5 s
                    return None
                if smp == getattr(self, '_tv_smp', None) and base == getattr(self, '_tv_base', None) \
                        and now - getattr(self, '_tv_t_full', 0.0) < 15:
                    return None                          # unchanged
                self._hud_log('reading the TV OSD at %#x (%dx%d, sample %.0f %% transparent)' % (base, w, hh, tr0 * 100))
                self._tv_smp, self._tv_base = smp, base
                self._tv_job = [base, bytearray(size), 0, (w, hh, st), h.tvosd_addr]
                return None
            return None
        base, buf, k, geo, rep_ = job
        if geo != (w, hh, st) or base not in cands:      # the camera re-laid the surface: start over
            self._tv_job = None
            return None
        B = 24
        y0, y1 = k * B, min(hh, (k + 1) * B)
        buf[y0 * st:y1 * st] = self.tr.read(base + y0 * st, (y1 - y0) * st)
        job[2] = k + 1
        if y1 < hh:
            return None
        self._tv_job, self._tv_t_full = None, now
        return ('raw', buf, geo, base, rep_)

    HUD_ORDERS = {'abgr': [3, 2, 1, 0], 'argb': [1, 2, 3, 0], 'rgba': [0, 1, 2, 3], 'bgra': [2, 1, 0, 3]}

    def _tv_finish(self, buf, geo, base, reported, size):
        """pool thread: raw TV OSD surface -> checked RGBA overlay -> compositor (prepared here, swapped in)"""
        try:
            w, hh, st = geo
            if getattr(self.args, 'hud_dump', ''):
                with open(self.args.hud_dump, 'wb') as fo:  # raw surface for format checks (w, h, stride in the log)
                    fo.write(buf)
                log('HUD: raw TV OSD %dx%d stride %d at %#x -> %s' % (w, hh, st, base, self.args.hud_dump))
                self.args.hud_dump = ''
            # b38fmt (owner: the P box is red; raw P pixel 255,16,19,111): the TV (HDMI) OSD is A,B,G,R in memory with
            # straight alpha (the LCD OSD is B,G,R,A). --hud-order selects another byte order for checks.
            order = self.HUD_ORDERS.get(getattr(self.args, 'hud_order', 'abgr'), self.HUD_ORDERS['abgr'])
            a = np.frombuffer(buf, np.uint8).reshape(hh, st // 4, 4)[:, :w, order]
            if not self._osd_plausible(a):
                self._hud_log('full read of %#x was not an OSD (redrawn meanwhile): last HUD kept' % base)
                self._tv_smp = None                      # forces a new full read at the next good sample
                return
            sig = hash(bytes(buf))
            if sig == getattr(self, '_hud_sig', 0):           # unchanged HUD: keep the prepared overlay
                return
            self.hud.set_osd(np.ascontiguousarray(a), size)
            self._hud_sig = sig
        except Exception as e:
            log('HUD update failed:', e)

    @staticmethod
    def _osd_plausible(a):
        """an OSD over live view is mostly fully transparent: >= 40 % of the pixels with alpha 0 (sampled grid)"""
        al = a[::8, ::8, 3]
        return bool(al.size) and (al == 0).mean() >= 0.4

    def _read_osd(self):
        """v9: the camera's HUD = the UI's front OSD buffer (ARGB, stride 5120; the LCD shows its top-left 720x480)
        cropped to the LCD picture rectangle -> RGBA numpy array, or None"""
        h = self.ring.hdr()
        if not self._hud_wanted(h) or not (h.osd_flags & 2) or not (0x05000000 <= h.osd_addr < 0x06000000) or np is None:
            return None
        x, y = struct.unpack('<hh', struct.pack('<I', h.osd_pic_xy))
        w, hh = h.osd_pic_wh & 0xffff, h.osd_pic_wh >> 16
        if not (0 < w <= 720 and 0 < hh <= 480 and 0 <= x and 0 <= y and x + w <= 1280 and y + hh <= 480):
            x, y, w, hh = 0, 0, 720, 480
        start = h.osd_addr + 5120 * y
        if not (0x05000000 <= start and start + 5120 * hh <= 0x06000000):
            return None                                  # IVA OSD region ends at 0x06000000: never read past it
        raw = self.tr.read(start, 5120 * hh)
        a = np.frombuffer(raw, np.uint8).reshape(hh, 1280, 4)[:, x:x + w]
        return np.ascontiguousarray(a[:, :, [2, 1, 0, 3]])          # BGRA in memory (0xAARRGGBB words) -> RGBA

    def request_probe(self, label, regions=None):
        """thread-safe: the reader thread takes the probe at its next poll (USB is never used from two threads)"""
        self._probe_req = (label, regions)

    @property
    def enc_ms(self):
        return getattr(self, '_enc_ms', '?')

    def _tick(self):
        """called on every header poll of the reader (also while the camera pauses): keep-alive once a second (layer
        mode stops after 10 s without it), the HUD refresh twice a second, requested probes"""
        now = time.time()
        if getattr(self.args, 'no_keepalive', False):
            self._t_ka = now                             # experiment: the camera's keep-alive watchdog stays inactive
        req = getattr(self, '_probe_req', None)
        if req is not None:
            self._probe_req = None
            try:
                probe_save(self.tr, req[0])
                if req[1]:
                    probe_save(self.tr, req[0] + '_big', req[1])
            except Exception as e:
                log('probe failed:', e)
        if now - self._t_ka >= 3.0:                      # camera watchdog: 10 s
            self._ka = (self._ka + 1) & 0xffff or 1
            try:
                self.tr.poke16(self.ring.addr + 0xf8, self._ka)
            except UsbError as e:
                log('keep-alive failed:', e)
            self._t_ka = now
        if getattr(self.args, 'hud', 'camera') != 'off' and now - self._t_osd >= 0.125:   # the HUD changes slowly
            # b38fmt: HUD bands only right after a frame was read (the camera's next frame is ~30 ms away), so the
            # frame reads never wait behind a HUD read (skipped frames); while no frames flow, any time
            self._t_osd = now
            if np is None or Image is None:                   # no HUD without numpy/Pillow: video keeps running
                self._hud_log('Pillow and numpy are needed for the camera HUD: HUD off')
                return
            try:
                h = self.ring.hdr()
                if self.layer and h.cap_wh < 10000:
                    self._enc_ms = h.cap_wh                   # usbcam: TV-layer job posted -> JPEG published
                rep_t = (h.osd_addr, h.tvosd_addr, h.tvosd_slot0)
                if rep_t != getattr(self, '_osd_rep', None):  # b38: which buffers the camera calls front, over time
                    self._osd_rep = rep_t
                    log('OSD buffers reported: LCD %#x, TV %#x (+0x10 %#x) at %.1f s' % (rep_t + (now - getattr(self, '_t0_osd', now),)))
                    if not hasattr(self, '_t0_osd'):
                        self._t0_osd = now
                if not self._hud_wanted(h):
                    if self.hud is not None and getattr(self, '_hud_sig', None) is not None:
                        self.hud.set_osd(None)
                        self._hud_sig = None
                    return
                if self.hud is None:
                    import concurrent.futures
                    self.hud = HudCompositor()
                    self.pool = concurrent.futures.ThreadPoolExecutor(4, thread_name_prefix='gx80-hud')
                if self.layer and getattr(self.args, 'hud_source', 'auto') != 'lcd' and (h.osd_flags & 4):
                    r = self._read_osd_tv_chunk(h)           # the +0x10 buffer only: sample check, banded full read
                    if r == 'off':
                        if getattr(self, '_hud_sig', None) is not None:
                            self.hud.set_osd(None)
                            self._hud_sig = None
                    elif r is not None:
                        _, buf, geo, base, rep_ = r
                        self._hud_osd_submit(self._tv_finish, buf, geo, base, rep_, (h.width, h.height))
                elif getattr(self.args, 'hud_source', 'auto') != 'tv' and now - getattr(self, '_t_lcd', 0.0) >= 1.0:
                    self._t_lcd = now
                    o = self._read_osd()
                    sig = hash(o.tobytes()) if o is not None else None
                    if sig != getattr(self, '_hud_sig', 0):
                        if o is not None and h.width and h.height:
                            self._hud_osd_submit(self._hud_apply_osd, o, (h.width, h.height), sig)
                        else:
                            self._hud_apply_osd(o, None, sig)
            except UsbError as e:
                self._hud_log('HUD read failed: %s' % e)
            except Exception as e:                            # a HUD problem must never stop the video stream
                self._hud_log('HUD update failed: %s' % e)

    def _reader(self):
        """reads frames as fast as the camera makes them; the newest 3 frames are kept, older ones are dropped
        (counted as 'host_dropped'); HUD frames are composited in a pool (pipelined)."""
        self._ka, self._t_ka, self._t_osd = 0, 0.0, 0.0
        try:
            for fr in self.it:
                if self.hud is not None and getattr(self, 'pool', None) is not None and fr.fmt == 'jpeg':
                    fut = self._hud_frame_submit(fr)
                    if fut is None:
                        continue                         # HUD backlog: drop this frame instead of growing the pool queue
                    fr = fut
                # b38fmt: HUD frames are futures blended in parallel; up to 3 in flight keeps 30 fps (with a queue of
                # one, each frame waited for the previous blend -> host_dropped); plain frames keep a queue of one
                limit = 3 if not isinstance(fr, Frame) else 1
                while True:
                    try:
                        while self.q.qsize() >= limit:
                            self.q.get_nowait()
                            self.stats['host_dropped'] = self.stats.get('host_dropped', 0) + 1
                        self.q.put_nowait(fr)
                        break
                    except Exception:
                        try:
                            self.q.get_nowait()
                            self.stats['host_dropped'] = self.stats.get('host_dropped', 0) + 1
                        except Exception:
                            pass
            self.q.put(StopIteration())
        except BaseException as e:
            self.q.put(e)

    def _start(self, code, budget, flags=0):
        self._check_stop()
        arg = code | (flags & 0xff) | ((budget & 0x1ffff) << 8) | ((flags >> 8 & 0x7f) << 25)
        r, t0 = self.ring.command(1 if self.args.start == 'mjpeg' else 2, arg), time.time()
        while r in (-1, -2) and time.time() - t0 < 6:      # b38fmt: right after stopping a stream (the NOVA menu's, or a
            self._sleep(0.25)                               # left-over one) the encoder is still winding down: busy /
            r = self.ring.command(1 if self.args.start == 'mjpeg' else 2, arg)   # "Wi-Fi live view" for a moment
        if r < 0:
            raise UsbRefused(r, 'camera refused start: error %d (%s)' % (r, UCAM_ERRORS.get(r, 'see usbcam.h UCAM_E_*')))
        self.started = True
        h = self.ring.hdr()
        self.res = '%dx%d' % (h.width, h.height)
        log('started %s: %s' % (self.res, h.diag()))
        if code in USB_HD_CODES and not (flags & F2_LAYERJPEG) and (h.src_info & 0xff) == 0 and h.src_obj:
            self.note = 'HDMI seems to be in use: the camera captures its LCD picture (upscaled). Unplug HDMI for real HD.'
            log(self.note)

    def _plan(self, args, h):
        """list of (size code, flags, label) to try in order. Default: the camera JPEG-encodes the genuine HD TV
        layer from memory (usbcam v6, --layer-jpeg) at 1920x1080; there is no automatic fallback to other sizes."""
        code = usb_size_code(getattr(args, 'res', ''), args.small)
        explicit = any(getattr(args, k, False) for k in ('tv_hd', 'layer_jpeg', 'force_tv', 'fw_aspect', 'capwin_scan')) \
            or getattr(args, 'monitor', 'auto') != 'auto'
        name = {v: k for k, v in USB_SIZES.items()}
        plan = []
        if code in USB_HD_CODES and not explicit:
            if not (h.caps & CAP_V6):
                raise SystemExit('the webcam needs NOVA b24 or newer (usbcam v6)')
            fl = F2_VFMT | F2_LAYERJPEG | F2_TVCOND | (0 if getattr(args, 'no_attach', False) else F2_ATTACH)
            plan = [(code, fl, name[code])]
            return plan
        elif code in USB_HD_CODES:                          # explicit experiments (--tv-hd, --monitor, ...)
            if not (h.caps & (CAP_V3 if code in (4, 5) else CAP_HD)):
                raise SystemExit('this NOVA build cannot do %s' % name.get(code, code))
            fl = usb_flags(code, getattr(args, 'monitor', 'auto'), getattr(args, 'fw_aspect', False),
                           getattr(args, 'force_tv', False))
            if getattr(args, 'layer_jpeg', False):
                args.tv_hd = True
                if not (h.caps & CAP_V6):
                    raise SystemExit('--layer-jpeg needs NOVA with usbcam v6')
            if getattr(args, 'tv_hd', False):
                if not (h.caps & CAP_V4) or code not in (2, 3, 5):
                    raise SystemExit('--tv-hd needs NOVA with usbcam v4 and --res 1920x1080')
                fl = (fl & ~F_KEEP_MON) | F2_VFMT
                if getattr(args, 'layer_jpeg', False):
                    fl = (fl & ~F_FORCE_TV) | F2_LAYERJPEG | (0 if getattr(args, 'no_tv_cond', False) else F2_TVCOND) \
                        | (0 if getattr(args, 'no_attach', False) else F2_ATTACH)
            plan = [(code, fl, name.get(code, str(code)))]
        else:
            plan = [(code, 0, name.get(code, str(code)))]
        return plan                                     # rc: no automatic fallback (owner: the fluid HD path only)

    def _set_exp(self, args, h):
        """recording experiments (hdr 0x10c, usbcam.h): always written before a layer start (0 = normal)"""
        x = 0
        spec = getattr(args, 'rec_exp', '') or ''
        for part in [p for p in spec.split(',') if p]:
            if part == 'allow':
                x |= 1
            elif part == 'small':
                x |= 2
            elif part == 'nojobs':
                x |= 4
            elif part == 'cap':
                x |= 8
            elif part == 'noref':
                x |= 32
            elif part == 'nogate':
                x |= 64
            elif part.isdigit():
                x |= (min(int(part), 0xffff) << 16)
            else:
                raise SystemExit('--rec-exp: allow, small, nojobs, cap, noref, nogate and/or a number of ms')
        if h.caps & CAP_V6:
            self.tr.poke16(self.ring.addr + 0x10c, x & 0xffff)
            self.tr.poke16(self.ring.addr + 0x10e, x >> 16)
            if x:
                log('recording experiment: %s (exp word %#x)' % (spec, x))

    def _start_chain(self, args, h):
        self._set_exp(args, h)
        if getattr(args, 'use_real_tv', False):          # encode the genuine HDMI layer; NOVA leaves the TV config alone
            cfg = struct.unpack('<12I', self.tr.read(0x01d766c4, 48))
            if cfg[3] != 3:
                raise SystemExit('--use-real-tv: no real HDMI output is active (video cfg ext %d); attach the monitor' % cfg[3])
            if cfg[1] != 4:                              # the firmware's webcam accepts 1920x1080 only (code 3)
                fmt = {2: '1280x720', 5: '3840x2160'}.get(cfg[1], 'format %d' % cfg[1])
                tip = '; set the camera HDMI output to 1080p' if cfg[1] in (2, 5) else ''
                raise SystemExit('--use-real-tv: the monitor is %s, but the webcam needs a 1920x1080 HDMI output%s'
                                 % (fmt, tip))
            res = '1920x1080'
            log('real HDMI output active: %s (cfg %s) - ChangeVFmt is skipped by the camera, nothing is restored' % (res, cfg[:6]))
            args.res, args.layer_jpeg = res, True
        plan = self._plan(args, h)
        want = plan[0][2]
        for i, (code, fl, label) in enumerate(plan):
            self._check_stop()
            last = i == len(plan) - 1
            try:
                self._start(code, args.budget if i == 0 else 0, fl)
            except UsbRefused as e:
                if last:
                    raise
                log('%s refused (%s): trying %s' % (label, e, plan[i + 1][2]))
                continue
            if code not in USB_HD_CODES or getattr(args, 'capwin_scan', False) or 'nojobs' in (getattr(args, 'rec_exp', '') or ''):
                break
            if self._await_first_frame(args, (fl & F2_VFMT) != 0):
                break
            h = self.ring.hdr()
            msg = 'no %s frame (state %s, last_err %d, encoder frames %d; %s; %s)' % (
                label, ST_NAMES.get(h.state, h.state), h.last_err - (1 << 32) if h.last_err >= 1 << 31 else h.last_err,
                h.fw_frames, h.diag(), h.diag2())
            if last:
                raise UsbError(msg)
            log(msg + ': trying ' + plan[i + 1][2])
            self._stop_wait()
        if self.res and want and self.res != want:
            self.note = '%s gave no picture on this camera: using %s' % (want, self.res)
            log(self.note)

    def _stop_wait(self):
        if self.ring.hdr().state == 1:
            self.ring.command(3)
        t1 = time.time()
        ev = getattr(self, 'stop_evt', None)
        while self.ring.hdr().state != 0 and time.time() - t1 < 3:
            if ev is not None:
                if ev.wait(0.05):
                    break
            else:
                time.sleep(0.05)
        self.started = False

    def _await_first_frame(self, args, tv_hd=False):
        """True when the first frame arrived within the timeout (HD via the TV output: at least 12 s, the output
        switch alone may take 6 s)."""
        timeout = getattr(args, 'hd_timeout', 6.0)
        if tv_hd or getattr(args, 'tv_hd', False):
            timeout = max(timeout, 20.0)                    # virtual HDMI attach (UI task) + layout: up to ~12 s
        t0 = time.time()
        while time.time() - t0 < timeout:
            self._check_stop()
            h = self.ring.hdr()
            if h.state == 1 and h.produced > 0:
                log('first HD frame after %.1f s: %s | %s' % (time.time() - t0, h.diag(), h.diag2()))
                return True
            if h.state != 1:
                break
            self._sleep(0.1)
        return False

    def __next__(self):
        if self.q is None:
            return next(self.it)
        import queue
        while True:
            try:
                x = self.q.get(timeout=(0.25 if self._t_new_out else 1 / 30) if self.layer else None)
                self._t_new_out = True
            except queue.Empty:
                # a camera pause (recording, mode change): after 250 ms without a new frame keep the output alive with
                # the last frame at ~30 fps; never while the camera is producing (jitter is not a pause)
                self._t_new_out = False
                if self.last is not None:
                    self.stats['repeated'] = self.stats.get('repeated', 0) + 1
                    return Frame(self.last.fmt, self.last.w, self.last.h, self.last.data, self.last.seq, rep=True)
                continue
            if isinstance(x, BaseException):
                raise x
            if hasattr(x, 'result'):                         # HUD frame being composited in the pool (pipelined)
                try:
                    x = x.result()
                except Exception as e:
                    log('HUD frame failed:', e)
                    st = getattr(self, 'stats', None)
                    if isinstance(st, dict):
                        st['hud_errors'] = st.get('hud_errors', 0) + 1
                    continue
            self.last = x
            return x

    def _finish_close(self):
        """Release the pool, stop the camera stream and close libusb once the reader has exited."""
        lock = getattr(self, '_close_lock', None)
        if lock is None:
            lock = threading.Lock()
            self._close_lock = lock
        with lock:
            if getattr(self, '_closed', False):
                return
            self._closed = True
            pool = getattr(self, 'pool', None)
            if pool is not None:
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except Exception as e:
                    log('pool shutdown failed:', e)
            try:
                if getattr(self, 'ring', None) is not None:
                    h = self.ring.hdr()
                    log('final: %s | %s' % (h.diag(), h.diag2()))
            except Exception as e:
                log('final header read failed:', e)
            try:
                if self.started and self.stop_on_exit:
                    self.ring.command(3)
            except Exception as e:
                log('stop failed:', e)
            try:
                self.u.close()
            except Exception as e:
                log('close failed:', e)
            self.close_pending = False

    def close(self):
        lock = getattr(self, '_close_lock', None)
        if lock is None:
            lock = threading.Lock()
            self._close_lock = lock
        with lock:
            if getattr(self, '_closed', False) or getattr(self, 'close_pending', False) or getattr(self, '_closing', False):
                return
            self._closing = True
        th = getattr(self, 'th', None)
        if th is not None:                                # no USB access from two threads: stop the reader first
            self.ring.stop.set()
            th.join(6)
            if th.is_alive():
                log('reader thread did not stop in 6 s: the USB connection stays owned until it closes')
                with lock:
                    self.close_pending = True
                    self._closing = False
                    if not getattr(self, '_cleanup_thread', None):
                        def cleanup():
                            try:
                                th.join()
                            finally:
                                self._finish_close()
                        self._cleanup_thread = threading.Thread(target=cleanup, name='gx80-usb-cleanup', daemon=True)
                        self._cleanup_thread.start()
                return
        self._finish_close()


# ---------------------------------------------------------------- Wi-Fi live view (cam.cgi + UDP), no firmware mod
def parse_lumix_udp(d):
    """One datagram -> (frag_index, more, payload_after_32_byte_header, info_len). Layout from program 0x1b02a8
    (map/usb-flash-factory.md 5.B.2): BE16 length, BE16 0x0100, BE32 fragment index, u8 more-fragments, ...,
    BE16 at 30 = length of the camera-info block that precedes the JPEG in fragment 0."""
    if len(d) < 32:
        return None
    ln, ver, idx, more = struct.unpack_from('>HHIB', d, 0)
    if ver != 0x0100 or ln < 32 or ln > len(d):
        return None                                      # unknown version or truncated/oversized length field
    info = struct.unpack_from('>H', d, 30)[0]
    if info > ln - 32:
        return None                                      # camera-info block does not fit in the datagram
    return idx, more, d[32:ln], info


class WifiSource(Source):
    MAX_FRAGMENTS = 256                 # a VGA JPEG is a handful of UDP fragments; cap hostile chains
    MAX_FRAME_BYTES = 4 << 20
    IDLE_TIMEOUT = 15.0                 # no datagram at all for this long: give up instead of waiting forever

    def __init__(self, ip='192.168.54.1', port=49199, name='gx80cam', keepalive=2.0, restream=0.0, http_port=80, size='vga',
                 stop_evt=None):
        self.ip, self.port, self.base = ip, port, 'http://%s:%d/cam.cgi' % (ip, http_port)
        self.stop = threading.Event()
        self.stop_evt = stop_evt
        self.alive, self.n, self.parts, self.info, self.expect = True, 0, [], 0, 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 21)
            self.sock.bind(('', port))
            self.sock.settimeout(0.25)
        except BaseException:                      # port in use etc.: never leak the socket (the engine retries starts)
            self.sock.close()
            raise
        ident = str(uuid.uuid5(uuid.NAMESPACE_DNS, socket.gethostname()))
        r = self.cgi(mode='accctrl', type='req_acc', value=ident, value2=name)   # may need confirming on the camera
        log('accctrl:', r)
        log('recmode:', self.cgi(mode='camcmd', value='recmode'))
        if size:                                   # 'vga' 640x480 / 'qvga' 320x240 (postboot5 menu XML)
            log('liveviewsize:', self.cgi(mode='setsetting', type='liveviewsize', value=size))
        log('startstream:', self.cgi(mode='startstream', value=str(port)))
        self.keep = threading.Thread(target=self._keepalive, args=(keepalive, restream), daemon=True)
        self.keep.start()

    def cgi(self, **q):
        url = self.base + '?' + urllib.parse.urlencode(q)
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                return r.read(400).decode('latin1', 'replace').replace('\n', ' ')
        except Exception as e:
            return 'ERROR %s' % e

    def _should_stop(self):
        return self.stop.is_set() or not self.alive or (self.stop_evt is not None and self.stop_evt.is_set())

    def _keepalive(self, every, restream):
        t_rs = time.time()
        while not self._should_stop():
            deadline = time.time() + every
            while time.time() < deadline and not self._should_stop():
                self.stop.wait(min(0.1, max(0.0, deadline - time.time())))
            if self._should_stop():
                break
            self.cgi(mode='getstate')
            if restream and time.time() - t_rs > restream:
                self.cgi(mode='startstream', value=str(self.port))
                t_rs = time.time()

    def __next__(self):
        deadline = time.time() + self.IDLE_TIMEOUT
        while True:
            if self._should_stop():
                raise StopIteration
            try:
                d, addr = self.sock.recvfrom(0x10000)
            except socket.timeout:
                if time.time() > deadline:
                    raise OSError('no Wi-Fi live view data from the camera for %.0f s (is live view streaming?)'
                                  % self.IDLE_TIMEOUT)
                continue
            except OSError:
                if self._should_stop():
                    raise StopIteration
                raise
            if not isinstance(addr, tuple) or not addr or addr[0] != self.ip:
                continue                                    # ignore datagrams from other hosts on the network
            p = parse_lumix_udp(d)
            if p is None:
                continue
            idx, more, pay, info = p
            if idx == 0:
                self.parts, self.info, self.expect = [pay], info, 1
            elif idx == self.expect and self.parts:
                self.parts.append(pay)
                self.expect += 1
            else:
                self.parts, self.info, self.expect = [], 0, 0   # lost fragment: drop the frame
                continue
            if len(self.parts) > self.MAX_FRAGMENTS or sum(len(x) for x in self.parts) > self.MAX_FRAME_BYTES:
                self.parts, self.info, self.expect = [], 0, 0   # hostile/broken fragment chain: reset
                continue
            if more:
                continue
            blob = b''.join(self.parts)
            self.parts = []
            if self.info > len(blob):
                continue
            j = blob[self.info:] if blob[self.info:self.info + 2] == b'\xff\xd8' else blob[max(0, blob.find(b'\xff\xd8')):]
            if j[:2] != b'\xff\xd8':
                continue
            self.n += 1
            dm = jpeg_dims(j) or (0, 0)
            return Frame('jpeg', dm[0], dm[1], j, self.n)

    def close(self):
        self.alive = False
        self.stop.set()
        log('stopstream:', self.cgi(mode='stopstream'))
        try:
            self.sock.close()
        except OSError:
            pass
        th = getattr(self, 'keep', None)
        if th is not None and th is not threading.current_thread():
            th.join(2.0)


# ------------------------------------------------------------------------------------------------ sinks
def _IOC(d, t, nr, size):
    return (d << 30) | (size << 16) | (ord(t) << 8) | nr


class v4l2_pix_format(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint32) for n in
                'width height pixelformat field bytesperline sizeimage colorspace priv flags ycbcr_enc quantization xfer_func'.split()]


class _v4l2_fmt_u(ctypes.Union):
    _fields_ = [('pix', v4l2_pix_format), ('raw', ctypes.c_uint8 * 200), ('_align', ctypes.c_void_p)]


class v4l2_format(ctypes.Structure):
    _fields_ = [('type', ctypes.c_uint32), ('fmt', _v4l2_fmt_u)]


class v4l2_capability(ctypes.Structure):
    _fields_ = [('driver', ctypes.c_char * 16), ('card', ctypes.c_char * 32), ('bus_info', ctypes.c_char * 32),
                ('version', ctypes.c_uint32), ('capabilities', ctypes.c_uint32), ('device_caps', ctypes.c_uint32),
                ('reserved', ctypes.c_uint32 * 3)]


VIDIOC_QUERYCAP = _IOC(2, 'V', 0, ctypes.sizeof(v4l2_capability))
VIDIOC_S_FMT = _IOC(3, 'V', 5, ctypes.sizeof(v4l2_format))
V4L2_BUF_TYPE_VIDEO_OUTPUT, V4L2_FIELD_NONE = 2, 1
FOURCC = lambda s: struct.unpack('<I', s.encode())[0]


class V4L2Sink:
    """Native v4l2loopback writer: S_FMT on the OUTPUT queue, then write() one frame per call."""

    def __init__(self, dev, w, h, mjpeg=False, limited=True, swap_uv=False, raw_limited=False, allow_non_loopback=False):
        if w <= 0 or h <= 0 or (not mjpeg and w & 1):
            raise ValueError('v4l2 sink needs positive dimensions and an even width for YUYV (got %dx%d)' % (w, h))
        self.dev, self.w, self.h, self.mjpeg, self.limited, self.swap, self.raw_limited = dev, w, h, mjpeg, limited, swap_uv, raw_limited
        self.fd = None
        fd = os.open(dev, os.O_RDWR)
        try:
            cap = v4l2_capability()
            fcntl.ioctl(fd, VIDIOC_QUERYCAP, cap)
            if b'loopback' not in cap.driver.lower() and b'loopback' not in cap.card.lower():
                if not allow_non_loopback:
                    raise OSError('%s is %r/%r, not v4l2loopback' % (dev, cap.driver, cap.card))
                log('warning: %s is %r/%r, not v4l2loopback' % (dev, cap.driver, cap.card))
            f = v4l2_format()
            f.type = V4L2_BUF_TYPE_VIDEO_OUTPUT
            p = f.fmt.pix
            p.width, p.height, p.field = w, h, V4L2_FIELD_NONE
            if mjpeg:
                p.pixelformat, p.bytesperline, p.sizeimage, p.colorspace = FOURCC('MJPG'), 0, w * h * 2, 7  # JPEG
            else:
                p.pixelformat, p.bytesperline, p.sizeimage, p.colorspace = FOURCC('YUYV'), w * 2, w * h * 2, 8  # sRGB
            fcntl.ioctl(fd, VIDIOC_S_FMT, f)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        self.fd = fd
        log('%s: %dx%d %s' % (dev, f.fmt.pix.width, f.fmt.pix.height, 'MJPG' if mjpeg else 'YUYV'))

    def write(self, fr):
        if self.mjpeg:
            if fr.fmt != 'jpeg':
                raise FrameDataError('MJPG v4l2 sink needs JPEG frames, got %s' % fr.fmt)
            _write_all(self.fd, fr.data)
            return
        try:
            if fr.fmt == 'jpeg':
                b = jpeg_to_yuyv(fr.data, self.w, self.h, self.limited)
            elif fr.fmt == 'nv16':
                if (fr.w, fr.h) != (self.w, self.h):
                    raise FrameDataError('raw NV16 frame %dx%d does not match v4l2 sink %dx%d' %
                                         (fr.w, fr.h, self.w, self.h))
                b = nv16_to_yuyv(fr.data, fr.w, fr.h, fr.stride, self.swap, self.raw_limited)
            elif fr.fmt == 'yuyv':
                if (fr.w, fr.h) != (self.w, self.h):
                    raise FrameDataError('raw YUYV frame %dx%d does not match v4l2 sink %dx%d' %
                                         (fr.w, fr.h, self.w, self.h))
                if len(fr.data) != self.w * self.h * 2:
                    raise FrameDataError('YUYV frame is %d bytes, expected %d' % (len(fr.data), self.w * self.h * 2))
                b = fr.data
            else:
                raise FrameDataError('unsupported frame format %s' % fr.fmt)
            if len(b) != self.w * self.h * 2:
                raise FrameDataError('converted frame is %d bytes, expected %d' % (len(b), self.w * self.h * 2))
        except FrameDataError:
            raise
        except Exception as e:                             # bad JPEG / conversion: skip this frame, keep the sink
            raise FrameDataError(str(e)) from e
        _write_all(self.fd, b)

    def close(self):
        os.close(self.fd)


def _write_all(fd, data):
    """os.write until every byte is written: v4l2loopback accepts short writes, and EINTR must be retried."""
    view = memoryview(data)
    while view:
        try:
            n = os.write(fd, view)
        except InterruptedError:
            continue
        if n <= 0:
            raise OSError('short write to the video device')
        view = view[n:]


class FfmpegSink:
    def __init__(self, out_args, fps=30, extra_in=None):
        self.out_args, self.fps, self.p, self.kind = out_args, fps, None, None

    def _start(self, fr):
        if fr.fmt == 'jpeg':
            inp = ['-f', 'mjpeg', '-framerate', str(self.fps), '-i', '-']
            self.kind = 'jpeg'
        elif fr.fmt == 'nv16':
            inp = ['-f', 'rawvideo', '-pix_fmt', 'nv16', '-video_size', '%dx%d' % (fr.stride, fr.h),
                   '-framerate', str(self.fps), '-i', '-', '-vf', 'crop=%d:%d:0:0' % (fr.w, fr.h)]
            self.kind = 'nv16'
        else:
            inp = ['-f', 'rawvideo', '-pix_fmt', 'yuyv422', '-video_size', '%dx%d' % (fr.w, fr.h),
                   '-framerate', str(self.fps), '-i', '-']
            self.kind = 'yuyv'
        cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-flags', 'low_delay'] + inp + \
              ['-fps_mode', 'passthrough', '-pix_fmt', 'yuyv422'] + self.out_args
        log('ffmpeg:', ' '.join(cmd))
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE)

    def write(self, fr):
        if self.p is None:
            self._start(fr)
        self.p.stdin.write(fr.data)
        self.p.stdin.flush()

    def close(self):
        p, self.p = self.p, None
        if p is None:
            return
        try:
            if p.stdin is not None:
                p.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                p.terminate()
            except OSError:
                pass
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    p.kill()
                except OSError:
                    pass
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass


class FileSink:
    def __init__(self, path):
        self.f = open(path, 'wb')

    def write(self, fr):
        self.f.write(fr.data)

    def close(self):
        self.f.close()


def _is_loopback_host(host):
    h = str(host).strip('[]')
    if h.lower() == 'localhost':
        return True
    try:
        import ipaddress
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _host_header_ok(value):
    """A loopback-bound stream accepts only localhost / loopback IP Host headers (DNS-rebinding guard)."""
    if not value:
        return False
    try:
        parts = urllib.parse.urlsplit('//' + value.strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return False
    if not host or parts.path or parts.query or parts.fragment:
        return False
    return _is_loopback_host(host)


class HttpMjpegSink:
    """multipart/x-mixed-replace MJPEG server (http://HOST:PORT/) - for OBS 'Media Source'/browser on any OS, e.g. to
    feed OBS Virtual Camera on Windows/macOS. Non-JPEG frames are JPEG-encoded with Pillow. Loopback only by default;
    a non-loopback address needs allow_external=True and a token (checked as ?token=... or the X-Gx80-Token header)."""

    def __init__(self, port, host='127.0.0.1', token=None, allow_external=False, request_timeout=10.0):
        import http.server, socketserver
        if not _is_loopback_host(host):
            if not allow_external:
                raise ValueError('refusing to serve the camera stream on non-loopback address %s' % host)
            if not token:
                raise ValueError('a token is required for a non-loopback MJPEG server')
        self.token = token or None
        self._token_b = self.token.encode('utf-8') if self.token else None
        self._loopback = _is_loopback_host(host)
        self.cond, self.jpeg, self.n, self.closed = threading.Condition(), None, 0, False
        sink = self

        class Hd(http.server.BaseHTTPRequestHandler):
            timeout = request_timeout                      # set before the request line is read (slow clients)

            def do_GET(s):
                parts = urllib.parse.urlsplit(s.path)
                path = parts.path
                if sink._loopback and not _host_header_ok(s.headers.get('Host', '')):
                    s.send_response(403)
                    s.send_header('Content-Length', '0')
                    s.end_headers()
                    return
                if sink.token:
                    tok = urllib.parse.parse_qs(parts.query).get('token', [''])[0] or s.headers.get('X-Gx80-Token', '')
                    if not hmac.compare_digest(tok.encode('utf-8', 'replace'), sink._token_b):
                        s.send_response(403)
                        s.send_header('Content-Length', '0')
                        s.end_headers()
                        return
                if path not in ('/', '/stream', '/stream.mjpeg'):
                    s.send_response(204 if path == '/favicon.ico' else 404)
                    s.send_header('Content-Length', '0')
                    s.end_headers()
                    return
                try:
                    s.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    s.connection.settimeout(5.0)
                except OSError:
                    pass
                s.send_response(200)
                s.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=gx80frame')
                s.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
                s.send_header('Pragma', 'no-cache')
                s.send_header('Connection', 'close')
                s.end_headers()
                last = -1
                try:
                    while not sink.closed:
                        with sink.cond:
                            sink.cond.wait_for(lambda: sink.n != last or sink.closed, timeout=5)
                            if sink.closed:
                                break
                            j, last = sink.jpeg, sink.n
                        if j is None:
                            continue
                        s.wfile.write(b'--gx80frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n' % len(j) + j + b'\r\n')
                        s.wfile.flush()
                except OSError:
                    pass

            def log_message(s, *a):
                pass

        class Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            address_family = socket.AF_INET6 if ':' in host else socket.AF_INET
        self.srv = Srv((host, port), Hd)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        log('MJPEG over HTTP on http://%s:%d/' % (host, self.srv.server_address[1]))

    def write(self, fr):
        if fr.fmt == 'jpeg':
            j = fr.data
        else:
            try:
                if fr.fmt == 'nv16':
                    j = yuyv_to_jpeg(nv16_to_yuyv(fr.data, fr.w, fr.h, fr.stride), fr.w, fr.h)
                elif fr.fmt == 'yuyv':
                    j = yuyv_to_jpeg(fr.data, fr.w, fr.h)
                else:
                    raise FrameDataError(fr.fmt)
            except FrameDataError:
                raise
            except Exception as e:                     # bad frame data: skip it, the stream server stays up
                raise FrameDataError(str(e)) from e
        with self.cond:
            self.jpeg, self.n = j, self.n + 1
            self.cond.notify_all()

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()
        self.srv.shutdown()
        self.srv.server_close()                             # free the port for the next start


class NullSink:
    def write(self, fr):
        pass

    def close(self):
        pass


# ------------------------------------------------------------------------------------------------ main loop
def run(src, sink, max_frames=0, stats_every=2.0, max_seconds=0.0):
    n, nb, t0 = 0, 0, time.time()
    tl, nl, nn, nnl = t0, 0, 0, 0
    lat_cam, lat_pc, nlat = 0.0, 0.0, 0
    caught = False
    try:
        for fr in src:
            sink.write(fr)
            n += 1
            if not getattr(fr, 'rep', False):
                nn += 1
                nb += len(fr.data)
                if getattr(fr, 'age', None) is not None:
                    lat_cam += fr.age
                    lat_pc += (time.time() - fr.t) * 1000.0
                    nlat += 1
            now = time.time()
            if now - tl >= stats_every:
                log('camera %.1f new fps, output %.1f fps, %.0f KiB/frame, %dx%d %s (%d new / %d out)' % (
                    (nn - nnl) / (now - tl), (n - nl) / (now - tl), nb / max(1, nn) / 1024, fr.w, fr.h, fr.fmt, nn, n)
                    + (' | latency: encode %s ms, camera->PC %.0f ms, PC %.0f ms' % (
                        getattr(src, 'enc_ms', '?'), lat_cam / nlat, lat_pc / nlat) if nlat else '')
                    + ('' if not getattr(src, 'stats', None) else ' %s' % src.stats))
                tl, nl, nnl = now, n, nn
                lat_cam, lat_pc, nlat = 0.0, 0.0, 0
            if max_frames and n >= max_frames:
                break
            if max_seconds and now - t0 >= max_seconds:
                break
    except KeyboardInterrupt:
        caught = True
    except BaseException:
        caught = True
        raise
    finally:
        cleanup = []
        for obj, label in ((src, 'source'), (sink, 'sink')):
            try:
                obj.close()
            except Exception as e:
                log('%s close failed:' % label, e)
                if not caught:
                    cleanup.append(e)
        if cleanup:
            raise cleanup[0]
    dt = time.time() - t0
    log('done: %d frames in %.1f s (%.1f fps)' % (n, dt, n / dt if dt else 0))
    return n


def make_source(args):
    s = args.source
    if s == 'test':
        return TestSource(args.width, args.height, args.fps, 'yuyv' if args.test_yuyv else 'jpeg')
    if s.startswith('file:'):
        return MjpegFileSource(s[5:], args.fps, args.loop)
    if s in ('-', 'pipe'):
        return MjpegFileSource('-', args.fps)
    if s == 'usb':
        return UsbSource(args)
    if s.startswith('wifi'):
        ip = s.split(':', 1)[1] if ':' in s else '192.168.54.1'
        return WifiSource(ip, args.udp_port, restream=args.restream, size=args.wifi_size,
                          stop_evt=getattr(args, 'stop_evt', None))
    raise SystemExit('unknown source ' + s)


def make_sink(args, first):
    s = args.sink
    if s == 'v4l2':
        if args.v4l2_mjpeg and first.fmt != 'jpeg':
            raise SystemExit('--v4l2-mjpeg needs a JPEG source (got %s)' % first.fmt)
        w, h = (args.out_width or first.w or args.width), (args.out_height or first.h or args.height)
        if first.fmt in ('nv16', 'yuyv') and (w, h) != (first.w, first.h):
            raise SystemExit('--out-width/--out-height are only supported for JPEG sources (got %dx%d frame)'
                             % (first.w, first.h))
        return V4L2Sink(args.device, w, h, args.v4l2_mjpeg, not args.full_range, args.swap_uv, args.raw_limited,
                        allow_non_loopback=getattr(args, 'allow_non_loopback_sink', False))
    if s == 'ffmpeg':
        out = args.ffmpeg_out.split() if args.ffmpeg_out else ['-f', 'v4l2', args.device]
        return FfmpegSink(out, args.fps)
    if s.startswith('file:'):
        return FileSink(s[5:])
    if s == 'null':
        return NullSink()
    if s.startswith('http'):
        host, port = parse_http_sink(s)
        return HttpMjpegSink(port, host, token=getattr(args, 'http_token', '') or None,
                             allow_external=getattr(args, 'http_allow_external', False))
    raise SystemExit('unknown sink ' + s)


def parse_http_sink(spec):
    """'http[:[HOST:]PORT]' -> (host, port); an IPv6 host is written in brackets, e.g. http:[::1]:8080."""
    rest = spec[4:]
    host, port = '127.0.0.1', 8080
    if not rest:
        return host, port
    if not rest.startswith(':'):
        raise SystemExit('bad http sink %r (use http[:[HOST:]PORT])' % spec)
    rest = rest[1:]
    if rest.startswith('['):
        end = rest.find(']')
        if end < 0:
            raise SystemExit('bad http sink %r (missing ])' % spec)
        host, tail = rest[1:end], rest[end + 1:]
        if tail and not tail.startswith(':'):
            raise SystemExit('bad http sink %r (use http:[HOST]:PORT)' % spec)
        port_s = tail[1:] if tail else ''
    elif ':' in rest:
        host, port_s = rest.rsplit(':', 1)
        if ':' in host:
            raise SystemExit('bad http sink %r (write an IPv6 host in brackets, e.g. http:[::1]:8080)' % spec)
    else:
        port_s = rest
    if not host:
        raise SystemExit('bad http sink %r (empty host)' % spec)
    if port_s:
        try:
            port = int(port_s)
        except ValueError:
            raise SystemExit('bad http sink port in %r' % spec)
        if not 0 <= port <= 65535:
            raise SystemExit('bad http sink port %r (0..65535)' % port_s)
    return host, port


def parse_regions(spec):
    return [(n, int(a, 0), int(l, 0)) for n, a, l in (r.split(':') for r in spec.split(','))] if spec else None


class _ProbeAt(Source):
    """pass frames through; take one display-state probe `at` seconds after start (same USB transport)"""
    def __init__(self, src, label, at, regions=None):
        self.src, self.label, self.at, self.t0, self.done, self.regions = src, label, at, time.time(), False, regions

    def __next__(self):
        if not self.done and time.time() - self.t0 >= self.at:
            self.done = True
            if getattr(self.src, 'th', None) is not None:
                self.src.request_probe(self.label, self.regions)    # taken by the USB reader thread
            else:
                probe_save(self.src.tr, self.label)
                if self.regions:
                    probe_save(self.src.tr, self.label + '_big', self.regions)
        return next(self.src)

    def close(self):
        self.src.close()

    @property
    def stats(self):
        return getattr(self.src, 'stats', None)

    @property
    def enc_ms(self):
        return getattr(self.src, 'enc_ms', '?')


class _Peek(Source):
    def __init__(self, first, src):
        self.first, self.src = first, src

    def __next__(self):
        if self.first is not None:
            f, self.first = self.first, None
            return f
        return next(self.src)

    def close(self):
        self.src.close()

    @property
    def stats(self):
        return getattr(self.src, 'stats', None)

    @property
    def enc_ms(self):
        return getattr(self.src, 'enc_ms', '?')


# ---------------------------------------------------------------- read-only display-state probe (HDMI investigation)
PROBE_REGIONS = [  # (name, address, length): all RAM, read with E2 only
    ('disp_objs', 0x0206adc8, 0x3a4), ('wrappers', 0x02041d90, 0x130), ('lvmgr', 0x01d7c8c0, 0x50),
    ('enc_lvc', 0x01d7c910, 0x70), ('monw', 0x01d761a4, 0x40), ('avio_tv', 0x01d76244, 0x60),
    ('disp_ptrs', 0x01d766ac, 0x60), ('monw_shadow', 0x01d9aa2c, 0x40), ('capflags', 0x01d7d2c4, 0x20),
    ('dispflags', 0x01d7d044, 0x10), ('memmode', 0x03c5b1f0, 0x10), ('memblk_list', 0x03df9670, 0x100),
    ('eep_tvfmt', 0x00051e00, 0x80)]


def probe_read(tr, regions=None):
    return {name: (a, tr.read(a, n)) for name, a, n in (regions or PROBE_REGIONS)}


def probe_summary(rg):
    out = []
    d = rg['disp_objs'][1]
    for name, off in (('LCD', 0), ('TV', 0x1a4)):
        o = lambda x: struct.unpack_from('<I', d, off + x)[0]
        b = lambda x: d[off + x]
        h16 = lambda x: struct.unpack_from('<4H', d, off + x)
        out.append('%s obj %#x: index %d active %d mode %d spec {%08x aspect %s size %s type %d} virtual %s cfg w/h %s '
                   'clip %d configured %d capturing %d last capture rect %s' %
                   (name, 0x0206adc8 + off, o(8), b(0x153), o(0x118), o(0xc), '%d:%d' % h16(0x10)[:2],
                    '%dx%d' % h16(0x14)[:2], o(0x18), h16(0x11c), '%dx%d' % h16(0x13c)[:2], b(0x140), b(0x151), b(0x152),
                    struct.unpack_from('<hhHH', d, off + 0x144)))
        for i in range(2):                          # the capture clip walks layers 0 and 1 (0x30e12a)
            L = off + 0x20 + 0x40 * i
            f = struct.unpack_from('<8I', d, L)
            out.append('  layer %d: en %d/%d fmt %d Y %08x C %08x stride %d src %dx%d at %s shown %dx%d' %
                       (i, d[L + 0x35], d[L + 0x34], f[0], f[2], f[4], f[5], f[7] & 0xffff, f[7] >> 16,
                        struct.unpack_from('<hh', d, L + 0x20), struct.unpack_from('<H', d, L + 0x28)[0],
                        struct.unpack_from('<H', d, L + 0x2a)[0]))
    w = rg['wrappers'][1]
    for name, off in (('LCD wrapper', 0), ('TV wrapper', 0x94)):
        out.append('%s %#x: type %d disp %08x flags %s size %s kind(+0x48) %d' %
                   (name, 0x02041d90 + off, struct.unpack_from('<I', w, off + 4)[0], struct.unpack_from('<I', w, off + 8)[0],
                    w[off + 0xc:off + 0x10].hex(), '%dx%d' % struct.unpack_from('<HH', w, off + 0x14),
                    struct.unpack_from('<I', w, off + 0x48)[0]))
    m = rg['monw'][1]
    out.append('MONW state %d fmt %d trans %d prohib %d | memory mode %#x | avio_tv %s | disp_ptrs+0x18 %s' %
               (struct.unpack_from('<I', m, 8)[0], struct.unpack_from('<I', m, 0xc)[0], struct.unpack_from('<I', m, 0x10)[0],
                struct.unpack_from('<I', m, 0x18)[0], struct.unpack_from('<I', rg['memmode'][1], 4)[0],
                rg['avio_tv'][1][:0x30].hex(), rg['disp_ptrs'][1][0x18:0x30].hex()))
    return '\n'.join(out)


def _dump_dir():
    d = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'dumps'))
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except OSError:
        alt = os.path.join(tempfile.gettempdir(), 'nova-webcam-dumps')
        os.makedirs(alt, exist_ok=True)
        log('dumps folder %s is not writable; using %s' % (d, alt))
        return alt


def _dump_path(name):
    return os.path.join(_dump_dir(), name)


def probe_save(tr, label, regions=None):
    import json
    rg = probe_read(tr, regions)
    path = _dump_path('ucam_probe_%s.json' % label)
    for n, (a, b) in rg.items():                     # raw copies too (big regions are diffed as .bin)
        with open(path[:-5] + '_%s_%08x.bin' % (n, a), 'wb') as fo:
            fo.write(b)
    with open(path, 'w') as f:
        json.dump({'label': label, 'time': time.time(),
                   'regions': {n: ['%#x' % a, b.hex()] for n, (a, b) in rg.items() if len(b) <= 0x10000}}, f, indent=1)
    log('probe %s saved to %s\n%s' % (label, path, probe_summary(rg) if regions is None else ''))
    return path


def probe_diff(pa, pb):
    import json
    with open(pa) as fa, open(pb) as fb:
        A, B = json.load(fa)['regions'], json.load(fb)['regions']
    for n in A:
        a0 = int(A[n][0], 16)
        x, y = bytes.fromhex(A[n][1]), bytes.fromhex(B[n][1])
        for i in range(0, min(len(x), len(y)) & ~3, 4):
            if x[i:i + 4] != y[i:i + 4]:
                print('%-12s %08x (+%#05x): %s -> %s' % (n, a0 + i, i, x[i:i + 4][::-1].hex(), y[i:i + 4][::-1].hex()))
    return 0


def capwin_scan(args, dwell=2.0):
    """v5 diagnostic: with the stream started (e.g. --tv-hd), try capture windows on the firmware's layer and count
    capture completions accepted (ok) / dropped (fail) and encoded frames per window. Saves one JPEG per window."""
    args.stop_on_exit = True                         # the diagnostic must not leave the camera stream running
    args.reader_thread = False                       # the scan uses USB from this thread only (no reader thread)
    src = UsbSource(args)
    try:
        r = src.ring
        t0 = time.time()
        while time.time() - t0 < 14:                    # --tv-hd: wait until the capture runs on the HD layer
            h = r.hdr()
            if h.state != 1:
                raise UsbError('stream not running (state %d, last_err %d)' % (h.state, h.last_err))
            if h.cap_wh and (not getattr(args, 'tv_hd', False) or (h.src_info >> 17) & 1):
                break
            time.sleep(0.2)
        time.sleep(1.0)
        h = r.hdr()
        X, Y = struct.unpack('<hh', struct.pack('<I', h.cap_xy))
        W, H = h.cap_wh & 0xffff, h.cap_wh >> 16
        log('layer capture rect %dx%d at %d,%d | %s' % (W, H, X, Y, h.diag2()))
        a8 = lambda v: max(0, min(255, v // 8))
        wins = [('layer (clip on)', None), ('full layer, clip off', (X, Y, W, H)), ('640x480', (X, Y, 640, 480)),
                ('720x480', (X, Y, 720, 480)), ('720 wide, full h', (X, Y, 720, H)), ('full w, 480 h', (X, Y, W, 480)),
                ('full w, h-16', (X, Y, W, H - 16)), ('full w, h-32 at y+8', (X, Y + 8, W, H - 32)),
                ('1024 wide, 576 h', (X, Y, min(W, 1024), min(H, 576))), ('at 0,0 640x480', (0, 0, 640, 480))]
        res = []
        for i, (name, wnd) in enumerate(wins):
            arg = 0 if wnd is None else a8(wnd[0]) | a8(wnd[1]) << 8 | a8(wnd[2]) << 16 | a8(wnd[3]) << 24
            rc = r.command(4, arg)
            time.sleep(0.3)
            h0 = r.hdr()
            time.sleep(dwell)
            h1 = r.hdr()
            ok, fail, prod = h1.lst_ok - h0.lst_ok, h1.lst_fail - h0.lst_fail, h1.produced - h0.produced
            jw = ''
            if prod and h1.latest < h1.nslots:
                seq, ln, ad, _ = h1.slots[h1.latest]
                j = src.tr.read(ad, ln)
                d = jpeg_dims(j)
                jw = '%dx%d' % d if d else '?'
                out = _dump_path('ucam_capwin_%d.jpg' % i)
                with open(out, 'wb') as fo:
                    fo.write(j)
            line = '%-22s rc %d: completions ok %3d fail %3d, encoded %3d %s (last capture %dx%d)' % (
                name, rc, ok, fail, prod, jw, h1.lst_wh & 0xffff, h1.lst_wh >> 16)
            log(line)
            res.append(line)
            if h1.state != 1:
                log('stream ended (state %d)' % h1.state)
                break
        r.command(4, 0)
        log('summary:\n' + '\n'.join(res))
    finally:
        src.close()
    return 0


def e2_bench(total, addr=0x800000, chunks=(16384, 65536, 131072, 262144)):
    """read-only E2 throughput test: `total` bytes from `addr` (NOVA's own image) per chunk size"""
    total = max(512, total & ~511)
    u = LibUsb()
    try:
        u.open()
        for c in chunks:
            tr = E2Transport(u, chunk=c)
            try:
                tr.read(0x40000, 512)                       # warm-up (prefix detection)
                t0 = time.time()
                tr.read(addr, total)
                dt = time.time() - t0
                log('E2 chunk %6d: %d bytes in %.3f s = %.2f MB/s, %.2f ms per call (%d calls)'
                    % (c, total, dt, total / dt / 1e6, dt * 1000 / max(1, tr.calls - 1), tr.calls - 1))
            except UsbError as e:
                log('E2 chunk %6d: FAILED (%s)' % (c, e))
                u.clear_halt(0x82)
                u.clear_halt(0x01)
        for res, size in (('640x480 MJPEG', 24e3), ('1280x720 MJPEG', 115e3), ('1920x1080 MJPEG', 165e3),
                          ('1280x720 raw NV16', 1408 * 720 * 2), ('1920x1080 raw NV16', 2176 * 1080 * 2)):
            log('needed for %-20s at 30 fps: %6.1f MB/s' % (res, size * 30 / 1e6))
    finally:
        u.close()
    return 0


def _positive_float(s):
    try:
        v = float(s)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError('invalid number: %r' % s)
    if not math.isfinite(v) or v <= 0:
        raise argparse.ArgumentTypeError('must be a positive number')
    return v


def _nonneg_float(s):
    try:
        v = float(s)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError('invalid number: %r' % s)
    if not math.isfinite(v) or v < 0:
        raise argparse.ArgumentTypeError('must be a non-negative number')
    return v


def _nonneg_int(s):
    try:
        v = int(s)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError('invalid integer: %r' % s)
    if v < 0:
        raise argparse.ArgumentTypeError('must not be negative')
    return v


def _positive_even_int(s):
    try:
        v = int(s)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError('invalid integer: %r' % s)
    if v <= 0 or v & 1:
        raise argparse.ArgumentTypeError('must be a positive even integer')
    return v


def _even_or_zero_int(s):
    try:
        v = int(s)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError('invalid integer: %r' % s)
    if v < 0 or v & 1:
        raise argparse.ArgumentTypeError('must be zero or a positive even integer')
    return v


def _chunk_size(s):
    try:
        v = int(s, 0)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError('invalid integer: %r' % s)
    if v <= 0 or v % 512:
        raise argparse.ArgumentTypeError('must be a positive multiple of 512')
    return v


def build_parser():
    """The command-line parser; front ends (dist/webcam) call build_parser().parse_args([...]) to get the options
    object that UsbSource / make_source / make_sink expect."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--source', default='test')
    ap.add_argument('--sink', default='v4l2')
    ap.add_argument('--device', default='/dev/video10')
    ap.add_argument('--fps', type=_positive_float, default=30)
    ap.add_argument('--width', type=_positive_even_int, default=640)
    ap.add_argument('--height', type=_positive_even_int, default=480)
    ap.add_argument('--out-width', type=_even_or_zero_int, default=0, help='v4l2 sink size for JPEG sources (default: source size)')
    ap.add_argument('--out-height', type=_even_or_zero_int, default=0)
    ap.add_argument('--frames', type=_nonneg_int, default=0, help='stop after N frames')
    ap.add_argument('--loop', action='store_true', help='file source: loop')
    ap.add_argument('--test-yuyv', action='store_true')
    ap.add_argument('--v4l2-mjpeg', action='store_true', help='v4l2 sink: pass JPEGs through as MJPG (no decode)')
    ap.add_argument('--full-range', action='store_true', help='v4l2 sink: keep JPEG full-range YCbCr (default: limited)')
    ap.add_argument('--swap-uv', action='store_true', help='raw NV16 frames: chroma order Cr,Cb (unverified order)')
    ap.add_argument('--raw-limited', action='store_true', help='raw NV16 frames are full range: compress to limited')
    ap.add_argument('--ffmpeg-out', default='', help='ffmpeg output args (default: -f v4l2 DEVICE)')
    # usb
    ap.add_argument('--hdr', type=lambda s: int(s, 0), default=None, help='usbcam header address (default: scan)')
    ap.add_argument('--start', choices=('mjpeg', 'raw'), help='usb: start the camera-side stream via the mailbox')
    ap.add_argument('--small', action='store_true', help=argparse.SUPPRESS)   # removed (b25): refused
    ap.add_argument('--res', default='', help='usb mjpeg: output size, one of %s (default %s)'
                    % (', '.join(USB_SIZES), USB_SIZE_DEFAULT))
    ap.add_argument('--budget', type=lambda s: int(s, 0), default=0, help='usb mjpeg: JPEG size budget (bytes, 0 = default '
                    'for the size; max 0x1f000)')
    ap.add_argument('--no-fallback', action='store_true', help='usb: accepted for compatibility; 1920x1080 has no smaller fallback')
    ap.add_argument('--fw-aspect', action='store_true', help='usb HD experiment: keep the firmware 4:3 monitor aspect')
    ap.add_argument('--monitor', choices=('auto', 'keep', 'hd'), default='auto',
                    help='usb HD experiment: keep = keep the firmware\'s 640x480 start and resize the encoder afterwards; '
                         'hd = virtual monitor of the requested size')
    ap.add_argument('--tv-hd', action='store_true', help='usb HD (v4): switch the TV output to a 1080p output like an '
                    'HDMI hot-plug (no cable needed), capture its genuine layer; restored on stop')
    ap.add_argument('--capwin-scan', action='store_true', help='usb diagnostic (v5): after start, try capture windows on '
                    'the layer and report accepted/dropped captures per window, then stop')
    ap.add_argument('--tv-cond', action='store_true', help='(default now) raise the camera-mode condition of a real HDMI '
                    'attach: 4K sensor readout -> genuine HD picture; cleared on stop')
    ap.add_argument('--no-attach', action='store_true', help='HD: plain ChangeVFmt instead of the HDMI manager attach (previous method)')
    ap.add_argument('--no-tv-cond', action='store_true', help='--layer-jpeg experiment without that condition (soft picture)')
    ap.add_argument('--hud-order', choices=('abgr', 'argb', 'rgba', 'bgra'), default='abgr', help='HUD: byte order of '
                    'the TV (HDMI) OSD surface in memory (abgr = b38fmt finding: alpha first, straight alpha)')
    ap.add_argument('--hud-addr', type=lambda v: int(v, 0), default=0, help='HUD experiment: read the TV OSD buffer at this '
                    'address instead of the +0x10 buffer (never 0x06014d00: that stalls the camera)')
    ap.add_argument('--hud-dump', default='', help='HUD: save the first complete raw TV OSD surface to this file')
    ap.add_argument('--hud-source', choices=('auto', 'tv', 'lcd'), default='auto', help='HUD: auto = the HDMI HUD (TV OSD) '
                    'in the HD modes, the rear-screen HUD otherwise')
    ap.add_argument('--hud', choices=('camera', 'on', 'off'), default='camera', help='EXPERIMENTAL camera HUD in the picture '
                    '(may stop the camera\'s stream after ~20 s; off = the stable mode): camera = '
                    'follow the NOVA option "Webcam: camera HUD (experimental)", Off by default (default), on / off = override')
    ap.add_argument('--rec-exp', default='', help='recording experiments: "allow" encode during recording, a number = '
                    'min ms between frames while recording, "small" = buffers outside the R1 work area (lower quality), '
                    'plus nojobs, cap, noref and nogate')
    ap.add_argument('--no-keepalive', action='store_true', help='experiment: never write the keep-alive (the camera then keeps '
                    'streaming after the PC exits; end it with --stop-stream)')
    ap.add_argument('--r1scan', default='', metavar='LABEL', help='one-shot read-only: map which 64 KiB blocks of the R1 work '
                    'area (0x08000000..0x10000000) are zero / static / changing (two reads 1 s apart) -> dumps/r1scan_LABEL.txt')
    ap.add_argument('--stop-stream', action='store_true', help='one-shot: stop the stream running on the camera, then exit')
    ap.add_argument('--use-real-tv', action='store_true', help='usb (v6, HDMI monitor attached): encode the genuine HDMI TV '
                    'layer (the monitor must be 1920x1080); the camera does not touch the TV configuration')
    ap.add_argument('--layer-jpeg', action='store_true', help='usb (v6): the camera JPEG-encodes the genuine HD TV layer '
                    'from memory (no MONW capture); implies --tv-hd')
    ap.add_argument('--force-tv', action='store_true', help='usb HDMI test: capture the TV object even while HDMI is active '
                    '(UCAM_F_FORCE_TV)')
    ap.add_argument('--probe', metavar='LABEL', default='', help='usb: read-only dump of the display state to '
                    'dumps/ucam_probe_LABEL.json (+ summary), then exit; with --start: snapshot during the stream (--probe-at)')
    ap.add_argument('--regions', default='', help='with --probe (no --start): dump these regions instead, '
                    'NAME:ADDR:LEN[,...] (read-only), for setting diffs')
    ap.add_argument('--probe-at', type=_nonneg_float, default=4.0, help='with --start and --probe: seconds after start (default 4)')
    ap.add_argument('--probe-diff', nargs=2, metavar=('A.json', 'B.json'), help='print the words that differ, then exit')
    ap.add_argument('--frame-timeout', type=_nonneg_float, default=5.0, help='usb: give up when no frame arrives for N s (0 = never)')
    ap.add_argument('--seconds', type=_nonneg_float, default=0.0, help='stop after N seconds (clean stop)')
    ap.add_argument('--bench', type=lambda s: int(s, 0), default=0, metavar='BYTES',
                    help='usb: read BYTES from NOVA\'s image (0x800000, read-only) with E2 at several chunk sizes, print MB/s')
    ap.add_argument('--hd-timeout', type=_positive_float, default=6.0, help='usb HD: seconds to wait for the first frame (default 6)')
    ap.add_argument('--stop-on-exit', action='store_true')
    ap.add_argument('--chunk', type=_chunk_size, default=262144, help='usb: bytes per E2 transfer (multiple of 512; 256 KiB = fastest measured, 35.6 MB/s)')
    ap.add_argument('--e2-prefix', choices=('auto', '0', '1'), default='auto')
    # wifi
    ap.add_argument('--udp-port', type=int, default=49199)
    ap.add_argument('--wifi-size', choices=('vga', 'qvga', ''), default='vga', help="wifi: live view size ('' = leave)")
    ap.add_argument('--restream', type=_nonneg_float, default=0.0, help='wifi: resend startstream every N s (0 = never)')
    ap.add_argument('--allow-non-loopback-sink', action='store_true',
                    help='v4l2 sink: allow a device that is not v4l2loopback (dangerous)')
    ap.add_argument('--http-token', default='', help='http sink: require ?token=... (or X-Gx80-Token) on the stream')
    ap.add_argument('--http-allow-external', action='store_true',
                    help='http sink: allow a non-loopback host (needs --http-token)')
    ap.add_argument('--selftest', action='store_true', help='run the optional offline self-test module (gx80cam_selftest; '
                    'not included in this copy)')
    return ap


def _close_quietly(obj):
    try:
        obj.close()
    except Exception as e:
        log('close failed:', e)


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.selftest:
        try:
            import gx80cam_selftest
        except ImportError:
            log('ERROR: the offline self-test module (gx80cam_selftest) is not included with this copy.')
            log('Run the test suite from a source checkout: python3 -m unittest discover -s webcam/tests -t .')
            return 2
        return gx80cam_selftest.main()
    if args.bench:
        try:
            return e2_bench(args.bench)
        except Exception as e:
            log('ERROR:', e)
            return 2
    if getattr(args, 'capwin_scan', False):
        if not args.start:
            raise SystemExit('--capwin-scan needs --source usb --start mjpeg --res ...')
        try:
            return capwin_scan(args)
        except Exception as e:
            log('ERROR:', e)
            return 2
    if args.probe_diff:
        try:
            return probe_diff(*args.probe_diff)
        except Exception as e:
            log('ERROR:', e)
            return 2
    if getattr(args, 'r1scan', ''):                    # one-shot, read-only: which parts of the R1 work area change
        try:
            u = LibUsb()
            try:
                u.open()
                tr = E2Transport(u, chunk=args.chunk)
                blk, lo, hi = 0x10000, 0x08000000, 0x10000000
                def snap():
                    out = []
                    for a in range(lo, hi, 0x100000):
                        d = tr.read(a, 0x100000)
                        out += [hash(d[i:i + blk]) if any(d[i:i + blk]) else 0 for i in range(0, 0x100000, blk)]
                    return out
                s1 = snap()
                time.sleep(1.0)
                s2 = snap()
                lines, cur = [], None
                for i, (x, y) in enumerate(zip(s1, s2)):
                    st = 'changing' if x != y else ('static data' if x else 'zero')
                    a = lo + i * blk
                    if cur and cur[1] == st:
                        cur[2] = a + blk
                    else:
                        if cur: lines.append('%08x..%08x %s' % (cur[0], cur[2], cur[1]))
                        cur = [a, st, a + blk]
                lines.append('%08x..%08x %s' % (cur[0], cur[2], cur[1]))
                path = _dump_path('r1scan_%s.txt' % args.r1scan)
                with open(path, 'w') as fo:
                    fo.write('\n'.join(lines) + '\n')
                log('R1 scan saved to %s:\n%s' % (path, '\n'.join(l for l in lines if 'zero' not in l)))
            finally:
                u.close()
            return 0
        except Exception as e:
            log('ERROR:', e)
            return 2
    if getattr(args, 'stop_stream', False):             # one-shot: stop whatever stream runs on the camera
        try:
            u = LibUsb()
            try:
                u.open()
                tr = E2Transport(u, chunk=args.chunk)
                a = args.hdr if args.hdr is not None else Ring.locate(tr)
                if a is None:
                    log('ERROR: usbcam header not found in 0x800000..0x910000')
                    return 2
                r = Ring(tr, a)
                h = r.hdr()
                log('state before: %s | %s' % (h.diag(), h.diag2()))
                if h.state == 1:
                    log('stop ->', r.command(3))
                    t1 = time.time()
                    while r.hdr().state != 0 and time.time() - t1 < 4:
                        time.sleep(0.05)
                log('state after: %d' % r.hdr().state)
            finally:
                u.close()
            return 0
        except Exception as e:
            log('ERROR:', e)
            return 2
    if args.probe and not args.start:
        try:
            regions = parse_regions(args.regions)       # NAME:ADDR:LEN,... (read-only), e.g. settings:0x40000:0x8000
            u = LibUsb()
            try:
                u.open()
                probe_save(E2Transport(u, chunk=args.chunk), args.probe, regions)
            finally:
                u.close()
            return 0
        except Exception as e:
            log('ERROR:', e)
            return 2
    import signal
    try:                                            # `timeout`/kill -TERM: stop the camera stream cleanly
        signal.signal(signal.SIGTERM, lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    except (ValueError, AttributeError):
        pass
    if args.seconds and hasattr(signal, 'SIGALRM'):  # --seconds also ends runs that never get a frame (e.g. nojobs)
        try:
            signal.signal(signal.SIGALRM, lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
            signal.alarm(int(args.seconds) + 25)    # + time for the HD start (attach, first frame)
        except (ValueError, AttributeError, OverflowError):
            pass
    try:
        src = make_source(args)
    except Exception as e:
        log('ERROR:', e)
        return 2
    try:
        first = next(src)
    except StopIteration:
        _close_quietly(src)
        raise SystemExit('source produced no frames')
    except KeyboardInterrupt as e:
        log('interrupted', e)
        _close_quietly(src)
        return 2
    except Exception as e:
        log('ERROR:', e)
        _close_quietly(src)
        return 2
    if not first.w and first.fmt == 'jpeg':
        first.w, first.h = jpeg_dims(first.data) or (args.width, args.height)
    try:
        sink = make_sink(args, first)
    except SystemExit:
        _close_quietly(src)
        raise
    except Exception as e:
        log('ERROR:', e)
        _close_quietly(src)
        return 2
    if args.probe and isinstance(src, UsbSource):
        try:
            probe_regions = parse_regions(args.regions)
        except Exception as e:
            log('ERROR:', e)
            _close_quietly(sink)
            _close_quietly(src)
            return 2
        src = _ProbeAt(src, args.probe, args.probe_at, probe_regions)
    try:
        return 0 if run(_Peek(first, src), sink, args.frames, max_seconds=args.seconds) else 1
    except Exception as e:                           # run() has already closed the source and sink
        log('ERROR:', e)
        return 2


if __name__ == '__main__':
    sys.exit(main())
