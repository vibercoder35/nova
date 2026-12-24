"""Regression tests for the third fresh-eyes installer audit."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
import unittest
from pathlib import Path
from unittest import mock

from helpers import (INSTALLER, P12, T, RecordingRunner, fresh, isolate_state, nova_release_zip, quiet_ui, tree,
                     fake_profile)
from gx80inst import EXIT_OK, EXIT_START, EXIT_VERIFY, InstallerError
from gx80inst import card as cardmod
from gx80inst import cli
from gx80inst import flow as flowmod
from gx80inst.camera import FakeCamera
from gx80inst.flow import Flow
from gx80inst.state import Lock, Progress
from gx80inst.targets import Targets
from gx80inst.ui import UI

isolate_state()
PROJECT = INSTALLER / "project"


def make_card(work: Path, name: str = "CARD", dcim: str = "DCIM") -> Path:
    card = work / name
    (card / dcim / "100_PANA").mkdir(parents=True)
    (card / dcim / "100_PANA" / "P1000001.JPG").write_bytes(b"photo")
    return card


def calibration() -> bytes:
    data = bytearray((i * 37 + 11) & 0xFF for i in range(49152))
    data[0xBD40:0xBD40 + 32] = b"Panasonic".ljust(32, b"\0")
    data[0xBD40 + 32:0xBD40 + 48] = b"DMC-GX80".ljust(16, b"\0")
    return bytes(data)


def load_project_module(name: str):
    if str(PROJECT) not in sys.path:
        sys.path.insert(0, str(PROJECT))
    spec = importlib.util.spec_from_file_location(name, PROJECT / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestCardSafetyFixes(unittest.TestCase):
    def setUp(self):
        self.work = fresh("audit3_card")
        self.ui = quiet_ui([])

    def test_fuseblk_and_fuse_volumes_are_never_offered(self):
        a, b = make_card(self.work, "A"), make_card(self.work, "B")
        a_esc = str(a).replace(" ", "\\040")
        b_esc = str(b).replace(" ", "\\040")
        mounts = (f"/dev/sda1 {a_esc} fuseblk rw 0 0\n"
                  f"/dev/sdb1 {b_esc} fuse.sshfs rw 0 0\n")
        got = cardmod.candidate_cards(lambda: [a, b], system="Linux", mounts_text=mounts)
        self.assertEqual(got, [])

    def test_picker_refuses_linux_volume_identified_as_fixed(self):
        card = make_card(self.work, "FIXED", dcim="DCIM")
        mounts = f"/dev/sda1 {card} vfat rw 0 0\n"
        got = cardmod.candidate_cards(lambda: [card], system="Linux", mounts_text=mounts,
                                      removable_check=lambda p, m: False)
        self.assertEqual(got, [])
        got = cardmod.candidate_cards(lambda: [card], system="Linux", mounts_text=mounts,
                                      removable_check=lambda p, m: True)
        self.assertEqual(len(got), 1)

    def test_linux_volume_removable_parses_lsblk_output(self):
        card = fresh("audit3_removable")
        card_esc = str(card).replace(" ", "\\040")
        mounts = f"/dev/sda1 {card_esc} vfat rw 0 0\n"

        class R:
            def __init__(self, out):
                self.stdout, self.returncode = out, 0

        def fake_run(cmd, **kw):
            if "PKNAME" in cmd:
                return R("sda\n")
            return R("0 sata\n")

        with mock.patch("platform.system", return_value="Linux"), \
                mock.patch.object(cardmod.shutil, "which", lambda n: "/usr/bin/lsblk"), \
                mock.patch.object(cardmod.subprocess, "run", side_effect=fake_run):
            self.assertIs(cardmod.linux_volume_removable(card, mounts), False)

        def usb_run(cmd, **kw):
            return R("1 usb\n" if "RM,TRAN" in cmd else "sda\n")

        with mock.patch("platform.system", return_value="Linux"), \
                mock.patch.object(cardmod.shutil, "which", lambda n: "/usr/bin/lsblk"), \
                mock.patch.object(cardmod.subprocess, "run", side_effect=usb_run):
            self.assertIs(cardmod.linux_volume_removable(card, mounts), True)

    def test_lowercase_dcim_photos_are_counted(self):
        card = make_card(self.work, "LOWER", dcim="dcim")
        card_esc = str(card).replace(" ", "\\040")
        info = cardmod.describe_card(card, system="Linux", mounts_text=f"/dev/sda1 {card_esc} exfat rw 0 0\n")
        self.assertEqual(info["photos"], 1)

    def test_final_parks_root_and_nested_novatmp_leftovers(self):
        card = make_card(self.work)
        (card / "GX80_V12.bin.novatmp").write_bytes(b"partial")
        (card / "LUTS").mkdir()
        (card / "LUTS" / "OLD.CUB.novatmp").write_bytes(b"partial cub")
        (card / "LUTS" / "KEEP.CUB").write_bytes(b"keep")
        (card / "NOVA.CFG").write_bytes(b"cfg")
        with mock.patch.object(cardmod, "settle_card", lambda *a, **k: "synced"):
            cardmod.prepare(T, P12, card, "final", self.ui, confirm=False)
        self.assertFalse((card / "GX80_V12.bin.novatmp").exists())
        self.assertFalse((card / "LUTS" / "OLD.CUB.novatmp").exists())
        self.assertEqual((card / "LUTS" / "KEEP.CUB").read_bytes(), b"keep")
        self.assertEqual((card / "NOVA.CFG").read_bytes(), b"cfg")
        holds = [p for p in (card / "GX80HOLD").iterdir() if p.is_dir()]
        self.assertEqual(len(holds), 1)
        self.assertTrue((holds[0] / "GX80_V12.bin.novatmp").is_file())
        self.assertTrue((holds[0] / "LUTS" / "OLD.CUB.novatmp").is_file())
        self.assertEqual(cardmod.verify_card_files(card, []), [])

    def test_final_release_space_is_checked_before_holding_files(self):
        card = make_card(self.work)
        (card / "GX80_V12.bin").write_bytes(b"held package")
        (card / "GX80LDR.BIN").write_bytes(b"old payload")
        prof = fake_profile(self.work)
        z = nova_release_zip(self.work / "NOVA-2.0.0.zip", payload=b"x" * (2 << 20))
        before = tree(card)
        usage = shutil._ntuple_diskusage(total=1 << 30, used=(1 << 30) - (17 << 20), free=17 << 20)
        with mock.patch.object(cardmod.shutil, "disk_usage", lambda p: usage), \
                mock.patch.object(cardmod, "verify_package", lambda *a: {"ok": True}):
            with self.assertRaises(InstallerError) as cm:
                cardmod.prepare(T, prof, card, "final", self.ui, nova_zip=z, confirm=False)
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("enough free space", str(cm.exception))
        self.assertEqual(tree(card), before)

    def test_missing_package_is_a_clean_error(self):
        card = make_card(self.work)
        prof = fake_profile(self.work)
        package = Path(prof["packages"]["key"]["file"])
        package.unlink()
        with mock.patch.object(cardmod, "verify_package", lambda *a: {"ok": True}):
            with self.assertRaises(InstallerError) as cm:
                cardmod.prepare(T, prof, card, "flash:key", self.ui, confirm=False)
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("firmware package file", str(cm.exception))

    def test_missing_test_payload_is_a_clean_error(self):
        prof = copy.deepcopy(P12)
        prof["test_payload"]["path"] = "loader/definitely-missing-payload.bin"
        with self.assertRaises(InstallerError) as cm:
            cardmod.test_payload(prof)
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("test payload", str(cm.exception))

    def test_non_removable_linux_volume_is_not_unmounted_or_powered_off(self):
        card, post = self.work / "card", self.work / "post"
        card.mkdir()
        post.mkdir()
        (post / "GX80LDR.BIN").write_bytes(b"payload")
        expected = [("GX80LDR.BIN", hashlib.sha256(b"payload").hexdigest())]
        calls = []

        class R:
            def __init__(self, out="", rc=0):
                self.stdout, self.returncode = out, rc

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[0] == "findmnt":
                if "--source" in cmd:
                    return R(f'SOURCE="/dev/sdz1" TARGET="{post}" FSTYPE="vfat"')
                return R(f'SOURCE="/dev/sdz1" TARGET="{card}" FSTYPE="vfat"')
            if cmd[0] == "lsblk":
                return R("0 sata" if "RM,TRAN" in cmd else "sdz")
            return R("", 0)

        ui = quiet_ui([])
        got = cardmod.settle_card(card, expected, ui, run=run, which=lambda n: "/usr/bin/" + n, system="Linux")
        self.assertEqual(got, "synced")
        self.assertFalse([c for c in calls if c[0] == "udisksctl"])
        self.assertIn("not marked as removable", ui.out.getvalue())


class TestUiAndFlowFixes(unittest.TestCase):
    def setUp(self):
        isolate_state()

    def test_verify_fails_when_loader_test_failed(self):
        cam = FakeCamera(T, "installed")
        cam.f.loader_status = (0x8000000F, 0, 0, 1, 0)
        ui = quiet_ui([])
        flow = Flow(T, ui, cam, RecordingRunner(ui, dry_run=False), dry_run=False)
        self.assertEqual(flow.verify(), EXIT_VERIFY)
        self.assertIn("SD loader test did not pass", flow.result_line)

    def test_install_no_update_message_does_not_claim_nothing_changed(self):
        cam = FakeCamera(T, "stock")

        def answers(prompt):
            if "continue" in prompt:
                return "y"
            if "ask whether to update" in prompt:
                return "n"
            return ""

        ui = quiet_ui(answers)
        flow = Flow(T, ui, cam, RecordingRunner(ui, dry_run=False), dry_run=False, skip_backup=True)
        flow.prepare_card = lambda prof, purpose: ui.say(f"(test: card {purpose})")
        with mock.patch.object(Flow, "preflight", lambda self, prof, route: None):
            with self.assertRaises(InstallerError):
                flow.install()
        out = ui.out.getvalue()
        self.assertIn("SD card was prepared", out)
        self.assertIn("camera was not changed", out)
        self.assertNotIn("nothing was changed", out.lower())

    def test_uninstall_no_update_message_does_not_claim_nothing_changed(self):
        cam = FakeCamera(T, "installed")

        def answers(prompt):
            if "Remove NOVA and go back" in prompt:
                return "y"
            if "ask whether to update" in prompt:
                return "n"
            return ""

        ui = quiet_ui(answers)
        flow = Flow(T, ui, cam, RecordingRunner(ui, dry_run=False), dry_run=False, skip_backup=True, mode="uninstall")
        flow.prepare_card = lambda prof, purpose: ui.say(f"(test: card {purpose})")
        with mock.patch.object(flowmod, "package_path", lambda prof, name: Path("unused-package")), \
                mock.patch.object(flowmod, "verify_package", lambda *a: {"ok": True}), \
                mock.patch.object(flow, "build_missing", lambda prof, name: None):
            with self.assertRaises(InstallerError):
                flow.uninstall()
        out = ui.out.getvalue()
        self.assertIn("SD card was prepared", out)
        self.assertIn("camera was not changed", out)
        self.assertNotIn("nothing was changed", out.lower())

    def test_text_card_chooser_ignores_unicode_digits(self):
        work = fresh("audit3_digits")
        a, b = make_card(work, "A"), make_card(work, "B")
        ui = quiet_ui(["²", "1"])
        flow = Flow(T, ui, FakeCamera(T, "stock"), RecordingRunner(ui, dry_run=True), dry_run=False,
                    card_finder=lambda: [a, b])
        flow._pause = lambda msg: ""
        self.assertEqual(flow._find_card(), a)

    def test_dry_run_missing_package_skips_post_build_verify(self):
        work = fresh("audit3_drypkg")
        missing = work / "missing.bin"
        ui = quiet_ui([])
        flow = Flow(T, ui, FakeCamera(T, "stock"), RecordingRunner(ui, dry_run=True), dry_run=True)
        built = []
        flow.build_missing = lambda prof, name: built.append(name)
        with mock.patch.object(flowmod, "package_path", lambda prof, name: missing), \
                mock.patch.object(flowmod, "verify_package", lambda *a: self.fail("post-build verify must be skipped")), \
                mock.patch.object(flowmod.cardmod, "test_payload", lambda prof: b"x"), \
                mock.patch.object(flowmod, "check_project_key", lambda t: Path("key")):
            flow.preflight(P12, ["key"])
        self.assertEqual(built, ["key"])

    def test_dry_run_v12_ram_key_uses_builtin_when_script_inputs_absent(self):
        work = fresh("audit3_drykey")
        ui = quiet_ui([])
        runner = RecordingRunner(ui, dry_run=True)
        flow = Flow(T, ui, FakeCamera(T, "stock"), runner, dry_run=True)
        with mock.patch.object(flowmod.paths, "repo_root", return_value=work):
            self.assertEqual(flow._ram_key(P12), 0)
        self.assertIn("built-in", ui.out.getvalue())
        self.assertEqual(runner.history, [])

    def test_official_path_is_cached_and_picker_retries_for_corrupt_file(self):
        work = fresh("audit3_official")
        good = work / "GX80_V12.bin"
        good.write_bytes(b"official")
        asked, calls = [], []

        def fake_find(prof, given=None):
            calls.append(given)
            if given is None:
                raise InstallerError("auto-found file is corrupt", EXIT_VERIFY)
            if str(given) != str(good):
                raise InstallerError("not this file", EXIT_VERIFY)
            return good

        ui = quiet_ui([])
        ui.ask_file = lambda *a, **k: (asked.append(1), str(good))[1]
        flow = Flow(T, ui, object(), object())
        with mock.patch("gx80inst.package.find_official", side_effect=fake_find):
            self.assertEqual(flow._official_file(P12), str(good))
            self.assertEqual(flow._official_file(P12), str(good))
        self.assertEqual(len(asked), 1, "the chosen file must be reused without asking again")
        self.assertEqual(calls, [None, str(good)], "the cache must avoid new searches and extraction")

    def test_official_picker_cancel_reraises_original_corrupt_error(self):
        work = fresh("audit3_official_cancel")
        ui = quiet_ui([])
        ui.ask_file = lambda *a, **k: ""

        def fake_find(prof, given=None):
            if given is None:
                raise InstallerError("auto-found file is corrupt", EXIT_VERIFY)
            self.fail("no path was given")

        flow = Flow(T, ui, object(), object())
        with mock.patch("gx80inst.package.find_official", side_effect=fake_find):
            with self.assertRaises(InstallerError) as cm:
                flow._official_file(P12)
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertIn("auto-found file is corrupt", str(cm.exception))

    def test_modern_loader_repair_screen_tells_user_to_eject_when_needed(self):
        class ModernUI(UI):
            def __init__(self):
                super().__init__(None, out=io.StringIO(), input_fn=lambda p: "y")
                self.screens = []

            def screen(self, **kw):
                self.screens.append(kw)
                return "primary"

            def working(self, *a, **k):
                pass

            def phases(self, *a, **k):
                pass

            def facts(self, *a, **k):
                pass

        for ejected in (False, True):
            cam = FakeCamera(T, "installed")
            e = cam.prof["test_payload"]["expect"]
            good = (e["open_rc"], e["bytes_read"], int(e["ret"], 16), e["min_tries"], int(e["cell"], 16))
            cam.f.loader_status = (0x8000000F, 0, 0, 1, 0)
            ui = ModernUI()
            flow = Flow(T, ui, cam, RecordingRunner(ui, dry_run=False), dry_run=False, skip_backup=True)

            def prepare_card(prof, purpose, ejected=ejected, cam=cam, good=good, flow=flow):
                if purpose == "loader-test":
                    cam.f.loader_status = good
                    flow.card_ejected = ejected

            flow.prepare_card = prepare_card
            self.assertEqual(flow.install(), EXIT_OK, ui.out.getvalue())
            actions = next(s for s in ui.screens if s.get("key") == "final")["actions"]
            self.assertIn("Put the SD card back in the camera.", actions)
            if ejected:
                self.assertNotIn("Eject the SD card safely from the computer first.", actions)
            else:
                self.assertIn("Eject the SD card safely from the computer first.", actions)


class TestStateAndValidationFixes(unittest.TestCase):
    def test_malformed_progress_is_ignored_and_save_recovers(self):
        for i, content in enumerate(("[]", '"text"', '{"_last": []}', '{"_last": {}}',
                                     '{"serial": "bad", "_last": {"step": 1}}')):
            work = fresh(f"audit3_progress_{i}")
            with mock.patch.dict(os.environ, {"GX80_STATEDIR": str(work)}):
                p = Progress()
                p.path.parent.mkdir(parents=True, exist_ok=True)
                p.path.write_text(content, encoding="utf-8")
                self.assertIsNone(p.last(), content)
                self.assertIsNone(p.last("serial"), content)
                p.save("serial", "step 1", done=False)
                rec = p.last("serial")
                self.assertEqual(rec["step"], "step 1")
                self.assertEqual(rec["done"], False)

    def test_lock_creation_error_is_clean_installer_error(self):
        work = fresh("audit3_lock")
        blocker = work / "file"
        blocker.write_text("x")
        with mock.patch.dict(os.environ, {"GX80_STATEDIR": str(blocker / "state")}):
            with self.assertRaises(InstallerError) as cm:
                Lock().acquire()
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("Could not create the lock file", str(cm.exception))

    def test_public_key_must_be_128_hex_chars_in_both_halves(self):
        for bad in ("0" * 64 + "z" * 64, "0" * 127, 12, None):
            data = copy.deepcopy(T.data)
            data["project_key"]["public_key_le"] = bad
            with self.assertRaises(InstallerError) as cm:
                Targets(data)
            self.assertIn("public_key_le", str(cm.exception))
        data = copy.deepcopy(T.data)
        data["project_key"]["public_key_le"] = "0" * 64 + "A" * 64
        Targets(data)

    @unittest.skipUnless(hasattr(os, "geteuid"), "Linux permission helpers")
    def test_udev_helper_requires_both_ids_and_skips_unreadable_rules(self):
        rules = fresh("audit3_udev")
        (rules / "bad.rules").write_text('SUBSYSTEM=="usb", ATTR{idProduct}=="2370"\n')
        (rules / "good.rules").write_text('SUBSYSTEM=="usb", ATTR{idVendor}=="04DA", ATTR{idProduct}=="2370"\n')
        (rules / "dir.rules").mkdir()
        with mock.patch.object(cli, "UDEV_RULES_DIR", rules):
            self.assertEqual(cli._udev_camera_rules(), [rules / "good.rules"])
            with mock.patch("platform.system", return_value="Linux"), \
                    mock.patch.object(cli.os, "geteuid", lambda: 1000):
                self.assertFalse(cli._udev_rule_missing())
            (rules / "good.rules").unlink()
            with mock.patch("platform.system", return_value="Linux"), \
                    mock.patch.object(cli.os, "geteuid", lambda: 1000):
                self.assertTrue(cli._udev_rule_missing())


class TestBackupAndScriptFixes(unittest.TestCase):
    class FakeUSB:
        data = calibration()
        exchanges = []

        def open(self, vid, pid):
            pass

        def close(self):
            pass

        def exchange_word(self, index, area, delay):
            type(self).exchanges.append((index, area))
            return int.from_bytes(type(self).data[index * 2:index * 2 + 2], "little")

    @unittest.skipIf(os.name == "nt", "POSIX permissions only")
    def test_slow_backup_output_and_sidecar_are_private(self):
        mod = load_project_module("gx80_backup_area")
        work = fresh("audit3_slowbackup")
        out = work / "eep_area20.bin"
        self.FakeUSB.data = calibration()
        self.FakeUSB.exchanges = []
        mod.LibUSB = self.FakeUSB
        old = os.umask(0o022)
        try:
            with mock.patch.object(sys, "argv", ["gx80_backup_area.py", "0x20", "0", "24576", str(out), "--delay", "0"]), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = mod.main()
        finally:
            os.umask(old)
        self.assertEqual(rc, 0)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(out.with_suffix(out.suffix + ".json").stat().st_mode), 0o600)

    @unittest.skipIf(os.name == "nt", "POSIX permissions only")
    def test_flow_backup_folder_and_files_are_private(self):
        work = fresh("audit3_flowbackup")
        data = calibration()

        class Cam:
            def open(self):
                pass

            def close(self):
                pass

            def read(self, addr, n):
                return data[:n]

        ui = quiet_ui([])
        flow = Flow(T, ui, Cam(), RecordingRunner(ui, dry_run=False), dry_run=False)
        flow.serial = "TESTCAM"
        old = os.umask(0o022)
        try:
            with mock.patch.dict(os.environ, {"GX80_BACKUPDIR": str(work)}):
                flow.backup(P12)
        finally:
            os.umask(old)
        bdir = work / "TESTCAM"
        out = bdir / "eep_area20.bin"
        self.assertEqual(stat.S_IMODE(bdir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(out.with_suffix(".bin.json").stat().st_mode), 0o600)

    def test_pubkey_inspect_without_program_image_is_a_clean_error(self):
        mod = load_project_module("gx80_pubkey_patch")
        work = fresh("audit3_pubkey")
        mod.PROGRAM_V12 = work / "missing-program.bin"
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["gx80_pubkey_patch.py", "--inspect"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = mod.main()
        self.assertEqual(rc, 2)
        self.assertIn("cannot read the v1.2 program image", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
