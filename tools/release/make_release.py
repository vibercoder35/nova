#!/usr/bin/env python3
"""make_release.py - MAINTAINER tool: package a NOVA build as a release archive.

Usage
  python make_release.py BUILD_DIR [BUILD_DIR ...] --version 0.9.0 [--out DIR]
                         [--api-level N] [--build-date YYYY-MM-DDTHH:MM:SSZ]
                         [--include-luts] [--extra FILE ...]

Each BUILD_DIR is searched (top level only, in the order given) for the files of a
NOVA build.  The result is  <out>/NOVA-<version>.zip  plus  <out>/NOVA-<version>.zip.sha256.

Archive layout = card layout.  Every entry sits exactly where it must sit on the SD card
root, so a user can simply unpack the archive onto the card:

  GX80LDR.BIN          card dispatcher (card layout: CARD=1 build, with NOVA12.BIN + NOVA13.BIN),
                       or the NOVA payload (legacy: built as GX80LDR_nova.BIN, renamed here)
  NOVA12.BIN           NOVA for firmware 1.2 (card layout)
  NOVA13.BIN           NOVA for firmware 1.3 (card layout)
  NOVALUTS.BIN         LUT pack
  THEME2UI.BIN         menu theme data
  THEMEDCW.BIN         menu theme data
  NOVALANG.BIN         translations (optional, only if present in the build)
  LUTS/*.CUB           sample LUTs (only with --include-luts; never overwrite user files)
  NOVA-MANIFEST.json   version, build date, loader API level, size + SHA-256 per file
  README.txt           short plain-text instructions

Determinism: entries are sorted, timestamps and permissions are fixed, the build date
comes from --build-date, else SOURCE_DATE_EPOCH, else the newest input file mtime.
The same inputs therefore always give a zip with the same SHA-256.

Standard library only.  Exit codes: 0 ok, 1 packaging error, 2 usage error.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from pathlib import Path

MANIFEST_NAME = "NOVA-MANIFEST.json"
README_NAME = "README.txt"
MANIFEST_FORMAT = 1
DEFAULT_API_LEVEL = 1
ZIP_DATE_TIME = (2020, 1, 1, 0, 0, 0)   # fixed timestamp for every zip entry
ZIP_FILE_MODE = 0o100644                 # regular file, rw-r--r--

# Card-dispatcher layout (mod: CARD=1 ./build.sh -> out/card_<build>/): GX80LDR.BIN is the small dispatcher that
# starts NOVA12.BIN on firmware 1.2 and NOVA13.BIN on firmware 1.3. One release then serves both firmware versions.
DISPATCHER_FILES = [
    ("GX80LDR.BIN", ["GX80LDR.BIN"], True),
    ("NOVA12.BIN", ["NOVA12.BIN"], True),
    ("NOVA13.BIN", ["NOVA13.BIN"], True),
]
DISPATCHER_FIRMWARE = ["1.2", "1.3"]
DISPATCHER_MAX = 2048          # the dispatcher must fit 2 KiB (fwdisp.ld)

# (card name, accepted source names in build dir, required?) -- legacy single-payload layout (firmware 1.2 only)
CARD_FILES = [
    ("GX80LDR.BIN", ["GX80LDR_nova.BIN"], True),
    ("NOVALUTS.BIN", ["NOVALUTS.BIN"], True),
    ("THEME2UI.BIN", ["THEME2UI.BIN"], True),
    ("THEMEDCW.BIN", ["THEMEDCW.BIN"], True),
    ("NOVALANG.BIN", ["NOVALANG.BIN"], False),
]

# Files that NOVA itself creates on the card. They must never be shipped in a release,
# because unpacking the archive would overwrite the user's settings.
# Files that NOVA itself creates on the card. A release must never contain them,
# because unpacking the archive would overwrite the user's settings or state.
USER_STATE_RE = re.compile(r"^(NOVA\.CFG|NOVA\.RUN|NOVA\.NEW|NOVACS\d\d\.BIN|NOVA\d{4}\.BMP|"
                           r"LOOK\d\d\.GXL|LUT\d\d\.GX3|UCAMSTAL\.TXT)\Z", re.IGNORECASE)
# Root names that collide with folders NOVA or the installer use on the card.
RESERVED_ROOT_NAMES = {"LUTS", "GX80HOLD", "NOVA-BACKUP", "NOVA-REMOVED"}
DOS_DEVICE_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
                              "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"})

SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\Z"
)
NAME_83_RE = re.compile(r"^[A-Z0-9_~!#$%&'()@^{}-]{1,8}(\.[A-Z0-9_~!#$%&'()@^{}-]{1,3})?\Z")
BUILD_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")


class ReleaseError(Exception):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_83(name: str) -> bool:
    return bool(NAME_83_RE.fullmatch(name))


def is_dos_reserved(name: str) -> bool:
    return name.split(".", 1)[0].upper() in DOS_DEVICE_NAMES


def check_version(version: str) -> str:
    if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
        raise ReleaseError(f"version {version!r} is not a semantic version (e.g. 0.9.0 or 0.9.0-dev)")
    return version


def find_source(build_dirs: list[Path], names: list[str]) -> list[Path]:
    """All top-level files in build_dirs matching one of names, in search order."""
    hits = []
    for d in build_dirs:
        for n in names:
            p = d / n
            if p.is_file():
                hits.append(p)
    return hits


def collect(build_dirs: list[Path], include_luts: bool = False, extras: list[Path] | None = None,
            warn=print) -> dict[str, Path]:
    """Return {card path (posix): source file}."""
    for d in build_dirs:
        if not d.is_dir():
            raise ReleaseError(f"build directory not found: {d}")
    out: dict[str, Path] = {}
    dispatcher = bool(find_source(build_dirs, ["NOVA12.BIN", "NOVA13.BIN"]))
    table = (DISPATCHER_FILES + CARD_FILES[1:]) if dispatcher else CARD_FILES
    for card_name, sources, required in table:
        hits = find_source(build_dirs, sources)
        if not hits:
            if required:
                raise ReleaseError(f"required file missing: {card_name} (looked for {', '.join(sources)} "
                                   f"in {', '.join(str(d) for d in build_dirs)})")
            continue
        chosen = hits[0]
        digests = {sha256_bytes(h.read_bytes()) for h in hits}
        if len(digests) > 1:
            raise ReleaseError(f"{card_name}: different versions found in several build dirs: "
                               f"{', '.join(str(h) for h in hits)} - pass only the right one")
        out[card_name] = chosen
    if dispatcher and out["GX80LDR.BIN"].stat().st_size > DISPATCHER_MAX:
        raise ReleaseError(f"GX80LDR.BIN is {out['GX80LDR.BIN'].stat().st_size} bytes: with NOVA12.BIN / NOVA13.BIN "
                           f"it must be the card dispatcher (at most {DISPATCHER_MAX} bytes), not a NOVA payload")
    reserved = {MANIFEST_NAME.upper(), README_NAME.upper()}
    for extra in extras or []:
        if not extra.is_file():
            raise ReleaseError(f"extra file not found: {extra}")
        key = extra.name.upper()
        if key in reserved:
            raise ReleaseError(f"extra file {extra} would replace the release's own {key}; pick another name")
        if key in RESERVED_ROOT_NAMES:
            raise ReleaseError(f"extra file {extra} has the reserved name {key}, which collides with a folder "
                               f"NOVA or the installer uses on the card")
        if key in out:
            raise ReleaseError(f"extra file {extra} would replace {out[key]} (both are {key}); pass only one of them")
        out[key] = extra
    if include_luts:
        for d in build_dirs:
            luts = d / "LUTS"
            if luts.is_dir():
                for p in sorted(luts.iterdir()):
                    if p.is_file():
                        key = "LUTS/" + p.name.upper()
                        if key in out:
                            if sha256_bytes(out[key].read_bytes()) != sha256_bytes(p.read_bytes()):
                                raise ReleaseError(f"two different LUT files map to the same card name {key}: "
                                                   f"{out[key]} and {p}")
                            continue
                        out[key] = p
    if include_luts and not any(k.startswith("LUTS/") for k in out):
        raise ReleaseError("--include-luts was given but no LUTS/*.CUB files were found in the build folders")
    for card_path in out:
        base = card_path.rsplit("/", 1)[-1]
        if "/" not in card_path and base.upper() in RESERVED_ROOT_NAMES:
            raise ReleaseError(f"{card_path} is a reserved folder name on the card; it must not be in a release")
        if USER_STATE_RE.fullmatch(base):
            raise ReleaseError(f"{card_path} is a file NOVA creates itself; it must not be in a release")
        if is_dos_reserved(base):
            raise ReleaseError(f"{card_path} is a reserved device name on Windows/FAT; it must not be in a release")
        if not is_83(base):
            raise ReleaseError(f"{card_path} is not an 8.3 file name; the camera cannot read it")
        if card_path.startswith("LUTS/") and not base.endswith(".CUB"):
            raise ReleaseError(f"{card_path}: LUT files must use the .CUB extension")
    return out


def default_build_date(sources: list[Path]) -> str:
    sde = os.environ.get("SOURCE_DATE_EPOCH")
    if sde:
        try:
            ts = int(sde)
        except ValueError:
            raise ReleaseError(f"SOURCE_DATE_EPOCH {sde!r} is not a whole number of seconds") from None
    else:
        ts = int(max(p.stat().st_mtime for p in sources))
    try:
        if ts < 0:
            raise ValueError("must not be negative")
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError) as e:
        raise ReleaseError(f"build date (SOURCE_DATE_EPOCH {ts}) is out of range: {e}") from None


def check_build_date(s: str) -> str:
    if not isinstance(s, str) or not BUILD_DATE_RE.fullmatch(s):
        raise ReleaseError(f"build date {s!r} must look like 2026-11-20T21:55:00Z")
    try:
        _dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ReleaseError(f"build date {s!r} must look like 2026-11-20T21:55:00Z") from None
    return s


def readme_text(version: str, build_date: str, api_level: int, dual_firmware: bool = True,
                include_luts: bool = False) -> str:
    firmware_line = ("  Firmware 1.2 and 1.3: GX80LDR.BIN starts NOVA12.BIN or NOVA13.BIN to match."
                     if dual_firmware else
                     "  Built for camera firmware 1.2 (single-file layout: GX80LDR.BIN is NOVA itself).")
    luts_line = ("     This archive includes sample LUTs in the LUTS folder. The helper never\r\n"
                 "     overwrites your own LUTs; when unpacking by hand, do not replace them.\r\n"
                 if include_luts else
                 "     Your NOVA.CFG and LUTS folder are not part of this archive and stay untouched.\r\n")
    lines = [
        f"NOVA {version} for the Panasonic Lumix DMC-GX80",
        f"Build date: {build_date}    Required loader API level: {api_level}",
        "",
        "Unofficial community modification. No warranty. Not affiliated with Panasonic.",
        "",
        "INSTALL / UPDATE",
        "  Your camera must already be prepared for NOVA (first-time installation guide:",
        "  https://github.com/frxncyyy/nova/blob/main/docs/installation-first-time.md).",
        firmware_line,
        "  1. Copy everything in this archive to the ROOT of the SD card",
        "     (GX80LDR.BIN must end up next to the DCIM folder, not inside a subfolder).",
        "     Replace existing NOVA files when asked. Your NOVA.CFG is never part of",
        "     this archive and stays untouched.",
        luts_line.rstrip("\r\n"),
        "  2. Eject the card safely, put it in the camera, switch on.",
        "  Or use the helper:  python nova_card.py install NOVA-" + version + ".zip <card>",
        "",
        "DISABLE",
        "  Once: hold DISP while switching on.",
        "  Completely: remove the card or delete GX80LDR.BIN - the camera starts stock.",
        "  NOVA never writes to the camera's internal memory.",
        "",
        "Every file's SHA-256 is listed in " + MANIFEST_NAME + ".",
        "Full guide and docs: the NOVA project, https://github.com/frxncyyy/nova (README.md, docs/).",
        "",
    ]
    return "\r\n".join(lines)


def build_manifest(files: dict[str, bytes], version: str, build_date: str, api_level: int) -> dict:
    m = {
        "name": "NOVA",
        "format": MANIFEST_FORMAT,
        "version": version,
        "build_date": build_date,
        "loader_api_level": int(api_level),
        "files": [
            {"path": p, "size": len(files[p]), "sha256": sha256_bytes(files[p])}
            for p in sorted(files)
        ],
    }
    if "NOVA12.BIN" in files and "NOVA13.BIN" in files:
        m["firmware"] = list(DISPATCHER_FIRMWARE)     # one release for both firmware versions (card dispatcher)
    return m


def _zinfo(name: str) -> zipfile.ZipInfo:
    zi = zipfile.ZipInfo(name, date_time=ZIP_DATE_TIME)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = ZIP_FILE_MODE << 16
    zi.create_system = 3  # unix, fixed so the host OS does not change the bytes
    return zi


def write_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name in sorted(entries):
            zf.writestr(_zinfo(name), entries[name], compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return buf.getvalue()


def _atomic_write(path: Path, data: bytes) -> None:
    """Write to a temporary file next to `path`, flush it to disk, then rename it into place."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def make_release(build_dirs: list[Path], version: str, out_dir: Path, api_level: int = DEFAULT_API_LEVEL,
                 build_date: str | None = None, include_luts: bool = False,
                 extras: list[Path] | None = None) -> tuple[Path, str, dict]:
    check_version(version)
    if int(api_level) < 1:
        raise ReleaseError("--api-level must be a positive integer")
    sources = collect([Path(d) for d in build_dirs], include_luts, extras)
    data = {p: src.read_bytes() for p, src in sources.items()}
    build_date = check_build_date(build_date) if build_date else default_build_date(list(sources.values()))
    dual = "NOVA12.BIN" in data and "NOVA13.BIN" in data
    luts_included = any(p.startswith("LUTS/") for p in data)
    data[README_NAME] = readme_text(version, build_date, api_level, dual, luts_included).encode("utf-8")
    manifest = build_manifest(data, version, build_date, api_level)
    entries = dict(data)
    entries[MANIFEST_NAME] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    blob = write_zip(entries)
    digest = sha256_bytes(blob)
    out_dir.mkdir(parents=True, exist_ok=True)
    zpath = out_dir / f"NOVA-{version}.zip"
    _atomic_write(zpath, blob)
    _atomic_write(out_dir / (zpath.name + ".sha256"), f"{digest}  {zpath.name}\n".encode("ascii"))
    return zpath, digest, manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Package a NOVA build as a deterministic release zip.")
    ap.add_argument("build_dirs", nargs="+", type=Path, help="build output directories, searched in order")
    ap.add_argument("--version", required=True, help="semantic version, e.g. 0.9.0 or 0.9.0-dev")
    ap.add_argument("--out", type=Path, default=Path("out"), help="output directory (default: ./out)")
    ap.add_argument("--api-level", type=int, default=DEFAULT_API_LEVEL,
                    help=f"loader/API level the payload requires (default {DEFAULT_API_LEVEL})")
    ap.add_argument("--build-date", help="UTC build date YYYY-MM-DDTHH:MM:SSZ (default: SOURCE_DATE_EPOCH "
                                          "or newest input file)")
    ap.add_argument("--include-luts", action="store_true", help="also ship BUILD_DIR/LUTS/*.CUB as samples")
    ap.add_argument("--extra", type=Path, action="append", default=[],
                    help="additional card-root file (e.g. a per-language file); repeatable")
    a = ap.parse_args(argv)
    try:
        zpath, digest, manifest = make_release(a.build_dirs, a.version, a.out, a.api_level, a.build_date,
                                               a.include_luts, a.extra)
    except ReleaseError as e:
        print(f"make_release: ERROR: {e}", file=sys.stderr)
        return 1
    print(f"NOVA {manifest['version']}  build {manifest['build_date']}  loader API level "
          f"{manifest['loader_api_level']}")
    for f in manifest["files"]:
        print(f"  {f['path']:<16} {f['size']:>9}  {f['sha256']}")
    print(f"wrote {zpath}")
    print(f"SHA-256 {digest}  {zpath.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
