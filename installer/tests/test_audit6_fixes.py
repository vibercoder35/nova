"""Regression tests for the sixth fresh-eyes installer audit: target-data validation, fixed --card folders,
per-run fallback serials, lock-file pid validation, rebuild component checks, key-file validation, --apply key
guard and clean libusb errors in the project scripts."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import socket
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

from helpers import INSTALLER, T, RecordingRunner, fresh, isolate_state, quiet_ui
from gx80inst import InstallerError
from gx80inst import card as cardmod
from gx80inst import rebuild as rebuildmod
from gx80inst.camera import FakeCamera
from gx80inst.flow import Flow
from gx80inst.state import Lock, _alive
from gx80inst.targets import Targets

isolate_state()
PROJECT = INSTALLER / "project"


def load_project_module(name: str):
    if str(PROJECT) not in sys.path:
        sys.path.insert(0, str(PROJECT))
    spec = importlib.util.spec_from_file_location(name, PROJECT / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_card(name: str = "CARD") -> Path:
    card = fresh("audit6_card") / name
    (card / "DCIM" / "100_PANA").mkdir(parents=True)
    (card / "DCIM" / "100_PANA" / "P1000001.JPG").write_bytes(b"photo")
    return card


def minimal_upd() -> tuple[bytes, bytes]:
    """A smallest well-formed UPD package with one unencrypted component 'program' (32 bytes)."""
    relative = 0x400
    plain = bytes(range(32))
    data = bytearray(512 + relative + len(plain))
    data[0:4] = b"UPD\0"
    struct.pack_into("<II", data, 4, 512, 512)
    data[12:28] = b"MC262".ljust(16, b"\0")
    data[0x200:0x20C] = b"panasonic\0\0\0"
    struct.pack_into("<I", data, 0x2E8, 1)
    struct.pack_into("<12s4I32s16s16s", data, 0x2EC, b"program".ljust(12, b"\0"), relative, len(plain), 0, 2,
                     b"\0" * 32, b"\0" * 16, b"\0" * 16)
    data[512 + relative:512 + relative + len(plain)] = plain
    struct.pack_into("<I", data, 0x3C, len(data) - 512)
    data[0x2A0:0x2E0] = data[:0x40]          # repeated header (the CRC field at 0x40 is not part of it)
    struct.pack_into("<I", data, 0x40, zlib.crc32(bytes(data[512:])) & 0xFFFFFFFF)
    return bytes(data), plain


class TestTargetValidationGaps(unittest.TestCase):
    def assert_invalid(self, mutate):
        data = copy.deepcopy(T.data)
        mutate(data)
        with self.assertRaises(InstallerError) as cm:
            Targets(data)
        self.assertIn("target data is invalid", str(cm.exception))

    def test_unhashable_route_and_restore_names_are_clean_errors(self):
        fw = lambda d: d["firmware"][0]  # noqa: E731
        cases = {
            "default_route_list": lambda d: fw(d).__setitem__("default_route", []),
            "default_route_dict": lambda d: fw(d).__setitem__("default_route", {}),
            "restore_package_list": lambda d: fw(d).__setitem__("restore_package", ["key"]),
            "restore_package_dict": lambda d: fw(d).__setitem__("restore_package", {}),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                self.assert_invalid(mutate)

    def test_bad_official_search_and_zip_hash_are_clean_errors(self):
        fw = lambda d: d["firmware"][0]  # noqa: E731
        cases = {
            "search_none": lambda d: fw(d)["official_package"].__setitem__("search", [None]),
            "search_number": lambda d: fw(d)["official_package"].__setitem__("search", [1]),
            "search_empty": lambda d: fw(d)["official_package"].__setitem__("search", [""]),
            "zip_sha_short": lambda d: fw(d)["official_package"].__setitem__("zip_sha256", "abc"),
            "name_empty": lambda d: fw(d)["official_package"].__setitem__("name", ""),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                self.assert_invalid(mutate)

    def test_valid_target_data_still_loads_and_official_candidates_work(self):
        t = Targets(copy.deepcopy(T.data))
        from gx80inst.package import official_candidates
        for fw in t.data["firmware"]:
            self.assertTrue(official_candidates(fw, "GX80_V13.bin"))


class TestFlowFixedCardAndSerial(unittest.TestCase):
    def make_flow(self, ui, card, finder):
        return Flow(T, ui, FakeCamera(T, "stock"), RecordingRunner(ui, True), card=str(card), card_finder=finder)

    def test_fixed_empty_card_folder_is_kept_when_it_was_not_ejected(self):
        card = fresh("audit6_card") / "EMPTY"
        card.mkdir(parents=True)

        def finder():
            raise AssertionError("an existing --card folder must not run the card search")

        flow = self.make_flow(quiet_ui([]), card, finder)
        self.assertEqual(flow._find_card(), card)

    def test_fixed_card_folder_is_used_while_it_has_dcim(self):
        card = make_card()
        calls = []

        def finder():
            calls.append("finder")
            return []

        ui = quiet_ui([])
        flow = self.make_flow(ui, card, finder)
        self.assertEqual(flow._find_card(), card)
        self.assertEqual(calls, [], "a present --card folder must not run the card search")

    def test_fixed_card_folder_that_was_ejected_or_moved_asks_for_the_card_again(self):
        card = make_card()
        import shutil
        shutil.rmtree(card)
        calls = []

        def finder():
            calls.append("finder")
            (card / "DCIM" / "100_PANA").mkdir(parents=True)
            return [card]

        def candidates(f, removable_check=None):
            return [{"path": str(p)} for p in f()]

        ui = quiet_ui([""])
        flow = self.make_flow(ui, card, finder)
        with mock.patch.object(cardmod, "candidate_cards", candidates):
            got = flow._find_card()
        self.assertEqual(got, card)
        self.assertEqual(calls, ["finder"], "the installer must ask for the card again when the fixed folder is gone")
        out = ui.out.getvalue()
        self.assertIn("put it in this", out)
        self.assertIn("Card found", out)

    def test_fallback_serial_stays_the_same_within_a_run(self):
        cam = FakeCamera(T, "stock")
        cam.f.usb_strings["serial"] = "<libusb error -3>"
        ui = quiet_ui([])
        flow = Flow(T, ui, cam, RecordingRunner(ui, True))
        flow.check(quiet=True)
        first = flow.serial
        self.assertNotEqual(first, "camera")
        self.assertTrue(first.isalnum())
        flow.check(quiet=True)
        self.assertEqual(flow.serial, first, "repeated checks must keep the run's backup/progress folder")
        cam.f.usb_strings["serial"] = "SIM0042"
        flow.check(quiet=True)
        self.assertEqual(flow.serial, "SIM0042", "a readable serial replaces the fallback")


class TestLockPidValidation(unittest.TestCase):
    def test_damaged_or_absurd_pids_in_the_lock_file_never_block(self):
        for value in (10 ** 30, 2 ** 40, -5, True, 1.5, "x", None):
            isolate_state()
            lock = Lock()
            lock.path.parent.mkdir(parents=True, exist_ok=True)
            lock.path.write_text(json.dumps({"pid": value, "host": socket.gethostname()}))
            with self.subTest(pid=value):
                lock.acquire()
                self.assertTrue(lock.held)
                lock.release()

    def test_alive_helper_rejects_out_of_range_and_non_int_values(self):
        for value in (0, -1, 10 ** 30, True, "1", None):
            with self.subTest(pid=value):
                self.assertFalse(_alive(value))


class TestRebuildComponentGuard(unittest.TestCase):
    def test_unknown_patch_component_is_rejected_instead_of_silently_skipped(self):
        fw, _ = minimal_upd()
        with self.assertRaises(ValueError) as cm:
            rebuildmod.rebuild(fw, {"typo": [(0, b"\x00" * 16)]})
        self.assertIn("unknown component", str(cm.exception))

    def test_known_component_patch_is_applied_and_crc_updated(self):
        fw, _ = minimal_upd()
        got = rebuildmod.rebuild(fw, {"program": [(0, b"\xaa" * 16)]})
        self.assertEqual(got[0x600:0x610], b"\xaa" * 16)
        self.assertEqual(got[0x610:0x620], bytes(range(16, 32)))
        self.assertEqual(struct.unpack_from("<I", got, 0x40)[0], zlib.crc32(got[512:]) & 0xFFFFFFFF)
        self.assertEqual(got[0x2EC + 0x1C:0x2EC + 0x3C],
                         hashlib.sha256(b"\xaa" * 16 + bytes(range(16, 32))).digest())


class TestSignKeyValidation(unittest.TestCase):
    SCRIPT = PROJECT / "gx80_sign.py"

    def setUp(self):
        self.mod = load_project_module("gx80_sign")
        self.work = fresh("audit6_sign")

    def test_keyfile_rejects_zero_out_of_range_and_non_hex_keys(self):
        key = self.work / "key.json"
        for content in ('{"d": "0"}', '{"d": "%064x"}' % self.mod.n, '{"d": "%064x"}' % (self.mod.n + 1),
                        '{"d": 5}', '{"d": "zz"}', "{}", "not json"):
            key.write_text(content)
            with self.subTest(content=content[:30]):
                with self.assertRaises((ValueError, KeyError)):
                    self.mod.keyfile(key)

    def test_keyfile_creates_a_valid_key_only_when_missing(self):
        key = self.work / "sub" / "newkey.json"
        d = self.mod.keyfile(key)
        self.assertTrue(0 < d < self.mod.n)
        self.assertEqual(self.mod.keyfile(key), d)

    def test_sign_script_with_a_bad_private_key_is_a_clean_error(self):
        fw = self.work / "fw.bin"
        fw.write_bytes(bytes(0x300))
        key = self.work / "badkey.json"
        for content in ('{"d": "0"}', '{"d": 5}'):
            key.write_text(content)
            r = subprocess.run([sys.executable, str(self.SCRIPT), str(fw), str(self.work / "out.bin"),
                                "--key", str(key)], capture_output=True, text=True, timeout=60)
            with self.subTest(content=content):
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("error: cannot sign", r.stderr)
                self.assertNotIn("Traceback", r.stderr)


class TestPubkeyApplyKeyGuard(unittest.TestCase):
    def test_apply_with_missing_key_refuses_and_never_creates_a_key(self):
        mod = load_project_module("gx80_pubkey_patch")
        work = fresh("audit6_pubkey")
        program = work / "program.bin"
        program.write_bytes(bytes(mod.BLOCK - mod.SERVICE - mod.BASE + 1024))

        class NoUsb:
            def __init__(self):
                raise AssertionError("the USB device must not be opened when the key is missing")

        mod.HERE = work
        mod.PROGRAM_V12 = program
        mod.LibUSB = NoUsb
        key = work / "keys" / "gx80_custom_p256.json"
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["gx80_pubkey_patch.py", "--apply", "--key", str(key)]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = mod.main()
        self.assertEqual(rc, 2, out.getvalue() + err.getvalue())
        self.assertIn("not found", err.getvalue())
        self.assertFalse(key.exists(), "--apply must never create a key")
        self.assertFalse((work / "keys").exists())


class TestPubkeyInspectErrors(unittest.TestCase):
    def test_inspect_with_missing_libusb_is_a_clean_error(self):
        mod = load_project_module("gx80_pubkey_patch")
        work = fresh("audit6_pubkey_usb")
        program = work / "program.bin"
        program.write_bytes(bytes(mod.BLOCK - mod.SERVICE - mod.BASE + 1024))

        class Broken:
            def __init__(self):
                raise OSError("libusb-1.0 not found")

        mod.HERE = work
        mod.PROGRAM_V12 = program
        mod.LibUSB = Broken
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["gx80_pubkey_patch.py", "--inspect", "--key", str(work / "nokey.json")]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = mod.main()
        self.assertEqual(rc, 1, out.getvalue() + err.getvalue())
        self.assertIn("error: libusb-1.0 not found", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


class TestProjectScriptErrors(unittest.TestCase):
    def test_usb_probe_reports_missing_libusb_cleanly(self):
        mod = load_project_module("gx80_usb_probe")

        class Broken:
            def __init__(self):
                raise OSError("libusb-1.0 not found")

        mod.LibUSB = Broken
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["gx80_usb_probe.py"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = mod.main()
        self.assertEqual(rc, 1)
        self.assertIn("error: libusb-1.0 not found", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_policy_probe_and_ram_patch_report_missing_libusb_cleanly(self):
        for name, argv in (("gx80_policy_probe", ["gx80_policy_probe.py", "0x80049000"]),
                           ("gx80_ram_patch", ["gx80_ram_patch.py", "--check", "unused.json"])):
            mod = load_project_module(name)

            class Broken:
                def __init__(self):
                    raise OSError("libusb-1.0 not found")

            mod.LibUSB = Broken
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(script=name), \
                    mock.patch.object(sys, "argv", argv), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = mod.main()
            self.assertEqual(rc, 1)
            self.assertIn("error: libusb-1.0 not found", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())

    def test_libusb_close_is_idempotent(self):
        mod = load_project_module("gx80_usb_probe")
        calls = []

        class Lib:
            pass

        lib = Lib()
        for event in ("libusb_release_interface", "libusb_close", "libusb_free_device_list", "libusb_exit"):
            def make(event):
                def fn(*args):
                    calls.append((event, args))
                    return 0
                return fn
            setattr(lib, event, make(event))
        usb = mod.LibUSB.__new__(mod.LibUSB)
        usb.lib = lib
        usb.handle = 111
        usb.devices = 222
        usb.ctx = 333
        usb.claimed = True
        usb.close()
        usb.close()
        self.assertEqual([c[0] for c in calls],
                         ["libusb_release_interface", "libusb_close", "libusb_free_device_list", "libusb_exit"])
        self.assertFalse(usb.handle)
        self.assertFalse(usb.devices)
        self.assertFalse(usb.ctx)
        self.assertFalse(usb.claimed)


if __name__ == "__main__":
    unittest.main()
