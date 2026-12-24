"""Prepare the SD card (in the computer's card reader) for each camera-side step, and verify the copy.

Card layouts reproduce the owner's flashes (GX80_MOD_STATUS.md): the package alone in the card root under the
file name the detected camera model looks for (e.g. GX85_V13.bin for a DMC-GX85; flashes 1 and 2:
"altri file in hold/"), plus the test GX80LDR.BIN for the loader flash (flash 3).
Card helpers (DCIM check, case-insensitive names, fsync'd writes) are reused from dist/nova_card.py.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

from . import EXIT_START, EXIT_VERIFY, EXIT_WRITE, InstallerError, paths
from .package import package_path, sha_file, verify_package
from .targets import Targets, card_file_names

HOLD_DIR = "GX80HOLD"
LOADER_FILE = "GX80LDR.BIN"


def _nova_card():
    # nova_card.py, the project's release tool (used unchanged): next to the engine in the app; in a checkout it is
    # in dist/ (maintainer's tree) or tools/release/ (the NOVA repository)
    for d in (str(paths.INSTALLER_DIR), str(paths.DIST_DIR), str(paths.INSTALLER_DIR.parent / "tools" / "release")):
        if d not in sys.path:
            sys.path.append(d)
    import nova_card
    return nova_card


def test_payload(prof: dict) -> bytes:
    tp = prof["test_payload"]
    try:
        data = (paths.repo_root() / tp["path"]).read_bytes()
    except OSError as e:
        raise InstallerError(f"test payload {tp['path']} cannot be read ({e}). Fix: download the complete "
                             "installer again.", EXIT_START) from None
    if hashlib.sha256(data).hexdigest() != tp["sha256"]:
        raise InstallerError(f"test payload {tp['path']} does not match its expected SHA-256", EXIT_VERIFY)
    return data


def plan_files(t: Targets, prof: dict, purpose: str) -> tuple[list, list]:
    """Returns (writes, None). writes = [(card name, description, bytes-or-path, sha256, package name or None)]."""
    writes = []
    if purpose.startswith("flash:") or purpose == "restore":
        name = prof["restore_package"] if purpose == "restore" else purpose.split(":", 1)[1]
        if name not in prof["packages"]:
            raise InstallerError(f"unknown firmware package {name!r} in card purpose {purpose!r}", EXIT_START)
        p = prof["packages"][name]
        writes.append((prof["card_name"], f"package '{name}'", package_path(prof, name), p["sha256"], name))
        if purpose != "restore" and p["result_state"] == "installed":
            writes.append((LOADER_FILE, "test payload (loader/payload_a.bin)", test_payload(prof),
                           prof["test_payload"]["sha256"], None))
    elif purpose == "loader-test":      # repair: only the test file the camera's SD loader runs at power-on
        writes.append((LOADER_FILE, "test payload (loader/payload_a.bin)", test_payload(prof),
                       prof["test_payload"]["sha256"], None))
    elif purpose == "cleanup":          # only park leftover firmware/loader files; nothing is written
        pass
    elif purpose != "final":
        raise InstallerError(f"unknown card purpose {purpose!r}")
    return writes, None


MIN_FREE_MARGIN = 16 * 1024 * 1024


def candidate_roots(system: Optional[str] = None, user: Optional[str] = None,
                    exists=os.path.isdir, listdir=os.listdir) -> list[Path]:
    """Where removable cards appear on each operating system (no device access: directory listings only)."""
    import platform
    system = system or platform.system()
    out: list = []
    if system == "Windows":
        from pathlib import PureWindowsPath
        return [PureWindowsPath(f"{c}:\\") for c in "DEFGHIJKLMNOPQRSTUVWXYZ" if exists(f"{c}:\\")]
    user = user or os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    bases = ["/Volumes"] if system == "Darwin" else [f"/media/{user}", f"/run/media/{user}", "/media", "/mnt"]
    for b in bases:
        if not exists(b):
            continue
        try:
            names = sorted(listdir(b))
        except OSError:
            continue
        for n in names:
            p = os.path.join(b, n)
            if exists(p) and Path(p) not in out and not (system == "Darwin" and n == "Macintosh HD"):
                out.append(Path(p))
    return out


def has_dcim(card) -> bool:
    try:
        with os.scandir(card) as it:
            return any(e.name.upper() == "DCIM" and e.is_dir() for e in it)
    except OSError:
        return False


def find_cards(system: Optional[str] = None, roots=None) -> list[Path]:
    """Mounted folders that look like a camera card (a DCIM folder in the top level)."""
    roots = candidate_roots(system) if roots is None else roots
    return [Path(r) for r in roots if has_dcim(r)]


def unmounted_removables(lsblk_json: str) -> list[str]:
    """Device paths of removable FAT/exFAT volumes that are not mounted (the output of `lsblk -J`). Pure function."""
    import json
    try:
        root = json.loads(lsblk_json)
        devices = root.get("blockdevices", []) if isinstance(root, dict) else []
    except (ValueError, AttributeError, TypeError):
        return []
    if not isinstance(devices, list):
        return []
    found: list[str] = []

    def walk(node, removable=False):
        if not isinstance(node, dict):
            return
        rm = node.get("rm")
        tran = str(node.get("tran") or "").strip().lower()
        removable = removable or rm is True or str(rm) == "1" or tran in ("usb", "mmc", "sd")
        mounts = node.get("mountpoints")
        if not isinstance(mounts, list):
            mounts = []
        mounted = bool(node.get("mountpoint")) or any(m for m in mounts if m)
        if removable and node.get("fstype") in ("vfat", "exfat") and not mounted and node.get("path"):
            found.append(node["path"])
        children = node.get("children") or []
        if isinstance(children, list):
            for child in children:
                walk(child, removable)

    for d in devices:
        walk(d)
    return found


def mount_removables(run=None, which=None) -> list[str]:
    """Linux: mount the camera's card when the desktop does not do it by itself (minimal desktops, window managers).
    Uses udisksctl, which needs no password for a local session. Returns the devices it mounted."""
    import platform
    import shutil
    import subprocess
    if platform.system() != "Linux":
        return []
    run = run or subprocess.run
    which = which or shutil.which
    if not which("lsblk") or not which("udisksctl"):
        return []
    try:
        out = run(["lsblk", "-J", "-p", "-o", "NAME,PATH,RM,TRAN,FSTYPE,MOUNTPOINT,TYPE"], capture_output=True, text=True,
                  timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    mounted = []
    for dev in unmounted_removables(out.stdout or ""):
        try:
            r = run(["udisksctl", "mount", "-b", dev, "--no-user-interaction"], capture_output=True, text=True,
                    timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0:
            mounted.append(dev)
    return mounted


# File systems of ordinary disks. A camera card is FAT32 or exFAT, so a volume with one of these is never offered.
DISK_FILESYSTEMS = {"ntfs", "ntfs3", "ntfs-3g", "fuseblk", "ext2", "ext3", "ext4", "btrfs", "xfs", "zfs", "apfs",
                    "hfs", "hfsplus", "refs", "f2fs", "jfs", "reiserfs"}


def _is_disk_filesystem(fs: Optional[str]) -> bool:
    """True for an ordinary disk file system (including FUSE-based mounts such as NTFS-3G)."""
    if not isinstance(fs, str) or not fs:
        return False
    name = fs.lower()
    return name in DISK_FILESYSTEMS or name.startswith("fuse")


def _windows_drive_root(path) -> Optional[str]:
    """Normalized 'X:\\' root ONLY when `path` is a Windows drive root (never a subfolder, relative, or UNC path)."""
    s = str(path).strip().rstrip("\\/")
    if len(s) == 2 and s[0].isascii() and s[0].isalpha() and s[1] == ":":
        return s[0].upper() + ":\\"
    return None


def _windows_volume_info(path) -> tuple[Optional[str], Optional[str]]:
    """Return (volume_label, filesystem_lower) for a Windows drive root, or (None, None)."""
    import platform
    root = _windows_drive_root(path)
    if root is None or platform.system() != "Windows":
        return None, None
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetVolumeInformationW.argtypes = (
            wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD,
        )
        k32.GetVolumeInformationW.restype = wintypes.BOOL
        name = ctypes.create_unicode_buffer(64)
        fs = ctypes.create_unicode_buffer(64)
        ok = k32.GetVolumeInformationW(root, name, 64, None, None, None, fs, 64)
        if not ok:
            return None, None
        return (name.value.strip() or None), (fs.value.strip().lower() or None)
    except (AttributeError, OSError):
        return None, None


def filesystem_of(path, system: Optional[str] = None, mounts_text: Optional[str] = None) -> Optional[str]:
    """Best effort name of the file system the folder is the root of (lower case), or None when unknown."""
    import platform
    system = system or platform.system()
    p = str(path)
    if system == "Windows":
        return _windows_volume_info(p)[1]
    if system == "Linux":
        try:
            text = mounts_text if mounts_text is not None else Path("/proc/mounts").read_text()
        except OSError:
            return None
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1].replace("\\040", " ") == p:
                return parts[2].lower()
    if system == "Darwin":
        try:
            r = subprocess.run(["diskutil", "info", "-plist", p], capture_output=True, text=True, timeout=15,
                               env=dict(os.environ, LC_ALL="C", LANG="C"))
        except (OSError, subprocess.SubprocessError):
            return None
        if getattr(r, "returncode", 1) != 0:
            return None
        stdout = getattr(r, "stdout", "") or ""
        try:
            import plistlib
            pl = plistlib.loads(stdout.encode("utf-8"))
            if isinstance(pl, dict):
                fs = pl.get("FilesystemType") or pl.get("FilesystemName") or pl.get("FilesystemUserVisibleName")
                if isinstance(fs, str) and fs.strip():
                    return fs.strip().lower()
        except Exception:
            pass
        bundle = personality = None
        for line in stdout.splitlines():
            key, sep, value = line.partition(":")
            if not sep:
                continue
            key = key.strip()
            value = value.strip().lower()
            if key == "Type (Bundle)" and value:
                bundle = value
            elif key == "File System Personality" and value:
                personality = value
        return bundle or personality
    return None


def describe_card(path, system: Optional[str] = None, mounts_text: Optional[str] = None,
                  photo_limit: int = 9999) -> dict:
    """What the user sees to recognise the card: name, size, free space, number of photos, where it is mounted."""
    import platform
    sysname = system or platform.system()
    p = Path(str(path))
    if sysname == "Windows":
        vol_label, fs = _windows_volume_info(p)
        display_name = vol_label or p.name or str(p)
    else:
        fs = filesystem_of(p, sysname, mounts_text)
        display_name = p.name or str(p)
    info = {"path": str(p), "name": display_name, "fs": fs,
            "total": None, "free": None, "photos": 0}
    try:
        u = shutil.disk_usage(p)
        info["total"], info["free"] = u.total, u.free
    except OSError:
        pass
    n = 0
    dcim = None
    try:
        with os.scandir(p) as it:
            for e in it:
                if e.name.upper() == "DCIM" and e.is_dir():
                    dcim = Path(e.path)
                    break
    except OSError:
        pass
    if dcim is not None:
        try:
            for _dirpath, _dirs, files in os.walk(dcim):
                n += sum(1 for f in files if not f.startswith("."))
                if n >= photo_limit:
                    break
        except OSError:
            pass
    info["photos"] = n
    return info


def _size_text(n) -> str:
    if n is None:
        return "?"
    return f"{n / 1e9:.0f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def card_label(info: dict) -> str:
    """One line for the drop-down: LUMIX: 58 GB card, 58 GB free, 3 photos (/run/media/me/LUMIX)."""
    photos = f"{info['photos']}{'+' if info['photos'] >= 9999 else ''} photo{'s' if info['photos'] != 1 else ''}"
    fs = f", {info['fs']}" if info.get("fs") else ""
    return (f"{info['name']}: {_size_text(info['total'])} card, {_size_text(info['free'])} free, {photos}{fs} "
            f"({info['path']})")


def linux_volume_removable(path, mounts_text: Optional[str] = None) -> Optional[bool]:
    """Linux: True/False when lsblk identifies the volume's removable/USB/MMC state, None when unknown."""
    import platform
    import shutil
    if platform.system() != "Linux":
        return None
    try:
        text = mounts_text if mounts_text is not None else Path("/proc/mounts").read_text()
    except OSError:
        return None
    src = None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1].replace("\\040", " ") == str(path):
            src = parts[0]
            break
    if not src or not src.startswith("/dev/") or not shutil.which("lsblk"):
        return None
    env = dict(os.environ, LC_ALL="C", LANG="C")

    def run(args):
        try:
            return subprocess.run(["lsblk"] + args, capture_output=True, text=True, timeout=10, env=env)
        except (OSError, subprocess.SubprocessError):
            return None

    r = run(["-no", "PKNAME", src])
    target = src
    if r is not None and r.returncode == 0 and (r.stdout or "").strip():
        target = f"/dev/{r.stdout.splitlines()[0].strip()}"
    r = run(["-dno", "RM,TRAN", target])
    if r is None or r.returncode != 0 or not (r.stdout or "").strip():
        return None
    return _removable_lsblk(0, r.stdout)


