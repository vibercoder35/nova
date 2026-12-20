#!/usr/bin/env python3
"""nova_card.py - put NOVA on an SD card for the Panasonic Lumix DMC-GX80, check it, or take it off.

Needs only Python 3.8+ (standard library); works on Windows, macOS and Linux.
It only ever touches the SD card you name. It never talks to the camera itself.

  python nova_card.py verify  NOVA-0.9.0.zip
  python nova_card.py install NOVA-0.9.0.zip  E:\\          (Windows)
  python nova_card.py install NOVA-0.9.0.zip  /Volumes/LUMIX   (macOS)
  python nova_card.py status  /media/me/LUMIX
  python nova_card.py remove  /media/me/LUMIX

install   checks the archive, backs up an existing GX80LDR.BIN, NOVA12/13.BIN, NOVA.CFG and NOVA-MANIFEST.json
          to NOVA-backup/<date-time>/ on the card, copies the new files, then reads every file
          back from the card and checks its SHA-256.  Your NOVA.CFG (settings) and your LUTS
          folder are never deleted or overwritten.
remove    moves NOVA's files to NOVA-removed/<date-time>/ on the card.  Photos, videos and
          your LUTS folder are left exactly where they are.

A card is recognised by its DCIM folder (the camera creates it the first time it uses a
card).  For any other folder, install and remove refuse to write unless you add --force.

Exit codes: 0 ok | 1 verification failed / files do not match | 2 cannot start (bad
arguments, not a camera card, not enough space) | 3 writing to the card failed part-way.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
import zlib
from pathlib import Path, PurePosixPath

TOOL_VERSION = "1.0.0"
MANIFEST_NAME = "NOVA-MANIFEST.json"
README_NAME = "README.txt"
SUPPORTED_FORMAT = 1
MAX_MANIFEST_BYTES = 1 << 20            # a release manifest is a few KB
MAX_MEMBER_BYTES = 64 << 20             # releases are a few MB; refuse absurd declared sizes before reading
MAX_ARCHIVE_MEMBERS = 256               # releases have a handful of files; refuse huge entry lists
MAX_ARCHIVE_BYTES = 128 << 20           # cap the total declared uncompressed size too
ZIP_READ_ERRORS = (zipfile.BadZipFile, OSError, zlib.error, RuntimeError, NotImplementedError, EOFError, ValueError)
PAYLOAD = "GX80LDR.BIN"
SETTINGS = "NOVA.CFG"
BACKUP_DIR = "NOVA-backup"
REMOVED_DIR = "NOVA-removed"
LUTS_DIR = "LUTS"
# Names NOVA uses on the card root (besides what a manifest lists).
KNOWN_NOVA_FILES = [PAYLOAD, "NOVA12.BIN", "NOVA13.BIN", "NOVALUTS.BIN", "THEME2UI.BIN", "THEMEDCW.BIN", "NOVALANG.BIN", SETTINGS,
                    MANIFEST_NAME, README_NAME]
# Files that NOVA or its camera modes create on the card. A release must never contain them.
NOVA_CREATED_RE = re.compile(r"^(NOVA\.CFG|NOVA\.RUN|NOVA\.NEW|NOVACS\d\d\.BIN|NOVA\d{4}\.BMP|"
                             r"LOOK\d\d\.GXL|LUT\d\d\.GX3|UCAMSTAL\.TXT)\Z", re.IGNORECASE)
# Root names that collide with folders the installer or NOVA uses on the card.
RESERVED_ROOT_NAMES = frozenset({LUTS_DIR.upper(), "GX80HOLD", BACKUP_DIR.upper(), REMOVED_DIR.upper()})
NAME_83_RE = re.compile(r"^[A-Z0-9_~!#$%&'()@^{}-]{1,8}(\.[A-Z0-9_~!#$%&'()@^{}-]{1,3})?\Z")
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\Z"
)
SHA_RE = re.compile(r"^[0-9a-f]{64}\Z")
BUILD_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
DOS_DEVICE_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
                              "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"})


def is_dos_reserved(name: str) -> bool:
    return name.split(".", 1)[0].upper() in DOS_DEVICE_NAMES

EXIT_OK, EXIT_MISMATCH, EXIT_USAGE, EXIT_WRITE = 0, 1, 2, 3


class NovaError(Exception):
    def __init__(self, msg: str, code: int = EXIT_MISMATCH):
        super().__init__(msg)
        self.code = code


def say(msg: str = "") -> None:
    print(msg, flush=True)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stamp() -> str:
    return _dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def unique_dir(parent: Path, name: str) -> Path:
    d = parent / name
    n = 2
    while d.exists():
        d = parent / f"{name}-{n}"
        n += 1
    return d


# ---------------------------------------------------------------- release archive

def check_member_path(path) -> str:
    if not isinstance(path, str) or not path:
        raise NovaError("manifest: file entry without a path")
    if "\x00" in path or "\\" in path or path.startswith("/") or ":" in path:
        raise NovaError(f"manifest: unsafe path {path!r}")
    parts = PurePosixPath(path).parts
    if not parts or any(p in ("", ".", "..") for p in parts) or len(parts) > 2:
        raise NovaError(f"manifest: unsafe path {path!r}")
    if path != "/".join(parts):
        raise NovaError(f"manifest: path {path!r} is not in canonical form")
    if len(parts) == 2 and parts[0] != LUTS_DIR:
        raise NovaError(f"manifest: only the LUTS folder may contain files, not {path!r}")
    base = parts[-1]
    if len(parts) == 1 and base.upper() in RESERVED_ROOT_NAMES:
        raise NovaError(f"manifest: {path!r} collides with a folder NOVA uses on the card")
    if is_dos_reserved(base):
        raise NovaError(f"manifest: {path!r} is a reserved device name on Windows/FAT")
    if path != README_NAME and not NAME_83_RE.fullmatch(base):
        raise NovaError(f"manifest: {path!r} is not an 8.3 name the camera can read")
    if len(parts) == 2 and not base.endswith(".CUB"):
        raise NovaError(f"manifest: LUT files must use the .CUB extension, not {path!r}")
    if NOVA_CREATED_RE.fullmatch(base):
        raise NovaError(f"manifest: {path!r} is created by NOVA on the card and must not be in a release")
    return path


def validate_manifest(m) -> dict:
    if not isinstance(m, dict):
        raise NovaError("manifest: not a JSON object")
    if m.get("name") != "NOVA":
        raise NovaError("manifest: this is not a NOVA release")
    fmt = m.get("format")
    if not isinstance(fmt, int) or isinstance(fmt, bool) or fmt < 1:
        raise NovaError("manifest: missing or invalid format number")
    if fmt > SUPPORTED_FORMAT:
        raise NovaError(f"manifest format {fmt} is newer than this tool understands ({SUPPORTED_FORMAT}); "
                        f"please get the latest nova_card.py", EXIT_USAGE)
    if not isinstance(m.get("version"), str) or not SEMVER_RE.fullmatch(m["version"]):
        raise NovaError("manifest: missing or invalid version")
    if "build_date" in m:
        bd = m["build_date"]
        if not isinstance(bd, str) or not BUILD_DATE_RE.fullmatch(bd):
            raise NovaError("manifest: invalid build_date")
        try:
            _dt.datetime.strptime(bd, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            raise NovaError("manifest: invalid build_date") from None
    if "firmware" in m:
        fw = m["firmware"]
        if isinstance(fw, list):
            valid_fw = bool(fw) and all(isinstance(x, str) and x for x in fw)
        else:
            valid_fw = isinstance(fw, str) and bool(fw)
        if not valid_fw:
            raise NovaError("manifest: invalid firmware field")
    lvl = m.get("loader_api_level")
    if not isinstance(lvl, int) or isinstance(lvl, bool) or lvl < 1:
        raise NovaError("manifest: missing or invalid loader_api_level")
    files = m.get("files")
    if not isinstance(files, list) or not files:
        raise NovaError("manifest: file list is empty")
    seen = set()
    for f in files:
        if not isinstance(f, dict):
            raise NovaError("manifest: bad file entry")
        p = check_member_path(f.get("path"))
        if p.upper() in seen:
            raise NovaError(f"manifest: {p} listed twice")
        seen.add(p.upper())
        if isinstance(f.get("size"), bool) or not isinstance(f.get("size"), int) or f["size"] < 0:
            raise NovaError(f"manifest: bad size for {p}")
        if not isinstance(f.get("sha256"), str) or not SHA_RE.fullmatch(f["sha256"]):
            raise NovaError(f"manifest: bad sha256 for {p}")
    if PAYLOAD not in seen:
        raise NovaError(f"manifest: release does not contain {PAYLOAD}")
    return m


class Release:
    """A verified NOVA release archive, held in memory (releases are a few MB)."""

    def __init__(self, zip_path: Path):
        self.path = Path(zip_path)
        if not self.path.is_file():
            raise NovaError(f"archive not found: {self.path}", EXIT_USAGE)
        try:
            with zipfile.ZipFile(self.path) as zf:
                infos = zf.infolist()
                if len(infos) > MAX_ARCHIVE_MEMBERS:
                    raise NovaError(f"archive has {len(infos)} entries - too many for a NOVA release "
                                    f"(limit {MAX_ARCHIVE_MEMBERS})")
                all_names = [i.filename for i in infos]
                dirs = [i.filename for i in infos if i.is_dir() or i.filename.endswith("/")]
                if dirs:
                    raise NovaError("archive contains directory entries (not allowed in a NOVA release): "
                                    + ", ".join(repr(n) for n in dirs[:5]))
                if len({n.upper() for n in all_names}) != len(all_names):
                    raise NovaError("archive has duplicate entry names")
                total = sum(i.file_size for i in infos)
                if total > MAX_ARCHIVE_BYTES:
                    raise NovaError(f"archive expands to {total} bytes - too big for a NOVA release "
                                    f"(limit {MAX_ARCHIVE_BYTES})")
                names = all_names
                if MANIFEST_NAME not in names:
                    raise NovaError(f"{MANIFEST_NAME} is missing - not a NOVA release archive")
                minfo = zf.getinfo(MANIFEST_NAME)
                if minfo.file_size > MAX_MANIFEST_BYTES:
                    raise NovaError(f"{MANIFEST_NAME} is {minfo.file_size} bytes - too big to be a NOVA manifest")
                try:
                    self.manifest_bytes = zf.read(MANIFEST_NAME)
                except ZIP_READ_ERRORS as e:
                    raise NovaError(f"{MANIFEST_NAME} cannot be read ({e})") from None
                try:
                    self.manifest = validate_manifest(json.loads(self.manifest_bytes.decode("utf-8")))
                except ValueError as e:
                    raise NovaError(f"{MANIFEST_NAME} is not valid JSON: {e}") from None
                listed = {f["path"] for f in self.manifest["files"]}
                errors = []
                extra = sorted(set(names) - listed - {MANIFEST_NAME})
                for n in extra:
                    errors.append(f"{n!r}: in the archive but not in the manifest")
                self.data: dict[str, bytes] = {}
                for f in self.manifest["files"]:
                    p = f["path"]
                    if p not in names:
                        errors.append(f"{p}: MISSING from the archive")
                        continue
                    info = zf.getinfo(p)
                    if info.file_size != f["size"]:
                        errors.append(f"{p}: size {info.file_size} in the archive but manifest says {f['size']} "
                                      f"(not read)")
                        continue
                    if info.file_size > MAX_MEMBER_BYTES:
                        errors.append(f"{p}: {info.file_size} bytes is too big for a NOVA release file (not read)")
                        continue
                    if info.flag_bits & 0x1:
                        errors.append(f"{p}: cannot be read (the archive entry is encrypted)")
                        continue
                    try:
                        b = zf.read(p)
                    except ZIP_READ_ERRORS as e:
                        errors.append(f"{p}: cannot be read ({e})")
                        continue
                    if len(b) != f["size"]:
                        errors.append(f"{p}: size {len(b)} but manifest says {f['size']}")
                    elif sha256_bytes(b) != f["sha256"]:
                        errors.append(f"{p}: SHA-256 does not match the manifest (file is corrupted)")
                    else:
                        self.data[p] = b
        except zipfile.BadZipFile as e:
            raise NovaError(f"{self.path.name} is not a valid zip archive ({e})") from None
        if errors:
            raise NovaError("archive verification FAILED:\n  " + "\n  ".join(errors))

    @property
    def version(self) -> str:
        return self.manifest["version"]

    @property
    def files(self) -> list[dict]:
        return self.manifest["files"]


# ---------------------------------------------------------------- card helpers

def find_ci(directory: Path, name: str) -> Path | None:
    """Existing entry in directory whose name equals name ignoring case (FAT is case-insensitive)."""
    try:
        with os.scandir(directory) as it:
            for e in it:
                if e.name.upper() == name.upper():
                    return directory / e.name
    except (FileNotFoundError, NotADirectoryError):
        return None
    return None


def card_path_of(card: Path, rel: str) -> Path | None:
    """Locate rel ('X.BIN' or 'LUTS/X.CUB') on the card, case-insensitively. None if absent."""
    cur = card
    for part in PurePosixPath(rel).parts:
        nxt = find_ci(cur, part)
        if nxt is None:
            return None
        cur = nxt
    return cur


def target_path(card: Path, rel: str) -> Path:
    """Where rel should be written: the existing spelling if present, else the manifest spelling."""
    parts = PurePosixPath(rel).parts
    cur = card
    for part in parts:
        nxt = find_ci(cur, part)
        cur = nxt if nxt is not None else cur / part
    return cur


def check_card(card: Path, force: bool) -> None:
    if not card.exists():
        raise NovaError(f"card path not found: {card}", EXIT_USAGE)
    if not card.is_dir():
        raise NovaError(f"card path is not a folder: {card}", EXIT_USAGE)
    dcim = find_ci(card, "DCIM")
    if dcim is None or not dcim.is_dir():
        if force:
            say(f"WARNING: {card} has no DCIM folder; continuing because of --force.")
        else:
            raise NovaError(
                f"{card} does not look like a camera SD card (no DCIM folder).\n"
                f"  Give the card's top folder (e.g. E:\\ or /Volumes/LUMIX). If the card is new, put it in\n"
                f"  the camera and take one photo first, or add --force if you are sure.", EXIT_USAGE)


def copy_verified(src: Path, dst: Path) -> None:
    data = src.read_bytes()
    write_file(dst, data)
    if sha256_file(dst) != sha256_bytes(data):
        raise NovaError(f"backup copy of {src.name} does not match the original", EXIT_WRITE)


def fsync_dir(d: Path) -> None:
    """Make the directory entries of `d` (a file created or renamed in it) durable. Not available on Windows, where
    flushing the file handle is what there is; harmless there."""
    if os.name == "nt":
        return
    try:
        fd = os.open(str(d), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_file(dst: Path, data: bytes) -> None:
    """Write `dst` so that it survives taking the card out: data flushed, then the rename flushed too. (Until
    2026-11-23 only the data was flushed: on a card taken out without ejecting, the last file could stay named
    '*.novatmp' and the camera could not find it.)"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".novatmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dst)
    except BaseException:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise
    fsync_dir(dst.parent)


