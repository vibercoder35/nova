"""Regression tests for the fifth fresh-eyes installer audit."""
from __future__ import annotations

import copy
import io
import json
import plistlib
import types
import unittest
from pathlib import Path
from unittest import mock

from helpers import (P12, P13, T, RecordingRunner, fake_profile, fresh, isolate_state, quiet_ui)
from gx80inst import (EXIT_OK, EXIT_START, EXIT_VERIFY, InstallerError)
from gx80inst import card as cardmod
from gx80inst import cli
from gx80inst import flow as flowmod
from gx80inst import package as pkgmod
from gx80inst.camera import FakeCamera
from gx80inst.flow import Flow
from gx80inst.targets import Targets
from gx80inst.ui import UI

isolate_state()


class TestCardPickerTextMode(unittest.TestCase):
    def make_card(self, name="LUMIX"):
        c = fresh("audit5_cardpick") / name
        (c / "DCIM" / "100_PANA").mkdir(parents=True)
        (c / "DCIM" / "100_PANA" / "P1000001.JPG").write_bytes(b"x")
        return c

    def flow(self, ui, finder):
        return Flow(T, ui, FakeCamera(T, "stock"), RecordingRunner(ui, dry_run=False), dry_run=False,
                    card_finder=finder)

    def test_text_picker_filters_fixed_volumes_and_warns(self):
        card = self.make_card()
        ui = quiet_ui(lambda prompt: "")
        with mock.patch.object(cardmod, "candidate_cards", return_value=[]) as cand:
            with self.assertRaises(InstallerError) as cm:
                self.flow(ui, lambda: [card])._find_card()
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertTrue(cand.called, "candidate_cards must filter the text picker too")
        self.assertIn("not a removable camera card", ui.out.getvalue())
        self.assertIn("No camera card found", ui.out.getvalue())

    def test_text_picker_uses_filtered_candidates(self):
        card = self.make_card()
        ui = quiet_ui([""])
        with mock.patch.object(cardmod, "candidate_cards",
                               return_value=[{"path": str(card)}]) as cand:
            got = self.flow(ui, lambda: [card, self.make_card("OTHER")])._find_card()
        self.assertEqual(got, card)
        self.assertTrue(cand.called)


class TestDryRunRealCamera(unittest.TestCase):
    class ReadOnlyCam:
        """Like RealCamera in a dry-run: it can read facts, but has no simulation methods."""

        def __init__(self, scenario):
            self.fake = FakeCamera(T, scenario)
            self.fact_reads = 0

        def facts(self):
            self.fact_reads += 1
            return copy.deepcopy(self.fake.f)

    def test_install_dry_run_real_camera_overlays_simulated_state(self):
        cam = self.ReadOnlyCam("stock")
        ui = quiet_ui([])
        runner = RecordingRunner(ui, dry_run=True)
        flow = Flow(T, ui, cam, runner, dry_run=True)
        with mock.patch.object(flow, "preflight", lambda prof, route: None):
            code = flow.install()
        self.assertEqual(code, EXIT_OK, ui.out.getvalue()[-2500:])
        self.assertGreaterEqual(cam.fact_reads, 2, "the real camera is still read for later checks")
        self.assertIn("dry-run", ui.out.getvalue())
        self.assertTrue(flow.result_line.startswith("DONE"))

    def test_uninstall_dry_run_real_camera_overlays_stock_and_cleans_card(self):
        cam = self.ReadOnlyCam("installed")
        ui = quiet_ui([])
        runner = RecordingRunner(ui, dry_run=True)
        flow = Flow(T, ui, cam, runner, dry_run=True, mode="uninstall")
        with mock.patch.object(flowmod, "package_path", lambda prof, name: Path("unused-package")), \
                mock.patch.object(flowmod, "verify_package", lambda *a: {"ok": True}), \
                mock.patch.object(flow, "build_missing", lambda prof, name: None):
            code = flow.uninstall()
        self.assertEqual(code, EXIT_OK, ui.out.getvalue()[-2500:])
        out = ui.out.getvalue()
        self.assertIn("card cleanup", out)
        self.assertTrue(flow.result_line.startswith("DONE"))

    def test_cli_rejects_simulate_with_real_camera(self):
        args = types.SimpleNamespace(simulate="stock", real_camera=True, dry_run=True)
        with self.assertRaises(InstallerError) as cm:
            cli.cmd_install(T, quiet_ui([]), args)
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("cannot be used together", str(cm.exception))