def windows_volume_removable(path, mounts_text: Optional[str] = None) -> Optional[bool]:
    """Windows: True/False when the drive root's removable/USB/SD/MMC state is known, None when unknown or not a
    drive root."""
    import platform
    import struct
    root = _windows_drive_root(path)
    if root is None or platform.system() != "Windows":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
        k32.GetDriveTypeW.restype = wintypes.UINT
        k32.CreateFileW.argtypes = (
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        )
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.DeviceIoControl.argtypes = (
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        )
        k32.DeviceIoControl.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.CloseHandle.restype = wintypes.BOOL
        dtype = k32.GetDriveTypeW(root)
        if dtype == 2:                                      # DRIVE_REMOVABLE
            return True
        if dtype in (4, 5, 6):                              # REMOTE, CDROM, RAMDISK
            return False
        if dtype == 3:                                      # DRIVE_FIXED: allow USB / SD / MMC readers
            invalid = ctypes.c_void_p(-1).value
            hdev = k32.CreateFileW("\\\\.\\" + root[:2], 0, 3, None, 3, 0, None)
            if hdev is None or hdev == invalid:
                return False
            try:
                inp = struct.pack("<II4s", 0, 0, b"\0\0\0\0")
                out = ctypes.create_string_buffer(256)
                ret = wintypes.DWORD(0)
                ok = k32.DeviceIoControl(hdev, 0x002D1400, inp, len(inp), out, len(out), ctypes.byref(ret), None)
                if not ok or ret.value < 32:
                    return False
                removable_media = bool(out.raw[10])
                bus_type = struct.unpack_from("<I", out.raw, 28)[0]
                return removable_media or bus_type in (7, 12, 13)   # BusTypeUsb, BusTypeSd, BusTypeMmc
            finally:
                k32.CloseHandle(hdev)
        return None
    except (AttributeError, OSError):
        return None


