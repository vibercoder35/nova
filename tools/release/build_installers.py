#!/usr/bin/env python3
"""Builds the NOVA Installer app for Linux, Windows and macOS. Run it on Linux:

    python3 tools/release/build_installers.py                  # all targets
    python3 tools/release/build_installers.py --only linux-x64
    python3 tools/release/build_installers.py --only win-x64,osx-arm64 --version 1.0.0

Each package is self-contained: the native app (Avalonia, .NET), the installer engine (installer/gx80inst,
pure Python) with its own Python runtime (python-build-standalone) and libusb. The user installs nothing.
Nothing here talks to a camera.

Downloads are cached in tools/release/.cache and verified: python-build-standalone against pinned per-file
SHA-256 values, the libusb wheels against the hashes pinned in installer/libusb-pins.txt.

Output (tools/release/out/installers/ in the repository; release/ in the maintainer's tree):
    NOVA-Installer-<ver>-linux-x64.tar.gz
    NOVA-Installer-<ver>-windows-x64.zip
    NOVA-Installer-<ver>-macos-arm64.zip      (contains "NOVA Installer.app")
    NOVA-Installer-<ver>-macos-x64.zip
    SHA256SUMS
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Two layouts, same script:
#   * the NOVA repository:  <repo>/tools/release/build_installers.py   (installer/, app/ at the repo root; the project
#     files the engine needs are committed in installer/project/)
#   * the maintainer's tree: <tree>/dist/build_installers.py            (dist/installer, dist/app; the project files
#     are the tree's own scripts, keys/ and loader/)
if (HERE.parent.parent / "installer" / "gx80inst").is_dir():
    LAYOUT = "repo"
    REPO = HERE.parent.parent
    INSTALLER, APP = REPO / "installer", REPO / "app"
    PROJECT = INSTALLER / "project"
    CACHE, OUT, WORK = HERE / ".cache", HERE / "out" / "installers", HERE / ".build"
    DOC_SOURCES = {"INSTALL-FIRST-TIME.md": REPO / "docs" / "installation-first-time.md",
                   "REGION-UNLOCK.md": REPO / "docs" / "region-unlock.md"}
else:
    LAYOUT = "tree"
    REPO = HERE.parent
    INSTALLER, APP = HERE / "installer", HERE / "app"
    PROJECT = REPO
    CACHE, OUT, WORK = HERE / ".cache", HERE / "release", HERE / ".build"
    DOC_SOURCES = {"INSTALL-FIRST-TIME.md": HERE / "INSTALL-FIRST-TIME.md",
                   "REGION-UNLOCK.md": HERE / "REGION-UNLOCK.md"}

PBS_REPO = "astral-sh/python-build-standalone"
# Pinned python-build-standalone release and per-asset SHA-256 values (from the release's SHA256SUMS, checked
# once when this pin was made). We never follow releases/latest or trust a remote checksum file at build time.
PBS_RELEASE = "20261201"
PBS_PYTHON = "3.12.16"
PBS_ASSETS = {
    "x86_64-unknown-linux-gnu": (
        "cpython-3.12.16+20261201-x86_64-unknown-linux-gnu-install_only.tar.gz",
        "ed82eead6b80ced86c75b6c7ecaa204e2dc4cb5b780eea0475f68414595afe55"),
    "x86_64-pc-windows-msvc": (
        "cpython-3.12.16+20261201-x86_64-pc-windows-msvc-install_only.tar.gz",
        "67d952ecde2c1e0b8d1ccc2912944e44399a7b6d67e5d23184d63c8ae6e8f4fa"),
    "aarch64-apple-darwin": (
        "cpython-3.12.16+20261201-aarch64-apple-darwin-install_only.tar.gz",
        "0e261d16dc690890b864c7e4895dd353b2b90d53177822ad3c16c5949e1417c2"),
    "x86_64-apple-darwin": (
        "cpython-3.12.16+20261201-x86_64-apple-darwin-install_only.tar.gz",
        "5f511089f588c511ed3c26bbbc1de5047dcbead229d2a715160f4dd159c0180e"),
}
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\Z"
)
SHA256_RE = re.compile(r"[0-9a-fA-F]{64}\Z")
LIBUSB_VERSION = "1.0.26.4"          # the version pinned (with hashes) in installer/libusb-pins.txt

TARGETS = {
    # key: (dotnet rid, python-build-standalone triple, libusb wheel tag, libusb file inside the wheel, label)
    "linux-x64": ("linux-x64", "x86_64-unknown-linux-gnu", "manylinux2014_x86_64", "libusb-1.0.so", "linux-x64"),
    "win-x64": ("win-x64", "x86_64-pc-windows-msvc", "win_amd64", "libusb-1.0.dll", "windows-x64"),
    "osx-arm64": ("osx-arm64", "aarch64-apple-darwin", "macosx_11_0_arm64", "libusb-1.0.dylib", "macos-arm64"),
    "osx-x64": ("osx-x64", "x86_64-apple-darwin", "macosx_10_9_x86_64", "libusb-1.0.dylib", "macos-x64"),
}

# Project files the engine reads at run time, relative to the repository root. The scripts are the project's own
# existing ones (never modified by the installer); the key is the project key the owner decided to publish.
PROJECT_FILES = [
    "gx80_usb_probe.py", "gx80_policy_probe.py", "gx80_ram_patch.py", "gx80_pubkey_patch.py",
    "gx80_backup_area.py", "gx80_sign.py",
    "keys/gx80_custom_p256.json",
    "loader/payload_a.bin", "loader/loader_v6_final.json",
    "dist/fw13/loader_v6_v13.json",
]
# Licence texts shipped in every package (source of truth: dist/licenses/). LICENSE.txt is NOVA's own licence.
LICENSES = {"LICENSE.txt": INSTALLER / "licenses" / "NOVA-LICENSE.txt",
            "THIRD-PARTY-NOTICES.txt": INSTALLER / "licenses" / "THIRD-PARTY-NOTICES.txt"}

# Parts of the Python runtime that the engine never uses (it needs only the standard library and ctypes).
PY_DROP = ["lib/python*/test", "lib/python*/idlelib", "lib/python*/tkinter", "lib/python*/turtledemo",
           "lib/python*/ensurepip", "lib/python*/lib2to3", "lib/python*/site-packages", "lib/python*/config-*",
           "lib/tcl*", "lib/tk*", "lib/itcl*", "lib/*.a", "lib/pkgconfig", "include", "share",
           "bin/pip*", "bin/idle*", "bin/2to3*", "bin/pydoc*", "bin/python3-config", "bin/python*-config",
           "Lib/test", "Lib/idlelib", "Lib/tkinter", "Lib/turtledemo", "Lib/ensurepip", "Lib/lib2to3",
           "Lib/site-packages", "tcl", "libs", "Scripts", "include", "DLLs/_tkinter.pyd", "DLLs/tcl*.dll",
           "DLLs/tk*.dll", "DLLs/_test*.pyd", "DLLs/_ctypes_test.pyd", "Doc"]


def log(*a):
    print("[build]", *a, flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_version(version: str) -> str:
    if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
        raise SystemExit(f"version {version!r} is not a semantic version (e.g. 1.0.0 or 1.0.0-rc.1)")
    return version


def read_engine_version(init_file: Path) -> str:
    try:
        text = Path(init_file).read_text(encoding="utf-8")
    except OSError as e:
        raise SystemExit(f"cannot read __version__ from {init_file}: {e}") from None
    m = re.search(r'^__version__ = "([^"]+)"\s*$', text, re.M)
    if not m:
        raise SystemExit(f"cannot read __version__ from {init_file}")
    return validate_version(m.group(1))


def merge_checksums(sums: Path, made: list[Path], match_prefix: str | None = None) -> dict:
    """Update a SHA256SUMS-style file for the archives in `made` and write it atomically.

    Entries for other archives that still exist in the same folder are kept (so building one target does not drop
    the checksums of the others); entries for files that no longer exist there are removed. When `match_prefix`
    is given, old entries that do not start with it are dropped too (for example entries from a previous version).
    Returns the mapping."""
    sums = Path(sums)
    entries: dict[str, str] = {}
    def plain_name(n: str) -> bool:
        return bool(n) and n not in (".", "..") and not any(c in n for c in "/\\\x00")

    if sums.is_file():
        for line in sums.read_text(encoding="ascii", errors="replace").splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2 and SHA256_RE.fullmatch(parts[0]):
                name = parts[1].strip()
                if plain_name(name):
                    entries[name] = parts[0]
    if match_prefix is not None:
        entries = {n: h for n, h in entries.items() if n.startswith(match_prefix)}
    for f in made:
        entries[Path(f).name] = sha256(Path(f))
    entries = {n: h for n, h in entries.items() if plain_name(n) and (sums.parent / n).is_file()}
    tmp = sums.with_name(sums.name + ".tmp")
    try:
        tmp.write_text("".join(f"{h}  {n}\n" for n, h in sorted(entries.items())), encoding="ascii")
        os.replace(tmp, sums)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return entries


def fetch(url: str, dest: Path) -> Path:
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    log("downloading", url)
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "nova-installer-build"})
        with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        tmp.replace(dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return dest


def getjson(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "nova-installer-build"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


# ------------------------------------------------------------------------------------------------ downloads

def python_runtime(triple: str) -> Path:
    asset = PBS_ASSETS.get(triple)
    if asset is None:
        raise SystemExit(f"no pinned python-build-standalone asset for {triple}")
    name, want = asset
    url = f"https://github.com/{PBS_REPO}/releases/download/{PBS_RELEASE}/{urllib.parse.quote(name)}"
    path = fetch(url, CACHE / name)
    if sha256(path) != want:
        path.unlink(missing_ok=True)
        raise SystemExit(f"SHA-256 of {name} does not match the pinned hash for python-build-standalone "
                         f"{PBS_RELEASE}; the download was deleted")
    log("python runtime", name, "verified (pinned)")
    return path


def validate_nova_bundle(nova: Path, expected_version: str | None = None) -> None:
    """Check the release zip bundled with the installer: archive integrity, version, and sidecar if present."""
    nova = Path(nova)
    sys.path.insert(0, str(HERE))
    try:
        import nova_card
    finally:
        try:
            sys.path.remove(str(HERE))
        except ValueError:
            pass
    try:
        rel = nova_card.Release(nova)
    except nova_card.NovaError as e:
        raise SystemExit(f"bundled NOVA archive {nova.name} is invalid: {e}") from None
    if expected_version is not None and rel.version != expected_version:
        raise SystemExit(f"bundled NOVA archive {nova.name} is version {rel.version}, but this build is "
                         f"version {expected_version}; put the matching release zip in installer/data/nova/")
    side = Path(str(nova) + ".sha256")
    if side.is_file():
        parts = side.read_text(encoding="ascii", errors="replace").split()
        want_name = parts[1].lstrip("*") if len(parts) > 1 else nova.name
        if not parts or len(parts[0]) != 64 or parts[0].lower() != sha256(nova) or want_name != nova.name:
            raise SystemExit(f"{side.name} does not match {nova.name}; refusing to bundle a mismatched release")


def _pinned_libusb_wheel(tag: str) -> tuple[Path, str]:
    """Fetch one libusb-package wheel and verify its PyPI and local pinned hashes."""
    pinned = set(re.findall(r"sha256:([0-9a-f]{64})", (INSTALLER / "libusb-pins.txt").read_text()))
    meta = getjson(f"https://pypi.org/pypi/libusb-package/{LIBUSB_VERSION}/json")
    f = next((x for x in meta.get("urls", []) if x.get("filename", "").endswith(".whl") and tag in x["filename"]), None)
    if f is None:
        raise SystemExit(f"no libusb-package {LIBUSB_VERSION} wheel for {tag}")
    path = fetch(f["url"], CACHE / f["filename"])
    digest = sha256(path)
    expected = (f.get("digests") or {}).get("sha256")
    if not expected or digest != expected or digest not in pinned:
        path.unlink(missing_ok=True)
        raise SystemExit(f"libusb wheel {f['filename']} is not one of the pinned, hash-checked files")
    return path, f["filename"]


def libusb_wrapper_licence(tag: str) -> bytes:
    """The Apache 2.0 licence of the libusb-package wheel the library is taken from (hash-checked)."""
    path, filename = _pinned_libusb_wheel(tag)
    with zipfile.ZipFile(path) as z:
        name = next((n for n in z.namelist() if n.endswith("licenses/LICENSE")), None)
        if name is None:
            raise SystemExit(f"{filename} has no licenses/LICENSE")
        return z.read(name)


def libusb_library(tag: str, member: str) -> tuple[bytes, str]:
    """The libusb-1.0 shared library from the hash-checked libusb-package wheel for this platform."""
    path, filename = _pinned_libusb_wheel(tag)
    ext = member.split("libusb-1.0")[1]                       # ".dll", ".dylib" or ".so"
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if Path(n).name.startswith("libusb-1.0") and Path(n).name.endswith(ext)
                 or (ext == ".so" and ".so" in Path(n).name and Path(n).name.startswith("libusb-1.0"))]
        if not names:
            raise SystemExit(f"{filename} has no libusb-1.0{ext}")
        log("libusb", filename, "->", names[0], "(hash verified)")
        return z.read(names[0]), Path(names[0]).name


# ------------------------------------------------------------------------------------------------ assembling

def drop(root: Path, patterns) -> None:
    for pat in patterns:
        for p in root.glob(pat):
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)


def copy_tree_clean(src: Path, dst: Path, ignore=("__pycache__", "*.pyc", "logs", "backups", "state", "tests",
                                                   "run_script.pyc", ".venv", "*.orig")):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(*ignore))


def clean_pycache(root: Path) -> None:
    for p in root.rglob("__pycache__"):
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    for p in root.rglob("*.pyc"):
        p.unlink(missing_ok=True)


def engine_python(key: str, eng: Path) -> Path:
    return eng / "python" / ("python.exe" if key.startswith("win") else "bin/python3")


def copy_docs(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for name, src in DOC_SOURCES.items():
        if not src.is_file():
            raise SystemExit(f"guide file missing: {src}")
        shutil.copy2(src, dest / name)


def build_engine(key: str, stage: Path, ver: str | None = None) -> Path:
    """<stage>/engine with python/, gx80inst/, data/, project/, udev/, libusb/, docs/."""
    rid, triple, wheel_tag, libname, _ = TARGETS[key]
    eng = stage / "engine"
    eng.mkdir(parents=True)

    # Python runtime
    with tarfile.open(python_runtime(triple)) as t:
        t.extractall(eng, filter="data")
    drop(eng / "python", PY_DROP)
    for p in (eng / "python").rglob("__pycache__"):
        shutil.rmtree(p, ignore_errors=True)

    # the engine itself (pure Python)
    copy_tree_clean(INSTALLER / "gx80inst", eng / "gx80inst")
    (eng / "data").mkdir()
    shutil.copy2(INSTALLER / "data" / "targets.json", eng / "data" / "targets.json")
    nova = sorted((INSTALLER / "data" / "nova").glob("NOVA-*.zip"))
    if len(nova) != 1:
        raise SystemExit(f"installer/data/nova must hold exactly one NOVA release zip, found {len(nova)}")
    validate_nova_bundle(nova[0], ver)
    (eng / "data" / "nova").mkdir()
    for f in (nova[0], Path(str(nova[0]) + ".sha256")):
        if f.exists():
            shutil.copy2(f, eng / "data" / "nova" / f.name)
    shutil.copytree(INSTALLER / "udev", eng / "udev")
    shutil.copy2(INSTALLER / "libusb-pins.txt", eng / "libusb-pins.txt")

    # project files, laid out as in the repository (gx80inst.paths.repo_root() = engine/project)
    for rel in PROJECT_FILES:
        src = PROJECT / rel
        if not src.is_file():
            raise SystemExit(f"project file missing: {src}")
        dst = eng / "project" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    # libusb
    data, name = libusb_library(wheel_tag, libname)
    (eng / "libusb").mkdir()
    (eng / "libusb" / name).write_bytes(data)
    (eng / "libusb" / "LICENSE-libusb-package.txt").write_bytes(libusb_wrapper_licence(wheel_tag))

    nova_card = HERE / "nova_card.py"                              # the card tool the installer imports
    shutil.copy2(nova_card, eng / "nova_card.py")

    copy_docs(eng / "docs")
    for name, src in LICENSES.items():
        if not src.is_file():
            raise SystemExit(f"licence file missing: {src}")
        shutil.copy2(src, eng / "docs" / name)
    check_engine(key, eng)
    return eng


# Everything the engine imports or opens at run time. A missing file here once broke the card step in a real run, so
# the build refuses to package an engine without them, and runs an import check where it can.
REQUIRED_ENGINE_FILES = [
    "gx80inst/__main__.py", "gx80inst/flow.py", "gx80inst/card.py", "gx80inst/engine.py", "gx80inst/run_script.py",
    "nova_card.py", "data/targets.json", "udev/60-gx80-service.rules",
    "docs/LICENSE.txt", "docs/THIRD-PARTY-NOTICES.txt", "libusb/LICENSE-libusb-package.txt",
    "project/gx80_usb_probe.py", "project/gx80_policy_probe.py", "project/gx80_ram_patch.py",
    "project/gx80_pubkey_patch.py", "project/gx80_backup_area.py", "project/gx80_sign.py",
    "project/keys/gx80_custom_p256.json", "project/loader/payload_a.bin", "project/loader/loader_v6_final.json",
    "project/dist/fw13/loader_v6_v13.json",
]


def required_engine_files() -> list[str]:
    """The static list plus every module in installer/gx80inst, so a new module cannot be left out by accident."""
    files = list(REQUIRED_ENGINE_FILES)
    src = INSTALLER / "gx80inst"
    if src.is_dir():
        for p in sorted(src.glob("*.py")):
            rel = f"gx80inst/{p.name}"
            if rel not in files:
                files.append(rel)
    return files


def check_engine(key: str, eng: Path) -> None:
    missing = [f for f in required_engine_files() if not (eng / f).is_file()]
    if missing:
        raise SystemExit(f"engine for {key} is missing: {', '.join(missing)}")
    if not any((eng / "libusb").glob("libusb-1.0*")):
        raise SystemExit(f"engine for {key} has no libusb")
    py = engine_python(key, eng)
    if not py.is_file() or py.stat().st_size == 0:
        raise SystemExit(f"engine for {key} is missing its bundled Python interpreter ({py.relative_to(eng)})")
    if key == "linux-x64":          # the only target this machine can run
        env = {"PATH": "/usr/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        mods = sorted(p.stem for p in (eng / "gx80inst").glob("*.py") if p.stem not in ("__init__", "__main__"))
        imports = ", ".join(f"gx80inst.{m}" for m in mods)
        r = subprocess.run([str(py), "-W", "ignore", "-c",
                            f"import {imports}; import gx80inst.card; gx80inst.card._nova_card(); print('imports ok')"],
                           cwd=str(eng), capture_output=True, text=True, env=env)
        if r.returncode != 0 or "imports ok" not in r.stdout:
            raise SystemExit(f"the engine for {key} fails its import check:\n{r.stderr[-600:]}")
        log("engine import check ok")
        clean_pycache(eng)


def dotnet_publish(rid: str, out: Path, ver: str | None = None) -> None:
    dotnet = shutil.which("dotnet") or str(Path.home() / ".dotnet" / "dotnet")
    env = dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1",
               DOTNET_ROOT=str(Path(dotnet).parent))
    log("dotnet publish", rid)
    cmd = [dotnet, "publish", str(APP / "Gx80Installer.csproj"), "-c", "Release", "-r", rid,
           "--self-contained", "true", "-p:PublishTrimmed=false", "-p:DebugType=none", "-o", str(out)]
    if ver is not None:
        cmd += [f"-p:Version={ver}", f"-p:InformationalVersion={ver}"]
    subprocess.run(cmd, check=True, env=env)


# ------------------------------------------------------------------------------------------------ packaging

README_COMMON = """NOVA Installer {ver}

