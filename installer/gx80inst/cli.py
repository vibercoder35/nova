"""Command line of the installer engine (the native app starts `engine`; `wizard` is the same text program).

  python -m gx80inst wizard                         guided installation in the terminal (text version)
  python -m gx80inst env                            check this computer (Python, libusb, permissions, files)
  python -m gx80inst check   [--simulate S]         read-only: identify the camera, decide if it is supported
  python -m gx80inst package [--rebuild [--official FILE]] [--route R]
  python -m gx80inst prepare-card CARD --for flash:key|flash:loader6|final|restore [--nova ZIP] [--dry-run]
  python -m gx80inst check-card   CARD --for ...     re-read the card and compare hashes
  python -m gx80inst install [--dry-run] [--route tested|direct|with-rehearsal] [--card CARD] [--nova ZIP]
  python -m gx80inst verify  [--simulate S]         read-only: confirm the project firmware is installed

Without --nova, the final card step installs the NOVA release shipped in data/nova/ (firmware 1.2 and 1.3).

Exit codes: 0 ok | 1 verification failed | 2 cannot start | 3 camera not supported | 4 write failed part-way |
5 stopped by the user. Every run writes a log file (path printed at the end).
"""
from __future__ import annotations

import argparse
import os
import platform
import shlex
import sys
from pathlib import Path
from typing import Optional

from . import (EXIT_ABORTED, EXIT_OK, EXIT_REFUSED, EXIT_START, EXIT_VERIFY, EXIT_WRITE, InstallerError,
               __version__, paths, usbshim)
from . import card as cardmod
from .camera import FakeCamera, RealCamera, ScriptRunner
from .flow import Flow
from .state import Lock
from .package import (build_package, check_project_key, package_path, rebuild_prerequisites, rebuild_selftest,
                      verify_package)
from .targets import Targets
from .ui import UI, default_log_path

UDEV_RULES_DIR = Path("/etc/udev/rules.d")


def _udev_camera_rules(rules_dir: Optional[Path] = None) -> list[Path]:
    """Readable udev rules that match both the camera's vendor and product IDs."""
    rules = UDEV_RULES_DIR if rules_dir is None else Path(rules_dir)
    try:
        if not rules.is_dir():
            return []
        paths = sorted(rules.glob("*.rules"))
    except OSError:
        return []
    found = []
    for p in paths:
        try:
            text = p.read_text(errors="ignore")
        except OSError:
            continue
        # Only active (non-comment) lines count, and one line must name both IDs.
        for line in text.splitlines():
            active = line.split("#", 1)[0].lower()
            if "04da" in active and "2370" in active:
                found.append(p)
                break
    return found


def make_camera(t, ui, simulate):
    return FakeCamera(t, simulate) if simulate else RealCamera(t, ui)


def cmd_env(t, ui, a) -> int:
    ui.title("This computer")
    ok = True
    ui.say(f"  Python {sys.version.split()[0]} on {platform.system()} {platform.release()} ({platform.machine()})")
    if sys.version_info < (3, 8):
        ui.say("  PROBLEM: Python 3.8 or newer is needed.")
        ok = False
    lib = usbshim.libusb_available()
    ui.say(f"  libusb-1.0: {lib or 'NOT FOUND'}")
    if not lib:
        ok = False
        ui.say("  PROBLEM: libusb-1.0 is needed to talk to the camera. Download the installer again (it carries its "
               "own copy).")
    if platform.system() == "Linux":
        rules = _udev_camera_rules()
        ui.say(f"  udev rule for 04da:2370: {rules[0] if rules else 'not installed (needed unless you run as root)'}")
    root = paths.repo_root()
    for s in paths.SCRIPTS:
        p = paths.script(s)
        ui.say(f"  {p.name}: {'found' if p.is_file() else 'MISSING'}")
        ok &= p.is_file()
    try:
        check_project_key(t)
        ui.say(f"  project key: OK")
    except InstallerError as e:
        ui.say(f"  project key: {e}")
        ok = False
    for extra in ("decrypted_v12/program.plaintext.bin", "dumps"):
        ui.say(f"  {extra}: {'found' if (root / extra).exists() else 'MISSING (needed by gx80_pubkey_patch.py)'}")
    miss = rebuild_prerequisites()
    ui.say("  rebuild self-test: " + ("available" if not miss else "not available here"))
    ui.say("Result: " + ("ready" if ok else "NOT READY (see the problems above)"))
    return EXIT_OK if ok else EXIT_START