def volume_removable(path, mounts_text: Optional[str] = None, system: Optional[str] = None) -> Optional[bool]:
    """Cross-platform removable-volume check: Linux (lsblk) and Windows (GetDriveTypeW / DeviceIoControl)."""
    import platform
    sysname = system or platform.system()
    if sysname == "Linux":
        return linux_volume_removable(path, mounts_text)
    if sysname == "Windows":
        return windows_volume_removable(path, mounts_text)
    return None


def candidate_cards(finder=None, system: Optional[str] = None, mounts_text: Optional[str] = None,
                    removable_check=None) -> list[dict]:
    """The volumes to offer: every folder the finder returns (it has a DCIM folder), described, minus those on an
    ordinary disk's file system. Never offers the system disk. On Linux and Windows the picker can also refuse a
    volume that the OS positively identifies as fixed (removable_check)."""
    import platform
    system = system or platform.system()
    out = []
    for c in (finder or find_cards_mounting)():
        info = describe_card(c, system, mounts_text)
        if _is_disk_filesystem(info["fs"]):
            continue
        if (system in ("Linux", "Windows") and removable_check is not None
                and removable_check(c, mounts_text) is False):
            continue
        out.append(info)
    return out


def find_cards_mounting() -> list[Path]:
    """find_cards(), and on Linux, when none is mounted, mount the removable volumes and look again."""
    cards = find_cards()
    if not cards and mount_removables():
        cards = find_cards()
    return cards


