#!/usr/bin/env python3
"""Build the NOVA Webcam packages (native app + its Python engine) for Windows, macOS and Linux, from Linux.

    python3 build_webcam.py                      # all four
    python3 build_webcam.py --only linux-x64     # or win-x64, osx-arm64, osx-x64

Needs: Python 3.12+ with pip, the .NET 8 SDK, internet (NuGet, python-build-standalone, libusb and Python wheels; cached
in .cache). Reuses build_installers.py for the Python runtime, libusb and archive writing. The Python wheels (NumPy,
Pillow, simplejpeg, and pyvirtualcam on Windows/macOS) are installed from engine/requirements-lock.txt with hash
checking. NOVA Webcam is GPL-2.0 because of pyvirtualcam (licenses/LICENSE.txt).

Output (OUT of build_installers.py):  NOVA-Webcam-<ver>-{linux-x64.tar.gz,windows-x64.zip,macos-arm64.zip,macos-x64.zip}
and SHA256SUMS-webcam.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_installers as bi  # noqa: E402

if bi.LAYOUT == "repo":
    WEBCAM = bi.REPO / "webcam"
    DOC_SOURCES = {"WEBCAM.md": bi.REPO / "docs" / "webcam.md"}
else:
    WEBCAM = HERE / "webcamapp"
    DOC_SOURCES = {"WEBCAM.md": WEBCAM / "WEBCAM.md"}
ENGINE, APP, LIC = WEBCAM / "engine", WEBCAM / "app", WEBCAM / "licenses"
LICENSES = {"LICENSE.txt": LIC / "LICENSE.txt", "THIRD-PARTY-NOTICES.txt": LIC / "THIRD-PARTY-NOTICES.txt"}
OUT, WORK = bi.OUT, bi.WORK / "webcam"
log = bi.log

# pip platform tags per target (the first is the one the runtime reports; several are accepted)
PIP_PLATFORMS = {
    "linux-x64": ["manylinux2014_x86_64", "manylinux_2_17_x86_64", "manylinux_2_28_x86_64"],
    "win-x64": ["win_amd64"],
    "osx-arm64": ["macosx_11_0_arm64"],
    "osx-x64": ["macosx_10_13_x86_64", "macosx_10_9_x86_64", "macosx_11_0_x86_64", "macosx_10_15_x86_64", "macosx_10_14_x86_64"],
}
SITE_DROP = ["numpy/tests", "numpy/*/tests", "numpy/_core/tests", "numpy/f2py", "numpy/typing/tests", "*/__pycache__"]

REQUIRED = ["gx80webcam/__main__.py", "gx80webcam/engine.py", "gx80webcam/core.py", "gx80webcam/usbshim.py", "gx80cam.py",
            "udev/60-gx80-service.rules", "docs/LICENSE.txt", "docs/THIRD-PARTY-NOTICES.txt",
            "libusb/LICENSE-libusb-package.txt"]


def site_dir(eng: Path, key: str) -> Path:
    if key.startswith("win"):
        return eng / "python" / "Lib" / "site-packages"
    lib = next((eng / "python" / "lib").glob("python3.*"))
    return lib / "site-packages"


def build_engine(key: str, stage: Path) -> Path:
    rid, triple, wheel_tag, libname, _ = bi.TARGETS[key]
    eng = stage / "engine"
    eng.mkdir(parents=True)
    with tarfile.open(bi.python_runtime(triple)) as t:
        t.extractall(eng, filter="data")
    bi.drop(eng / "python", bi.PY_DROP)
    site = site_dir(eng, key)
    site.mkdir(parents=True, exist_ok=True)
    lock = (ENGINE / "requirements-lock.txt").read_text()
    if key == "linux-x64":                               # pyvirtualcam has no Linux wheel (Linux uses v4l2loopback)
        lock = re.sub(r"^pyvirtualcam==.*?(?=^\S|\Z)", "", lock, flags=re.S | re.M)
    req = WORK / f"requirements-{key}.txt"
    req.parent.mkdir(parents=True, exist_ok=True)
    req.write_text(lock)
    pip = [sys.executable, "-m", "pip", "install", "--quiet", "--no-deps", "--only-binary=:all:", "--require-hashes",
           "--target", str(site), "--python-version", "3.12", "--implementation", "cp", "--abi", "cp312",
           "-r", str(req)]
    for p in PIP_PLATFORMS[key]:
        pip += ["--platform", p]
    log("pip install (hash-checked)", key)
    subprocess.run(pip, check=True)
    bi.drop(site, SITE_DROP)
    for p in (eng / "python").rglob("__pycache__"):
        shutil.rmtree(p, ignore_errors=True)

    bi.copy_tree_clean(ENGINE / "gx80webcam", eng / "gx80webcam")
    shutil.copy2(ENGINE / "gx80cam.py", eng / "gx80cam.py")
    shutil.copy2(ENGINE / "requirements-lock.txt", eng / "requirements-lock.txt")
    shutil.copytree(ENGINE / "udev", eng / "udev")
    data, name = bi.libusb_library(wheel_tag, libname)
    (eng / "libusb").mkdir()
    (eng / "libusb" / name).write_bytes(data)
    (eng / "libusb" / "LICENSE-libusb-package.txt").write_bytes(bi.libusb_wrapper_licence(wheel_tag))
    (eng / "docs").mkdir()
    for name, src in DOC_SOURCES.items():
        if src.is_file():
            shutil.copy2(src, eng / "docs" / name)
    for name, src in LICENSES.items():
        if not src.is_file():
            raise SystemExit(f"licence file missing: {src}")
        shutil.copy2(src, eng / "docs" / name)
    missing = [f for f in REQUIRED if not (eng / f).is_file()]
    if missing:
        raise SystemExit(f"engine for {key} is missing: {', '.join(missing)}")
    if key == "linux-x64":                                    # the only target this machine can run
        py = eng / "python" / "bin" / "python3"
        r = subprocess.run([str(py), "-W", "ignore", "-c",
                            "import numpy, PIL, simplejpeg; from gx80webcam import core, engine, checks, helptext; "
                            "print('imports ok')"], cwd=str(eng), capture_output=True, text=True, env={"PATH": "/usr/bin"})
        if "imports ok" not in r.stdout:
            raise SystemExit(f"the webcam engine for {key} fails its import check:\n{r.stderr[-800:]}")
        r = subprocess.run([str(py), "-W", "ignore", "-m", "gx80webcam", "check"], cwd=str(eng), capture_output=True,
                           text=True, env={"PATH": "/usr/bin"})
        if "-> OK" not in r.stdout:
            raise SystemExit(f"the webcam engine's self check fails:\n{r.stdout[-600:]}{r.stderr[-400:]}")
        log("engine import and self check ok")
    return eng


def dotnet_publish(rid: str, out: Path) -> None:
    dotnet = shutil.which("dotnet") or str(Path.home() / ".dotnet" / "dotnet")
    env = dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1", DOTNET_ROOT=str(Path(dotnet).parent))
    log("dotnet publish", rid)
    subprocess.run([dotnet, "publish", str(APP / "NOVA-Webcam.csproj"), "-c", "Release", "-r", rid, "--self-contained",
                    "true", "-p:PublishTrimmed=false", "-p:DebugType=none", "-o", str(out)], check=True, env=env)


README_COMMON = """NOVA Webcam {ver}

