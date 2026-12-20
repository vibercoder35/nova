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

REQUIRED = ["gx80webcam/__init__.py", "gx80webcam/__main__.py", "gx80webcam/checks.py", "gx80webcam/engine.py",
            "gx80webcam/core.py", "gx80webcam/helptext.py", "gx80webcam/paths.py", "gx80webcam/usbshim.py", "gx80cam.py",
            "udev/60-gx80-service.rules", "docs/LICENSE.txt", "docs/THIRD-PARTY-NOTICES.txt",
            "libusb/LICENSE-libusb-package.txt"]


def required_engine_files() -> list[str]:
    """The static list plus every module in webcam/engine/gx80webcam, so a new module cannot be left out by accident."""
    files = list(REQUIRED)
    src = ENGINE / "gx80webcam"
    if src.is_dir():
        for p in sorted(src.glob("*.py")):
            rel = f"gx80webcam/{p.name}"
            if rel not in files:
                files.append(rel)
    return files


def read_engine_version() -> str:
    return bi.read_engine_version(ENGINE / "gx80webcam" / "__init__.py")


def site_dir(eng: Path, key: str) -> Path:
    if key.startswith("win"):
        return eng / "python" / "Lib" / "site-packages"
    lib = next((eng / "python" / "lib").glob("python3.*"), None)
    if lib is None:
        raise SystemExit(f"engine for {key} has no Python lib folder ({eng / 'python' / 'lib'})")
    return lib / "site-packages"


def copy_docs(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for name, src in DOC_SOURCES.items():
        if not src.is_file():
            raise SystemExit(f"guide file missing: {src}")
        shutil.copy2(src, dest / name)


def check_engine(key: str, eng: Path) -> None:
    missing = [f for f in required_engine_files() if not (eng / f).is_file()]
    if missing:
        raise SystemExit(f"engine for {key} is missing: {', '.join(missing)}")
    py = bi.engine_python(key, eng)
    if not py.is_file() or py.stat().st_size == 0:
        raise SystemExit(f"engine for {key} is missing its bundled Python interpreter ({py.relative_to(eng)})")
    site = site_dir(eng, key)
    mods = ["numpy", "PIL", "simplejpeg"] + ([] if key == "linux-x64" else ["pyvirtualcam"])
    missing_mods = [m for m in mods if not (site / m / "__init__.py").is_file()]
    if missing_mods:
        raise SystemExit(f"engine for {key} is missing Python packages in {site.relative_to(eng)}: "
                         f"{', '.join(missing_mods)}")
    if key == "linux-x64":                                    # the only target this machine can run
        env = {"PATH": "/usr/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        r = subprocess.run([str(py), "-W", "ignore", "-c",
                            "import numpy, PIL, simplejpeg; from gx80webcam import core, engine, checks, helptext; "
                            "print('imports ok')"], cwd=str(eng), capture_output=True, text=True, env=env)
        if r.returncode != 0 or "imports ok" not in r.stdout:
            raise SystemExit(f"the webcam engine for {key} fails its import check:\n{r.stderr[-800:]}")
        r = subprocess.run([str(py), "-W", "ignore", "-m", "gx80webcam", "check"], cwd=str(eng), capture_output=True,
                           text=True, env=env)
        if r.returncode != 0 or "-> OK" not in r.stdout:
            raise SystemExit(f"the webcam engine's self check fails:\n{r.stdout[-600:]}{r.stderr[-400:]}")
        log("engine import and self check ok")
        bi.clean_pycache(eng)
    if not any(p.is_file() for p in (eng / "libusb").glob("libusb-1.0*")):
        raise SystemExit(f"engine for {key} has no libusb library")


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
    if key == "linux-x64":                               # not needed on Linux (Linux uses v4l2loopback), so leave it out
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
    bi.clean_pycache(eng / "python")

    bi.copy_tree_clean(ENGINE / "gx80webcam", eng / "gx80webcam")
    shutil.copy2(ENGINE / "gx80cam.py", eng / "gx80cam.py")
    shutil.copy2(ENGINE / "requirements-lock.txt", eng / "requirements-lock.txt")
    shutil.copytree(ENGINE / "udev", eng / "udev")
    data, name = bi.libusb_library(wheel_tag, libname)
    (eng / "libusb").mkdir()
    (eng / "libusb" / name).write_bytes(data)
    (eng / "libusb" / "LICENSE-libusb-package.txt").write_bytes(bi.libusb_wrapper_licence(wheel_tag))
    copy_docs(eng / "docs")
    for name, src in LICENSES.items():
        if not src.is_file():
            raise SystemExit(f"licence file missing: {src}")
        shutil.copy2(src, eng / "docs" / name)
    check_engine(key, eng)
    return eng


def dotnet_publish(rid: str, out: Path, ver: str | None = None) -> None:
    dotnet = shutil.which("dotnet") or str(Path.home() / ".dotnet" / "dotnet")
    env = dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1", DOTNET_ROOT=str(Path(dotnet).parent))
    log("dotnet publish", rid)
    cmd = [dotnet, "publish", str(APP / "NOVA-Webcam.csproj"), "-c", "Release", "-r", rid, "--self-contained",
           "true", "-p:PublishTrimmed=false", "-p:DebugType=none", "-o", str(out)]
    if ver is not None:
        cmd += [f"-p:Version={ver}", f"-p:InformationalVersion={ver}"]
    subprocess.run(cmd, check=True, env=env)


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
        dotnet_publish(rid, macos, ver)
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
        copy_docs(stage / "docs")
        fix = stage / "Fix-macOS.command"
        fix.write_text(FIX_MACOS)
        fix.chmod(0o755)
        dest = OUT / f"NOVA-Webcam-{ver}-{label}.zip"
        bi.write_zip(stage, dest, mode_fn=mode_for)
    else:
        top = stage / "NOVA-Webcam"
        dotnet_publish(rid, top, ver)
        eng = build_engine(key, stage / "_engine")
        shutil.move(str(eng), str(top / "engine"))
        shutil.rmtree(stage / "_engine")
        shutil.copy2(icon / "icon.png", top / "icon.png")
        (top / "README.txt").write_text(text)
        for name, src in LICENSES.items():
            shutil.copy2(src, top / name)
        copy_docs(top / "docs")
        if key == "win-x64":
            dest = OUT / f"NOVA-Webcam-{ver}-{label}.zip"
            bi.write_zip(top, dest, "NOVA-Webcam", mode_fn=mode_for)
        else:
            dest = OUT / f"NOVA-Webcam-{ver}-{label}.tar.gz"
            bi.write_targz(top, dest, "NOVA-Webcam", mode_fn=mode_for)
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
    ap.add_argument("--keep-stage", action="store_true", help="keep .build/webcam (unpacked apps, for testing)")
    a = ap.parse_args()
    source_ver = read_engine_version()
    if a.version:
        ver = bi.validate_version(a.version)
        if ver != source_ver:
            raise SystemExit(f"--version {ver} does not match the engine version {source_ver} in "
                             f"gx80webcam/__init__.py; update the engine version first")
    else:
        ver = source_ver
    keys = [k.strip() for k in a.only.split(",")] if a.only else list(bi.TARGETS)
    for k in keys:
        if k not in bi.TARGETS:
            raise SystemExit(f"unknown target {k}")
    made = [package(k, ver) for k in keys]
    write_checksums(made, ver)
    if not a.keep_stage:
        shutil.rmtree(WORK, ignore_errors=True)
    log("done:", ", ".join(p.name for p in made))
    return 0


if __name__ == "__main__":
    sys.exit(main())