def check_ready(card: Path, need: int) -> list[str]:
    """Plain-language problems that stop the card step, each with its fix. Empty list = ready."""
    card = Path(card)
    if not card.is_dir():
        return [f"The card folder {card} was not found. Put the card in the card reader and try again."]
    if not has_dcim(card):
        return ["This card has not been prepared by the camera. Fix: put it in the camera, format it there "
                "(MENU > Setup > Format), take one photo, then put it back in the computer."]
    probs = []
    probe = card / ".gx80-write-test"
    try:
        with open(probe, "wb") as f:
            f.write(b"x")
        probe.unlink()
    except OSError:
        probs.append("The card cannot be written (it is locked or read-only). Fix: take it out, slide the small "
                     "switch on its side away from LOCK, and put it back.")
    try:
        free = shutil.disk_usage(card).free
    except OSError as e:
        probs.append(f"The card's free space cannot be read ({e}). Fix: put the card in the reader again.")
        return probs
    if free < need + MIN_FREE_MARGIN:
        probs.append(f"The card does not have enough free space: {free // 1048576} MB free, "
                     f"{(need + MIN_FREE_MARGIN) // 1048576} MB needed. Fix: use a card of at least 1 GB, formatted "
                     "in the camera (formatting erases it: copy your photos first).")
    return probs


def root_files(card: Path) -> list[Path]:
    out = []
    try:
        with os.scandir(card) as it:
            entries = sorted(it, key=lambda e: e.name.upper())
        for e in entries:
            if e.is_file() and not e.name.startswith("."):
                out.append(Path(e.path))
    except OSError as e:
        raise InstallerError(f"The card folder {card} cannot be read ({e}). Fix: check that the card is in the "
                             "reader, then try again.", EXIT_START) from None
    return out


def stamp() -> str:
    return _dt.datetime.now().strftime("%Y%m%d-%H%M%S")


LAST_SETTLE = ""        # what the last prepare() did to the card at the end: "ejected" or "synced"


def verify_card_files(card, expected) -> list[str]:
    """Problems (plain language) with the files expected on the card [(name, sha256)]; leftovers of an interrupted
    write ('*.novatmp') count as problems. Empty list = as written."""
    nc = _nova_card()
    probs = []
    for name, digest in expected:
        try:
            p = nc.card_path_of(Path(card), name)
            if p is None:
                probs.append(f"{name} is not on the card")
            elif sha_file(p) != digest:
                probs.append(f"{name} on the card is not what was written")
        except OSError as e:
            probs.append(f"{name} cannot be read: {e}")
    try:
        with os.scandir(card):
            pass
    except OSError as e:
        probs.append(f"the card cannot be read: {e}")
        return probs
    for dirpath, dirs, files in os.walk(card):
        d = Path(dirpath)
        if d == Path(card):
            dirs[:] = [x for x in dirs if x.upper() != HOLD_DIR]
        for name in files:
            if name.upper().endswith(".NOVATMP"):
                rel = (d / name).relative_to(Path(card)).as_posix()
                probs.append(f"{rel} is a leftover of a write that did not finish")
    return probs


def _nova_status_problems(card, nc) -> list[str]:
    import contextlib
    import io
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = nc.main(["status", str(card)])
    except OSError as e:
        return [f"the NOVA files on the card cannot be checked: {e}"]
    if rc == 0:
        return []
    detail = " ".join(buf.getvalue().split())
    return ["the NOVA files on the card do not match the release"
            + (": " + detail[:200] if detail else f" (exit code {rc})")]