def cmd_check(t, ui, a) -> int:
    flow = Flow(t, ui, make_camera(t, ui, a.simulate), ScriptRunner(ui, True))
    ui.say("Read-only check. Nothing is written to the camera.")
    d = flow.check()
    ui.result = ("OK: this camera can be used (" + d.summary() + ")." if d.supported
                 else "NOT USABLE: see PROBLEM above. Nothing was changed.")
    return d.exit_code


def cmd_verify(t, ui, a) -> int:
    flow = Flow(t, ui, make_camera(t, ui, a.simulate), ScriptRunner(ui, True))
    code = flow.verify()
    ui.result = flow.result_line
    return code


def cmd_package(t, ui, a) -> int:
    profs = [t.profile_by_id(a.firmware)] if a.firmware else t.data["firmware"]
    ok = True
    for prof in profs:
        if a.all or a.build:
            names = list(prof["packages"])
        else:
            rname = a.route or prof["default_route"]
            if rname not in prof["routes"]:
                raise InstallerError(f"unknown route {rname!r}; choose one of {', '.join(prof['routes'])}")
            names = list(prof["routes"][rname]["packages"])
        ui.title(f"Firmware {prof['label']}: project package(s)")
        if a.build:
            for n in names:
                out = package_path(prof, n)
                if out.is_file() and not a.force:
                    try:
                        verify_package(t, prof, n)
                        ui.say(f"  {n}: {out} exists (use --force to rebuild it)")
                        continue
                    except InstallerError as e:
                        ui.say(f"  {n}: the existing file failed its check ({e}); rebuilding it")
                got = build_package(t, prof, n, out, ScriptRunner(ui, a.dry_run), ui, a.official, a.keep)
                if got:
                    if got != prof["packages"][n]["sha256"]:
                        try:
                            out.unlink()
                        except OSError:
                            pass
                        ui.say(f"  {n}: the rebuilt file does not match the expected file; it was deleted.")
                        ok = False
                    else:
                        ui.say(f"  {n}: built {out}  SHA-256 {got}")
            if a.dry_run:
                continue
        for n in names:
            if a.rebuild and not package_path(prof, n).is_file():
                ui.say(f"  {n}: not built yet (the rebuild below builds it)")
                continue
            try:
                info = verify_package(t, prof, n)
            except InstallerError as e:
                ui.say(f"  {n}: {e}")
                ok = False
                continue
            ui.say(f"  {n}: {info['path']}")
            ui.say(f"      SHA-256 {info['sha256']}  size {info['size']}  header {info['header_version']}  "
                   f"signature {info['signature']}")
        if a.rebuild:
            ui.title(f"Firmware {prof['label']}: rebuild self-test (offline)")
            r = rebuild_selftest(t, prof, names, ScriptRunner(ui, a.dry_run), ui, a.official, a.keep)
            if not a.dry_run:
                ui.say("Self-test: " + ("PASSED, every rebuild is bit-identical" if r else "FAILED"))
                ok &= r
    return EXIT_OK if ok else 1


def nova_zip_arg(a, ui=None):
    """--nova ZIP, else the release shipped with the installer (data/nova/), else None."""
    if getattr(a, "nova", None):
        return Path(a.nova)
    z = paths.bundled_nova()
    if z is not None and ui is not None:
        ui.say(f"NOVA release shipped with the installer: {z.name}")
    return z