Unofficial community project. No warranty. Not made, endorsed or supported by Panasonic.
Licence: see LICENSE.txt (NOVA and this installer: MIT with the Commons Clause, free to use and share, not for
sale). Third-party components: see THIRD-PARTY-NOTICES.txt.

Prepares a Lumix DMC-GX80 / GX85 / GX7 Mark II for NOVA. You need: the camera with a fully charged battery, its USB
cable, its SD card (formatted in the camera, one photo taken) and a card reader. The installer asks for Panasonic's
official firmware file when it needs it. Full guide: docs/INSTALL-FIRST-TIME.md
"""

README_PLATFORM = {
    "linux-x64": "Start: run NOVA-Installer (double-click it, or ./NOVA-Installer in a terminal).\n"
                 "The first time the installer asks to allow USB access to the camera (one button, the system asks "
                 "for your password).\n",
    "win-x64": "Start: double-click NOVA-Installer.exe.\n"
               "Windows needs the WinUSB driver for the camera's service connection (USB 04DA:2370): see the guide, "
               "section 'Windows'. It is not installed by this program.\n"
               "If Windows SmartScreen warns about an unknown publisher, choose 'More info' > 'Run anyway'.\n",
    "osx-arm64": "Start: open 'NOVA Installer.app'. The app is not signed by Apple. First, double-click\n"
                 "'Fix-macOS.command' once (it removes the download quarantine and signs the app on this Mac), or\n"
                 "right-click the app > Open.\n",
    "osx-x64": "Start: open 'NOVA Installer.app'. The app is not signed by Apple. First, double-click\n"
               "'Fix-macOS.command' once (it removes the download quarantine and signs the app on this Mac), or\n"
               "right-click the app > Open.\n",
}

FIX_MACOS = """#!/bin/sh
# Run once after downloading: lets macOS open the unsigned NOVA Installer app.
cd "$(dirname "$0")" || exit 1
APP="NOVA Installer.app"
[ -d "$APP" ] || { echo "Put this file next to '$APP'."; exit 1; }
echo "Removing the download quarantine ..."
xattr -dr com.apple.quarantine "$APP" 2>/dev/null
echo "Signing the app on this Mac (ad-hoc, no account needed) ..."
codesign --force --deep --sign - "$APP" && echo "Done. You can open NOVA Installer now." \\
    || echo "Signing failed. Try: right-click the app > Open."