def _nova_release_card_problems(card: Path, rel, nc) -> list[str]:
    """Compare the installed card manifest with a specific release archive."""
    try:
        card_m = nc.read_card_manifest(card)
    except nc.NovaError as e:
        return [str(e)]
    if card_m is None:
        return ["NOVA is not installed on this card (no NOVA-MANIFEST.json)"]
    problems = []
    if card_m.get("version") != rel.manifest.get("version"):
        problems.append(f"the card has NOVA {card_m.get('version', '?')}, not release {rel.manifest.get('version', '?')}")
    want = {f["path"].upper(): (f.get("size"), f.get("sha256")) for f in rel.manifest.get("files", [])}
    have = {f["path"].upper(): (f.get("size"), f.get("sha256")) for f in card_m.get("files", [])}
    if want != have:
        problems.append("the NOVA files on the card are from another release")
    return problems


def _removable_lsblk(returncode: int, text: str) -> bool:
    """True when lsblk -dno RM,TRAN says the device is removable or uses USB/MMC."""
    if returncode != 0:
        return False
    for line in (text or "").splitlines():
        parts = line.split()
        if not parts:
            continue
        rm = parts[0].strip().lower() in ("1", "true", "yes")
        tran = parts[1].strip().lower() if len(parts) > 1 else ""
        if rm or tran in ("usb", "mmc", "sd"):
            return True
    return False