def _card_profile(t, a) -> dict:
    prof = t.profile_by_id(getattr(a, "firmware", None) or "v1.2")
    model = getattr(a, "model", None)
    if model:
        from .targets import card_file_name
        prof = dict(prof, card_name=card_file_name(prof, model))
    return prof


def cmd_prepare(t, ui, a) -> int:
    prof = _card_profile(t, a)
    return cardmod.prepare(t, prof, Path(a.card), a.purpose, ui, dry_run=a.dry_run, force=a.force,
                           nova_zip=nova_zip_arg(a, ui) if a.purpose == "final" else None)


def cmd_check_card(t, ui, a) -> int:
    prof = _card_profile(t, a)
    nz = nova_zip_arg(a, ui) if a.purpose == "final" else None
    return cardmod.check_card(t, prof, Path(a.card), a.purpose, ui, nova_zip=nz)


def cmd_install(t, ui, a) -> int:
    if a.simulate and a.real_camera:
        raise InstallerError("--simulate and --real-camera cannot be used together")
    sim = a.simulate or ("stock" if a.dry_run and not a.real_camera else None)
    if a.simulate and not a.dry_run:
        raise InstallerError("--simulate is only allowed together with --dry-run")
    cam = make_camera(t, ui, sim)
    if a.dry_run:
        ui.box(["DRY RUN: nothing is written to the camera, the card or anywhere else.",
                "The camera is " + (f"SIMULATED ('{sim}')." if sim else "real, but only read.")])
    nz = nova_zip_arg(a, ui)
    flow = Flow(t, ui, cam, ScriptRunner(ui, a.dry_run), dry_run=a.dry_run, route=a.route, card=a.card,
                nova_zip=str(nz) if nz else None, skip_backup=a.skip_backup)
    try:
        if a.dry_run:
            code = flow.install()
        else:
            with Lock():
                code = flow.install()
    finally:
        ui.result = flow.result_line
    return code


UDEV_RULE_DST = "/etc/udev/rules.d/60-gx80-service.rules"


def _udev_rule_missing() -> bool:
    if platform.system() != "Linux" or os.geteuid() == 0:
        return False
    return not _udev_camera_rules()


def offer_udev_rule(ui) -> None:
    """Linux only: the camera's USB service interface needs a udev rule. In the app this is one button (the system
    asks for the password); the text installer keeps telling the user what to run."""
    if not _udev_rule_missing() or not hasattr(ui, "screen"):
        return
    src = paths.INSTALLER_DIR / "udev" / "60-gx80-service.rules"
    r = ui.screen(key="usb-permission", icon="usb", headline="Allow access to the camera",
                  text="Linux needs your permission before a program may talk to the camera over USB. This installs "
                       "one small rule, once. Your password is asked by the system, not by this installer.",
                  button="Allow", secondary="Not now")
    if r != "primary":
        return
    if not src.is_file():
        ui.say(f"PROBLEM: the rule file {src} is missing from the installer.")
        return
    import shutil
    import subprocess
    cmd = (f"cp -- {shlex.quote(str(src))} {shlex.quote(UDEV_RULE_DST)} "
           "&& udevadm control --reload-rules && udevadm trigger")
    if not shutil.which("pkexec"):
        ui.say("PROBLEM: this system has no pkexec. Run this in a terminal, then start the installer again:\n"
               f"  sudo sh -c {shlex.quote(cmd)}")
        return
    rc = subprocess.run(["pkexec", "sh", "-c", cmd]).returncode
    ui.say("USB access allowed." if rc == 0 else
           f"PROBLEM: the USB rule could not be installed (exit code {rc}). If you cancelled the password question, "
           "start the installer again.")


