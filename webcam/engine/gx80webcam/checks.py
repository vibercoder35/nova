# SPDX-License-Identifier: GPL-2.0-only
"""Read-only environment checks (no camera access): v4l2loopback, USB permission, OBS / pyvirtualcam.

Everything takes injectable roots / functions so that the tests can fake /sys, /dev and the ioctl.
Nothing here ever opens the camera's USB device; the USB check only reads sysfs and calls os.access().
"""
from __future__ import annotations

import ctypes
import glob
import os
import re
import sys
from dataclasses import dataclass, field

VID, PID = 0x04DA, 0x2370
LOOPBACK_LABEL = "GX80 Webcam"


# ------------------------------------------------------------------------------------------- v4l2loopback (Linux)
class _v4l2_capability(ctypes.Structure):                 # same layout as gx80cam.v4l2_capability
    _fields_ = [("driver", ctypes.c_char * 16), ("card", ctypes.c_char * 32), ("bus_info", ctypes.c_char * 32),
                ("version", ctypes.c_uint32), ("capabilities", ctypes.c_uint32), ("device_caps", ctypes.c_uint32),
                ("reserved", ctypes.c_uint32 * 3)]


VIDIOC_QUERYCAP = (2 << 30) | (ctypes.sizeof(_v4l2_capability) << 16) | (ord("V") << 8) | 0


def querycap(dev: str) -> tuple[str, str] | None:
    """(driver, card) of a V4L2 device via VIDIOC_QUERYCAP, or None if it cannot be opened/queried."""
    try:
        import fcntl
    except ImportError:
        return None
    try:
        fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        cap = _v4l2_capability()
        fcntl.ioctl(fd, VIDIOC_QUERYCAP, cap)
        return cap.driver.decode("latin1", "replace"), cap.card.decode("latin1", "replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def _devnum(path: str) -> int:
    m = re.search(r"(\d+)$", path)
    return int(m.group(1)) if m else 1 << 30


@dataclass
class LoopbackStatus:
    module_loaded: bool
    devices: list = field(default_factory=list)       # [(path, card)] loopback devices, preferred first
    writable: bool = False

    @property
    def device(self) -> str | None:
        return self.devices[0][0] if self.devices else None

    @property
    def ok(self) -> bool:
        return bool(self.devices) and self.writable


def _sysfs_video_name(root: str, dev: str) -> str:
    """The V4L2 card name from sysfs, readable without opening the device."""
    name = os.path.basename(dev)
    try:
        with open(os.path.join(root, "sys/class/video4linux", name, "name"), encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def find_loopback(root: str = "/", query=querycap, access=os.access) -> LoopbackStatus:
    """Detect v4l2loopback and pick its device. A device counts when QUERYCAP's driver or card mentions
    'loopback' or our card label; an unreadable device is still recognised from its sysfs name. Devices
    labelled 'GX80' are preferred, then the lowest number; the first writable device in that order is put first."""
    loaded = os.path.isdir(os.path.join(root, "sys/module/v4l2loopback"))
    found = []
    for dev in sorted(glob.glob(os.path.join(root, "dev/video*")), key=_devnum):
        qc = query(dev)
        if qc:
            drv, card = qc
            if "loopback" in drv.lower() or "loopback" in card.lower() or "gx80" in card.lower():
                found.append((dev, card))
            continue
        card = _sysfs_video_name(root, dev)
        low = card.lower()
        if "loopback" in low or "gx80" in low or (loaded and "dummy video device" in low):
            found.append((dev, card or "loopback"))
    found.sort(key=lambda dc: (0 if "gx80" in dc[1].lower() else 1, _devnum(dc[0])))
    writable = False
    for i, dc in enumerate(found):
        if access(dc[0], os.R_OK | os.W_OK):
            found = [dc] + found[:i] + found[i + 1:]
            writable = True
            break
    return LoopbackStatus(loaded or bool(found), found, writable)


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def distro(root: str = "/") -> str:
    """'arch' | 'debian' | 'fedora' | 'other' from /etc/os-release (ID and ID_LIKE)."""
    try:
        txt = _read(os.path.join(root, "etc/os-release")).lower()
    except OSError:
        return "other"
    ids = " ".join(re.findall(r"^(?:id|id_like)=\"?([^\"\n]*)", txt, re.M)).split()
    for key, names in (("arch", ("arch", "manjaro", "endeavouros", "cachyos")),
                       ("debian", ("debian", "ubuntu", "linuxmint", "pop")),
                       ("fedora", ("fedora", "rhel", "centos", "nobara"))):
        if any(n in ids for n in names):
            return key
    return "other"


# ------------------------------------------------------------------------------------------- USB (sysfs only)
def usb_status(root: str = "/", access=os.access) -> tuple[str, str | None]:
    """('absent' | 'no_permission' | 'ok' | 'unknown', /dev/bus/usb node). Linux only; never opens the device."""
    if not sys.platform.startswith("linux") and root == "/":
        return "unknown", None
    for d in glob.glob(os.path.join(root, "sys/bus/usb/devices/*")):
        try:
            v = _read(os.path.join(d, "idVendor")).strip()
            p = _read(os.path.join(d, "idProduct")).strip()
            if int(v, 16) != VID or int(p, 16) != PID:
                continue
            bus = int(_read(os.path.join(d, "busnum")))
            num = int(_read(os.path.join(d, "devnum")))
        except (OSError, ValueError):
            continue
        node = os.path.join(root, "dev/bus/usb/%03d/%03d" % (bus, num))
        return ("ok" if access(node, os.R_OK | os.W_OK) else "no_permission"), node
    return "absent", None


# ------------------------------------------------------------------------------------------- OBS / pyvirtualcam
def pyvirtualcam_module():
    """The pyvirtualcam module, or None when it is not installed (it is optional)."""
    try:
        import pyvirtualcam
        return pyvirtualcam
    except Exception:
        return None


def obs_installed() -> bool | None:
    """Best-effort hint whether OBS Studio is installed (None = cannot tell on this OS)."""
    if sys.platform == "darwin":
        return os.path.isdir("/Applications/OBS.app")
    if sys.platform == "win32":
        for base in filter(None, (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"),
                                  os.environ.get("ProgramFiles(x86)"))):
            if os.path.exists(os.path.join(base, "obs-studio", "bin", "64bit", "obs64.exe")):
                return True
        return False
    return None