# ---------------------------------------------------------------- commands

def cmd_verify(a) -> int:
    rel = Release(a.zip)
    m = rel.manifest
    say(f"NOVA {m['version']}  (build {m.get('build_date', '?')}, needs loader API level {m['loader_api_level']})")
    for f in rel.files:
        say(f"  OK  {f['path']:<16} {f['size']:>9} bytes  {f['sha256'][:16]}...")
    say(f"archive SHA-256: {sha256_file(rel.path)}")
    say("Archive is complete and every file matches its SHA-256.")
    return EXIT_OK


def cmd_install(a) -> int:
    rel = Release(a.zip)
    card = Path(a.card)
    check_card(card, a.force)
    say(f"Release NOVA {rel.version} verified ({len(rel.files)} files).")

    # Plan: which files to write. User LUTs that already exist are never overwritten.
    plan: list[tuple[str, Path, bytes]] = []
    skipped = []
    for f in rel.files:
        p = f["path"]
        dst = target_path(card, p)
        if p.startswith(LUTS_DIR + "/") and dst.exists():
            skipped.append(p)
            continue
        plan.append((p, dst, rel.data[p]))
    # Payload last, so an interrupted copy never leaves a new payload with old data files.
    plan.sort(key=lambda t: (t[0] == PAYLOAD, t[0]))

    # Back up every existing file the install will overwrite, plus the settings file and old manifest.
    backups = []
    seen_backups = set()
    for _, dst, _ in plan:
        if dst.is_file():
            key = str(dst).upper()
            if key not in seen_backups:
                seen_backups.add(key)
                backups.append(dst)
    for n in (SETTINGS, MANIFEST_NAME):
        x = card_path_of(card, n)
        if x is not None and x.is_file() and str(x).upper() not in seen_backups:
            seen_backups.add(str(x).upper())
            backups.append(x)
    need = sum(len(d) for _, _, d in plan) + len(rel.manifest_bytes) + sum(b.stat().st_size for b in backups)
    free = shutil.disk_usage(card).free
    if free < need + 64 * 1024:
        raise NovaError(f"not enough free space on the card: need {need // 1024} KiB, have {free // 1024} KiB",
                        EXIT_USAGE)

    if a.dry_run:
        for p, dst, _ in plan:
            say(f"  would write {dst}")
        for p in skipped:
            say(f"  would keep your existing {p}")
        for b in backups:
            say(f"  would back up {b.name}")
        return EXIT_OK

    written = []
    bdir = None
    try:
        if backups:
            dest = unique_dir(card / BACKUP_DIR, stamp())
            for b in backups:
                copy_verified(b, dest / b.name)
            bdir = dest
            say(f"Backed up {', '.join(b.name for b in backups)} to {bdir}")
        for p, dst, data in plan:
            write_file(dst, data)
            written.append((p, dst, data))
            say(f"  copied {p}")
        # Read everything back from the card and compare.
        bad = [p for p, dst, data in written if sha256_file(dst) != sha256_bytes(data)]
        if bad:
            raise NovaError("files on the card do not match after copying: " + ", ".join(bad) +
                            "\n  The card may be faulty. Try again or use another card.", EXIT_WRITE)
        mdst = target_path(card, MANIFEST_NAME)
        write_file(mdst, rel.manifest_bytes)
        if sha256_file(mdst) != sha256_bytes(rel.manifest_bytes):
            raise NovaError(f"{MANIFEST_NAME} on the card does not match after copying", EXIT_WRITE)
    except OSError as e:
        note = (f"your previous files are in {bdir}." if bdir is not None
                else "no backup was made (nothing was overwritten before the failure)." if not backups
                else "the backup could not be made.")
        raise NovaError(f"writing to the card failed: {e}\n  The card may now be partly updated. Fix the problem "
                        f"(card full? write-protect switch?) and run install again; {note}", EXIT_WRITE) from None

    for p in skipped:
        say(f"  kept your existing {p}")
    cfg = card_path_of(card, SETTINGS)
    say(f"Read back and verified {len(written) + 1} files on the card.")
    say(f"Settings: {'your NOVA.CFG was kept' if cfg else 'NOVA.CFG will be created by the camera on first use'}.")
    say(f"NOVA {rel.version} is installed. Eject the card safely before removing it.")
    return EXIT_OK