def cmd_wizard(t, ui, a) -> int:
    """The text version of the guided installation: computer check, then install or remove NOVA."""
    ui.box(["GX80 installer " + __version__,
            "Prepares a Lumix GX80 / GX85 / GX7 Mark II for NOVA. You need: the camera with a FULLY",
            "CHARGED battery, its USB cable, its SD card and a card reader on this computer."])
    demo = bool(getattr(a, "demo", False))
    if not demo:
        offer_udev_rule(ui)
    if selftest(t, ui, quiet=True, demo=demo) != EXIT_OK:
        ui.result = "NOT DONE: this computer is not ready (see PROBLEM above). Nothing was changed."
        return EXIT_START
    nz = nova_zip_arg(a, ui)
    if demo:
        ui.box(["DEMO: simulated camera and card. Nothing is read from or written to any device."])
        flow = Flow(t, ui, FakeCamera(t, getattr(a, "simulate", None) or "stock"), ScriptRunner(ui, True),
                    route=a.route, nova_zip=str(nz) if nz else None, demo=True, mode=getattr(a, "mode", None))
    else:
        flow = Flow(t, ui, RealCamera(t, ui), ScriptRunner(ui, False), route=a.route,
                    nova_zip=str(nz) if nz else None, mode=getattr(a, "mode", None))
    try:
        if demo:
            code = flow.run_wizard()          # demo: do not create a lock or any state file
        else:
            with Lock():
                code = flow.run_wizard()
    finally:
        ui.result = flow.result_line
        ui.next_steps = flow.next_steps
    return code


def selftest(t, ui, quiet: bool = False, demo: bool = False) -> int:
    """Checks that need no camera: Python, libusb, USB permission, project files, firmware packages, key, the
    decision logic on simulated cameras, and that logs and progress can be saved. In `demo` mode (a simulated
    camera and card, nothing is opened) the host USB checks are skipped, so the demo works on any computer."""
    from .state import state_dir
    ui.title("Checking this computer (no camera needed)")
    probs, notes = [], []
    if sys.version_info < (3, 8):
        probs.append("Python 3.8 or newer is needed. Fix: install Python from python.org.")
    if demo:
        notes.append("demo mode: the USB library and permission checks are skipped (no camera is used)")
    else:
        lib = usbshim.libusb_available()
        if not lib:
            probs.append("The USB library (libusb) is missing. Fix: download the installer again (it carries its own "
                         "copy); when running from source on Linux, install the package 'libusb-1.0'.")
        sysname = platform.system()
        if sysname == "Linux" and os.geteuid() != 0:
            if not _udev_camera_rules():
                probs.append("USB permission for the camera is missing. Fix: run install-linux.sh and answer 'y' when "
                             "it offers the USB rule.")
        if sysname == "Windows":
            import struct
            if struct.calcsize("P") != 8:
                probs.append("64-bit Python is required on Windows to load libusb safely "
                             "(32-bit Python was detected).")
            notes.append("Windows: the camera's USB driver (WinUSB via Zadig) can only be checked with the camera "
                         "connected; see the guide.")
    for s in paths.SCRIPTS:
        if not paths.script(s).is_file():
            probs.append(f"Project file {paths.SCRIPTS[s]} is missing. Fix: download the complete project folder.")
    try:
        check_project_key(t)
    except InstallerError as e:
        probs.append(str(e))
    for prof in t.data["firmware"]:
        for n in prof["routes"][prof["default_route"]]["packages"]:
            if not package_path(prof, n).is_file():
                notes.append(f"firmware {prof['label']} package '{n}': built from Panasonic's official file when "
                             "needed")
                continue
            try:
                verify_package(t, prof, n)
                notes.append(f"firmware {prof['label']} package '{n}': OK")
            except InstallerError as e:
                probs.append(f"Firmware {prof['label']} package '{n}': {e}")
    for scen, want in (("stock", 0), ("stock,fw=v1.3", 0), ("installed", 0), ("version=0x0110", 3),
                       ("stock,area=0x001,model=DMC-GX85,retail", 0), ("modified", 1)):
        from .targets import decide
        d = decide(t, FakeCamera(t, scen).facts())
        if d.exit_code != want:
            probs.append(f"internal decision check failed for simulated camera '{scen}'")
    if not demo:                             # demo writes no state, log-test or backup files
        for d in (paths.log_dir(), state_dir(), paths.backup_dir()):
            try:
                d.mkdir(parents=True, exist_ok=True)
                p = d / ".write-test"
                p.write_text("x")
                p.unlink()
            except OSError:
                probs.append(f"Cannot write to {d}. Fix: move the installer folder somewhere you can write "
                             "(for example your Documents folder).")
    if not quiet:
        for n in notes:
            ui.say("  ok: " + n)
    for p in probs:
        ui.say("  PROBLEM: " + p)
    ui.say("Computer check: " + ("passed" if not probs else "NOT passed"))
    return EXIT_OK if not probs else EXIT_START


