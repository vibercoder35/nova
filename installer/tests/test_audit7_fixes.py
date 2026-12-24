"""Regression tests for the seventh installer audit: Windows card root/removable/eject safety and volume labels,
PermissionError handling in find_official, slow-backup partial resume preservation, reconnect firmware/model pinning,
uninstall confirmation/lock/cable symmetry, real NOVA GXLD payload recognition, and 32-bit Windows Python guard."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import unittest
from pathlib import Path
from unittest import mock

from helpers import P12, P13, T, RecordingRunner, fresh, isolate_state, quiet_ui
from gx80inst import EXIT_ABORTED, EXIT_OK, EXIT_START, EXIT_VERIFY, InstallerError
from gx80inst import camera as cammod
from gx80inst import card as cardmod
from gx80inst import cli
from gx80inst import flow as flowmod
from gx80inst import package as pkgmod
from gx80inst.camera import CameraSetupError, FakeCamera
from gx80inst.flow import CALIBRATION_BYTES, Flow
from gx80inst.targets import check_loader_status
from gx80inst.ui import UI

isolate_state()


class TestWindowsCardSafety(unittest.TestCase):
    class R:
        def __init__(self, out="", rc=0):
            self.stdout, self.returncode = out, rc

    def test_windows_drive_root_accepts_only_drive_roots(self):
        self.assertEqual(cardmod._windows_drive_root("e:"), "E:\\")
        self.assertEqual(cardmod._windows_drive_root("E:/"), "E:\\")
        self.assertEqual(cardmod._windows_drive_root("e:\\"), "E:\\")
        for bad in ("E:\\sub", "D:/folder/card", "\\\\server\\share", "relative", "1:\\", ""):
            with self.subTest(bad=bad):
                self.assertIsNone(cardmod._windows_drive_root(bad))

    def test_windows_settle_refuses_subfolder_non_fat_and_fixed_drive(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return self.R("", 0)

        ui = quiet_ui([])
        got = cardmod.settle_card(Path("D:\\some\\sub"), [], ui, run=run, system="Windows")
        self.assertEqual(got, "synced")
        self.assertEqual(calls, [])
        self.assertIn("not a drive root", ui.out.getvalue())

        ui = quiet_ui([])
        with mock.patch.object(cardmod, "filesystem_of", return_value="ntfs"):
            got = cardmod.settle_card(Path("E:\\"), [], ui, run=run, system="Windows")
        self.assertEqual(got, "synced")
        self.assertEqual(calls, [])
        self.assertIn("not FAT/exFAT", ui.out.getvalue())

        ui = quiet_ui([])
        with mock.patch.object(cardmod, "filesystem_of", return_value="exfat"), \
                mock.patch.object(cardmod, "windows_volume_removable", return_value=False):
            got = cardmod.settle_card(Path("E:\\"), [], ui, run=run, system="Windows")
        self.assertEqual(got, "synced")
        self.assertEqual(calls, [])
        self.assertIn("not marked as removable", ui.out.getvalue())

    def test_windows_settle_flushes_and_warns_when_still_mounted(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return self.R("", 0)

        ui = quiet_ui([])
        with mock.patch.object(cardmod, "filesystem_of", return_value="exfat"), \
                mock.patch.object(cardmod, "windows_volume_removable", return_value=True), \
                mock.patch.object(cardmod.os.path, "isdir", return_value=True), \
                mock.patch("time.sleep", return_value=None):
            got = cardmod.settle_card(Path("E:\\"), [], ui, run=run, system="Windows")
        self.assertEqual(got, "synced")
        self.assertEqual(len(calls), 1)
        self.assertIn("Write-VolumeCache -DriveLetter 'E'", calls[0][-1])
        self.assertIn("could not eject", ui.out.getvalue())

    def test_windows_settle_reports_ejected_without_claiming_recheck(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return self.R("", 0)

        ui = quiet_ui([])
        with mock.patch.object(cardmod, "filesystem_of", return_value="fat32"), \
                mock.patch.object(cardmod, "windows_volume_removable", return_value=True), \
                mock.patch.object(cardmod.os.path, "isdir", return_value=False):
            got = cardmod.settle_card(Path("E:\\"), [], ui, run=run, system="Windows")
        self.assertEqual(got, "synced")
        self.assertEqual(len(calls), 1)
        self.assertIn("cannot re-read", ui.out.getvalue())

    def test_candidate_cards_runs_removable_check_on_windows(self):
        card = fresh("audit7_win_cand") / "LUMIX"
        (card / "DCIM").mkdir(parents=True)
        with mock.patch.object(cardmod, "_windows_volume_info", return_value=("LUMIX", "exfat")):
            got = cardmod.candidate_cards(lambda: [card], system="Windows", removable_check=lambda p, m: False)
            self.assertEqual(got, [])
            got = cardmod.candidate_cards(lambda: [card], system="Windows", removable_check=lambda p, m: True)
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0]["name"], "LUMIX")
            self.assertEqual(got[0]["fs"], "exfat")


class TestFindOfficialPermissionError(unittest.TestCase):
    def test_permission_error_on_candidate_falls_through_to_next(self):
        work = fresh("audit7_perm")
        bad = work / "unreadable.bin"
        good = work / "GX80_V13.bin"
        data = b"official firmware image" * 16
        good.write_bytes(data)
        prof = copy.deepcopy(P13)
        prof["official_package"].update(size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                                        search=[str(bad), str(good)])
        orig_is_file = Path.is_file

        def fake_is_file(self):
            if self == bad:
                raise PermissionError("access denied")
            return orig_is_file(self)

        with mock.patch.dict("os.environ", {"GX80_OFFICIAL_V12": "", "GX80_OFFICIAL_V13": ""}), \
                mock.patch.object(Path, "is_file", fake_is_file):
            got = pkgmod.find_official(prof)
        self.assertEqual(got, good)

    def test_permission_error_on_only_candidate_is_clean_installer_error(self):
        work = fresh("audit7_perm_only")
        bad = work / "unreadable.bin"
        prof = copy.deepcopy(P13)
        prof["official_package"]["search"] = [str(bad)]
        orig_is_file = Path.is_file

        def fake_is_file(self):
            if self == bad:
                raise PermissionError("access denied")
            return orig_is_file(self)

        with mock.patch.dict("os.environ", {"GX80_OFFICIAL_V12": "", "GX80_OFFICIAL_V13": ""}), \
                mock.patch.object(Path, "is_file", fake_is_file):
            with self.assertRaises(InstallerError) as cm:
                pkgmod.find_official(prof)
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertIn("cannot be read", str(cm.exception))


class TestPartialBackupResumePreserved(unittest.TestCase):
    def test_valid_partial_and_sidecar_are_preserved(self):
        work = fresh("audit7_partial")
        out = work / "eep_area20.bin"
        meta = out.with_suffix(".bin.json")
        partial = bytes((i * 13 + 5) & 0xFF for i in range(4096))
        out.write_bytes(partial)
        meta.write_text(json.dumps({
            "area": "0x20", "start_index": "0x0000", "words": len(partial) // 2, "bytes": len(partial),
            "total_bytes": CALIBRATION_BYTES, "partial": True, "sha256": hashlib.sha256(partial).hexdigest(),
        }), encoding="utf-8")
        Flow._discard_unusable_backup(out)
        self.assertTrue(out.is_file())
        self.assertTrue(meta.is_file())

    def test_corrupt_partial_sidecar_is_discarded(self):
        work = fresh("audit7_partial_bad")
        out = work / "eep_area20.bin"
        meta = out.with_suffix(".bin.json")
        partial = bytes((i * 13 + 5) & 0xFF for i in range(4096))
        out.write_bytes(partial)
        meta.write_text(json.dumps({
            "area": "0x20", "start_index": "0x0000", "words": len(partial) // 2, "bytes": len(partial),
            "total_bytes": CALIBRATION_BYTES, "partial": True, "sha256": "0" * 64,
        }), encoding="utf-8")
        Flow._discard_unusable_backup(out)
        self.assertFalse(meta.exists())
        self.assertTrue(out.is_file())


class TestSameCameraTargetOnReconnect(unittest.TestCase):
    def setUp(self):
        isolate_state()

    def test_flash_stops_if_firmware_or_model_swaps_on_reconnect(self):
        for swap in ("stock,fw=v1.2", "stock,fw=v1.3,model=DMC-GX80"):
            with self.subTest(swap=swap):
                cam_start = FakeCamera(T, "stock,fw=v1.3,model=DMC-GX85")
                cam_swap = FakeCamera(T, swap)
                reads = {"n": 0}

                class SwapCam:
                    def facts(self):
                        reads["n"] += 1
                        return cam_start.facts() if reads["n"] == 1 else cam_swap.facts()

                ui = quiet_ui(lambda p: "y" if "continue" in p else "")
                flow = Flow(T, ui, SwapCam(), RecordingRunner(ui, False), dry_run=False, skip_backup=True)
                flow.prepare_card = lambda prof, purpose: None
                with mock.patch.object(Flow, "preflight", lambda self, prof, route: None):
                    with self.assertRaises(InstallerError) as cm:
                        flow.install()
                self.assertEqual(cm.exception.code, EXIT_VERIFY)
                self.assertIn("different camera or firmware version", ui.out.getvalue())

    def test_uninstall_stops_if_firmware_swaps_on_reconnect(self):
        cam_start = FakeCamera(T, "installed,fw=v1.3,model=DMC-GX85")
        cam_swap = FakeCamera(T, "installed,fw=v1.2,model=DMC-GX85")
        reads = {"n": 0}

        class SwapCam:
            def facts(self):
                reads["n"] += 1
                return cam_start.facts() if reads["n"] == 1 else cam_swap.facts()

        ui = quiet_ui(lambda p: "y" if "Remove NOVA" in p else "")
        flow = Flow(T, ui, SwapCam(), RecordingRunner(ui, False), dry_run=False, skip_backup=True, mode="uninstall")
        flow.prepare_card = lambda prof, purpose: None
        with mock.patch.object(flowmod, "package_path", lambda prof, name: Path("unused")), \
                mock.patch.object(flowmod, "verify_package", lambda *a: {"ok": True}), \
                mock.patch.object(flow, "build_missing", lambda prof, name: None):
            with self.assertRaises(InstallerError) as cm:
                flow.uninstall()
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertIn("different camera or firmware version", ui.out.getvalue())


class TestUninstallConfirmationSymmetry(unittest.TestCase):
    class ModernUI(UI):
        def __init__(self, replies):
            super().__init__(None, out=io.StringIO(), input_fn=lambda p: "")
            self.replies = replies
            self.screens = []

        def screen(self, **kw):
            self.screens.append(kw)
            return self.replies.get(kw["key"], "primary")

        def working(self, *a, **k):
            pass

        def phases(self, *a, **k):
            pass

        def facts(self, *a, **k):
            pass

    def setUp(self):
        isolate_state()

    def _run_modern(self, replies):
        cam = FakeCamera(T, "installed,fw=v1.3")
        ui = self.ModernUI(replies)
        flow = Flow(T, ui, cam, RecordingRunner(ui, False), dry_run=False, skip_backup=True, mode="uninstall")
        flow.prepare_card = lambda prof, purpose: None
        orig_screen = ui.screen

        def screen_and_flash(**kw):
            r = orig_screen(**kw)
            if kw.get("key") == "uninstall-update" and r == "primary":
                cam.simulate_flash("stock")
            return r

        ui.screen = screen_and_flash
        with mock.patch.object(flowmod, "package_path", lambda prof, name: Path("unused")), \
                mock.patch.object(flowmod, "verify_package", lambda *a: {"ok": True}), \
                mock.patch.object(flow, "build_missing", lambda prof, name: None):
            return flow.uninstall(), ui

    def test_modern_uninstall_splits_confirm_and_locked_update(self):
        code, ui = self._run_modern({})
        self.assertEqual(code, EXIT_OK)
        by_key = {s["key"]: s for s in ui.screens}
        confirm = by_key["uninstall-confirm"]
        update = by_key["uninstall-update"]
        self.assertFalse(confirm.get("lock"))
        self.assertEqual(confirm.get("secondary"), "Cancel")
        self.assertEqual(confirm.get("style"), "danger")
        self.assertTrue(confirm.get("checkbox"))
        self.assertTrue(update.get("lock"))
        self.assertTrue(any("Unplug the USB cable" in a for a in update.get("actions", [])))

    def test_modern_uninstall_cancel_on_confirm_writes_nothing(self):
        with self.assertRaises(InstallerError) as cm:
            self._run_modern({"uninstall-confirm": "secondary"})
        self.assertEqual(cm.exception.code, EXIT_ABORTED)
        self.assertIn("SD card was prepared", str(cm.exception))
        self.assertIn("Nothing was written", str(cm.exception))

    def test_text_uninstall_requires_typed_update(self):
        cam = FakeCamera(T, "installed,fw=v1.3")
        ui = quiet_ui(lambda p: "y" if ("Remove NOVA" in p or "ask whether to update" in p) else
                      "no" if "Type UPDATE" in p else "")
        flow = Flow(T, ui, cam, RecordingRunner(ui, False), dry_run=False, skip_backup=True, mode="uninstall")
        flow.prepare_card = lambda prof, purpose: None
        with mock.patch.object(flowmod, "package_path", lambda prof, name: Path("unused")), \
                mock.patch.object(flowmod, "verify_package", lambda *a: {"ok": True}), \
                mock.patch.object(flow, "build_missing", lambda prof, name: None):
            with self.assertRaises(InstallerError) as cm:
                flow.uninstall()
        self.assertEqual(cm.exception.code, EXIT_ABORTED)
        self.assertIn("Nothing was written", str(cm.exception))


class TestLoaderStatusRealNova(unittest.TestCase):
    def test_accepts_test_payload_and_real_nova_gxld_payload(self):
        cam = FakeCamera(T, "installed,fw=v1.3")
        self.assertTrue(check_loader_status(P13, cam.f))
        cam.f.loader_status = (0, 512000, 42, 1, 0x12345678)
        cam.f.payload_head = b"GXLD" + b"\0" * 20
        self.assertTrue(check_loader_status(P13, cam.f))
        cam.f.loader_status = (0, 512000, 220, 1, 0)         # out-of-range task id
        self.assertFalse(check_loader_status(P13, cam.f))
        cam.f.loader_status = (0, 512000, 42, 1, 0)
        cam.f.payload_head = b"XXXX" + b"\0" * 20            # not GXLD
        self.assertFalse(check_loader_status(P13, cam.f))
        cam.f.loader_status = (0x8000000F, 512000, 42, 1, 0) # open error
        cam.f.payload_head = b"GXLD" + b"\0" * 20
        self.assertFalse(check_loader_status(P13, cam.f))


class TestWindows64BitGuard(unittest.TestCase):
    def test_real_camera_open_refuses_32bit_windows_python(self):
        cam = cammod.RealCamera(T, quiet_ui([]))
        with mock.patch.object(cammod.usbshim, "libusb_available", lambda: "libusb-1.0.dll"), \
                mock.patch.object(cammod.os, "name", "nt"), \
                mock.patch.object(cammod.struct, "calcsize", return_value=4):
            with self.assertRaises(CameraSetupError) as cm:
                cam.open()
        self.assertIn("64-bit Python", str(cm.exception))

    def test_selftest_reports_32bit_windows_python(self):
        import struct
        ui = quiet_ui([])
        with mock.patch.object(cli.platform, "system", return_value="Windows"), \
                mock.patch.object(cli.usbshim, "libusb_available", lambda: "libusb-1.0.dll"), \
                mock.patch.object(struct, "calcsize", return_value=4):
            code = cli.selftest(T, ui, quiet=True)
        self.assertEqual(code, EXIT_START)
        self.assertIn("64-bit Python", ui.out.getvalue())


if __name__ == "__main__":
    unittest.main()