class TestUninstallCleanup(unittest.TestCase):
    def setup_card(self):
        work = fresh("audit5_cleanup")
        card = work / "CARD"
        (card / "DCIM").mkdir(parents=True)
        prof = fake_profile(work)
        return card, prof

    def test_cleanup_plan_files_writes_nothing(self):
        card, prof = self.setup_card()
        self.assertEqual(cardmod.plan_files(T, prof, "cleanup"), ([], None))

    def test_cleanup_moves_restore_firmware_and_leftovers_but_keeps_user_files(self):
        card, prof = self.setup_card()
        for name in ("GX80_V12.bin", "GX85_V12.bin"):
            (card / name).write_bytes(b"restore firmware " + name.encode())
        (card / "GX80LDR.BIN.novatmp").write_bytes(b"temp")
        (card / "LUTS").mkdir()
        (card / "LUTS" / "X.CUB.novatmp").write_bytes(b"temp2")
        (card / "NOTES.TXT").write_bytes(b"keep")
        (card / "NOVA.CFG").write_bytes(b"settings")
        with mock.patch.object(cardmod, "settle_card", lambda *a, **k: "synced"):
            cardmod.prepare(T, prof, card, "cleanup", quiet_ui([]), confirm=False)
        self.assertFalse((card / "GX80_V12.bin").exists())
        self.assertFalse((card / "GX85_V12.bin").exists())
        self.assertFalse((card / "GX80LDR.BIN.novatmp").exists())
        self.assertTrue((card / "NOTES.TXT").exists())
        self.assertTrue((card / "NOVA.CFG").exists())
        held = [p.name for p in (card / "GX80HOLD").rglob("*") if p.is_file()]
        self.assertIn("GX80_V12.bin", held)
        self.assertIn("GX85_V12.bin", held)
        self.assertIn("GX80LDR.BIN.novatmp", held)
        self.assertIn("X.CUB.novatmp", held)
        cardmod.check_card(T, prof, card, "cleanup", quiet_ui())


class TestUiLogErrors(unittest.TestCase):
    class BadLog:
        def __init__(self, fail_write=False, fail_close=False):
            self.fail_write, self.fail_close = fail_write, fail_close
            self.closed = False

        def write(self, text):
            if self.fail_write:
                raise OSError("disk full")

        def flush(self):
            if self.fail_write:
                raise OSError("disk full")

        def close(self):
            self.closed = True
            if self.fail_close:
                raise OSError("close failed")

    def test_log_write_failure_does_not_abort_and_disables_log(self):
        ui = UI(None, out=io.StringIO(), input_fn=lambda p: "")
        ui._log = self.BadLog(fail_write=True)
        ui.log("hello")
        self.assertEqual(ui.log_error, "disk full")
        self.assertIsNone(ui._log)
        self.assertTrue(ui._log is None)
        ui.say("still visible")
        self.assertIn("still visible", ui.out.getvalue())

    def test_close_failure_is_ignored_and_reported(self):
        ui = UI(None, out=io.StringIO(), input_fn=lambda p: "")
        log = self.BadLog(fail_close=True)
        ui._log = log
        ui.close()
        self.assertTrue(log.closed)
        self.assertIsNone(ui._log)
        self.assertEqual(ui.log_error, "close failed")

    def test_header_write_failure_does_not_break_ui_construction(self):
        bad = self.BadLog(fail_write=True)
        with mock.patch("builtins.open", return_value=bad):
            ui = UI(Path("unused.log"), out=io.StringIO(), input_fn=lambda p: "")
        self.assertIsNone(ui._log)
        self.assertEqual(ui.log_error, "disk full")
        ui.close()


