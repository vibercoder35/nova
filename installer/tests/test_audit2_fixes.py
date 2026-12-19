"""Tests for the second audit fixes: dry-run backup safety, final-card checks, log errors, serial IDs,
remount verification of held files, nova_card diagnostics, CLI model names, clean card errors, LibUSB and
project-key errors, pubkey-patch side effects, package mismatch cleanup, locale-safe card commands,
partial-backup binding, official candidate fallback and deterministic bundled NOVA selection."""
import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import (INSTALLER, P12, P13, REPO, T, RecordingRunner, fake_profile, fresh, isolate_state,
                     nova_release_zip, paths as pathsmod, pkgmod, quiet_ui, tree)
from gx80inst import EXIT_OK, EXIT_START, EXIT_VERIFY, InstallerError
from gx80inst import card as cardmod, camera as cammod, cli, package as pkg
from gx80inst.flow import Flow
from gx80inst.targets import CameraFacts, Targets, card_file_name
from gx80inst.ui import UI

isolate_state()
PROJECT = INSTALLER / "project"


def calibration():
    data = bytearray((i * 37 + 11) & 0xFF for i in range(49152))
    data[0xBD40:0xBD40 + 32] = b"Panasonic".ljust(32, b"\0")
    data[0xBD40 + 32:0xBD40 + 48] = b"DMC-GX80".ljust(16, b"\0")
    return bytes(data)


def make_card(base, name="CARD"):
    card = base / name
    (card / "DCIM").mkdir(parents=True)
    return card