def cmd_selftest(t, ui, a) -> int:
    code = selftest(t, ui)
    ui.result = ("READY: this computer is ready. Next: open the installer and follow the steps."
                 if code == EXIT_OK else "NOT READY: fix the PROBLEM lines above, then run the check again.")
    return code


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="gx80inst", description="GX80 first-time installer")
    ap.add_argument("--version", action="version", version=f"gx80inst {__version__}")
    ap.add_argument("--log-dir", help="where to write the log file")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("engine", help="the installation for the native app (JSON lines on stdin/stdout)")
    s.add_argument("--route", help=argparse.SUPPRESS)
    s.add_argument("--nova", help="NOVA release .zip for the final card step")
    s.add_argument("--demo", action="store_true", help="simulated camera and card (for trying the app; writes nothing)")
    s.add_argument("--simulate", metavar="SCENARIO", help="with --demo: start state of the simulated camera")
    s.add_argument("--mode", choices=("install", "uninstall"), help="skip the first question and do this")
    s.set_defaults(fn=cmd_engine_placeholder)
    s = sub.add_parser("wizard", help="guided installation, text version")
    s.add_argument("--route", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_wizard)
    s = sub.add_parser("env", help="check this computer (details)")
    s.set_defaults(fn=cmd_env)
    s = sub.add_parser("selftest", help="check this computer before connecting the camera")
    s.set_defaults(fn=cmd_selftest)
    for name, fn in (("check", cmd_check), ("verify", cmd_verify)):
        s = sub.add_parser(name)
        s.add_argument("--simulate", metavar="SCENARIO", help="use a simulated camera (testing)")
        s.set_defaults(fn=fn)
    s = sub.add_parser("package", help="verify the firmware package; --rebuild = offline self-test")
    s.add_argument("--rebuild", action="store_true")
    s.add_argument("--build", action="store_true", help="build missing package files from the official file")
    s.add_argument("--force", action="store_true", help="with --build: rebuild even if the file exists")
    s.add_argument("--firmware", help="v1.2 or v1.3 (default: all)")
    s.add_argument("--official", help="official Panasonic firmware file (GX80_V1x, GX85_V1x or GX7M2V1x; .bin or "
                                        ".zip) for --build / --rebuild")
    s.add_argument("--route")
    s.add_argument("--all", action="store_true", help="all packages, not just the route's")
    s.add_argument("--keep", action="store_true", help="keep rebuilt files in the work folder")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_package)
    for name, fn in (("prepare-card", cmd_prepare), ("check-card", cmd_check_card)):
        s = sub.add_parser(name)
        s.add_argument("card")
        s.add_argument("--for", dest="purpose", required=True,
                       help="flash:key | flash:loader6 | flash:identical | final | restore")
        s.add_argument("--firmware", help="firmware profile for the card files (v1.2 or v1.3; default v1.2)")
        s.add_argument("--model", choices=("DMC-GX80", "DMC-GX85", "DMC-GX7MK2"),
                       help="camera model for the card file name (default: GX80)")
        s.add_argument("--nova", help="NOVA release .zip (with --for final)")
        if name == "prepare-card":
            s.add_argument("--dry-run", action="store_true")
            s.add_argument("--force", action="store_true", help="write even if the folder has no DCIM folder")
        s.set_defaults(fn=fn)
    s = sub.add_parser("install", help="the one-time camera-side steps")
    s.add_argument("--dry-run", action="store_true", help="change nothing; simulated camera unless --real-camera")
    s.add_argument("--real-camera", action="store_true", help="with --dry-run: read the real camera (read-only)")
    s.add_argument("--simulate", metavar="SCENARIO", help="with --dry-run: start state of the simulated camera")
    s.add_argument("--route")
    s.add_argument("--card", help="card folder (otherwise asked when needed)")
    s.add_argument("--nova", help="NOVA release .zip for the final card step")
    s.add_argument("--skip-backup", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_install)
    return ap


