"""Shared helpers for the offline tests. No camera, no USB, no network. Temporary files: <repo>/tmp/dist_work/tests."""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import struct
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
INSTALLER = HERE.parent
sys.path.insert(0, str(INSTALLER))
sys.dont_write_bytecode = True

from gx80inst import paths  # noqa: E402
from gx80inst import package as pkgmod  # noqa: E402
from gx80inst.camera import ScriptRunner  # noqa: E402
from gx80inst.targets import Targets  # noqa: E402
from gx80inst.ui import UI  # noqa: E402

REPO = paths.repo_root()
WORK = REPO / "tmp" / "dist_work" / "tests"
T = Targets.load(paths.targets_file())
P12 = T.profile_by_id("v1.2")
P13 = T.profile_by_id("v1.3")


def isolate_state():
    """Each test run gets its own state/log/backup folders (never the real ones)."""
    base = fresh("state_env")
    os.environ["GX80_STATEDIR"] = str(base / "state")
    os.environ["GX80_LOGDIR"] = str(base / "logs")
    os.environ["GX80_BACKUPDIR"] = str(base / "backups")
    return base


def fresh(name: str) -> Path:
    d = WORK / name
    if d.exists():
        for p in d.rglob("*"):
            try:
                p.chmod(0o755 if p.is_dir() else 0o644)
            except OSError:
                pass
        shutil.rmtree(d)
    d.mkdir(parents=True)
    return d


def quiet_ui(answers=None, log=None):
    """UI with scripted answers: a list (consumed in order) or a callable(prompt) -> str."""
    if callable(answers):
        fn = answers
    else:
        it = iter(answers or [])
        fn = lambda prompt: next(it)  # noqa: E731
    u = UI(log, input_fn=fn, out=io.StringIO())
    u.result = ""
    return u


def tree(d: Path) -> dict:
    return {str(p.relative_to(d)): (hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "dir")
            for p in sorted(d.rglob("*"))}


def have(*rel) -> bool:
    return all((REPO / r).exists() for r in rel)


class RecordingRunner(ScriptRunner):
    """Never starts a process; records the command and returns a scripted exit code."""

    def __init__(self, ui, dry_run=False, rc=0, on_run=None):
        super().__init__(ui, dry_run)
        self.rc = rc
        self.on_run = on_run

    def run(self, name, args, env_extra=None):
        self.history.append([name] + list(args))
        if self.dry_run:
            return 0
        if self.on_run:
            self.on_run(name, args)
        return self.rc


def fake_profile(work: Path, prof=None) -> dict:
    """Profile whose packages are small files, for card tests (the copy logic is identical)."""
    p = json.loads(json.dumps(prof or P12))
    for name in p["packages"]:
        f = work / f"{p['id']}-{name}.bin"
        data = (name * 1000).encode()
        f.write_bytes(data)
        p["packages"][name].update(file=str(f), sha256=hashlib.sha256(data).hexdigest(), size=len(data))
    return p


def thumb_bl(b: bytes, o: int, base: int):
    """Independent Thumb-2 BL/BLX/B.W decoder (for checking the v1.3 loader stub without capstone)."""
    h1, h2 = struct.unpack_from("<HH", b, o)
    if (h1 & 0xf800) != 0xf000 or (h2 & 0xd000) not in (0xd000, 0xc000, 0x9000):
        return None
    s = (h1 >> 10) & 1
    j1, j2 = (h2 >> 13) & 1, (h2 >> 11) & 1
    off = (s << 24) | ((1 - (j1 ^ s)) << 23) | ((1 - (j2 ^ s)) << 22) | ((h1 & 0x3ff) << 12) | ((h2 & 0x7ff) << 1)
    if s:
        off -= 1 << 25
    if (h2 & 0xd000) == 0xc000:
        return ((base + o + 4) & ~3) + off
    return base + o + 4 + off


class MemCamera:
    """Replays memory of the owner's camera (RAM dumps of a stock v1.2 camera) for collect_facts().
    SIMULATION: for v1.3 the program image is decrypted_v13 and the few RAM values the installer reads are placed at
    their relocated v1.3 addresses (no v1.3 camera has ever been dumped)."""

    def __init__(self, fw="v1.2", installed=False, retail_pal=False):
        prof = T.profile_by_id(fw)
        prog = bytearray((REPO / ("decrypted_v12" if fw == "v1.2" else "decrypted_v13") / "program.plaintext.bin")
                         .read_bytes())
        if installed:
            for comp, items in pkgmod.recipe_patches(T, prof, "loader6").items():
                for off, b in items:
                    prog[off:off + len(b)] = b
        self.prog = bytes(prog)
        self.low = bytearray((REPO / "dumps/gx80_mem_22m.bin").read_bytes())
        self.data = bytearray((REPO / "dumps/live_data_1d00000.bin").read_bytes())
        if fw == "v1.3":   # move the values read by the installer to their v1.3 addresses (fwreloc, high)
            for a12, a13, n in ((0x1d7866c, 0x1d78670, 1), (0x1d7bc40, 0x1d7bc48, 4)):
                v = bytes(self.data[a12 - 0x1d00000:a12 - 0x1d00000 + n])
                self.data[a13 - 0x1d00000:a13 - 0x1d00000 + n] = v
        if retail_pal:
            struct.pack_into("<H", self.low, 0x40426, 1)
            self.data[prof_addr(prof, "pal_latch_addr") - 0x1d00000] = 1
        self.extra = {}
        if installed:   # loader status and payload as read after the owner's third flash
            self.extra[0x3f100] = struct.pack("<5I", 0, 0x18, 0x1234, 1, 0x600DC0DE)
            self.extra[0x800000] = (REPO / "loader/payload_a.bin").read_bytes()
        self.reads = []

    def read(self, addr, n):
        self.reads.append(addr)
        for a, b in self.extra.items():
            if a <= addr < a + len(b):
                return b[addr - a:addr - a + n]
        if 0x1d00000 <= addr < 0x2100000:
            return bytes(self.data[addr - 0x1d00000:addr - 0x1d00000 + n])
        if 0x40000 <= addr < 0x85000:
            return bytes(self.low[addr:addr + n])
        if 0x20000 <= addr < 0x920000:
            return self.prog[addr - 0x20000:addr - 0x20000 + n]
        return bytes(self.low[addr:addr + n])

    def words(self, area, index, count):
        assert area == 0x20
        return bytes(self.low[0x49000 + index * 2:0x49000 + (index + count) * 2])


def prof_addr(prof, key):
    return int(prof["settings"][key], 16)


def nova_release_zip(path, firmware=None, version="1.0.0", payload=b"LDR", extra_files=None,
                     manifest_overrides=None):
    """A small valid NOVA release archive, for tests that do not need real payloads."""
    path = Path(path)
    files = {"GX80LDR.BIN": payload}
    files.update(extra_files or {})
    manifest = {
        "name": "NOVA", "format": 1, "version": version, "loader_api_level": 1,
        "files": [{"path": n, "size": len(d), "sha256": hashlib.sha256(d).hexdigest()}
                  for n, d in files.items()],
    }
    if firmware is not None:
        manifest["firmware"] = firmware
    manifest.update(manifest_overrides or {})
    with zipfile.ZipFile(path, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
        z.writestr("NOVA-MANIFEST.json", json.dumps(manifest))
    return path