def read_card_manifest(card: Path) -> dict | None:
    mp = card_path_of(card, MANIFEST_NAME)
    if mp is None:
        return None
    try:
        return validate_manifest(json.loads(mp.read_text(encoding="utf-8")))
    except (ValueError, NovaError) as e:
        raise NovaError(f"{MANIFEST_NAME} on the card is damaged ({e}); reinstall NOVA") from None


def cmd_status(a) -> int:
    card = Path(a.card)
    if not card.is_dir():
        raise NovaError(f"card path not found or not a folder: {card}", EXIT_USAGE)
    if find_ci(card, "DCIM") is None:
        say(f"Note: {card} has no DCIM folder - is this really the camera card?")
    m = read_card_manifest(card)
    payload = card_path_of(card, PAYLOAD)
    rc = EXIT_OK
    if m is None:
        if payload:
            say(f"{PAYLOAD} is present, but there is no {MANIFEST_NAME}; version unknown "
                f"(installed by hand or by an older release). Reinstall with this tool to enable checks.")
        else:
            say("NOVA is not installed on this card (the camera will start stock).")
        rc = EXIT_MISMATCH
    else:
        say(f"Installed: NOVA {m['version']}  (build {m.get('build_date', '?')}, "
            f"loader API level {m['loader_api_level']})")
        for f in m["files"]:
            p = f["path"]
            optional = p.startswith(LUTS_DIR + "/") or p == README_NAME
            cp = card_path_of(card, p)
            if cp is None:
                state = "missing"
            elif cp.stat().st_size != f["size"] or sha256_file(cp) != f["sha256"]:
                state = "CHANGED" if not optional else "changed"
            else:
                state = "OK"
            if state == "missing" and not optional:
                state = "MISSING"
            if state in ("MISSING", "CHANGED"):
                rc = EXIT_MISMATCH
            say(f"  {state:<8} {p}")
        if rc == EXIT_OK:
            say("All NOVA files match the installed release.")
        else:
            say("Some NOVA files are missing or changed - run install again.")
    cfg = card_path_of(card, SETTINGS)
    say(f"Settings file NOVA.CFG: {'present' if cfg else 'not yet created'}")
    luts = card_path_of(card, LUTS_DIR)
    if luts and luts.is_dir():
        with os.scandir(luts) as it:
            n = sum(1 for e in it if e.is_file() and e.name.upper().endswith(".CUB"))
        say(f"Your LUTS folder: {n} .CUB file(s)")
    b = card_path_of(card, BACKUP_DIR)
    if b and b.is_dir():
        with os.scandir(b) as it:
            n = sum(1 for e in it if e.is_dir())
        say(f"Backups in {BACKUP_DIR}/: {n}")
    return rc


