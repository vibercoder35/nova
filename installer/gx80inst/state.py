"""Single-instance lock and saved progress, so that a closed window, a pulled cable or a second double-click never
leaves the user guessing. The camera itself is always re-read before anything is done: the saved progress is only
used to explain where the last run stopped."""
from __future__ import annotations

import datetime as _dt
import json
import os
import socket
from pathlib import Path
from typing import Optional

from . import EXIT_START, InstallerError, paths


def state_dir() -> Path:
    env = os.environ.get("GX80_STATEDIR")
    if env:
        return Path(env)
    d = paths.data_dir()
    return d / "state" if d else paths.INSTALLER_DIR / "state"


def _alive(pid: int) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or pid > 0xFFFFFFFF:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.CloseHandle.restype = wintypes.BOOL
        h = k32.OpenProcess(0x1000, False, pid)                      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5                      # ERROR_ACCESS_DENIED: the process exists
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return True                                          # exists, exit code unreadable
            return code.value == 259                                 # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, OSError):
        return False
    return True


def _try_lock(fd: int) -> bool:
    """Take an exclusive, non-blocking OS lock on the open lock file. False when another process holds it."""
    if os.name == "nt":
        import msvcrt
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


class Lock:
    """Single-instance lock: an OS lock (flock / msvcrt.locking) on installer.lock plus pid + host inside it.

    The OS releases the lock by itself when the process ends, so a lock left by a closed or crashed window is
    taken over without deleting any file (no stale-file race). An empty or damaged lock file never blocks: if no
    process holds the OS lock it is treated as stale and overwritten. A live pid written by an older installer
    (which did not use the OS lock) is still respected."""

    def __init__(self, name: str = "installer.lock"):
        self.path = state_dir() / name
        self.held = False
        self._fd: Optional[int] = None

    @staticmethod
    def _read_info(fd: int) -> dict:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            raw = os.read(fd, 4096)
            info = json.loads(raw.decode("utf-8")) if raw.strip() else {}
        except (OSError, ValueError):
            return {}
        return info if isinstance(info, dict) else {}

    def acquire(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as e:
            raise InstallerError(f"Could not create the lock file {self.path}: {e}", EXIT_START) from None
        busy = InstallerError("The installer is already running in another window. Use that window, or close it "
                              "first.", EXIT_START)
        if os.name == "nt":                    # msvcrt.locking needs at least one byte in the file
            try:
                if os.lseek(fd, 0, os.SEEK_END) == 0:
                    os.write(fd, b"\n")
            except OSError:
                pass
        if not _try_lock(fd):
            os.close(fd)
            raise busy
        try:
            # We hold the OS lock, so no other installer using this scheme is running. A live pid in the file
            # can only come from an older installer without the OS lock: respect it.
            info = self._read_info(fd)
            if info.get("host") == socket.gethostname():
                raw_pid = info.get("pid", 0)
                if isinstance(raw_pid, (bool, float)):
                    pid = 0
                else:
                    try:
                        pid = int(raw_pid)
                    except (TypeError, ValueError):
                        pid = 0
                if pid > 0 and _alive(pid):
                    raise busy
            meta = json.dumps({"pid": os.getpid(), "host": socket.gethostname(),
                               "since": _dt.datetime.now().isoformat(timespec="seconds")}).encode("utf-8")
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, meta)
            try:
                os.fsync(fd)
            except OSError:
                pass
        except BaseException:
            _unlock(fd)
            os.close(fd)
            raise
        self._fd = fd
        self.held = True

    def release(self) -> None:
        if not self.held:
            return
        fd, self._fd = self._fd, None
        self.held = False
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)                 # clear the metadata; the file itself stays (never unlinked)
        except OSError:
            pass
        _unlock(fd)
        try:
            os.close(fd)
        except OSError:
            pass

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *a):
        self.release()


class Progress:
    """progress.json: last step reached, per camera serial."""

    def __init__(self):
        self.path = state_dir() / "progress.json"

    @staticmethod
    def _valid_record(value) -> bool:
        return (isinstance(value, dict) and isinstance(value.get("step"), str)
                and isinstance(value.get("time"), str) and isinstance(value.get("done"), bool))

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items()
                if isinstance(k, str) and (k == "_last" or isinstance(v, dict))
                and self._valid_record(v)}

    def last(self, serial: Optional[str] = None) -> Optional[dict]:
        d = self.load()
        if serial and serial in d:
            return d[serial]
        return d.get("_last")

    def save(self, serial: str, step: str, detail: str = "", done: bool = False) -> None:
        d = self.load()
        rec = {"step": step, "detail": detail, "done": done,
               "time": _dt.datetime.now().isoformat(timespec="seconds")}
        d[serial or "camera"] = rec
        d["_last"] = dict(rec, serial=serial)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)