echo; printf 'Press Enter to close. '; read -r _
"""

INFO_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>NOVA Installer</string>
  <key>CFBundleDisplayName</key><string>NOVA Installer</string>
  <key>CFBundleIdentifier</key><string>org.nova-project.installer</string>
  <key>CFBundleExecutable</key><string>NOVA-Installer</string>
  <key>CFBundleIconFile</key><string>icon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>{ver}</string>
  <key>CFBundleShortVersionString</key><string>{ver}</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
</dict></plist>
"""


def mode_for(path: Path, rel: str) -> int:
    m = path.stat().st_mode
    executable = bool(m & stat.S_IXUSR) or rel.endswith((".sh", ".command")) or "/bin/" in rel or rel.endswith(
        ("NOVA-Installer", "libusb-1.0.so")) or "/MacOS/" in rel and Path(rel).suffix in ("", ".dylib")
    return 0o755 if executable else 0o644


def _atomic_archive(dest: Path, write) -> None:
    """Run write(tmp_path) next to dest, then rename it into place; never leave a half-written archive."""
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        write(tmp)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def write_zip(root: Path, dest: Path, top: str | None = None, mode_fn=None) -> None:
    mode = mode_fn or mode_for
    files = sorted(p for p in root.rglob("*") if p.is_file() or p.is_symlink())

    def write(tmp: Path) -> None:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for p in files:
                rel = p.relative_to(root).as_posix()
                arc = f"{top}/{rel}" if top else rel
                if p.is_symlink():
                    zi = zipfile.ZipInfo(arc)
                    zi.create_system = 3
                    zi.external_attr = (stat.S_IFLNK | 0o755) << 16
                    z.writestr(zi, os.readlink(p))
                    continue
                zi = zipfile.ZipInfo.from_file(p, arc)
                zi.create_system = 3
                zi.external_attr = (stat.S_IFREG | mode(p, rel)) << 16
                zi.compress_type = zipfile.ZIP_DEFLATED
                with open(p, "rb") as f:
                    z.writestr(zi, f.read(), zipfile.ZIP_DEFLATED, 9)

    _atomic_archive(dest, write)