def settle_card(card, expected, ui, nova: bool = False, run=None, which=None, system=None) -> str:
    """Get everything onto the card for real, then eject it. Returns "ejected" or "synced".

    A card taken out of the computer without being ejected can lose what was written last (the rename of the last
    file did exactly that on 2026-11-23: the camera's loader then found no GX80LDR.BIN). So after writing:
      * everything is flushed to the device (sync);
      * Linux: the card is unmounted, mounted again and the files are CHECKED again from what really is on it, then
        it is unmounted and the reader powered off. This is the only check that proves the data is on the card;
      * macOS: the volume is unmounted, mounted again and the files are CHECKED again, then ejected; "ejected" is
        returned only after that check passed; otherwise "synced";
      * Windows: flushed and the eject verb is tried, but the files cannot be read back after the drive letter is
        gone, so this returns "synced" (never a false "checked again / ejected" claim)."""
    import platform
    import re
    import shutil
    import subprocess
    system = system or platform.system()
    run = run or subprocess.run
    which = which or shutil.which
    if hasattr(os, "sync"):
        os.sync()

    def out(cmd, timeout=60):
        try:
            r = run(cmd, capture_output=True, text=True, timeout=timeout,
                    env=dict(os.environ, LC_ALL="C", LANG="C"))
            text = (r.stdout or "").strip()
            if r.returncode != 0 and not text:
                text = (getattr(r, "stderr", "") or "").strip()
            return r.returncode, text
        except (OSError, subprocess.SubprocessError):
            return 1, ""

    if system == "Linux" and which("udisksctl") and which("findmnt") and which("lsblk"):
        # Only a volume that IS the card: the folder must be the mount point itself and the file system FAT or exFAT.
        # (findmnt --target also answers for a folder somewhere on a system disk; that must never be unmounted.)
        import shlex
        rc, info = out(["findmnt", "-n", "-P", "-o", "SOURCE,TARGET,FSTYPE", "--target", str(card)])
        fields: dict = {}
        if rc == 0 and info:
            try:
                fields = dict(kv.split("=", 1) for kv in shlex.split(info) if "=" in kv)
            except ValueError:
                fields = {}
        src = fields.get("SOURCE", "")
        is_card = (src.startswith("/dev/") and fields.get("FSTYPE") in ("vfat", "exfat")
                   and os.path.realpath(fields.get("TARGET", "")) == os.path.realpath(str(card)))
        if is_card:
            rc, parent = out(["lsblk", "-no", "PKNAME", src])
            parent = (f"/dev/{parent.splitlines()[0].strip()}"
                      if rc == 0 and parent.strip() else None)
            rc_rm, rm_text = out(["lsblk", "-dno", "RM,TRAN", parent or src])
            if not _removable_lsblk(rc_rm, rm_text):
                ui.warn("the card volume is not marked as removable; it was not unmounted or powered off.")
                return "synced"
            if out(["udisksctl", "unmount", "-b", src, "--no-user-interaction"])[0] == 0:
                rc, text = out(["udisksctl", "mount", "-b", src, "--no-user-interaction"])
                again = None
                if rc == 0:
                    rc2, info2 = out(["findmnt", "-n", "-P", "-o", "SOURCE,TARGET,FSTYPE", "--source", src])
                    if rc2 == 0 and info2:
                        try:
                            fields2 = dict(kv.split("=", 1) for kv in shlex.split(info2) if "=" in kv)
                            if fields2.get("TARGET"):
                                again = Path(fields2["TARGET"])
                        except ValueError:
                            again = None
                verified = False
                if again is not None:
                    probs = verify_card_files(again, expected)
                    if nova:
                        probs += _nova_status_problems(again, _nova_card())
                    if probs:
                        raise InstallerError("After flushing the card, what is on it is not what was written: "
                                             + "; ".join(probs) + ". Do not use this card for the update; run this "
                                             "step again (or try another card).", EXIT_WRITE)
                    ui.say("  checked again after unmounting and mounting the card: all files are on it")
                    verified = True
                    rc_um, msg_um = out(["udisksctl", "unmount", "-b", src, "--no-user-interaction"])
                    if rc_um != 0:
                        rc_um, msg_um = out(["udisksctl", "unmount", "-b", src, "--no-user-interaction"])
                    if rc_um != 0:
                        detail = msg_um or f"exit code {rc_um}"
                        ui.warn("the card was checked again, but it could not be unmounted (" + detail + "). "
                                "Eject it safely in the file manager before you take it out.")
                        return "synced"
                else:
                    ui.say("  (the card could not be mounted again to check it; it was flushed when unmounted)")
                if parent:
                    out(["udisksctl", "power-off", "-b", parent, "--no-user-interaction"])
                return "ejected" if verified else "synced"
        return "synced"
    if system == "Darwin":
        rc, info = out(["diskutil", "info", "-plist", str(card)])
        dev = None
        if rc == 0:
            try:
                import plistlib
                pl = plistlib.loads(info.encode("utf-8"))
                if isinstance(pl, dict) and pl.get("Internal") is True \
                        and not (pl.get("RemovableMedia") is True or pl.get("Ejectable") is True):
                    ui.warn("the card volume is an internal volume and is not marked removable or ejectable; "
                            "it was not unmounted or ejected.")
                    return "synced"
                ident = pl.get("DeviceIdentifier") if isinstance(pl, dict) else None
                if isinstance(ident, str) and ident:
                    dev = ident if ident.startswith("/dev/") else "/dev/" + ident
            except Exception:
                pass
            if dev is None:
                m = re.search(r"Device Node:\s+(\S+)", info)
                if m:
                    dev = m.group(1)
        if not dev:
            out(["diskutil", "eject", str(card)])       # cannot find the device to remount and check: best effort
            return "synced"
        if out(["diskutil", "unmount", dev])[0] != 0:   # busy or not a removable volume: do not unplug it
            return "synced"
        if out(["diskutil", "mount", dev])[0] != 0:
            ui.say("  (the card could not be mounted again to check it; it was flushed when unmounted)")
            out(["diskutil", "eject", dev])
            return "synced"
        probs = verify_card_files(card, expected)
        if nova:
            probs += _nova_status_problems(card, _nova_card())
        if probs:
            raise InstallerError("After flushing the card, what is on it is not what was written: "
                                 + "; ".join(probs) + ". Do not use this card for the update; run this "
                                 "step again (or try another card).", EXIT_WRITE)
        ui.say("  checked again after unmounting and mounting the card: all files are on it")
        return "ejected" if out(["diskutil", "eject", dev])[0] == 0 else "synced"
    if system == "Windows":
        import time
        root = _windows_drive_root(card)
        if root is None:
            ui.warn("the card path is not a drive root; it was not ejected.")
            return "synced"
        fs = filesystem_of(root, "Windows")
        if fs is not None and fs not in ("fat", "fat32", "exfat"):
            ui.warn("the card volume is not FAT/exFAT; it was not ejected.")
            return "synced"
        if windows_volume_removable(root) is False:
            ui.warn("the card volume is not marked as removable; it was not ejected.")
            return "synced"
        drive = root[:2]
        letter = root[0]
        ps_cmd = (f"try {{ Write-VolumeCache -DriveLetter '{letter}' -ErrorAction Stop }} catch {{}}; "
                  f"$v = (New-Object -comObject Shell.Application).Namespace(17).ParseName('{drive}'); "
                  "if ($v) { $v.InvokeVerb('Eject') }")
        out(["powershell", "-NoProfile", "-Command", ps_cmd], timeout=30)
        for _ in range(10):
            if not os.path.isdir(root):
                break
            time.sleep(0.5)
        if os.path.isdir(root):
            ui.warn("Windows could not eject the card automatically (close any Explorer window open on it, "
                    "then use Safely Remove Hardware / Eject before removing it).")
        else:
            ui.say("  Windows ejected the card (note: Windows cannot re-read an ejected card to double-check it).")
        return "synced"                       # not re-read after eject: never claim it was checked again


def _source_size(src) -> int:
    if isinstance(src, Path):
        try:
            return src.stat().st_size
        except OSError as e:
            raise InstallerError(f"The firmware package file {src} was not found or cannot be read ({e}). "
                                 "Fix: run the installer again or download the complete installer.",
                                 EXIT_START) from None
    return len(src)


def _nova_release_space_needed(card: Path, rel, nc) -> int:
    """Bytes nova_card.py install needs for its files, manifest, and backups of overwritten files."""
    plan = []
    for f in rel.files:
        p = f["path"]
        dst = nc.target_path(card, p)
        if p.startswith(nc.LUTS_DIR + "/") and dst.exists():
            continue
        plan.append((p, dst, rel.data[p]))
    backups = []
    seen = set()
    for _, dst, _ in plan:
        if dst.is_file():
            key = str(dst).upper()
            if key not in seen:
                seen.add(key)
                backups.append(dst)
    for n in (nc.SETTINGS, nc.MANIFEST_NAME):
        x = nc.card_path_of(card, n)
        if x is not None and x.is_file() and str(x).upper() not in seen:
            seen.add(str(x).upper())
            backups.append(x)
    return (sum(len(d) for _, _, d in plan) + len(rel.manifest_bytes)
            + sum(b.stat().st_size for b in backups))