class TestTargetValidationExtra(unittest.TestCase):
    def assert_invalid(self, mutate):
        data = copy.deepcopy(T.data)
        mutate(data)
        with self.assertRaises(InstallerError) as cm:
            Targets(data)
        self.assertIn("target data is invalid", str(cm.exception))

    def test_more_malformed_target_values_are_rejected(self):
        fw = lambda d: d["firmware"][0]  # noqa: E731
        cases = {
            "expect_ret": lambda d: fw(d)["test_payload"]["expect"].__setitem__("ret", "zz"),
            "expect_cell": lambda d: fw(d)["test_payload"]["expect"].__setitem__("cell", "zz"),
            "expect_open_rc": lambda d: fw(d)["test_payload"]["expect"].__setitem__("open_rc", "0"),
            "unsupported_no_message": lambda d: d.__setitem__(
                "known_unsupported", [{"version_word": "0x0110"}]),
            "unsupported_empty_message": lambda d: d.__setitem__(
                "known_unsupported", [{"version_word": "0x0110", "message": " "}]),
            "unknown_ram_block": lambda d: fw(d)["ram_key"].__setitem__("block", "missing"),
            "ram_key_outside": lambda d: fw(d)["ram_key"].__setitem__("key_addr", "0x65c800"),
            "ram_key_over_end": lambda d: fw(d)["ram_key"].__setitem__("key_addr", "0x65bbf0"),
            "areas_tested_bad": lambda d: fw(d)["areas"].__setitem__("tested", ["zz"]),
            "identity_words_zero": lambda d: fw(d)["identity"].__setitem__("words", 0),
            "block_len_zero": lambda d: fw(d)["blocks"]["key"].__setitem__("len", 0),
            "calibration_len_zero": lambda d: fw(d)["calibration_ram"].__setitem__("len", 0),
            "official_size_zero": lambda d: fw(d)["official_package"].__setitem__("size", 0),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                self.assert_invalid(mutate)

    def test_targets_download_site_is_https(self):
        for fw in T.data["firmware"]:
            self.assertEqual(fw["official_package"]["download_site"],
                             "https://av.jpn.support.panasonic.com/support/global/cs/dsc/")


class TestVerifyPackageReadError(unittest.TestCase):
    def test_unreadable_package_file_is_clean_installer_error(self):
        work = fresh("audit5_readerr")
        p = work / "pkg.bin"
        p.write_bytes(b"data")
        with mock.patch.object(pkgmod, "package_path", lambda prof, name: p), \
                mock.patch.object(Path, "read_bytes", side_effect=PermissionError("access denied")):
            with self.assertRaises(InstallerError) as cm:
                pkgmod.verify_package(T, P12, "key")
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("cannot be read", str(cm.exception))


class TestCardPlatformExtra(unittest.TestCase):
    class R:
        def __init__(self, out="", rc=0):
            self.stdout, self.returncode = out, rc

    def test_macos_internal_volume_is_not_unmounted(self):
        work = fresh("audit5_darwin_internal")
        card = work / "card"
        (card / "DCIM").mkdir(parents=True)
        plist = plistlib.dumps({"DeviceIdentifier": "disk4s1", "Internal": True,
                                "RemovableMedia": False, "Ejectable": False}).decode()
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[:2] == ["diskutil", "info"]:
                return self.R(plist, 0)
            return self.R("", 0)

        ui = quiet_ui([])
        got = cardmod.settle_card(card, [], ui, run=run, which=lambda n: "/usr/bin/" + n, system="Darwin")
        self.assertEqual(got, "synced")
        self.assertIn("internal volume", ui.out.getvalue())
        self.assertFalse([c for c in calls if c[:2] in (["diskutil", "unmount"], ["diskutil", "eject"])])

    def test_macos_ejectable_volume_still_unmounts_and_ejects(self):
        work = fresh("audit5_darwin_external")
        card = work / "card"
        (card / "DCIM").mkdir(parents=True)
        plist = plistlib.dumps({"DeviceIdentifier": "disk4s1", "Internal": True,
                                "RemovableMedia": False, "Ejectable": True}).decode()
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[:2] == ["diskutil", "info"]:
                return self.R(plist, 0)
            return self.R("", 0)

        got = cardmod.settle_card(card, [], quiet_ui([]), run=run, which=lambda n: "/usr/bin/" + n,
                                  system="Darwin")
        self.assertEqual(got, "ejected")
        self.assertIn(["diskutil", "unmount", "/dev/disk4s1"], calls)
        self.assertIn(["diskutil", "eject", "/dev/disk4s1"], calls)

    def test_check_card_reports_novatmp_for_all_purposes(self):
        work = fresh("audit5_novatmp")
        prof = fake_profile(work)
        for purpose in ("flash:loader6", "loader-test", "final"):
            with self.subTest(purpose):
                card = work / ("CARD_" + purpose.replace(":", "_"))
                (card / "DCIM").mkdir(parents=True)
                (card / "GX80LDR.BIN.novatmp").write_bytes(b"temp")
                with mock.patch.object(cardmod, "_nova_status_problems", lambda *a: []):
                    with self.assertRaises(InstallerError) as cm:
                        cardmod.check_card(T, prof, card, purpose, quiet_ui())
                self.assertEqual(cm.exception.code, EXIT_VERIFY)
                self.assertIn("leftover", str(cm.exception))

    def test_unknown_flash_package_is_a_clean_error(self):
        work = fresh("audit5_unknownpkg")
        card = work / "CARD"
        (card / "DCIM").mkdir(parents=True)
        with self.assertRaises(InstallerError) as cm:
            cardmod.plan_files(T, P12, "flash:typo")
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("unknown firmware package", str(cm.exception))

    def test_unmounted_removables_accepts_usb_and_mmc_transport(self):
        lsblk = json.dumps({"blockdevices": [
            {"name": "/dev/sda", "path": "/dev/sda", "rm": False, "tran": "usb", "fstype": None,
             "type": "disk", "children": [
                 {"name": "/dev/sda1", "path": "/dev/sda1", "rm": False, "tran": "usb", "fstype": "exfat",
                  "mountpoint": None}]},
            {"name": "/dev/mmcblk0", "path": "/dev/mmcblk0", "rm": 0, "tran": "mmc", "fstype": "vfat",
             "mountpoint": None},
            {"name": "/dev/sdb", "path": "/dev/sdb", "rm": False, "tran": "sata", "fstype": "vfat",
             "mountpoint": None},
            {"name": "/dev/sdc", "path": "/dev/sdc", "rm": True, "tran": "usb", "fstype": "vfat",
             "mountpoint": "/run/media/u/CARD"},
        ]})
        self.assertEqual(cardmod.unmounted_removables(lsblk), ["/dev/sda1", "/dev/mmcblk0"])

    def test_mount_removables_queries_transport(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[0] == "lsblk":
                return self.R(json.dumps({"blockdevices": [
                    {"path": "/dev/sda1", "rm": False, "tran": "usb", "fstype": "exfat",
                     "mountpoint": None}]}), 0)
            return self.R("Mounted", 0)

        with mock.patch("platform.system", return_value="Linux"):
            got = cardmod.mount_removables(run=run, which=lambda n: "/usr/bin/" + n)
        self.assertEqual(got, ["/dev/sda1"])
        self.assertIn("TRAN", next(c for c in calls if c[0] == "lsblk")[-1])


if __name__ == "__main__":
    unittest.main()