HELP_SCREEN = {
    EXIT_START: ["The installer could not continue. Nothing irreversible was done.",
                 "- Read the PROBLEM / ERROR line above: it says what to fix.",
                 "- Camera not found: check the cable, switch the camera off and on, try the",
                 "  service-mode start the installer describes.",
                 "- Then start the installer again. It continues from where the camera is."],
    EXIT_REFUSED: ["This camera or its state is not supported (see the PROBLEM line).",
                   "Nothing was changed. If it says the battery is not full: charge it and try again."],
    EXIT_VERIFY: ["A check did not give the expected result. The installer stopped to be safe.",
                  "- Do not try to update the camera by yourself.",
                  "- If the camera still works normally: switch it off, take the battery out for",
                  "  10 seconds, and start the installer again.",
                  "- If the camera does not start: send the log file (path below) to the project."],
    EXIT_WRITE: ["A step that writes stopped part-way.",
                 "- Camera RAM step: choose No on the camera, take the battery out; nothing is lost.",
                 "- Card step: check the card is not locked or full, then start again.",
                 "- Send the log file if it happens again."],
    EXIT_ABORTED: ["You stopped the installer. If a firmware update was running on the camera, let it",
                   "finish by itself. Start the installer again whenever you are ready."],
}


def cmd_engine_placeholder(t, ui, a):          # replaced in main(); the parser needs a callable
    raise InstallerError("internal: engine runs outside the text UI")


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd == "engine":                      # protocol on stdout only: no text-UI output at all
        from .engine import run_engine
        try:
            t = Targets.load(paths.targets_file())
        except InstallerError as e:
            sys.stderr.write(f"ERROR: {e}\n")
            return e.code
        return run_engine(t, a, cmd_wizard, HELP_SCREEN)
    log_dir = Path(a.log_dir) if a.log_dir else paths.log_dir()
    ui = UI(default_log_path(log_dir, a.cmd))
    log_failed_at_start = bool(ui.log_error)
    if ui.log_error:
        ui.say(f"WARNING: the log file could not be opened ({ui.log_error}); continuing without a log file.")
    ui.result = ""
    code = EXIT_OK
    try:
        t = Targets.load(paths.targets_file())
        code = a.fn(t, ui, a)
    except InstallerError as e:
        ui.say("")
        ui.say(f"ERROR: {e}")
        code = e.code
    except KeyboardInterrupt:
        ui.say("\nStopped (Ctrl+C).")
        code = EXIT_ABORTED
    except Exception as e:  # unexpected: keep the traceback in the log
        import traceback
        ui.log(traceback.format_exc())
        ui.say(f"\nUNEXPECTED ERROR: {e!r}. Please send the log file.")
        code = EXIT_START
    if code != EXIT_OK and a.cmd in ("wizard", "install"):
        ui.box(["WHAT TO DO NOW"] + HELP_SCREEN.get(code, HELP_SCREEN[EXIT_START]))
    if not ui.result:
        ui.result = "DONE." if code == EXIT_OK else "NOT DONE: see the messages above."
    if ui.log_error and not log_failed_at_start:
        ui.say("")
        ui.say(f"WARNING: the log file could not be written ({ui.log_error}); the log is incomplete.")
    ui.say("")
    ui.raw(ui.result)
    log_note = "none" if not ui.log_path else (f"{ui.log_path} (incomplete)" if ui.log_error else str(ui.log_path))
    ui.raw(f"(exit code {code}; log file: {log_note})")
    ui.close()
    return code
