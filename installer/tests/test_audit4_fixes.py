"""Regression tests for the fourth fresh-eyes installer audit."""
from __future__ import annotations

import copy
import io
import json
import types
import unittest
from unittest import mock

from helpers import P12, T, RecordingRunner, fresh, isolate_state, quiet_ui
from gx80inst import EXIT_OK, EXIT_START, EXIT_WRITE, InstallerError
from gx80inst import card as cardmod
from gx80inst import cli
from gx80inst import package as pkgmod
from gx80inst import rebuild as rebuildmod
from gx80inst.camera import CameraNotFound, CameraSetupError, FakeCamera, usb_error_kind
from gx80inst.flow import Flow
from gx80inst.targets import Targets
from gx80inst.ui import UI

isolate_state()


class TestCameraErrorFixes(unittest.TestCase):
    def test_usb_error_kind_classifies_messages(self):
        self.assertEqual(usb_error_kind("expected exactly one 04da:2370 device, found 0"), "notfound")
        self.assertEqual(usb_error_kind("expected exactly one 04da:2370 device, found 2"), "multiple")
        self.assertEqual(usb_error_kind("libusb -3"), "denied")
        self.assertEqual(usb_error_kind("libusb -12"), "nodriver")
        self.assertEqual(usb_error_kind("libusb -6"), "busy")
        self.assertEqual(usb_error_kind("libusb -7"), "stopped")
        self.assertEqual(usb_error_kind("something else"), "other")

    def test_missing_libusb_is_not_camera_not_found(self):
        from gx80inst import camera as cammod
        cam = cammod.RealCamera(T, quiet_ui([]))
        with mock.patch.object(cammod.usbshim, "libusb_available", lambda: None):
            with self.assertRaises(CameraSetupError) as cm:
                cam.open()
        self.assertNotIsInstance(cm.exception, CameraNotFound)
        self.assertIn("libusb", str(cm.exception))

    def test_libusb_missing_stops_at_once_without_service_mode_hint_or_retry(self):
        prompts = []

        def answer(prompt):
            prompts.append(prompt)
            return ""

        class Cam:
            def facts(self):
                raise CameraSetupError("The USB library (libusb) was not found. Download the installer again.")

        ui = quiet_ui(answer)
        flow = Flow(T, ui, Cam(), RecordingRunner(ui, dry_run=False), dry_run=False, skip_backup=True)
        with self.assertRaises(CameraSetupError):
            flow._connect_and_check(first=True)
        out = ui.out.getvalue()
        self.assertNotIn("PLAYBACK", out)
        self.assertFalse([p for p in prompts if "Try again" in p], "must not offer a retry that cannot help")

    def test_libusb_missing_does_not_show_the_notfound_screen(self):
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

        class Cam:
            def facts(self):
                raise CameraSetupError("The USB library (libusb) was not found.")

        ui = ModernUI()
        flow = Flow(T, ui, Cam(), RecordingRunner(ui, dry_run=False), dry_run=False, skip_backup=True)
        with self.assertRaises(CameraSetupError):
            flow._connect_and_check(first=True, screen=dict(key="connect", headline="Connect your camera"))
        self.assertEqual([s.get("key") for s in ui.screens], ["connect"])

    def test_unplugged_fake_camera_raises_camera_not_found(self):
        cam = FakeCamera(T, "stock")
        cam.unplugged = 1
        with self.assertRaises(CameraNotFound):
            cam.open()


class TestTargetValidationFixes(unittest.TestCase):
    def mutations(self):
        def base():
            return copy.deepcopy(T.data)
        fw0 = lambda d: d["firmware"][0]  # noqa: E731

        def no_version_word(d):
            del fw0(d)["version_word"]

        def route_without_packages(d):
            del fw0(d)["routes"]["tested"]["packages"]

        def no_usb(d):
            del d["usb"]

        def no_version_word_addr(d):
            del d["version_word_addr"]

        def package_without_file(d):
            del fw0(d)["packages"]["key"]["file"]

        def no_restore_package(d):
            del fw0(d)["restore_package"]

        def header_bump_string(d):
            fw0(d)["header_bump"] = "oops"

        def block_addr_string(d):
            fw0(d)["blocks"]["key"]["addr"] = "zz"

        def bad_recipe_offset(d):
            fw0(d)["packages"]["key"]["recipe"][0]["offset"] = "zz"

        def routes_list(d):
            fw0(d)["routes"] = []

        def firmware_entry_string(d):
            d["firmware"][0] = "nope"

        def usb_vid_string(d):
            d["usb"]["vid"] = "zz"

        def no_firmware(d):
            d["firmware"] = []

        def no_key_path(d):
            del d["project_key"]["path"]

        def bad_identity(d):
            fw0(d)["identity"] = {}

        def bad_settings(d):
            fw0(d)["settings"]["init_state_addr"] = "zz"

        def bad_expect(d):
            fw0(d)["test_payload"]["expect"] = {}

        def unsupported_string(d):
            d["known_unsupported"] = "oops"

        def unsupported_overlap(d):
            d["known_unsupported"] = [{"version_word": "0x0120"}]

        return [no_version_word, route_without_packages, no_usb, no_version_word_addr, package_without_file,
                no_restore_package, header_bump_string, block_addr_string, bad_recipe_offset, routes_list,
                firmware_entry_string, usb_vid_string, no_firmware, no_key_path, bad_identity, bad_settings,
                bad_expect, unsupported_string, unsupported_overlap]

    def test_malformed_target_data_is_a_clean_installer_error(self):
        for mutate in self.mutations():
            data = copy.deepcopy(T.data)
            mutate(data)
            with self.subTest(mutate.__name__):
                with self.assertRaises(InstallerError) as cm:
                    Targets(data)
                self.assertIn("target data is invalid", str(cm.exception))
                self.assertNotIn("Traceback", str(cm.exception))

    def test_load_wraps_damaged_json_and_non_object_data(self):
        work = fresh("audit4_targets")
        bad_json = work / "bad.json"
        bad_json.write_text("{not json")
        with self.assertRaises(InstallerError) as cm:
            Targets.load(bad_json)
        self.assertIn("cannot read target data", str(cm.exception))
        not_object = work / "list.json"
        not_object.write_text("[]")
        with self.assertRaises(InstallerError) as cm:
            Targets.load(not_object)
        self.assertIn("target data is invalid", str(cm.exception))