def cmd_remove(a) -> int:
    card = Path(a.card)
    check_card(card, a.force)
    names = set(KNOWN_NOVA_FILES)
    try:
        m = read_card_manifest(card)
    except NovaError as e:
        say(f"Note: {e}")
        m = None
    if m:
        names |= {f["path"] for f in m["files"] if "/" not in f["path"]}  # never the user's LUTS folder
    if a.keep_settings:
        names.discard(SETTINGS)
    found = []
    for n in sorted(names):
        p = card_path_of(card, n)
        if p is not None and p.is_file():
            found.append(p)
    with os.scandir(card) as it:
        card_entries = sorted(it, key=lambda e: e.name)
    for e in card_entries:
        if e.is_file() and NOVA_CREATED_RE.fullmatch(e.name) and e.name.upper() != SETTINGS:
            found.append(card / e.name)
    if not found:
        say("No NOVA files found on this card; nothing to do.")
        return EXIT_OK
    rdir = unique_dir(card / REMOVED_DIR, stamp())
    rdir.mkdir(parents=True)
    try:
        for p in found:
            shutil.move(str(p), str(rdir / p.name))
            say(f"  moved {p.name}")
    except OSError as e:
        raise NovaError(f"moving files failed: {e}", EXIT_WRITE) from None
    fsync_dir(rdir)
    fsync_dir(card)
    say(f"Moved {len(found)} file(s) to {rdir}.")
    say("Photos, videos and your LUTS folder were not touched. The camera will now start stock.")
    say(f"To use NOVA again, run install (or move the files back from {REMOVED_DIR}/).")
    return EXIT_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="nova_card.py", description="Install, check or remove NOVA on a GX80 SD card.")
    ap.add_argument("--version", action="version", version=f"nova_card.py {TOOL_VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("verify", help="check a release archive and every file's SHA-256")
    s.add_argument("zip", type=Path)
    s.set_defaults(fn=cmd_verify)
    s = sub.add_parser("install", help="verify a release and copy it to the card")
    s.add_argument("zip", type=Path)
    s.add_argument("card", type=Path, help="top folder of the SD card, e.g. E:\\ or /Volumes/LUMIX")
    s.add_argument("--force", action="store_true", help="write even if the folder has no DCIM folder")
    s.add_argument("--dry-run", action="store_true", help="only show what would be done")
    s.set_defaults(fn=cmd_install)
    s = sub.add_parser("status", help="show the installed NOVA version and check its files")
    s.add_argument("card", type=Path)
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("remove", help="move NOVA's files to NOVA-removed/ on the card")
    s.add_argument("card", type=Path)
    s.add_argument("--force", action="store_true", help="act even if the folder has no DCIM folder")
    s.add_argument("--keep-settings", action="store_true", help="leave NOVA.CFG on the card")
    s.set_defaults(fn=cmd_remove)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except NovaError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return e.code
    except OSError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return EXIT_WRITE
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return EXIT_WRITE


if __name__ == "__main__":
    sys.exit(main())