Unofficial community project. No warranty. Not made, endorsed or supported by Panasonic.
Licence: GNU General Public License v2 (LICENSE.txt). NOVA itself and the NOVA Installer keep their own licence.
Third-party components: see THIRD-PARTY-NOTICES.txt.

Turns a Lumix DMC-GX80 / GX85 / GX7 Mark II that runs NOVA into a webcam (1080p over the USB cable).
Every time: NOVA running on the camera, recording mode, USB cable connected, then press Start in the app.
Full guide: docs/WEBCAM.md
"""
README_PLATFORM = {
    "linux-x64": "Start: run NOVA-Webcam. For a virtual camera other apps can pick you need v4l2loopback and USB\n"
                 "permission for the camera (rule in engine/udev); the Set up button shows the commands.\n",
    "win-x64": "Start: double-click NOVA-Webcam.exe. Needs the WinUSB driver for the camera (Zadig, once) and OBS Studio\n"
               "to turn the picture into a webcam; the Set up button explains both.\n"
               "If Windows SmartScreen warns about an unknown publisher: More info > Run anyway.\n",
    "osx-arm64": "Start: first double-click Fix-macOS.command once (removes the download quarantine and signs the app on\n"
                 "this Mac), then open 'NOVA Webcam.app'. OBS Studio turns the picture into a webcam (Set up button).\n",
    "osx-x64": "Start: first double-click Fix-macOS.command once (removes the download quarantine and signs the app on\n"
               "this Mac), then open 'NOVA Webcam.app'. OBS Studio turns the picture into a webcam (Set up button).\n",
}
FIX_MACOS = bi.FIX_MACOS.replace("NOVA Installer.app", "NOVA Webcam.app").replace("NOVA Installer now", "NOVA Webcam now")
INFO_PLIST = bi.INFO_PLIST.replace("NOVA Installer", "NOVA Webcam").replace("org.nova-project.installer", "org.nova-project.webcam") \
    .replace("NOVA-Installer", "NOVA-Webcam")


def mode_for(path: Path, rel: str) -> int:
    m = path.stat().st_mode
    exe = bool(m & stat.S_IXUSR) or rel.endswith((".sh", ".command")) or "/bin/" in rel or rel.endswith(
        ("NOVA-Webcam", "libusb-1.0.so")) or ("/MacOS/" in rel and Path(rel).suffix in ("", ".dylib"))
    return 0o755 if exe else 0o644


bi.mode_for = mode_for                # the archive writers of build_installers use this name


def package(key: str, ver: str) -> Path:
    rid, triple, _, _, label = bi.TARGETS[key]
    stage = WORK / key
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    OUT.mkdir(parents=True, exist_ok=True)
    text = README_COMMON.format(ver=ver) + "\n" + README_PLATFORM[key]
    icon = APP / "assets"
    if key.startswith("osx-"):
        app = stage / "NOVA Webcam.app"
        macos, res = app / "Contents" / "MacOS", app / "Contents" / "Resources"
        dotnet_publish(rid, macos)
        res.mkdir(parents=True, exist_ok=True)
        shutil.copy2(icon / "icon.icns", res / "icon.icns")
        (app / "Contents" / "Info.plist").write_text(INFO_PLIST.format(ver=ver))
        eng = build_engine(key, stage / "_engine")
        shutil.move(str(eng), str(res / "engine"))
        shutil.rmtree(stage / "_engine")
        (stage / "README.txt").write_text(text)
        for name, src in LICENSES.items():
            shutil.copy2(src, stage / name)
            shutil.copy2(src, res / name)
        fix = stage / "Fix-macOS.command"
        fix.write_text(FIX_MACOS)
        fix.chmod(0o755)
        dest = OUT / f"NOVA-Webcam-{ver}-{label}.zip"
        bi.write_zip(stage, dest)
    else:
        top = stage / "NOVA-Webcam"
        dotnet_publish(rid, top)
        eng = build_engine(key, stage / "_engine")
        shutil.move(str(eng), str(top / "engine"))
        shutil.rmtree(stage / "_engine")
        shutil.copy2(icon / "icon.png", top / "icon.png")
        (top / "README.txt").write_text(text)
        for name, src in LICENSES.items():
            shutil.copy2(src, top / name)
        (top / "docs").mkdir(exist_ok=True)
        for name, src in DOC_SOURCES.items():
            if src.is_file():
                shutil.copy2(src, top / "docs" / name)
        if key == "win-x64":
            dest = OUT / f"NOVA-Webcam-{ver}-{label}.zip"
            bi.write_zip(top, dest, "NOVA-Webcam")
        else:
            dest = OUT / f"NOVA-Webcam-{ver}-{label}.tar.gz"
            bi.write_targz(top, dest, "NOVA-Webcam")
    log("package", dest.name, f"{dest.stat().st_size // 1024 // 1024} MB")
    return dest


def write_checksums(made: list[Path], ver: str | None = None) -> Path:
    """Update OUT/SHA256SUMS-webcam for the archives built now; keep other targets of this version, drop stale ones."""
    sums = OUT / "SHA256SUMS-webcam"
    bi.merge_checksums(sums, made, match_prefix=f"NOVA-Webcam-{ver}-" if ver else None)
    return sums


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma list of: " + ", ".join(bi.TARGETS))
    ap.add_argument("--version", default=None, help="default: gx80webcam.__version__")
    a = ap.parse_args()
    if a.version:
        ver = a.version
    else:
        m = re.search(r'__version__ = "([^"]+)"', (ENGINE / "gx80webcam" / "__init__.py").read_text())
        if not m:
            raise SystemExit("cannot read __version__ from webcam/engine/gx80webcam/__init__.py")
        ver = m.group(1)
    ver = bi.validate_version(ver)
    keys = [k.strip() for k in a.only.split(",")] if a.only else list(bi.TARGETS)
    for k in keys:
        if k not in bi.TARGETS:
            raise SystemExit(f"unknown target {k}")
    made = [package(k, ver) for k in keys]
    write_checksums(made, ver)
    log("done:", ", ".join(p.name for p in made))
    return 0


if __name__ == "__main__":
    sys.exit(main())