def load_project_module(name):
    if str(PROJECT) not in sys.path:
        sys.path.insert(0, str(PROJECT))
    spec = importlib.util.spec_from_file_location(name, PROJECT / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestDryRunBackup(unittest.TestCase):
    def test_dry_run_does_not_delete_damaged_backup_or_sidecar(self):
        work = fresh("dry_backup")
        bdir = work / "TESTCAM"
        bdir.mkdir()
        out = bdir / "eep_area20.bin"
        side = bdir / "eep_area20.bin.json"
        out.write_bytes(b"damaged backup")
        side.write_text('{"sha256": "bad"}')
        before = tree(bdir)
        ui = quiet_ui([])
        runner = RecordingRunner(ui, dry_run=True)
        flow = Flow(T, ui, object(), runner, dry_run=True)
        flow.serial = "TESTCAM"
        with mock.patch.dict(os.environ, {"GX80_BACKUPDIR": str(work)}):
            flow.backup(P12)
        self.assertEqual(tree(bdir), before, "dry-run changed an existing backup folder")
        self.assertIn("backup", [c[0] for c in runner.history])


class TestFinalCardCheck(unittest.TestCase):
    def install_release(self, card, z):
        nc = cardmod._nova_card()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = nc.main(["install", str(z), str(card)])
        self.assertEqual(rc, 0)

    def test_good_missing_corrupt_and_release_mismatch(self):
        work = fresh("checkfinal")
        card = make_card(work)
        z = nova_release_zip(work / "NOVA-1.2.0.zip", firmware=["1.2", "1.3"], version="1.2.0")
        self.install_release(card, z)
        ui = quiet_ui([])
        self.assertEqual(cardmod.check_card(T, P12, card, "final", ui), EXIT_OK)
        self.assertEqual(cardmod.check_card(T, P12, card, "final", quiet_ui([]), nova_zip=z), EXIT_OK)

        (card / "GX80LDR.BIN").write_bytes(b"corrupt")
        with self.assertRaises(InstallerError) as cm:
            cardmod.check_card(T, P12, card, "final", quiet_ui([]))
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertIn("card check failed", str(cm.exception))

        (card / "GX80LDR.BIN").unlink()
        with self.assertRaises(InstallerError) as cm:
            cardmod.check_card(T, P12, card, "final", quiet_ui([]))
        self.assertEqual(cm.exception.code, EXIT_VERIFY)

        self.install_release(card, z)
        z2 = nova_release_zip(work / "NOVA-2.0.0.zip", firmware=["1.2", "1.3"], version="2.0.0")
        with self.assertRaises(InstallerError) as cm:
            cardmod.check_card(T, P12, card, "final", quiet_ui([]), nova_zip=z2)
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertIn("not release", str(cm.exception))

    def test_final_with_no_nova_at_all_fails(self):
        work = fresh("checkfinal_empty")
        card = make_card(work)
        with self.assertRaises(InstallerError) as cm:
            cardmod.check_card(T, P12, card, "final", quiet_ui([]))
        self.assertEqual(cm.exception.code, EXIT_VERIFY)


class TestLogPathHandling(unittest.TestCase):
    def test_ui_disables_logging_when_path_cannot_be_opened(self):
        work = fresh("badlog")
        blocker = work / "not_a_dir"
        blocker.write_text("x")
        ui = UI(blocker / "x.log", out=io.StringIO())
        self.assertIsNone(ui.log_path)
        self.assertTrue(ui.log_error)
        ui.say("still works")
        self.assertIn("still works", ui.out.getvalue())

    def test_cli_reports_bad_log_path_without_traceback(self):
        work = fresh("badlog_cli")
        blocker = work / "not_a_dir"
        blocker.write_text("x")
        env = dict(os.environ, GX80_DATADIR=str(work), GX80_STATEDIR=str(work / "state"),
                   GX80_WORKDIR=str(work / "work"), PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run([sys.executable, "-W", "ignore", "-m", "gx80inst", "--log-dir", str(blocker),
                            "check", "--simulate", "stock"], cwd=str(INSTALLER), env=env,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("log file could not be opened", r.stdout)
        self.assertIn("log file: none", r.stdout)
        self.assertNotIn("Traceback", r.stdout + r.stderr)

    def test_engine_reports_bad_log_path_and_sends_hello_and_done(self):
        work = fresh("badlog_engine")
        blocker = work / "not_a_dir"
        blocker.write_text("x")
        env = dict(os.environ, GX80_DATADIR=str(work), GX80_STATEDIR=str(work / "state"),
                   GX80_WORKDIR=str(work / "work"), PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.run([sys.executable, "-W", "ignore", "-m", "gx80inst", "--log-dir", str(blocker),
                            "engine"], cwd=str(INSTALLER), env=env, input='{"t":"cancel"}\n',
                           capture_output=True, text=True, timeout=120)
        msgs = [json.loads(line) for line in p.stdout.splitlines() if line.strip()]
        types = [m.get("t") for m in msgs]
        self.assertIn("hello", types)
        warn = [m for m in msgs if m.get("t") == "say" and "log file could not be opened" in m.get("text", "")]
        self.assertTrue(warn and warn[0]["level"] == "warn", msgs)
        self.assertIn("done", types)
        self.assertEqual([m for m in msgs if m.get("t") == "done"][0]["log"], "")
        self.assertNotIn("Traceback", p.stderr)


class TestSerialIdentity(unittest.TestCase):
    def test_error_placeholder_and_long_serials_become_safe_identity(self):
        self.assertIsNone(Flow._serial_id("<USB error>"))
        self.assertIsNone(Flow._serial_id(""))
        self.assertEqual(Flow._serial_id("AB-12/34 xyz"), "AB1234xyz")
        self.assertEqual(len(Flow._serial_id("A" * 200)), 32)
        cam = cammod.FakeCamera(T, "stock")
        cam.f.usb_strings["serial"] = "<libusb error -3>"
        flow = Flow(T, quiet_ui([]), cam, RecordingRunner(quiet_ui([]), True))
        flow.check(quiet=True)
        self.assertNotIn("USB", flow.serial)
        self.assertNotIn("error", flow.serial.lower())
        self.assertLessEqual(len(flow.serial), 32)
        self.assertTrue(flow.serial.isalnum())
        self.assertTrue(flow.serial)
        self.assertNotEqual(flow.serial, "camera", "failed serial must not use the shared generic folder")

    def test_valid_serial_is_kept(self):
        cam = cammod.FakeCamera(T, "stock")
        cam.f.usb_strings["serial"] = "SIM0001"
        flow = Flow(T, quiet_ui([]), cam, RecordingRunner(quiet_ui([]), True))
        flow.check(quiet=True)
        self.assertEqual(flow.serial, "SIM0001")

    def test_two_cameras_without_serial_get_different_backup_folders(self):
        serials = []
        for _ in range(2):
            cam = cammod.FakeCamera(T, "stock")
            cam.f.usb_strings["serial"] = "<libusb error -3>"
            flow = Flow(T, quiet_ui([]), cam, RecordingRunner(quiet_ui([]), True))
            flow.check(quiet=True)
            serials.append(flow.serial)
        self.assertNotEqual(serials[0], serials[1], "two cameras without a serial must not share a backup folder")
        for s in serials:
            self.assertTrue(s and s.isalnum() and len(s) <= 32 and s != "camera", s)

    def test_existing_backup_for_other_camera_is_not_reused_or_deleted(self):
        work = fresh("backup_ident")
        bdir = work / "TESTCAM"
        bdir.mkdir(parents=True)
        old = calibration()
        old_side = json.dumps({"sha256": hashlib.sha256(old).hexdigest(), "bytes": len(old)})
        (bdir / "eep_area20.bin").write_bytes(old)
        (bdir / "eep_area20.bin.json").write_text(old_side)
        current = bytearray(old)
        current[0xBD40 + 32:0xBD40 + 48] = b"DMC-GX85".ljust(16, b"\0")
        current = bytes(current)

        class Cam:
            def __init__(self):
                self.opened = 0

            def open(self):
                self.opened += 1

            def close(self):
                pass

            def read(self, addr, n):
                assert addr == 0x49000, hex(addr)
                return current[:n]

        cam = Cam()
        ui = quiet_ui([])
        flow = Flow(T, ui, cam, RecordingRunner(ui, dry_run=False), dry_run=False)
        flow.serial = "TESTCAM"
        flow.last_facts = CameraFacts(identity=current[0xBD40:0xBD70])
        with mock.patch.dict(os.environ, {"GX80_BACKUPDIR": str(work)}):
            flow.backup(P12)
        self.assertNotEqual(flow.serial, "TESTCAM", "a different camera's folder must not be reused")
        self.assertEqual((bdir / "eep_area20.bin").read_bytes(), old, "the other camera's backup must not be overwritten")
        self.assertEqual((bdir / "eep_area20.bin.json").read_text(), old_side, "the other sidecar must not be deleted")
        newdir = work / flow.serial
        self.assertEqual((newdir / "eep_area20.bin").read_bytes(), current)
        self.assertEqual(json.loads((newdir / "eep_area20.bin.json").read_text())["sha256"],
                         hashlib.sha256(current).hexdigest())
        self.assertIn("another camera", ui.out.getvalue())


class TestHeldFileRemountVerification(unittest.TestCase):
    def test_moved_hold_files_are_passed_to_settle_card(self):
        work = fresh("holdverify")
        card = make_card(work)
        (card / "OLD.BIN").write_bytes(b"old contents")
        prof = fake_profile(work)
        seen = []

        def fake_settle(c, expected, ui, nova=False, **kw):
            seen.extend(expected)
            return "synced"

        with mock.patch.object(cardmod, "verify_package", lambda *a: {"ok": True}), \
                mock.patch.object(cardmod, "settle_card", fake_settle):
            cardmod.prepare(T, prof, card, "flash:key", quiet_ui([]), confirm=False)
        holds = [e for e in seen if e[0].upper().startswith("GX80HOLD/")]
        self.assertEqual(len(holds), 1, seen)
        self.assertEqual(holds[0][1], hashlib.sha256(b"old contents").hexdigest())
        self.assertTrue((card / holds[0][0]).is_file())
        self.assertIn(("GX80_V12.bin", prof["packages"]["key"]["sha256"]), seen)


class TestNovaCardDiagnostics(unittest.TestCase):
    def test_status_problems_capture_stderr(self):
        def fake_main(argv):
            print("ERROR: detailed failure", file=sys.stderr)
            return 1
        probs = cardmod._nova_status_problems(Path("/tmp/card"), SimpleNamespace(main=fake_main))
        self.assertTrue(probs)
        self.assertIn("detailed failure", probs[0])

    def test_install_error_captures_stderr(self):
        work = fresh("novastderr")
        card = make_card(work)
        nc = cardmod._nova_card()

        def fake_main(argv):
            print("normal line")
            print("ERROR: stderr detail", file=sys.stderr)
            return 2

        ui = quiet_ui([])
        with mock.patch.object(cardmod, "nova_release_matches", lambda *a: None), \
                mock.patch.object(nc, "main", fake_main):
            with self.assertRaises(InstallerError) as cm:
                cardmod.prepare(T, P12, card, "final", ui, nova_zip=work / "fake-NOVA.zip", confirm=False)
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertIn("stderr detail", str(cm.exception))
        self.assertIn("stderr detail", ui.out.getvalue())


class TestCliCardModel(unittest.TestCase):
    def test_cli_prepare_and_check_use_model_card_names(self):
        seen = []

        def prepare(t, prof, card, purpose, ui, **kw):
            seen.append(("prepare", prof["card_name"]))
            return 0

        def check(t, prof, card, purpose, ui, **kw):
            seen.append(("check", prof["card_name"], kw.get("nova_zip")))
            return 0

        with mock.patch.object(cardmod, "prepare", prepare), mock.patch.object(cardmod, "check_card", check), \
                mock.patch.object(cli, "nova_zip_arg", lambda *a: None):
            ui = quiet_ui([])
            cli.cmd_prepare(T, ui, SimpleNamespace(card="/tmp/c", purpose="flash:key", firmware="v1.3",
                                                   model="DMC-GX85", dry_run=True, force=False))
            cli.cmd_prepare(T, ui, SimpleNamespace(card="/tmp/c", purpose="flash:key", firmware="v1.2",
                                                   model="DMC-GX7MK2", dry_run=True, force=False))
            cli.cmd_check_card(T, ui, SimpleNamespace(card="/tmp/c", purpose="flash:key", firmware="v1.3",
                                                      model="DMC-GX85"))
            cli.cmd_check_card(T, ui, SimpleNamespace(card="/tmp/c", purpose="final", firmware="v1.3",
                                                      model=None))
        self.assertEqual(seen, [("prepare", "GX85_V13.bin"), ("prepare", "GX7M2V12.bin"),
                                ("check", "GX85_V13.bin", None), ("check", "GX80_V13.bin", None)])
        args = cli.build_parser().parse_args(["check-card", "/tmp/c", "--for", "flash:key", "--model", "DMC-GX85"])
        self.assertEqual(args.model, "DMC-GX85")


class TestCardErrors(unittest.TestCase):
    def test_missing_card_gives_clean_error(self):
        work = fresh("missingcard")
        with self.assertRaises(InstallerError) as cm:
            cardmod.check_card(T, P12, work / "gone", "flash:key", quiet_ui([]))
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("was not found", str(cm.exception))
        with self.assertRaises(InstallerError) as cm:
            cardmod.root_files(work / "gone")
        self.assertEqual(cm.exception.code, EXIT_START)

    def test_prepare_dry_run_force_missing_card_gives_clean_error(self):
        work = fresh("missingcard_dry")
        prof = fake_profile(work)
        with self.assertRaises(InstallerError) as cm:
            cardmod.prepare(T, prof, work / "gone", "flash:key", quiet_ui([]), dry_run=True, force=True,
                            confirm=False)
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("was not found", str(cm.exception))

    def test_unreadable_file_is_reported_not_crashed(self):
        work = fresh("unreadablecard")
        card = make_card(work)
        prof = fake_profile(work)
        with mock.patch.object(cardmod, "verify_package", lambda *a: {"ok": True}), \
                mock.patch.object(cardmod, "settle_card", lambda *a, **k: "synced"):
            cardmod.prepare(T, prof, card, "flash:key", quiet_ui([]), confirm=False)
        with mock.patch.object(cardmod, "sha_file", side_effect=PermissionError("access denied")):
            with self.assertRaises(InstallerError) as cm:
                cardmod.check_card(T, prof, card, "flash:key", quiet_ui([]))
            self.assertEqual(cm.exception.code, EXIT_VERIFY)
            self.assertIn("cannot be read", str(cm.exception))
            probs = cardmod.verify_card_files(card, [("GX80_V12.bin", "0" * 64)])
            self.assertTrue(any("cannot be read" in p for p in probs), probs)


class TestRealCameraOpen(unittest.TestCase):
    def test_libusb_constructor_error_is_a_clean_installer_error(self):
        cam = cammod.RealCamera(T, quiet_ui([]))
        cam._import = lambda: setattr(cam, "_probe", SimpleNamespace(
            LibUSB=lambda: (_ for _ in ()).throw(OSError("cannot load libusb"))))
        with mock.patch.object(cammod.usbshim, "libusb_available", lambda: "/fake/libusb"):
            with self.assertRaises(InstallerError) as cm:
                cam.open()
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("cannot load libusb", str(cm.exception))
        self.assertNotIn("Traceback", str(cm.exception))


class TestProjectKeyErrors(unittest.TestCase):
    def test_malformed_key_json_is_a_clean_error(self):
        work = fresh("badkey")
        kp = work / "key.json"
        for content in ("[]", "null", '{"d": null}', '{"d": 0}', '{"d": "zz"}', "not json"):
            kp.write_text(content)
            with mock.patch.object(pkg, "project_key_path", lambda t: kp):
                with self.assertRaises(InstallerError) as cm:
                    pkg.check_project_key(T)
            self.assertEqual(cm.exception.code, EXIT_START, content)
            self.assertIn("unreadable", str(cm.exception), content)


class TestPubkeyPatchInspect(unittest.TestCase):
    def test_inspect_does_not_create_key_and_ignores_dumps_error(self):
        mod = load_project_module("gx80_pubkey_patch")
        work = fresh("pubkeyinspect")
        program = work / "program.bin"
        size = mod.BLOCK - mod.SERVICE - mod.BASE + 1024
        program.write_bytes(bytes(size))
        ref_block = bytes(1024)
        dumps = work / "dumps"
        dumps.write_text("a file blocks the dumps folder")

        class FakeUSB:
            def open(self, vid, pid):
                pass
            def close(self):
                pass

        def fail_keyfile(path):
            raise AssertionError("keyfile must not be called for --inspect without a key")

        mod.HERE = work
        mod.PROGRAM_V12 = program
        mod.LibUSB = FakeUSB
        mod.read_block = lambda usb, addr: ref_block
        mod.keyfile = fail_keyfile
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["gx80_pubkey_patch.py", "--inspect"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = mod.main()
        self.assertEqual(rc, 0, out.getvalue() + err.getvalue())
        self.assertIn("official", out.getvalue())
        self.assertFalse((work / "keys").exists(), "inspect created a key folder")


class TestPackageMismatchCleanup(unittest.TestCase):
    def test_mismatched_built_package_is_deleted(self):
        work = fresh("pkgmismatch")
        files = {n: work / f"{n}.bin" for n in P12["packages"]}
        for p in files.values():
            p.write_bytes(b"damaged")
        good = {n: ("good " + n).encode() for n in files}
        data = copy.deepcopy(T.data)
        prof = next(f for f in data["firmware"] if f["id"] == "v1.2")
        for n in files:
            prof["packages"][n]["sha256"] = hashlib.sha256(good[n]).hexdigest()
        t = Targets(data)

        def verify(t, prof, n, data=None):
            if data is None:
                if not files[n].is_file():
                    raise InstallerError(f"package file not found: {files[n]}", EXIT_START)
                data = files[n].read_bytes()
            if data != good[n]:
                raise InstallerError(f"package {n}.bin failed verification: SHA-256 differs", EXIT_VERIFY)
            return {"path": str(files[n]), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                    "header_version": "0x0121", "signature": "valid"}

        def build(t, prof, n, out, runner, ui, official=None, keep=False):
            pkgmod.atomic_write_bytes(out, b"wrong build")
            return hashlib.sha256(b"wrong build").hexdigest()

        args = SimpleNamespace(firmware="v1.2", all=False, build=True, route=None, force=False, official=None,
                               keep=False, dry_run=False, rebuild=False)
        ui = quiet_ui([])
        with mock.patch.object(cli, "package_path", lambda p, n: files[n]), \
                mock.patch.object(cli, "verify_package", verify), \
                mock.patch.object(cli, "build_package", build):
            rc = cli.cmd_package(t, ui, args)
        self.assertNotEqual(rc, EXIT_OK)
        for p in files.values():
            self.assertFalse(p.exists(), f"{p.name} must be deleted after a hash mismatch")
        self.assertIn("does not match the expected file", ui.out.getvalue())


class TestLocaleSafeCardCommands(unittest.TestCase):
    class R:
        def __init__(self, out="", rc=0):
            self.stdout, self.returncode = out, rc

    def test_linux_mountpoint_comes_from_findmnt_and_env_is_forced_to_c(self):
        work = fresh("locale_settle")
        card = work / "card"
        post = work / "post"
        card.mkdir()
        post.mkdir()
        (post / "GX80LDR.BIN").write_bytes(b"payload")
        expected = [("GX80LDR.BIN", hashlib.sha256(b"payload").hexdigest())]
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw))
            if cmd[0] == "findmnt":
                if "--source" in cmd:
                    return self.R(f'SOURCE="/dev/sdz1" TARGET="{post}" FSTYPE="vfat"')
                return self.R(f'SOURCE="/dev/sdz1" TARGET="{card}" FSTYPE="vfat"')
            if cmd[:2] == ["udisksctl", "unmount"]:
                return self.R("", 0)
            if cmd[:2] == ["udisksctl", "mount"]:
                return self.R("Gerät eingehängt", 0)       # no English ' at '
            if cmd[0] == "lsblk":
                return self.R("1 usb" if "RM,TRAN" in cmd else "sdz")
            return self.R("", 0)

        got = cardmod.settle_card(card, expected, quiet_ui([]), run=run,
                                  which=lambda n: "/usr/bin/" + n, system="Linux")
        self.assertEqual(got, "ejected")
        self.assertTrue(any(c[0] == "findmnt" and "--source" in c for c, _ in calls))
        for _, kw in calls:
            self.assertEqual(kw.get("env", {}).get("LC_ALL"), "C")

    def test_macos_plist_supplies_filesystem_and_device(self):
        work = fresh("mac_plist")
        card = make_card(work)
        pl = plistlib.dumps({"DeviceIdentifier": "disk4s1", "FilesystemType": "exfat"}).decode("utf-8")
        seen = []

        def fake_run(cmd, **kw):
            seen.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 0, pl, "")

        with mock.patch.object(cardmod.subprocess, "run", side_effect=fake_run):
            self.assertEqual(cardmod.filesystem_of(card, "Darwin"), "exfat")
        self.assertEqual(seen[0][0][:3], ["diskutil", "info", "-plist"])
        self.assertEqual(seen[0][1].get("env", {}).get("LC_ALL"), "C")

        (card / "GX80LDR.BIN").write_bytes(b"payload")
        expected = [("GX80LDR.BIN", hashlib.sha256(b"payload").hexdigest())]
        calls = []

        class R:
            def __init__(self, out="", rc=0):
                self.stdout, self.returncode = out, rc

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[:2] == ["diskutil", "info"]:
                return R(pl, 0)
            return R("", 0)

        got = cardmod.settle_card(card, expected, quiet_ui([]), run=run,
                                  which=lambda n: "/usr/bin/" + n, system="Darwin")
        self.assertEqual(got, "ejected")
        self.assertEqual(calls[0][:3], ["diskutil", "info", "-plist"])
        self.assertIn("/dev/disk4s1", calls[1])


class FakeUSB:
    data = calibration()
    opened = 0
    exchanges = []

    def __init__(self):
        pass

    def open(self, vid, pid):
        type(self).opened += 1

    def close(self):
        pass

    def exchange_word(self, index, area, delay):
        self.exchanges.append((index, area))
        return int.from_bytes(self.data[index * 2:index * 2 + 2], "little")


class TestPartialBackupBinding(unittest.TestCase):
    def setUp(self):
        self.mod = load_project_module("gx80_backup_area")
        FakeUSB.opened = 0
        FakeUSB.exchanges = []
        FakeUSB.data = calibration()
        self.mod.LibUSB = FakeUSB
        self.work = fresh("backupbind")

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["gx80_backup_area.py", *argv]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.mod.main()
        return rc, out.getvalue(), err.getvalue()

    def test_partial_with_wrong_area_restarts_from_zero(self):
        out = self.work / "eep.bin"
        prefix = calibration()[:1000]
        out.write_bytes(prefix)
        self.mod.write_sidecar(out, prefix, 0x21, 0, partial=True, total_bytes=49152)
        rc, _, err = self.run_main("0x20", "0", "24576", str(out), "--resume")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeUSB.exchanges[0], (0, 0x20))
        self.assertEqual(len(FakeUSB.exchanges), 24576)
        self.assertEqual(out.read_bytes(), calibration())

    def test_partial_with_wrong_start_restarts_from_zero(self):
        out = self.work / "eep.bin"
        prefix = calibration()[:1000]
        out.write_bytes(prefix)
        self.mod.write_sidecar(out, prefix, 0x20, 5, partial=True, total_bytes=49152)
        rc, _, err = self.run_main("0x20", "0", "24576", str(out), "--resume")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeUSB.exchanges[0], (0, 0x20))
        self.assertEqual(len(FakeUSB.exchanges), 24576)

    def test_interrupted_partial_is_saved_and_resumed(self):
        out = self.work / "eep.bin"
        data = calibration()

        class Flaky:
            exchanges = []
            def open(self, vid, pid):
                pass
            def close(self):
                pass
            def exchange_word(self, index, area, delay):
                self.exchanges.append((index, area))
                if index >= 100:
                    raise OSError("USB disconnected")
                return int.from_bytes(data[index * 2:index * 2 + 2], "little")

        self.mod.LibUSB = Flaky
        rc, _, err = self.run_main("0x20", "0", "24576", str(out))
        self.assertEqual(rc, 1, err)
        self.assertEqual(out.stat().st_size, 200)
        side = json.loads(self.mod.sidecar_path(out).read_text())
        self.assertTrue(side.get("partial"))
        self.assertEqual(side.get("bytes"), 200)
        FakeUSB.opened = 0
        FakeUSB.exchanges = []
        FakeUSB.data = data
        self.mod.LibUSB = FakeUSB
        rc, _, err = self.run_main("0x20", "0", "24576", str(out), "--resume")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeUSB.exchanges[0], (100, 0x20))
        self.assertEqual(len(FakeUSB.exchanges), 24576 - 100)
        self.assertEqual(out.read_bytes(), data)

    def test_full_copy_with_sidecar_for_other_area_is_rebuilt(self):
        out = self.work / "eep.bin"
        data = calibration()
        out.write_bytes(data)
        self.mod.write_sidecar(out, data, 0x21, 0)
        rc, _, err = self.run_main("0x20", "0", "24576", str(out), "--resume")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeUSB.opened, 1)
        self.assertEqual(FakeUSB.exchanges[0], (0, 0x20))
        meta = json.loads(self.mod.sidecar_path(out).read_text())
        self.assertEqual((meta["area"], meta["start_index"], meta["partial"]), ("0x20", "0x0000", False))