def prepare(t: Targets, prof: dict, card: Path, purpose: str, ui, dry_run: bool = False, force: bool = False,
            nova_zip: Optional[Path] = None, confirm: bool = True) -> int:
    global LAST_SETTLE
    LAST_SETTLE = ""
    nc = _nova_card()
    card = Path(card)
    nova_rel = nova_release_matches(prof, nova_zip) if purpose == "final" and nova_zip else None
    writes, _ = plan_files(t, prof, purpose)
    need0 = sum(_source_size(src) for _, _, src, _, _ in writes)
    if not card.is_dir():
        raise InstallerError(check_ready(card, need0)[0], EXIT_START)
    probs = check_ready(card, need0) if not dry_run else ([] if has_dcim(card) or force else
                                                           check_ready(card, need0)[:1])
    if force and probs and probs[0].startswith("This card has not"):
        probs = probs[1:]
    if probs:
        raise InstallerError("\n".join(probs), EXIT_START)
    for _, what, src, _, pkg in writes:
        if pkg:
            ui.say(f"Checking {what}: {src.name} ...")
            verify_package(t, prof, pkg)

    # what to move out of the card root into GX80HOLD/<stamp>/
    tp_sha = prof["test_payload"]["sha256"]
    package_names = {n.upper() for n in card_file_names(prof)}
    holds = []
    hold_expected: list = []
    for f in root_files(card):
        up = f.name.upper()
        if purpose in ("final", "cleanup"):
            if up in package_names or up.endswith(".NOVATMP"):
                holds.append(f)      # the model's card file, another body's, or a stale temp file
            elif up == LOADER_FILE and sha_file(f) == tp_sha:
                holds.append(f)
        elif purpose == "loader-test":
            if up.endswith(".NOVATMP") or up == LOADER_FILE:   # a leftover, or an existing loader file to keep
                holds.append(f)
        else:
            holds.append(f)     # the owner flashed with nothing else in the card root
    # Final/cleanup also parks interrupted-write leftovers in subfolders (for example LUTS/*.novatmp).
    extra_holds: list[Path] = []
    if purpose in ("final", "cleanup"):
        for dirpath, dirs, files in os.walk(card):
            d = Path(dirpath)
            if d == card:
                dirs[:] = [x for x in dirs if x.upper() != HOLD_DIR]
            for fname in sorted(files):
                if fname.upper().endswith(".NOVATMP"):
                    f = d / fname
                    if f not in holds and f not in extra_holds:
                        extra_holds.append(f)
    to_hold = holds + extra_holds

    nova_need = 0
    if nova_rel is not None:
        try:
            nova_need = _nova_release_space_needed(card, nova_rel, nc)
        except OSError as e:
            raise InstallerError(f"The NOVA release space on the card cannot be checked ({e}).",
                                 EXIT_START) from None
    need = sum(_source_size(src) for _, _, src, _, _ in writes) + nova_need
    try:
        free = shutil.disk_usage(card).free
    except OSError as e:
        raise InstallerError(f"The card's free space cannot be read ({e}). Fix: put the card in the reader again.",
                             EXIT_START) from None
    ui.title(f"SD card: {card}  ({purpose})")
    for f in to_hold:
        rel = f.relative_to(card).as_posix()
        ui.say(f"  move   {rel}  ->  {HOLD_DIR}/<date-time>/{rel}")
    for name, what, src, digest, _ in writes:
        ui.say(f"  write  {name}  ({what}, SHA-256 {digest[:16]}...)")
    if purpose == "final" and nova_zip:
        ui.say(f"  then   install NOVA release {nova_zip.name} with nova_card.py")
    if not to_hold and not writes and not nova_zip:
        ui.say("  nothing to do")
    if free < need + MIN_FREE_MARGIN:
        raise InstallerError(f"The card does not have enough free space ({free // 1048576} MB free, "
                             f"{(need + MIN_FREE_MARGIN) // 1048576} MB needed).", EXIT_START)
    if dry_run:
        ui.say("[dry-run] the card was not changed.")
        return 0
    if confirm:
        ui.require_yes("Change the card as listed above?")

    try:
        if to_hold:
            hold = nc.unique_dir(card / HOLD_DIR, stamp())
            hold.mkdir(parents=True)
            hold_rel = hold.relative_to(card).as_posix()
            for f in to_hold:
                rel = f.relative_to(card)
                before = sha_file(f)
                dst = hold / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), str(dst))
                if sha_file(dst) != before:
                    raise InstallerError(f"moving {rel.as_posix()} to {hold} changed it", EXIT_WRITE)
                hold_expected.append((f"{hold_rel}/{rel.as_posix()}", before))
            ui.say(f"Moved {len(to_hold)} file(s) to {hold}")
        for name, what, src, digest, _ in writes:
            data = src.read_bytes() if isinstance(src, Path) else src
            dst = nc.target_path(card, name)
            ui.say(f"Copying {what} to {dst} ...")
            nc.write_file(dst, data)
            got = sha_file(dst)
            if got != digest:
                raise InstallerError(f"{name} on the card does not match after copying (got {got[:16]}...). "
                                     "The card may be faulty: try another card.", EXIT_WRITE)
            ui.say(f"  read back and verified {name}")
    except OSError as e:
        raise InstallerError(f"writing to the card failed: {e}. Fix the problem (card full? write-protect "
                             "switch?) and run this step again.", EXIT_WRITE) from None

    if purpose == "final" and nova_zip:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = nc.main(["install", str(nova_zip), str(card)] + (["--force"] if force else []))
        for line in buf.getvalue().splitlines():
            ui.raw("    | " + line)
        if rc != 0:
            detail = " ".join(buf.getvalue().split())
            raise InstallerError(f"nova_card.py install failed (exit {rc})"
                                 + (f": {detail[:300]}" if detail else ""),
                                 EXIT_WRITE if rc == 3 else EXIT_VERIFY)
    ui.say("Making sure everything has reached the card ...")
    expected = [(name, digest) for name, _, _, digest, _ in writes] + hold_expected
    LAST_SETTLE = settle_card(card, expected, ui, nova=(purpose == "final" and bool(nova_zip)))
    ui.say("Card ready. " + ("It was flushed, checked again and ejected: take it out of the computer."
                             if LAST_SETTLE == "ejected" else
                             "Eject it safely before removing it from the computer."))
    return 0