def write_targz(root: Path, dest: Path, top: str, mode_fn=None) -> None:
    mode = mode_fn or mode_for

    def write(tmp: Path) -> None:
        with tarfile.open(tmp, "w:gz", compresslevel=9) as t:
            for p in sorted(root.rglob("*")):
                rel = p.relative_to(root).as_posix()
                ti = t.gettarinfo(str(p), f"{top}/{rel}")
                ti.uid = ti.gid = 0
                ti.uname = ti.gname = ""
                if p.is_file():
                    ti.mode = mode(p, rel)
                    with open(p, "rb") as f:
                        t.addfile(ti, f)
                else:
                    t.addfile(ti)

    _atomic_archive(dest, write)


def package(key: str, ver: str, nova_ver: str | None = None) -> Path:
    rid, triple, _, _, label = TARGETS[key]
    bundle_ver = nova_ver or ver
    stage = WORK / key
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    OUT.mkdir(parents=True, exist_ok=True)
    text = README_COMMON.format(ver=ver) + "\n" + README_PLATFORM[key]

    if key.startswith("osx-"):
        app = stage / "NOVA Installer.app"
        macos = app / "Contents" / "MacOS"
        res = app / "Contents" / "Resources"
        dotnet_publish(rid, macos, ver)
        res.mkdir(parents=True, exist_ok=True)
        shutil.copy2(APP / "assets" / "icon.icns", res / "icon.icns")
        (app / "Contents" / "Info.plist").write_text(INFO_PLIST.format(ver=ver))
        eng = build_engine(key, stage / "_engine", bundle_ver)
        shutil.move(str(eng), str(res / "engine"))
        shutil.rmtree(stage / "_engine")
        (stage / "README.txt").write_text(text)
        for name, src in LICENSES.items():
            shutil.copy2(src, stage / name)
            shutil.copy2(src, res / name)
        copy_docs(stage / "docs")
        fix = stage / "Fix-macOS.command"
        fix.write_text(FIX_MACOS)
        fix.chmod(0o755)
        dest = OUT / f"NOVA-Installer-{ver}-{label}.zip"
        write_zip(stage, dest)
    else:
        top = stage / "NOVA-Installer"
        dotnet_publish(rid, top, ver)
        eng = build_engine(key, stage / "_engine", bundle_ver)
        shutil.move(str(eng), str(top / "engine"))
        shutil.rmtree(stage / "_engine")
        shutil.copy2(APP / "assets" / "icon.png", top / "icon.png")
        (top / "README.txt").write_text(text)
        for name, src in LICENSES.items():
            shutil.copy2(src, top / name)
        copy_docs(top / "docs")
        if key == "win-x64":
            dest = OUT / f"NOVA-Installer-{ver}-{label}.zip"
            write_zip(top, dest, "NOVA-Installer")
        else:
            dest = OUT / f"NOVA-Installer-{ver}-{label}.tar.gz"
            write_targz(top, dest, "NOVA-Installer")
    log("package", dest.name, f"{dest.stat().st_size // 1024 // 1024} MB")
    return dest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma list of: " + ", ".join(TARGETS))
    ap.add_argument("--version", default=None, help="default: the one in gx80inst/__init__.py")
    ap.add_argument("--nova-version", default=None,
                    help="expected version of the bundled NOVA release zip (default: same as --version)")
    ap.add_argument("--keep-stage", action="store_true", help="keep .build (unpacked apps, for testing)")
    a = ap.parse_args()
    source_ver = read_engine_version(INSTALLER / "gx80inst" / "__init__.py")
    if a.version:
        ver = validate_version(a.version)
        if ver != source_ver:
            raise SystemExit(f"--version {ver} does not match the engine version {source_ver} in "
                             f"gx80inst/__init__.py; update the engine version first")
    else:
        ver = source_ver
    nova_ver = validate_version(a.nova_version) if a.nova_version else ver
    keys = [k.strip() for k in a.only.split(",")] if a.only else list(TARGETS)
    bad = [k for k in keys if k not in TARGETS]
    if bad:
        raise SystemExit("unknown target(s): " + ", ".join(bad))
    built = [package(k, ver, nova_ver) if nova_ver != ver else package(k, ver) for k in keys]
    merge_checksums(OUT / "SHA256SUMS", built, match_prefix=f"NOVA-Installer-{ver}-")
    if not a.keep_stage:
        shutil.rmtree(WORK, ignore_errors=True)
    log("done:", ", ".join(f.name for f in built))
    return 0


if __name__ == "__main__":
    sys.exit(main())