class TestOfficialFallbackAndBundled(unittest.TestCase):
    def test_find_official_skips_bad_candidates_and_uses_a_later_valid_one(self):
        work = fresh("officialfallback")
        data = b"official image content" * 20
        bad_dir, good_dir = work / "bad", work / "good"
        bad_dir.mkdir()
        good_dir.mkdir()
        (bad_dir / "GX80_V13.bin").write_bytes(b"not official")
        (good_dir / "GX80_V13.bin").write_bytes(data)
        prof = copy.deepcopy(P13)
        prof["card_name"] = "GX80_V13.bin"
        prof["official_package"].update(name="GX80_V13.bin", size=len(data),
                                         sha256=hashlib.sha256(data).hexdigest(),
                                         search=[str(bad_dir / "GX80_V13.bin"), str(good_dir / "GX80_V13.bin")])
        prof["official_package"].pop("zip_sha256", None)
        with mock.patch.dict(os.environ, {"GX80_WORKDIR": str(work / "wd")}):
            got = pkg.find_official(prof)
        self.assertEqual(got, good_dir / "GX80_V13.bin")
        self.assertEqual(got.read_bytes(), data)

    def test_bundled_nova_missing_env_path_is_loud(self):
        with mock.patch.dict(os.environ, {"GX80_NOVA_ZIP": "/definitely/not/here/NOVA.zip"}):
            with self.assertRaises(InstallerError) as cm:
                pathsmod.bundled_nova()
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("GX80_NOVA_ZIP", str(cm.exception))

    def test_bundled_nova_picks_highest_version_not_newest_mtime(self):
        work = fresh("bundlednova")
        d = work / "data" / "nova"
        d.mkdir(parents=True)
        old = d / "NOVA-1.9.0.zip"
        new = d / "NOVA-1.10.0.zip"
        old.write_bytes(b"x")
        new.write_bytes(b"x")
        os.utime(old, (2000000000, 2000000000))
        os.utime(new, (1000000000, 1000000000))
        with mock.patch.object(pathsmod, "INSTALLER_DIR", work), \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GX80_NOVA_ZIP", None)
            self.assertEqual(pathsmod.bundled_nova(), new)


if __name__ == "__main__":
    unittest.main()