def _load_nova_release(prof: dict, nova_zip: Path):
    """Verify a NOVA release archive and return its Release object for this camera firmware."""
    nc = _nova_card()
    try:
        rel = nc.Release(nova_zip)
    except (nc.NovaError, OSError, ValueError, KeyError) as e:
        raise InstallerError(f"{nova_zip} is not a NOVA release ({e}).", EXIT_START) from None
    m = rel.manifest
    fw = m.get("firmware", "1.2")
    if isinstance(fw, str) and fw:
        fws = [fw]
    elif isinstance(fw, list) and fw and all(isinstance(x, str) and x for x in fw):
        fws = list(fw)                    # a list: card-dispatcher release (1.2 + 1.3)
    else:
        raise InstallerError(f"{nova_zip} has an invalid firmware value in NOVA-MANIFEST.json. Fix: download the "
                             "NOVA release again.", EXIT_START)
    fw = " / ".join(fws)
    if prof["label"] not in fws:
        raise InstallerError(f"This NOVA release ({m.get('version', '?')}) is built for camera firmware {fw}, but "
                             f"the camera has firmware {prof['label']}. Fix: download the NOVA release for firmware "
                             f"{prof['label']}, then start the installer again. Nothing was changed.", EXIT_START)
    return rel


def nova_release_matches(prof: dict, nova_zip: Path):
    """Check a NOVA release archive and that it works on the camera's firmware. Releases made by the current
    make_release.py carry no firmware field and are v1.2 builds; a release for 1.3 must say "firmware": "1.3".
    The whole archive is verified here, before any card file is moved or written. Returns its Release object."""
    return _load_nova_release(prof, nova_zip)


def check_card(t: Targets, prof: dict, card: Path, purpose: str, ui, nova_zip: Optional[Path] = None) -> int:
    """Re-verify the card (e.g. after ejecting and re-inserting it, so the data comes from the card, not a cache)."""
    nc = _nova_card()
    card = Path(card)
    if not card.is_dir():
        raise InstallerError(f"The card folder {card} was not found. Put the card in the card reader and try again.",
                             EXIT_START)
    writes, _ = plan_files(t, prof, purpose)
    bad = []
    for name, what, _, digest, _ in writes:
        try:
            p = nc.card_path_of(card, name)
            if p is None:
                bad.append(f"{name} missing")
            elif not p.is_file() or sha_file(p) != digest:
                bad.append(f"{name} differs")
            else:
                ui.say(f"  OK  {name} ({what})")
        except OSError as e:
            bad.append(f"{name} cannot be read ({e})")
    if purpose == "final":
        if nova_zip:
            try:
                nova_release_matches(prof, nova_zip)
                rel = nc.Release(nova_zip)
            except InstallerError as e:
                bad.append(str(e))
            except (nc.NovaError, OSError, ValueError, KeyError) as e:
                bad.append(f"NOVA release {nova_zip} cannot be read ({e})")
            else:
                for prob in _nova_release_card_problems(card, rel, nc):
                    if prob not in bad:
                        bad.append(prob)
        for prob in _nova_status_problems(card, nc):
            if prob not in bad:
                bad.append(prob)
    for prob in verify_card_files(card, []):
        if prob not in bad:
            bad.append(prob)
    others = [f.name for f in root_files(card) if f.name.upper() not in {w[0].upper() for w in writes}]
    if others and purpose != "final":
        ui.warn("other files in the card root: " + ", ".join(others) + " (the owner flashed with none)")
    if bad:
        raise InstallerError("card check failed: " + "; ".join(bad), EXIT_VERIFY)
    return 0