class TestPackageErrorFixes(unittest.TestCase):
    def test_missing_loader_description_is_a_clean_error(self):
        work = fresh("audit4_loader_missing")
        with mock.patch.object(pkgmod.paths, "repo_root", return_value=work):
            with self.assertRaises(InstallerError) as cm:
                pkgmod.recipe_patches(T, P12, "loader6")
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("loader description", str(cm.exception))
        self.assertIn("download the complete installer", str(cm.exception))

    def test_invalid_loader_description_is_a_clean_error(self):
        work = fresh("audit4_loader_bad")
        step = next(s for s in P12["packages"]["loader6"]["recipe"] if s["kind"] == "loader_json")
        p = work / step["path"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json")
        with mock.patch.object(pkgmod.paths, "repo_root", return_value=work):
            with self.assertRaises(InstallerError) as cm:
                pkgmod.recipe_patches(T, P12, "loader6")
        self.assertEqual(cm.exception.code, EXIT_START)
        p.write_text(json.dumps({"blob_addr": "0x0"}))
        with mock.patch.object(pkgmod.paths, "repo_root", return_value=work):
            with self.assertRaises(InstallerError) as cm:
                pkgmod.recipe_patches(T, P12, "loader6")
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("invalid", str(cm.exception))

    def _build(self, work, ui, runner, **patches):
        off = work / "GX80_V12.bin"
        off.write_bytes(b"official")
        defaults = [mock.patch.object(pkgmod, "check_project_key", lambda t: work / "key.json"),
                    mock.patch.object(pkgmod, "find_official", lambda prof, given=None: off),
                    mock.patch.object(pkgmod, "recipe_patches", lambda t, prof, name: {})]
        for p in defaults + [mock.patch(k, **v) if isinstance(v, dict) else mock.patch(k, v) for k, v in patches.items()]:
            p.start()
            self.addCleanup(p.stop)
        return pkgmod.build_package(T, P12, "identical", work / "out.bin", runner, ui)

    def test_rebuild_failure_is_a_clean_error(self):
        work = fresh("audit4_build_rebuild")
        ui, runner = quiet_ui([]), None
        runner = RecordingRunner(ui, dry_run=False)
        with self.assertRaises(InstallerError) as cm:
            self._build(work, ui, runner, **{"gx80inst.rebuild.rebuild": {"side_effect": ValueError("bad UPD")}})
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("could not be rebuilt", str(cm.exception))

    def test_sign_failure_is_a_clean_error(self):
        work = fresh("audit4_build_sign")
        ui = quiet_ui([])
        runner = RecordingRunner(ui, dry_run=False)
        with self.assertRaises(InstallerError) as cm:
            self._build(work, ui, runner, **{
                "gx80inst.rebuild.rebuild": {"return_value": b"rebuilt"},
                "gx80inst.package.bump_header": {},
                "gx80inst.package._sign_in_process": {"side_effect": ValueError("bad private key")},
            })
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("could not sign", str(cm.exception))

    def test_write_failure_is_a_clean_error(self):
        work = fresh("audit4_build_write")
        ui = quiet_ui([])
        runner = RecordingRunner(ui, dry_run=False)
        with self.assertRaises(InstallerError) as cm:
            self._build(work, ui, runner, **{
                "gx80inst.rebuild.rebuild": {"return_value": b"rebuilt"},
                "gx80inst.package.bump_header": {},
                "gx80inst.package._sign_in_process": {"return_value": b"signed"},
                "gx80inst.package.atomic_write_bytes": {"side_effect": OSError("disk full")},
            })
        self.assertEqual(cm.exception.code, EXIT_WRITE)
        self.assertIn("could not be written", str(cm.exception))

    def test_unreadable_official_file_is_a_clean_error(self):
        work = fresh("audit4_build_official")
        off = work / "official.bin"
        off.mkdir()                       # a directory where the file is expected
        ui = quiet_ui([])
        runner = RecordingRunner(ui, dry_run=False)
        with self.assertRaises(InstallerError) as cm:
            self._build(work, ui, runner, **{
                "gx80inst.package.find_official": {"return_value": off},
            })
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("cannot be read", str(cm.exception))


class TestCliAndCardFixes(unittest.TestCase):
    def test_package_unknown_route_is_a_clean_error(self):
        args = types.SimpleNamespace(firmware="v1.2", all=False, build=False, route="nope")
        with self.assertRaises(InstallerError) as cm:
            cli.cmd_package(T, quiet_ui([]), args)
        self.assertIn("unknown route 'nope'", str(cm.exception))
        self.assertIn("tested", str(cm.exception))

    def test_udev_rule_comment_only_is_not_an_installed_rule(self):
        rules = fresh("audit4_udev")
        (rules / "comment.rules").write_text("# Panasonic 04da image, pid 2370 mentioned here\n")
        (rules / "split.rules").write_text("# 04da\n# 2370\n")
        (rules / "good.rules").write_text('SUBSYSTEM=="usb", ATTR{idVendor}=="04DA", ATTR{idProduct}=="2370"\n')
        with mock.patch.object(cli, "UDEV_RULES_DIR", rules):
            self.assertEqual(cli._udev_camera_rules(), [rules / "good.rules"])
        (rules / "good.rules").unlink()
        with mock.patch.object(cli, "UDEV_RULES_DIR", rules):
            self.assertEqual(cli._udev_camera_rules(), [])

    def test_settle_card_survives_malformed_findmnt_output(self):
        card, post = fresh("audit4_findmnt") / "card", fresh("audit4_findmnt") / "post"
        card.mkdir()
        post.mkdir()
        calls = []

        class R:
            def __init__(self, out="", rc=0):
                self.stdout, self.returncode = out, rc

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[0] == "findmnt":
                return R("SOURCE=\"/dev/sdz1\" TARGET=\"/run/media/me/My 'Card\" FSTYPE=\"vfat\"")
            return R("")

        ui = quiet_ui([])
        got = cardmod.settle_card(card, [], ui, run=run, which=lambda n: "/usr/bin/" + n, system="Linux")
        self.assertEqual(got, "synced")
        self.assertFalse([c for c in calls if c[0] == "udisksctl"])

    def test_unmounted_removables_ignores_non_object_entries(self):
        text = json.dumps({"blockdevices": [
            "oops", None, 7,
            {"rm": True, "fstype": "vfat", "path": "/dev/sdb1", "children": "bad"},
            {"rm": "1", "fstype": "exfat", "mountpoints": "not-a-list", "path": "/dev/sdc1", "children": ["x"]},
        ]})
        self.assertEqual(cardmod.unmounted_removables(text), ["/dev/sdb1", "/dev/sdc1"])
        self.assertEqual(cardmod.unmounted_removables('{"blockdevices": {"a": 1}}'), [])
        self.assertEqual(cardmod.unmounted_removables("[]"), [])
        self.assertEqual(cardmod.unmounted_removables('{"blockdevices": [{"rm": true, "fstype": "vfat", '
                                                      '"mountpoints": [null], "path": "/dev/sdd1"}]}'),
                         ["/dev/sdd1"])


class TestFlowAndRebuildFixes(unittest.TestCase):
    def test_preflight_checks_only_the_remaining_steps(self):
        cam = FakeCamera(T, "keyed")
        order = []

        def answers(prompt):
            if "continue" in prompt or "ask whether to update" in prompt or "Try again" in prompt:
                return "y"
            if "Type UPDATE" in prompt:
                order.append("UPDATE")
                return "UPDATE"
            if "progress bar" in prompt:
                cam.simulate_flash("installed" if order else "keyed")
                return ""
            return ""

        ui = quiet_ui(answers)
        runner = RecordingRunner(ui, dry_run=False)
        flow = Flow(T, ui, cam, runner, dry_run=False, skip_backup=True)
        flow.prepare_card = lambda prof, purpose: ui.say(f"(test: card {purpose})")
        seen = []
        flow.preflight = lambda prof, route: seen.append(list(route))
        self.assertEqual(flow.install(), EXIT_OK, ui.out.getvalue()[-1500:])
        self.assertEqual(seen, [["loader6"]])

    def test_plaintext_cache_key_includes_the_iv(self):
        calls = []

        def fake_cbc(raw, key, iv, encrypt=False):
            calls.append(iv)
            return raw

        rebuildmod._PLAIN_CACHE.clear()
        self.addCleanup(rebuildmod._PLAIN_CACHE.clear)
        with mock.patch.object(rebuildmod.aes5, "cbc", side_effect=fake_cbc):
            rebuildmod._decrypt_cached(b"abc", "00" * 16)
            rebuildmod._decrypt_cached(b"abc", "00" * 16)
            self.assertEqual(len(calls), 1)
            rebuildmod._decrypt_cached(b"abc", "11" * 16)
            self.assertEqual(len(calls), 2)
            rebuildmod._decrypt_cached(b"abc", "11" * 16)
            self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
