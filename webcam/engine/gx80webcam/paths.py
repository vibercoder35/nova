# SPDX-License-Identifier: GPL-2.0-only
"""Where the engine's parts are. Everything ships inside the engine folder (<engine>/gx80cam.py, <engine>/libusb,
<engine>/udev), so nothing is looked up elsewhere. GX80CAM_DIR overrides the folder holding gx80cam.py (tests)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parent.parent           # <engine>


def _add_path(p: Path) -> None:
    s = str(p)
    if p.is_dir() and s not in sys.path:
        sys.path.insert(0, s)


def engine_dirs() -> list[Path]:
    out = []
    env = os.environ.get("GX80CAM_DIR")
    if env:
        out.append(Path(env))
    out.append(ENGINE_DIR)
    return out


def import_engine():
    """Import gx80cam, the project's USB webcam engine."""
    try:
        import gx80cam  # already importable (caller set sys.path)
        return gx80cam
    except ImportError:
        pass
    for d in engine_dirs():
        if (d / "gx80cam.py").exists():
            _add_path(d)
            break
    import gx80cam  # noqa: F811  - raises ImportError with a clear name if still missing
    return gx80cam


def install_usbshim() -> str | None:
    """Make ctypes.util.find_library('usb-1.0') also find the libusb shipped with the app (Windows/macOS).
    Returns the library gx80cam will load, or None when none is found."""
    from . import usbshim
    return usbshim.libusb_available()


def udev_rule() -> Path | None:
    p = ENGINE_DIR / "udev" / "60-gx80-service.rules"
    return p if p.exists() else None
