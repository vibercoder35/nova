"""Focused tests for the audit hardening fixes: backup script validation, signing exit codes, CLI options,
shell quoting, demo mode and the engine warning level."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import INSTALLER, P12, P13, T, fresh, isolate_state, quiet_ui
from gx80inst import EXIT_OK, EXIT_START, EXIT_VERIFY, InstallerError
from gx80inst import card as cardmod
from gx80inst import cli
from gx80inst.engine import EngineUI

isolate_state()
PROJECT = INSTALLER / "project"


def load_project_module(name):
    if str(PROJECT) not in sys.path:
        sys.path.insert(0, str(PROJECT))
    spec = importlib.util.spec_from_file_location(name, PROJECT / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def calibration():
    data = bytearray((i * 37 + 11) & 0xFF for i in range(49152))
    data[0xBD40:0xBD40 + 32] = b"Panasonic".ljust(32, b"\0")
    data[0xBD40 + 32:0xBD40 + 48] = b"DMC-GX80".ljust(16, b"\0")
    return bytes(data)


class FakeUSB:
    opened = 0
    exchanges = []
    data = calibration()

    def __init__(self):
        type(self).opened += 1

    def open(self, vid, pid):
        pass

    def close(self):
        pass

    def exchange_word(self, index, area, delay):
        self.exchanges.append((index, area))
        return int.from_bytes(self.data[index * 2:index * 2 + 2], "little")


class TestBackupAreaScript(unittest.TestCase):
    """gx80_backup_area.py --resume must validate existing full-size copies instead of accepting them."""

    def setUp(self):
        self.mod = load_project_module("gx80_backup_area")
        FakeUSB.opened = 0
        FakeUSB.exchanges = []
        FakeUSB.data = calibration()
        self.mod.LibUSB = FakeUSB
        self.work = fresh("backupscript")

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["gx80_backup_area.py", *argv]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.mod.main()
        return rc, out.getvalue(), err.getvalue()

    def sidecar(self, out):
        return out.with_suffix(out.suffix + ".json")

    def test_valid_full_copy_with_matching_sidecar_needs_no_usb_read(self):
        out = self.work / "eep_area20.bin"
        data = calibration()
        out.write_bytes(data)
        self.mod.write_sidecar(out, data, 0x20, 0)
        rc, _, _ = self.run_main("0x20", "0", "24576", str(out), "--resume")
        self.assertEqual(rc, 0)
        self.assertEqual(FakeUSB.opened, 0)
        self.assertEqual(FakeUSB.exchanges, [])
        self.assertEqual(out.read_bytes(), data)

    def test_zero_full_size_copy_is_rebuilt_from_camera(self):
        out = self.work / "eep_area20.bin"
        zero = b"\0" * 49152
        out.write_bytes(zero)
        self.sidecar(out).write_text(json.dumps({"sha256": hashlib.sha256(zero).hexdigest(), "bytes": len(zero)}))
        rc, _, err = self.run_main("0x20", "0", "24576", str(out), "--resume")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeUSB.opened, 1)
        self.assertEqual(len(FakeUSB.exchanges), 24576)
        self.assertEqual(out.read_bytes(), calibration())
        meta = json.loads(self.sidecar(out).read_text())
        self.assertEqual(meta["sha256"], hashlib.sha256(calibration()).hexdigest())
        self.assertNotIn(".tmp", " ".join(p.name for p in self.work.iterdir()))

    def test_damaged_full_size_copy_with_stale_hash_is_rebuilt(self):
        out = self.work / "eep_area20.bin"
        damaged = bytearray(calibration())
        damaged[0x100] ^= 0xFF
        out.write_bytes(bytes(damaged))
        self.sidecar(out).write_text(json.dumps({"sha256": "0" * 64, "bytes": 49152}))
        rc, _, err = self.run_main("0x20", "0", "24576", str(out), "--resume")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeUSB.opened, 1)
        self.assertEqual(out.read_bytes(), calibration())

    def test_zero_full_size_copy_without_sidecar_is_rebuilt(self):
        out = self.work / "eep_area20.bin"
        out.write_bytes(b"\0" * 49152)
        rc, _, err = self.run_main("0x20", "0", "24576", str(out), "--resume")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeUSB.opened, 1)
        self.assertEqual(out.read_bytes(), calibration())

    def test_partial_copy_resumes_from_the_next_word(self):
        out = self.work / "eep_area20.bin"
        data = calibration()
        out.write_bytes(data[:1000])
        self.mod.write_sidecar(out, data[:1000], 0x20, 0, partial=True, total_bytes=49152)
        rc, _, err = self.run_main("0x20", "0", "24576", str(out), "--resume")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeUSB.opened, 1)
        self.assertEqual(FakeUSB.exchanges[0], (500, 0x20))
        self.assertEqual(len(FakeUSB.exchanges), 24576 - 500)
        self.assertEqual(out.read_bytes(), data)

    def test_invalid_words_from_camera_are_rejected_and_not_left_as_a_backup(self):
        FakeUSB.data = b"\0" * 49152
        out = self.work / "eep_area20.bin"
        rc, _, err = self.run_main("0x20", "0", "24576", str(out))
        self.assertEqual(rc, 2)
        self.assertIn("does not look like valid", err)
        self.assertFalse(out.exists())
        self.assertFalse(self.sidecar(out).exists())

    def test_damaged_full_copy_is_not_accepted_when_identity_is_wrong(self):
        out = self.work / "eep_area20.bin"
        bad = bytearray(calibration())
        bad[0xBD40:0xBD60] = b"NotPanasonic".ljust(32, b"\0")
        out.write_bytes(bytes(bad))
        self.sidecar(out).write_text(json.dumps({"sha256": hashlib.sha256(bytes(bad)).hexdigest(), "bytes": 49152}))
        rc, _, err = self.run_main("0x20", "0", "24576", str(out), "--resume")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.read_bytes(), calibration())


class TestSignScript(unittest.TestCase):
    SCRIPT = PROJECT / "gx80_sign.py"

    def setUp(self):
        self.work = fresh("signscript")
        self.fw = self.work / "firmware.bin"
        self.fw.write_bytes(bytes(0x300))

    def run_sign(self, *args):
        return subprocess.run([sys.executable, str(self.SCRIPT), *args], capture_output=True, text=True, timeout=60)

    def test_missing_output_is_a_clean_error_not_a_traceback(self):
        r = self.run_sign(str(self.fw))
        self.assertEqual(r.returncode, 2)
        self.assertIn("output file is required", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_missing_input_is_a_clean_error(self):
        r = self.run_sign(str(self.work / "missing.bin"), str(self.work / "out.bin"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot read firmware", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_invalid_signature_exits_nonzero_and_prints_invalid(self):
        r = self.run_sign(str(self.fw), "--verify-with", "11" * 64)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), "INVALID")

    def test_bad_verify_key_is_a_clean_error(self):
        r = self.run_sign(str(self.fw), "--verify-with", "zz")
        self.assertEqual(r.returncode, 2)
        self.assertIn("invalid --verify-with public key", r.stderr)

    def test_sign_then_verify_returns_zero_for_a_valid_signature(self):
        out = self.work / "signed.bin"
        key = self.work / "key.json"
        signed = self.run_sign(str(self.fw), str(out), "--key", str(key))
        self.assertEqual(signed.returncode, 0, signed.stderr)
        info = json.loads(signed.stdout)
        self.assertTrue(out.is_file())
        checked = self.run_sign(str(out), "--verify-with", info["public_key_le"])
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(checked.stdout.strip(), "valid")


class TestCliHardening(unittest.TestCase):
    def test_card_commands_accept_firmware_and_default_to_v12(self):
        captured = []

        def prepare(t, prof, card, purpose, ui, **kw):
            captured.append(("prepare", prof["id"]))
            return 0

        def check(t, prof, card, purpose, ui, **kw):
            captured.append(("check", prof["id"]))
            return 0

        with mock.patch.object(cardmod, "prepare", prepare), mock.patch.object(cardmod, "check_card", check):
            cli.cmd_prepare(T, quiet_ui([]), SimpleNamespace(card="/tmp/card", purpose="flash:key", firmware="v1.3",
                                                             dry_run=True, force=False))
            cli.cmd_prepare(T, quiet_ui([]), SimpleNamespace(card="/tmp/card", purpose="flash:key", dry_run=True,
                                                             force=False))
            cli.cmd_check_card(T, quiet_ui([]), SimpleNamespace(card="/tmp/card", purpose="final", firmware="v1.3"))
            cli.cmd_check_card(T, quiet_ui([]), SimpleNamespace(card="/tmp/card", purpose="final"))
        self.assertEqual(captured, [("prepare", "v1.3"), ("prepare", "v1.2"), ("check", "v1.3"), ("check", "v1.2")])
        args = cli.build_parser().parse_args(["prepare-card", "/tmp/card", "--for", "final", "--firmware", "v1.3"])
        self.assertEqual(args.firmware, "v1.3")

    def test_udev_command_quotes_paths_and_blocks_shell_injection(self):
        work = fresh("udevquote") / "it's; touch PWNED"
        src = work / "udev" / "60-gx80-service.rules"
        src.parent.mkdir(parents=True)
        src.write_text("rule")
        calls, said = [], []

        class Ui:
            def screen(self, **kw):
                return "primary"
            def say(self, msg=""):
                said.append(msg)

        with mock.patch.object(cli, "_udev_rule_missing", lambda: True), \
                mock.patch.object(cli.paths, "INSTALLER_DIR", work), \
                mock.patch("shutil.which", lambda n: "/usr/bin/pkexec"), \
                mock.patch("subprocess.run", lambda cmd, **kw: calls.append(cmd) or SimpleNamespace(returncode=0)):
            cli.offer_udev_rule(Ui())
        self.assertEqual(len(calls), 1)
        cmd = calls[0]
        self.assertEqual(cmd[:3], ["pkexec", "sh", "-c"])
        parts = shlex.split(cmd[3])
        self.assertEqual(parts[0], "cp")
        self.assertEqual(parts[1], "--")
        self.assertEqual(parts[2], str(src))
        self.assertEqual(parts[3], cli.UDEV_RULE_DST)
        self.assertIn("udevadm control --reload-rules", cmd[3])

    def test_demo_wizard_skips_lock_and_state_writes(self):
        class FakeFlow:
            def __init__(self, *a, **kw):
                self.result_line = "DONE."
                self.next_steps = []
            def run_wizard(self):
                return EXIT_OK

        with mock.patch.object(cli, "selftest", lambda *a, **kw: EXIT_OK), \
                mock.patch.object(cli, "nova_zip_arg", lambda *a, **kw: None), \
                mock.patch.object(cli, "Flow", FakeFlow), \
                mock.patch.object(cli, "Lock", side_effect=AssertionError("demo must not take the lock")):
            rc = cli.cmd_wizard(T, quiet_ui([]), SimpleNamespace(demo=True, simulate=None, route=None, mode=None))
        self.assertEqual(rc, EXIT_OK)

    def test_demo_selftest_creates_no_state_or_backup_dirs(self):
        work = fresh("demoselftest")
        env = {"GX80_STATEDIR": str(work / "state"), "GX80_BACKUPDIR": str(work / "backups"),
               "GX80_LOGDIR": str(work / "logs")}
        with mock.patch.dict(os.environ, env):
            rc = cli.selftest(T, quiet_ui([]), quiet=True, demo=True)
        self.assertEqual(rc, EXIT_OK)
        self.assertFalse((work / "state").exists())
        self.assertFalse((work / "backups").exists())
        self.assertFalse((work / "logs").exists())


class TestEngineWarning(unittest.TestCase):
    class Wire:
        def __init__(self):
            self.lines = []
        def write(self, s):
            self.lines.append(s)
            return len(s)
        def flush(self):
            pass

    def test_rejected_firmware_file_is_sent_with_warning_level(self):
        from gx80inst import flow as flowmod
        wire = self.Wire()
        ui = EngineUI(None, out=wire)
        answers = iter(["/bad/GX80_V13.bin", "/good/GX80_V13.bin"])
        ui.ask_file = lambda *a, **k: next(answers)

        def fake_find(prof_arg, given=None):
            if given is None:
                raise InstallerError("official firmware not found", EXIT_START)
            if given.startswith("/bad"):
                raise InstallerError(f"{given} is not Panasonic's official 1.3 firmware", EXIT_VERIFY)
            return Path(given)

        flow = flowmod.Flow(T, ui, object(), object())
        with mock.patch("gx80inst.package.find_official", side_effect=fake_find):
            got = flow._official_file(P13)
        self.assertEqual(got, str(Path("/good/GX80_V13.bin")))
        messages = [json.loads(line) for line in wire.lines]
        rejection = [m for m in messages if m.get("t") == "say" and "not Panasonic's official" in m.get("text", "")]
        self.assertEqual(len(rejection), 1)
        self.assertEqual(rejection[0]["level"], "warn")


if __name__ == "__main__":
    unittest.main()
