"""The guided installation against a SIMULATED camera: both firmware versions, dry-run, confirmations, every
'idiot-proof' situation (unplugged cable, closed window, second window, already installed, low battery, refused
camera, failed preparation, unexpected update result), resume, the RAM-key step, and the one-line result."""
import copy
import hashlib
import json
import os
import socket
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from helpers import (REPO, P12, P13, T, MemCamera, RecordingRunner, fresh, have, isolate_state, nova_release_zip,
                     quiet_ui, tree)
from gx80inst import (EXIT_ABORTED, EXIT_OK, EXIT_REFUSED, EXIT_START, EXIT_VERIFY, EXIT_WRITE, InstallerError)
from gx80inst import camera as cammod
from gx80inst.camera import FakeCamera
from gx80inst.flow import Flow
from gx80inst.state import Lock, Progress, state_dir
from gx80inst.targets import sha

isolate_state()


class FlowBase(unittest.TestCase):
    def setUp(self):
        isolate_state()
        p = mock.patch.object(Flow, "preflight", lambda self, prof, route: None)   # packages are tested elsewhere
        p.start()
        self.addCleanup(p.stop)

    def real_flow(self, cam, answers, rc=0, **kw):
        """Not a dry run: fake camera, recording runner (nothing executed), card steps stubbed."""
        ui = quiet_ui(answers)
        runner = RecordingRunner(ui, dry_run=False, rc=rc)
        flow = Flow(T, ui, cam, runner, dry_run=False, skip_backup=True, **kw)
        flow.prepare_card = lambda prof, purpose: ui.say(f"(test: card {purpose})")
        return flow, ui, runner

    @staticmethod
    def happy(cam, order=None, extra=None):
        order = [] if order is None else order

        def answers(prompt):
            if extra:
                r = extra(prompt)
                if r is not None:
                    return r
            if "continue" in prompt or "ask whether to update" in prompt or "Try again" in prompt:
                return "y"
            if "Type UPDATE" in prompt:
                order.append("UPDATE")
                return "UPDATE"
            if "progress bar" in prompt:
                cam.simulate_flash("keyed" if order.count("UPDATE") == 1 and cam.f.blocks["key"] ==
                                   cam.prof["blocks"]["key"]["official"] else "installed")
                return ""
            return ""
        return answers


class TestDryRun(FlowBase):
    def test_dry_run_both_versions_write_nothing(self):
        if not (REPO / "candidates/gx80_v12_key_v121_signed.bin").exists():
            self.skipTest("flashed candidate packages are not in this checkout")
        for scen in ("stock", "stock,fw=v1.3", "stock,area=0x001,model=DMC-GX85,retail"):
            cam = FakeCamera(T, scen)
            ui = quiet_ui([])                                    # dry-run must not ask anything
            runner = RecordingRunner(ui, dry_run=True)
            work = fresh("dry")
            card = work / "CARD"
            (card / "DCIM").mkdir(parents=True)
            (card / "OLD.BIN").write_bytes(b"x")
            before = tree(card)
            with mock.patch.object(Flow, "preflight", lambda *a: None), \
                    mock.patch("gx80inst.card.verify_package", lambda *a: {}):
                code = Flow(T, ui, cam, runner, dry_run=True, card=str(card)).install()
            self.assertEqual(code, EXIT_OK, (scen, ui.out.getvalue()[-1500:]))
            self.assertEqual(cam.writes, [])
            self.assertEqual(tree(card), before, "dry-run changed the card")
            self.assertEqual(ui.out.getvalue().count("would ask you to type UPDATE"), 2, scen)
            self.assertFalse((state_dir() / "progress.json").exists(), "dry-run saved progress")

    def test_dry_run_v13_uses_builtin_ram_key_and_v13_card_name(self):
        ui = quiet_ui([])
        runner = RecordingRunner(ui, dry_run=True)
        Flow(T, ui, FakeCamera(T, "stock,fw=v1.3"), runner, dry_run=True).install()
        out = ui.out.getvalue()
        self.assertIn("built-in", out)
        self.assertIn("GX80_V13.bin", out)
        self.assertNotIn("pubkey", [c[0] for c in runner.history])

    def test_dry_run_card_file_name_follows_model(self):
        for fw, model, want, other in (("v1.2", "DMC-GX85", "GX85_V12.bin", "GX80_V12.bin"),
                                       ("v1.3", "DMC-GX7MK2", "GX7M2V13.bin", "GX80_V13.bin"),
                                       ("v1.3", "DMC-GX80", "GX80_V13.bin", "GX85_V13.bin")):
            ui = quiet_ui([])
            runner = RecordingRunner(ui, dry_run=True)
            code = Flow(T, ui, FakeCamera(T, f"stock,fw={fw},model={model}"), runner, dry_run=True).install()
            self.assertEqual(code, EXIT_OK, (fw, model, ui.out.getvalue()[-1500:]))
            out = ui.out.getvalue()
            self.assertIn(want, out, (fw, model))
            self.assertNotIn(other, out, (fw, model))

    def test_dry_run_from_keyed_does_only_the_loader_update(self):
        ui = quiet_ui([])
        self.assertEqual(Flow(T, ui, FakeCamera(T, "keyed"), RecordingRunner(ui, True), dry_run=True).install(),
                         EXIT_OK)
        self.assertEqual(ui.out.getvalue().count("would ask you to type UPDATE"), 1)

    def test_remaining_routes(self):
        for prof in (P12, P13):
            r = prof["routes"]
            self.assertEqual(Flow.remaining(prof, r["tested"]["packages"], "stock"), ["key", "loader6"])
            self.assertEqual(Flow.remaining(prof, r["tested"]["packages"], "keyed"), ["loader6"])
            self.assertEqual(Flow.remaining(prof, r["tested"]["packages"], "installed"), [])


class TestRealFlowSimulated(FlowBase):
    def test_full_install_v12_and_v13(self):
        for scen in ("stock", "stock,fw=v1.3"):
            isolate_state()
            cam = FakeCamera(T, scen)
            keys = []
            order = []
            flow, ui, runner = self.real_flow(cam, self.happy(cam, order),
                                              ram_key_fn=lambda prof: (keys.append(prof["id"]), 0)[1])
            self.assertEqual(flow.install(), EXIT_OK, ui.out.getvalue()[-2500:])
            self.assertEqual(order, ["UPDATE", "UPDATE"])
            self.assertEqual(keys, [cam.prof["id"]])          # RAM key exactly once, only after the confirmation
            self.assertTrue(flow.result_line.startswith("DONE"))
            self.assertTrue(Progress().last()["done"])

    def test_already_installed_is_never_flashed_again(self):
        cam = FakeCamera(T, "installed")
        flow, ui, runner = self.real_flow(cam, lambda p: "y", ram_key_fn=lambda prof: self.fail("RAM key"))
        self.assertEqual(flow.install(), EXIT_OK)
        self.assertNotIn("UPDATE", ui.out.getvalue().split("already installed")[1])
        self.assertIn("already installed", ui.out.getvalue())
        self.assertTrue(flow.result_line.startswith("DONE"))

    def test_wrong_confirmation_word_writes_nothing(self):
        cam = FakeCamera(T, "stock")
        called = []
        flow, ui, _ = self.real_flow(cam, self.happy(cam, extra=lambda p: "update" if "Type UPDATE" in p else None),
                                     ram_key_fn=lambda prof: called.append(1) or 0)
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_ABORTED)
        self.assertEqual(called, [])

    def test_low_battery_stops_before_any_write(self):
        cam = FakeCamera(T, "lowbatt")
        called = []
        flow, ui, _ = self.real_flow(cam, self.happy(cam), ram_key_fn=lambda prof: called.append(1) or 0)
        flow.skip_backup = False
        flow.backup = lambda prof: self.fail("backup must not run with a low battery")
        flow.prepare_card = lambda prof, purpose: self.fail("card must not be prepared with a low battery")
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_REFUSED)
        self.assertIn("Charge it completely", ui.out.getvalue())
        self.assertIn("Nothing was changed", ui.out.getvalue())
        self.assertEqual(called, [])

    def test_battery_drop_after_card_is_prepared_reports_truthfully(self):
        cam = FakeCamera(T, "stock")
        flow, ui, _ = self.real_flow(cam, self.happy(cam), ram_key_fn=lambda prof: self.fail("RAM key"))
        prepared = []
        flow.prepare_card = lambda prof, purpose: (prepared.append(purpose), setattr(cam.f, "battery_code", 3))
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_REFUSED)
        self.assertEqual(prepared, ["flash:key"])
        out = " ".join(ui.out.getvalue().split())
        self.assertIn("SD card was prepared", out)
        self.assertNotIn("Nothing was changed", out)

    def test_low_battery_uninstall_stops_before_card(self):
        cam = FakeCamera(T, "installed,lowbatt")
        flow, ui, _ = self.real_flow(cam, lambda p: "y")
        flow.prepare_card = lambda prof, purpose: self.fail("card must not be prepared with a low battery")
        with self.assertRaises(InstallerError) as cm:
            flow.uninstall()
        self.assertEqual(cm.exception.code, EXIT_REFUSED)
        out = " ".join(ui.out.getvalue().split())
        self.assertIn("Charge it completely", out)
        self.assertIn("Nothing was changed", out)

    def test_uninstall_battery_drop_after_card_reports_truthfully(self):
        from gx80inst import flow as flowmod
        cam = FakeCamera(T, "installed")
        flow, ui, _ = self.real_flow(cam, lambda p: "y")
        prepared = []

        def card(prof, purpose):
            prepared.append(purpose)
            cam.f.battery_code = 3
        flow.prepare_card = card
        with mock.patch.object(flowmod, "package_path", lambda prof, name: Path("unused-package")), \
                mock.patch.object(flowmod, "verify_package", lambda *a: {"ok": True}), \
                mock.patch.object(flow, "build_missing", lambda prof, name: None):
            with self.assertRaises(InstallerError) as cm:
                flow.uninstall()
        self.assertEqual(cm.exception.code, EXIT_REFUSED)
        self.assertEqual(prepared, ["restore"])
        out = " ".join(ui.out.getvalue().split())
        self.assertIn("SD card was prepared", out)
        self.assertNotIn("Nothing was changed", out)

    def test_refused_camera_says_why_and_changes_nothing(self):
        for scen, word in (("version=0x0110", "official firmware 1.3"), ("badmodel", "DMC-GX9"),
                           ("stock,area=0x10d", "region code")):
            cam = FakeCamera(T, scen)
            flow, ui, _ = self.real_flow(cam, self.happy(cam), ram_key_fn=lambda prof: self.fail("write"))
            self.assertEqual(flow.install(), EXIT_REFUSED, scen)
            self.assertIn(word, ui.out.getvalue())
            self.assertTrue(flow.result_line.startswith("NOT DONE"))

    def test_unplugged_cable_mid_way_retries(self):
        cam = FakeCamera(T, "stock")
        state = {"n": 0}

        def extra(prompt):
            if "progress bar" in prompt and state["n"] == 0:
                state["n"] = 1
                cam.unplugged = 2          # the next two connection attempts fail (cable out)
            return None
        flow, ui, _ = self.real_flow(cam, self.happy(cam, extra=extra), ram_key_fn=lambda prof: 0)
        self.assertEqual(flow.install(), EXIT_OK, ui.out.getvalue()[-2000:])
        self.assertIn("cable unplugged", ui.out.getvalue())
        self.assertIn("PLAYBACK, AF/AE LOCK and the RIGHT arrow", ui.out.getvalue())   # service-mode hint

    def test_camera_never_found_gives_up_cleanly(self):
        cam = FakeCamera(T, "stock")
        cam.unplugged = 99
        flow, ui, _ = self.real_flow(cam, lambda p: "y" if "continue" in p or "Try again" in p else "")
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_START)

    def test_failed_ram_key_stops_before_the_update(self):
        cam = FakeCamera(T, "stock")
        flow, ui, _ = self.real_flow(cam, self.happy(cam), ram_key_fn=lambda prof: 3)
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertNotIn("choose Yes on the camera", ui.out.getvalue())

    def test_unexpected_update_result_stops(self):
        cam = FakeCamera(T, "keyed")
        flow, ui, _ = self.real_flow(cam, self.happy(cam, extra=lambda p: "error message, bar stopped"
                                                     if "progress bar" in p else None))
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_VERIFY)

    def test_ram_key_failure_rc_1_reports_stop_message_and_exit_write(self):
        cam = FakeCamera(T, "stock")
        flow, ui, _ = self.real_flow(cam, self.happy(cam), ram_key_fn=lambda prof: 1)
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_WRITE)
        out = " ".join(ui.out.getvalue().split())          # the text UI wraps lines
        self.assertIn("STOP: the preparation step failed", out)
        self.assertIn("choose No, switch it off and take the battery out", out)

    def test_declining_the_update_word_says_card_was_prepared_camera_untouched(self):
        cam = FakeCamera(T, "stock")
        flow, ui, _ = self.real_flow(cam, self.happy(cam, extra=lambda p: "no" if "Type UPDATE" in p else None),
                                     ram_key_fn=lambda prof: self.fail("RAM key"))
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_ABORTED)
        msg = str(cm.exception)
        self.assertIn("SD card was prepared", msg)
        self.assertIn("Nothing was written to the camera", msg)
        self.assertIn("(test: card flash:key)", ui.out.getvalue())

    def test_camera_not_offering_update_stops_safely(self):
        cam = FakeCamera(T, "stock")
        flow, ui, _ = self.real_flow(cam, self.happy(cam, extra=lambda p: "n" if "ask whether to update" in p else None),
                                     ram_key_fn=lambda prof: self.fail("write"))
        with self.assertRaises(InstallerError):
            flow.install()

    def test_closed_window_then_resume(self):
        """Window closed (Ctrl+C) after the first update; the next run says where it stopped and continues."""
        cam = FakeCamera(T, "stock")
        order = []

        def extra(prompt):
            if "Do not press PLAYBACK" in prompt or ("When the camera is on" in prompt and order == ["UPDATE"]
                                                      and cam.f.blocks["key"] != cam.prof["blocks"]["key"]["official"]):
                raise KeyboardInterrupt
            return None
        flow, ui, _ = self.real_flow(cam, self.happy(cam, order, extra=extra), ram_key_fn=lambda prof: 0)
        with self.assertRaises(KeyboardInterrupt):
            flow.install()
        last = Progress().last()
        self.assertFalse(last["done"])
        flow2, ui2, _ = self.real_flow(cam, self.happy(cam), ram_key_fn=lambda prof: self.fail("second RAM key"))
        self.assertEqual(flow2.install(), EXIT_OK, ui2.out.getvalue()[-2000:])
        self.assertIn("Last time the installer stopped at", ui2.out.getvalue())

    def test_region_step_reported_never_automated(self):
        cam = FakeCamera(T, "stock,area=0x109,retail")
        flow, ui, _ = self.real_flow(cam, self.happy(cam), ram_key_fn=lambda prof: 0)
        self.assertEqual(flow.install(), EXIT_OK, ui.out.getvalue()[-1500:])
        self.assertIn("REGION-UNLOCK.md", ui.out.getvalue())
        self.assertIn("REGION-UNLOCK.md", flow.result_line)
        self.assertIn("not been tested", ui.out.getvalue())          # EB is not tested yet
        cam2 = FakeCamera(T, "stock")
        flow2, ui2, _ = self.real_flow(cam2, self.happy(cam2), ram_key_fn=lambda prof: 0)
        flow2.install()
        self.assertNotIn("REGION-UNLOCK", flow2.result_line)

    def test_verify_reports_restriction(self):
        for scen, word in (("installed", "no regional video restrictions"),
                           ("installed,area=0x109,retail", "still has its regional")):
            flow, ui, _ = self.real_flow(FakeCamera(T, scen), [])
            self.assertEqual(flow.verify(), EXIT_OK)
            self.assertIn(word, flow.result_line)
        flow, ui, _ = self.real_flow(FakeCamera(T, "keyed"), [])
        self.assertEqual(flow.verify(), EXIT_VERIFY)


class TestLock(unittest.TestCase):
    def test_second_window_blocked(self):
        isolate_state()
        with Lock():
            with self.assertRaises(InstallerError) as cm:
                Lock().acquire()
            self.assertIn("already running", str(cm.exception))
        l = Lock()
        l.acquire()
        l.release()

    def test_stale_lock_from_closed_window_taken_over(self):
        isolate_state()
        l = Lock()
        l.path.parent.mkdir(parents=True, exist_ok=True)
        l.path.write_text(json.dumps({"pid": 999999999, "host": socket.gethostname()}))
        l.acquire()
        self.assertTrue(l.held)
        l.release()

    def test_empty_or_damaged_lock_file_never_blocks(self):
        for content in ("", "{not json", "[]", "{\"pid\": \"x\"}"):
            isolate_state()
            l = Lock()
            l.path.parent.mkdir(parents=True, exist_ok=True)
            l.path.write_text(content)
            l.acquire()
            self.assertTrue(l.held, repr(content))
            l.release()

    def test_live_pid_from_an_older_installer_is_respected(self):
        isolate_state()
        l = Lock()
        l.path.parent.mkdir(parents=True, exist_ok=True)
        l.path.write_text(json.dumps({"pid": os.getpid(), "host": socket.gethostname()}))
        with self.assertRaises(InstallerError) as cm:
            Lock().acquire()
        self.assertIn("already running", str(cm.exception))
        l.path.write_text("")     # the live process is gone / the file is stale: now it works
        n = Lock()
        n.acquire()
        self.assertTrue(n.held)
        n.release()

    def test_release_allows_the_next_instance(self):
        isolate_state()
        a = Lock()
        a.acquire()
        a.release()
        a.release()               # harmless
        b = Lock()
        b.acquire()
        self.assertTrue(b.held)
        b.release()


class TestNovaReleaseCheckedBeforeFlash(FlowBase):
    def make_zip(self, firmware, version="1.0.0"):
        return nova_release_zip(fresh("novazipflow") / "NOVA-x.zip", firmware=firmware, version=version)

    def test_wrong_firmware_release_stops_before_backup_card_or_flash(self):
        cam = FakeCamera(T, "stock,fw=v1.3")
        z = self.make_zip("1.2")
        flow, ui, _ = self.real_flow(cam, self.happy(cam), nova_zip=str(z))
        flow.prepare_card = lambda prof, purpose: self.fail("the card must not be touched")
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("Nothing was changed", str(cm.exception))
        self.assertNotIn("left without NOVA", str(cm.exception))
        self.assertEqual(cam.writes, [])
        self.assertNotIn("(test: card", ui.out.getvalue())
        self.assertNotIn("UPDATE", ui.out.getvalue())

    def test_corrupt_release_is_rejected_before_backup_card_or_flash(self):
        cam = FakeCamera(T, "stock,fw=v1.3")
        work = fresh("novazipflow")
        z = work / "NOVA-bad.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("NOVA-MANIFEST.json", "[]")
        flow, ui, _ = self.real_flow(cam, self.happy(cam), nova_zip=str(z))
        flow.skip_backup = False
        flow.backup = lambda prof: self.fail("the backup must not run")
        flow.prepare_card = lambda prof, purpose: self.fail("the card must not be touched")
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertEqual(cam.writes, [])
        self.assertNotIn("UPDATE", ui.out.getvalue())


class TestRamKeyBuiltin(unittest.TestCase):
    """The v1.3 RAM key step (same guards as gx80_pubkey_patch.py) against a stand-in transport."""

    def run_with_block(self, block_kind):
        prof = P13
        blk = prof["blocks"]["key"]
        base, key_addr = int(blk["addr"], 16), int(prof["ram_key"]["key_addr"], 16)
        if not have("decrypted_v13/program.plaintext.bin"):
            self.skipTest("decrypted v1.3 missing")
        img = bytearray((Path(T.source).parents[3] / "decrypted_v13/program.plaintext.bin").read_bytes()
                        [base - 0x20000:base - 0x20000 + 1024])
        if block_kind == "custom":
            img[key_addr - base:key_addr - base + 64] = bytes.fromhex(T.public_key_le)
        if block_kind == "other":
            img[0] ^= 1
        writes = []

        class Cam:
            usb = object()
            def open(self): pass
            def close(self): pass
            def read(self, addr, n):
                return bytes(img[addr - base:addr - base + n])

        def write_word(usb, addr, value):
            writes.append(addr)
            o = addr - 0x80000000 - base
            img[o:o + 2] = value.to_bytes(2, "little")
        import types
        fake = types.SimpleNamespace(write_word=write_word)
        with mock.patch.dict("sys.modules", {"gx80_policy_probe": fake}):
            rc = cammod.ram_key_apply_builtin(Cam(), T, prof, quiet_ui())
        return rc, writes, img

    def test_official_block_patched_and_verified(self):
        rc, writes, img = self.run_with_block("official")
        self.assertEqual(rc, 0)
        self.assertEqual(len(writes), 32)
        self.assertEqual(sha(bytes(img)), P13["blocks"]["key"]["custom"])

    def test_already_custom_writes_nothing(self):
        rc, writes, _ = self.run_with_block("custom")
        self.assertEqual((rc, writes), (0, []))

    def test_unexpected_block_writes_nothing(self):
        rc, writes, _ = self.run_with_block("other")
        self.assertEqual((rc, writes), (3, []))

    def make_builtin_case(self, fail_on):
        prof = copy.deepcopy(P12)
        base, key_addr = 0x10000, 0x10020
        before = bytes((i * 7 + 3) & 0xFF for i in range(1024))
        custom = bytes.fromhex(T.public_key_le)
        off = key_addr - base
        want = before[:off] + custom + before[off + 64:]
        prof["blocks"]["key"] = {"addr": hex(base), "official": sha(before), "custom": sha(want)}
        prof["ram_key"] = {"tool": "builtin", "key_addr": hex(key_addr), "block": "key"}
        img = bytearray(before)
        writes = []

        class Cam:
            usb = object()

            def __init__(self):
                self.reads = self.opened = self.closed = 0

            def open(self):
                self.opened += 1
                if fail_on == "open":
                    raise InstallerError("camera not found", EXIT_START)

            def close(self):
                self.closed += 1

            def read(self, addr, n):
                self.reads += 1
                if fail_on == "reread" and self.reads == 2:
                    raise InstallerError("USB timeout on read-back", EXIT_START)
                return bytes(img[addr - base:addr - base + n])

        def write_word(usb, addr, value):
            writes.append(addr)
            o = addr - 0x80000000 - base
            img[o:o + 2] = value.to_bytes(2, "little")
        import types
        return prof, writes, Cam(), types.SimpleNamespace(write_word=write_word)

    def test_read_back_error_after_writes_returns_1_instead_of_escaping(self):
        prof, writes, cam, fake = self.make_builtin_case("reread")
        ui = quiet_ui([])
        with mock.patch.dict("sys.modules", {"gx80_policy_probe": fake}):
            rc = cammod.ram_key_apply_builtin(cam, T, prof, ui)
        self.assertEqual(rc, 1)
        self.assertEqual(len(writes), 32)
        self.assertIn("USB error during the RAM key step", ui.out.getvalue())
        self.assertGreaterEqual(cam.closed, 1)

    def test_open_error_returns_1_instead_of_escaping(self):
        prof, writes, cam, fake = self.make_builtin_case("open")
        ui = quiet_ui([])
        with mock.patch.dict("sys.modules", {"gx80_policy_probe": fake}):
            rc = cammod.ram_key_apply_builtin(cam, T, prof, ui)
        self.assertEqual((rc, writes), (1, []))
        self.assertIn("USB error during the RAM key step", ui.out.getvalue())
        self.assertGreaterEqual(cam.closed, 1)

    def test_flow_ram_key_uses_builtin_and_returns_1_on_read_back_error(self):
        prof, writes, cam, fake = self.make_builtin_case("reread")
        ui = quiet_ui([])
        flow = Flow(T, ui, cam, RecordingRunner(ui, dry_run=False), dry_run=False)
        with mock.patch.dict("sys.modules", {"gx80_policy_probe": fake}):
            rc = flow._ram_key(prof)
        self.assertEqual(rc, 1)
        self.assertEqual(len(writes), 32)


@unittest.skipUnless(have("decrypted_v12/program.plaintext.bin", "decrypted_v13/program.plaintext.bin",
                          "dumps/gx80_mem_22m.bin", "dumps/live_data_1d00000.bin"), "images/dumps missing")
class TestEndToEndReplay(FlowBase):
    """SIMULATION: the whole guided installation where every camera read is answered from the recorded memory of
    the owner's camera (v1.2) or its synthetic v1.3 equivalent, through the real collect_facts() address logic.
    The 'flash' is simulated by swapping in the memory image of the installed firmware."""

    class ReplayCam:
        def __init__(self, fw):
            self.fw = fw
            self.mem = MemCamera(fw)
            self.prof = T.profile_by_id(fw)
            self.f = None
            self.flashes = 0

        def facts(self):
            from gx80inst.camera import collect_facts
            return collect_facts(self.mem, T)

        def simulate_flash(self, state):
            self.flashes += 1
            if state == "installed":
                self.mem = MemCamera(self.fw, installed=True)
            else:                                # keyed: official program + project key only
                m = MemCamera(self.fw)
                prog = bytearray(m.prog)
                off = int(self.prof["packages"]["key"]["recipe"][0]["offset"], 16)
                prog[off:off + 64] = bytes.fromhex(T.public_key_le)
                m.prog = bytes(prog)
                self.mem = m

    def test_replayed_install_both_versions(self):
        for fw in ("v1.2", "v1.3"):
            isolate_state()
            cam = self.ReplayCam(fw)
            order = []

            def answers(prompt):
                if "continue" in prompt or "ask whether to update" in prompt:
                    return "y"
                if "Type UPDATE" in prompt:
                    order.append(1)
                    return "UPDATE"
                if "progress bar" in prompt:
                    cam.simulate_flash("keyed" if len(order) == 1 else "installed")
                return ""
            flow, ui, _ = self.real_flow(cam, answers, ram_key_fn=lambda prof: 0)
            self.assertEqual(flow.install(), EXIT_OK, (fw, ui.out.getvalue()[-2500:]))
            self.assertEqual(cam.flashes, 2)
            self.assertIn("region: EG", ui.out.getvalue())
            self.assertTrue(flow.result_line.startswith("DONE"))


class RamCamera:
    """Replays the owner's RAM dump for the quick calibration copy (SIMULATION: dumps/gx80_mem_22m.bin)."""

    def __init__(self, fail=False, garbage=False):
        self.low = (Path(helpers_repo()) / "dumps/gx80_mem_22m.bin").read_bytes()
        self.fail, self.garbage, self.opened = fail, garbage, 0

    def open(self):
        self.opened += 1

    def close(self):
        pass

    def read(self, addr, n):
        if self.fail:
            raise InstallerError("USB timeout", EXIT_START)
        return bytes(n) if self.garbage else self.low[addr:addr + n]


def helpers_repo():
    from helpers import REPO
    return REPO


@unittest.skipUnless(have("dumps/gx80_mem_22m.bin"), "RAM dump missing")
class TestQuickBackup(FlowBase):
    def run_backup(self, cam):
        return self.run_backup_for(P12, cam)

    def run_backup_for(self, prof, cam):
        work = fresh("quickbackup")
        ui = quiet_ui([])

        class SlowCopyRunner(RecordingRunner):
            """Stands in for gx80_backup_area.py: writes what the slow copy would have saved."""
            def run(self, name, args, env_extra=None):
                rc = super().run(name, args, env_extra)
                if name == "backup":
                    Path(args[3]).parent.mkdir(parents=True, exist_ok=True)
                    Path(args[3]).write_bytes(RamCamera().low[0x49000:0x49000 + 49152])
                return rc

        runner = SlowCopyRunner(ui, dry_run=False)
        flow = Flow(T, ui, cam, runner, dry_run=False)
        flow.serial = "TESTCAM"
        with mock.patch.dict(os.environ, {"GX80_BACKUPDIR": str(work)}):
            flow.backup(prof)
        return flow, ui, runner, work / "TESTCAM"

    def test_quick_copy_matches_the_word_by_word_copy(self):
        flow, ui, runner, out = self.run_backup(RamCamera())
        data = (out / "eep_area20.bin").read_bytes()
        self.assertEqual(len(data), 49152)
        self.assertEqual(runner.history, [], "the slow script must not run when the quick copy works")
        # the 2026-11-18 word-by-word copy of the same camera (one run-time byte, 0x9f52, may differ)
        old = (helpers_repo() / "backups/eep_area20.bin")
        if old.exists():
            diff = [i for i, (a, b) in enumerate(zip(data, old.read_bytes())) if a != b]
            self.assertLessEqual(len(diff), 4, diff[:10])
        meta = json.loads((out / "eep_area20.bin.json").read_text())
        self.assertEqual(meta["bytes"], 49152)
        self.assertIn("RAM copy", meta["source"])

    def test_falls_back_to_the_slow_copy_when_the_read_fails(self):
        flow, ui, runner, out = self.run_backup(RamCamera(fail=True))
        self.assertIn("using the slow method", ui.out.getvalue())
        self.assertEqual([c[0] for c in runner.history], ["backup"], runner.history)

    def test_falls_back_when_the_data_is_not_a_calibration(self):
        flow, ui, runner, out = self.run_backup(RamCamera(garbage=True))
        self.assertIn("does not look like the camera's calibration", ui.out.getvalue())
        self.assertTrue(runner.history)

    def test_v13_uses_the_same_address_and_is_guarded_by_the_identity_check(self):
        self.assertEqual(P13["calibration_ram"]["addr"], P12["calibration_ram"]["addr"])
        self.assertEqual(P13["calibration_ram"]["len"], 49152)
        # not yet read on a 1.3 camera: bytes that are not a calibration must fall back to the slow copy
        flow, ui, runner, out = self.run_backup_for(P13, RamCamera(garbage=True))
        self.assertIn("does not look like the camera's calibration", ui.out.getvalue())
        self.assertEqual([c[0] for c in runner.history], ["backup"])


class PickingUI:
    """A native-app style UI for the card question: scripted answers to `screen` and `select`."""

    def __init__(self, picks):
        self.picks, self.selects, self.said, self.screens = list(picks), [], [], []
        from gx80inst.ui import UI
        self.base = UI(None, out=__import__("io").StringIO())

    def screen(self, **kw):
        self.screens.append(kw.get("key"))
        return "primary"

    def select(self, **kw):
        self.selects.append(kw)
        return self.picks.pop(0)

    def working(self, *a, **k):
        pass

    def say(self, msg=""):
        self.said.append(msg)

    def log(self, *a):
        pass

    def __getattr__(self, name):
        return getattr(self.base, name)


class TestCardPick(FlowBase):
    def make(self, name):
        base = fresh("cardpick") / name
        (base / "DCIM").mkdir(parents=True)
        (base / "DCIM" / "P1000001.JPG").write_bytes(b"x")
        return base

    def flow(self, ui, finder):
        return Flow(T, ui, FakeCamera(T, "stock"), RecordingRunner(ui, dry_run=False), dry_run=False,
                    card_finder=finder)

    def test_a_single_card_is_still_chosen_by_the_user(self):
        sd = self.make("LUMIX")
        ui = PickingUI([0])
        got = self.flow(ui, lambda: [sd])._find_card()
        self.assertEqual(got, sd)
        self.assertEqual(len(ui.selects), 1, "even one card must be picked from the list")
        self.assertEqual(len(ui.selects[0]["options"]), 1)
        self.assertEqual(ui.selects[0]["button"], "Use this card")

    def test_the_chosen_entry_is_the_one_returned(self):
        a, b = self.make("A"), self.make("B")
        ui = PickingUI([1])
        self.assertEqual(self.flow(ui, lambda: [a, b])._find_card(), b)

    def test_refresh_reads_the_list_again(self):
        a, b = self.make("A"), self.make("B")
        calls = []

        def finder():
            calls.append(1)
            return [a] if len(calls) == 1 else [a, b]

        ui = PickingUI([None, 1])            # first "Refresh the list", then the second entry of the new list
        self.assertEqual(self.flow(ui, finder)._find_card(), b)
        self.assertEqual([len(x["options"]) for x in ui.selects], [1, 2])

    def test_nothing_suitable_shows_the_missing_card_screen(self):
        ui = PickingUI([])
        f = self.flow(ui, lambda: [])
        with self.assertRaises(InstallerError):
            f._find_card()
        self.assertIn("card-missing", ui.screens)
        self.assertEqual(ui.selects, [])


class TestLoaderRepair(FlowBase):
    """The camera's SD loader test fails although the firmware is installed (the file on the card was not really
    there): the installer repairs the card and tests again, instead of stopping."""
    BROKEN = (0x8000000F, 0, 0, 1, 0)

    def setUp(self):
        super().setUp()
        self.calls = []

    def flow_for(self, cam, answers=None):
        order = []
        flow, ui, runner = self.real_flow(cam, answers or self.happy(cam, order), ram_key_fn=lambda prof: 0)

        def card(prof, purpose):
            self.calls.append(purpose)
            if purpose == "loader-test" and not self.repair_fails:
                cam.f.loader_status = self.good
        flow.prepare_card = card
        return flow, ui

    repair_fails = False

    def make_cam(self, scenario):
        cam = FakeCamera(T, scenario)
        e = cam.prof["test_payload"]["expect"]
        self.good = (e["open_rc"], e["bytes_read"], int(e["ret"], 16), e["min_tries"], int(e["cell"], 16))
        return cam

    def test_a_failed_loader_test_after_update_2_is_repaired_not_fatal(self):
        cam = self.make_cam("stock")
        real = cam.simulate_flash

        def flash(target):
            real(target)
            if target == "installed":
                cam.f.loader_status = self.BROKEN
        cam.simulate_flash = flash
        flow, ui = self.flow_for(cam)
        self.assertEqual(flow.install(), EXIT_OK, ui.out.getvalue()[-1800:])
        self.assertEqual(self.calls.count("loader-test"), 1)
        self.assertLess(self.calls.index("loader-test"), self.calls.index("final"))
        self.assertIn("loader test has not passed yet", ui.out.getvalue())
        self.assertTrue(flow.result_line.startswith("DONE"))

    def test_an_installed_camera_with_a_broken_loader_is_repaired(self):
        cam = self.make_cam("installed")
        cam.f.loader_status = self.BROKEN
        flow, ui = self.flow_for(cam, lambda p: "y")
        self.assertEqual(flow.install(), EXIT_OK, ui.out.getvalue()[-1800:])
        self.assertEqual(self.calls, ["loader-test", "final"])
        self.assertIn("Switch the camera off", ui.out.getvalue(), "the camera is restarted to test again")

    def test_an_installed_camera_that_is_fine_only_gets_the_final_card_step(self):
        cam = self.make_cam("installed")
        flow, ui = self.flow_for(cam, lambda p: "y")
        self.assertEqual(flow.install(), EXIT_OK, ui.out.getvalue()[-1800:])
        self.assertEqual(self.calls, ["final"], "nothing to repair, nothing to flash")
        self.assertNotIn("Switch the camera off", ui.out.getvalue(), "no restart is needed")
        self.assertNotIn("UPDATE", ui.out.getvalue().split("already installed")[1])

    def test_when_the_repair_does_not_help_the_installation_stops_with_a_reason(self):
        cam = self.make_cam("installed")
        cam.f.loader_status = self.BROKEN
        self.repair_fails = True
        flow, ui = self.flow_for(cam, lambda p: "y")
        with self.assertRaises(InstallerError) as cm:
            flow.install()
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertEqual(self.calls, ["loader-test"], "the final card step must not run on a failed check")


class TestUninstall(FlowBase):
    """Remove NOVA / back to Panasonic firmware. One flash of the project-signed 'identical' package (the project
    key is already in flash, so no RAM key), then the camera reads as stock."""

    def answers(self, cam, order):
        def a(prompt):
            if "Remove NOVA and go back" in prompt or "ask whether to update" in prompt or "Try again" in prompt:
                return "y"
            if "Type UPDATE" in prompt:
                order.append("UPDATE")
                return "UPDATE"
            if "what you see" in prompt.lower():         # after the bar: report the camera restarted
                cam.simulate_flash("stock"); order.append("flash"); return "ok"
            return ""
        return a

    def flow_for(self, cam, answers=None):
        ui = quiet_ui(answers or (lambda p: "y"))
        runner = RecordingRunner(ui, dry_run=False, rc=0)
        flow = Flow(T, ui, cam, runner, dry_run=False, skip_backup=True, mode="uninstall")
        self.prep = []
        flow.prepare_card = lambda prof, purpose: (self.prep.append(purpose), ui.say(f"(card {purpose})"))[1]
        return flow, ui

    def test_removes_nova_from_an_installed_camera(self):
        from gx80inst.package import package_path
        if not package_path(P12, P12["restore_package"]).is_file():
            self.skipTest("the restore package is not built in this checkout (needs Panasonic's firmware)")
        cam = FakeCamera(T, "installed")
        order = []
        flow, ui = self.flow_for(cam, lambda p: self.answers(cam, order)(p))
        code = flow.uninstall()
        self.assertEqual(code, EXIT_OK, ui.out.getvalue()[-1200:])
        self.assertEqual(self.prep, ["restore", "cleanup"], "restore package, then move it to GX80HOLD")
        self.assertIn("back to Panasonic firmware", flow.result_line)
        self.assertEqual(cam.f.blocks["key"], cam.prof["blocks"]["key"]["official"], "official key back in flash")

    def test_remove_nova_uses_the_model_card_file_name(self):
        from gx80inst import flow as flowmod
        for fw, model, want in (("v1.2", "DMC-GX85", "GX85_V12.bin"),
                                ("v1.3", "DMC-GX7MK2", "GX7M2V13.bin")):
            cam = FakeCamera(T, f"installed,fw={fw},model={model}")
            order = []
            flow, ui = self.flow_for(cam, lambda p, cam=cam, order=order: self.answers(cam, order)(p))
            seen = []
            flow.prepare_card = lambda prof, purpose, seen=seen: (seen.append((purpose, prof["card_name"])),
                                                                    ui.say(f"(card {purpose})"))[1]
            with mock.patch.object(flowmod, "package_path", lambda prof, name: Path("unused-package")), \
                    mock.patch.object(flowmod, "verify_package", lambda *a: {"ok": True}), \
                    mock.patch.object(flow, "build_missing", lambda prof, name: None):
                code = flow.uninstall()
            self.assertEqual(code, EXIT_OK, (fw, model, ui.out.getvalue()[-1800:]))
            self.assertEqual(seen, [("restore", want), ("cleanup", want)], (fw, model))

    def test_removing_on_a_stock_camera_is_a_no_op(self):
        cam = FakeCamera(T, "stock")
        flow, ui = self.flow_for(cam)
        flow.uninstall()
        self.assertEqual(self.prep, [], "nothing is written to a stock camera")
        self.assertIn("already has Panasonic", flow.result_line)

    def test_an_unusable_camera_is_refused(self):
        cam = FakeCamera(T, "modified")          # a camera the installer cannot positively identify
        flow, ui = self.flow_for(cam)
        code = flow.uninstall()
        self.assertNotEqual(code, EXIT_OK)
        self.assertEqual(self.prep, [], "nothing is written to a camera that is not a known NOVA state")

    def test_run_wizard_dispatches_on_mode(self):
        cam = FakeCamera(T, "stock")
        ui = quiet_ui([])
        flow = Flow(T, ui, cam, RecordingRunner(ui, dry_run=False), dry_run=False, mode="uninstall")
        seen = []
        flow.uninstall = lambda: seen.append("uninstall") or EXIT_OK
        flow.install = lambda: seen.append("install") or EXIT_OK
        flow.run_wizard()
        self.assertEqual(seen, ["uninstall"])
        flow.mode = "install"
        flow.run_wizard()
        self.assertEqual(seen, ["uninstall", "install"])


class TestMissingPackage(FlowBase):
    def test_missing_package_on_a_computer_that_cannot_build(self):
        from gx80inst import flow as flowmod, package as pkg
        cam = FakeCamera(T, "stock,fw=v1.3")
        flow, ui, _ = self.real_flow(cam, [])
        missing = fresh("missingpackage") / "key.bin"
        with mock.patch.object(flowmod, "package_path", lambda *a: missing), \
                mock.patch.object(pkg, "rebuild_prerequisites", lambda: ["a Linux computer"]):
            with self.assertRaises(InstallerError) as cm:
                flow.build_missing(P13, "key")
        self.assertIn("download the complete installer", str(cm.exception))

    def _damaged_case(self, good=b"rebuilt package bytes", mismatch=False):
        from gx80inst import flow as flowmod, package as pkgmod
        work = fresh("missingpkg")
        out = work / "key.bin"
        out.write_bytes(b"damaged")
        prof = copy.deepcopy(P12)
        prof["packages"]["key"]["file"] = str(out)
        prof["packages"]["key"]["sha256"] = hashlib.sha256(good).hexdigest()
        ui = quiet_ui([])
        flow = Flow(T, ui, FakeCamera(T, "stock"), RecordingRunner(ui, dry_run=False), dry_run=False)
        calls = []

        def verify(t, p, n):
            if out.read_bytes() != good:
                raise InstallerError(f"package {out.name} failed verification: SHA-256 differs", EXIT_VERIFY)
            return {"ok": True}

        def build(t, p, n, target, runner, ui_, official=None, keep=False):
            calls.append((n, str(target)))
            data = b"a different build" if mismatch else good
            pkgmod.atomic_write_bytes(target, data)
            return hashlib.sha256(data).hexdigest()

        patches = [mock.patch.object(flowmod, "verify_package", verify),
                   mock.patch.object(pkgmod, "rebuild_prerequisites", lambda: []),
                   mock.patch.object(pkgmod, "build_package", build),
                   mock.patch.object(flow, "_official_file", lambda p: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return flow, ui, out, calls

    def test_damaged_existing_package_is_deleted_and_rebuilt(self):
        flow, ui, out, calls = self._damaged_case()
        flow.build_missing(self._prof(out, b"rebuilt package bytes"), "key")
        self.assertEqual(len(calls), 1)
        self.assertEqual(out.read_bytes(), b"rebuilt package bytes")
        self.assertIn("failed its check", ui.out.getvalue())

    def test_rebuild_that_differs_from_expected_is_deleted_and_refused(self):
        flow, ui, out, calls = self._damaged_case(mismatch=True)
        with self.assertRaises(InstallerError) as cm:
            flow.build_missing(self._prof(out, b"rebuilt package bytes"), "key")
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertFalse(out.exists())
        self.assertEqual(len(calls), 1)

    @staticmethod
    def _prof(out, good):
        prof = copy.deepcopy(P12)
        prof["packages"]["key"]["file"] = str(out)
        prof["packages"]["key"]["sha256"] = hashlib.sha256(good).hexdigest()
        return prof


class TestBackupValidation(unittest.TestCase):
    """The calibration backup: an existing copy is trusted only when the .bin still matches the sidecar SHA-256."""

    @staticmethod
    def calibration():
        data = bytearray((i * 37 + 11) & 0xFF for i in range(49152))
        data[0xBD40:0xBD40 + 32] = b"Panasonic".ljust(32, b"\0")
        data[0xBD40 + 32:0xBD40 + 48] = b"DMC-GX80".ljust(16, b"\0")
        return bytes(data)

    class Cam:
        def __init__(self, data, fail=False):
            self.data, self.opened, self.closed, self.fail = data, 0, 0, fail

        def open(self):
            self.opened += 1

        def close(self):
            self.closed += 1

        def read(self, addr, n):
            assert addr == 0x49000, hex(addr)
            if self.fail:
                raise InstallerError("USB timeout", EXIT_START)
            return self.data[:n]

    def run_backup(self, cam, work):
        ui = quiet_ui([])
        flow = Flow(T, ui, cam, RecordingRunner(ui, dry_run=False), dry_run=False)
        flow.serial = "TESTCAM"
        with mock.patch.dict(os.environ, {"GX80_BACKUPDIR": str(work)}):
            flow.backup(P12)
        return flow, ui

    def test_quick_copy_writes_both_files_atomically(self):
        work = fresh("backupval")
        data = self.calibration()
        cam = self.Cam(data)
        flow, ui = self.run_backup(cam, work)
        out = work / "TESTCAM"
        self.assertEqual((out / "eep_area20.bin").read_bytes(), data)
        meta = json.loads((out / "eep_area20.bin.json").read_text())
        self.assertEqual(meta["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["eep_area20.bin", "eep_area20.bin.json"])
        self.assertEqual(cam.opened, 1)
        _, ui2 = self.run_backup(cam, work)
        self.assertEqual(cam.opened, 1, "a valid existing copy must be reused")
        self.assertIn("already exists", ui2.out.getvalue())

    def test_missing_or_damaged_bin_redoes_the_backup(self):
        work = fresh("backupval")
        data = self.calibration()
        cam = self.Cam(data)
        self.run_backup(cam, work)
        out = work / "TESTCAM"
        (out / "eep_area20.bin").unlink()
        _, ui = self.run_backup(cam, work)
        self.assertEqual(cam.opened, 2)
        self.assertTrue((out / "eep_area20.bin").is_file())
        self.assertIn("incomplete or damaged", ui.out.getvalue())
        (out / "eep_area20.bin").write_bytes(b"corrupted")
        _, ui = self.run_backup(cam, work)
        self.assertEqual(cam.opened, 3)
        self.assertEqual((out / "eep_area20.bin").read_bytes(), data)
        self.assertEqual(json.loads((out / "eep_area20.bin.json").read_text())["sha256"],
                         hashlib.sha256(data).hexdigest())
        self.assertIn("incomplete or damaged", ui.out.getvalue())

    def test_write_error_becomes_a_clear_installer_error(self):
        work = fresh("backupval")
        cam = self.Cam(self.calibration())
        ui = quiet_ui([])
        flow = Flow(T, ui, cam, RecordingRunner(ui, dry_run=False), dry_run=False)
        flow.serial = "TESTCAM"
        with mock.patch.dict(os.environ, {"GX80_BACKUPDIR": str(work)}), \
                mock.patch("gx80inst.flow.atomic_write_bytes", side_effect=OSError("disk full")):
            with self.assertRaises(InstallerError) as cm:
                flow.backup(P12)
        self.assertEqual(cm.exception.code, EXIT_WRITE)
        self.assertIn("could not be saved", str(cm.exception))
        self.assertFalse((work / "TESTCAM" / "eep_area20.bin").exists())

    def test_zero_full_size_copy_with_matching_sidecar_is_rebuilt(self):
        work = fresh("backupval")
        data = self.calibration()
        cam = self.Cam(data)
        bdir = work / "TESTCAM"
        bdir.mkdir(parents=True)
        zero = b"\0" * 49152
        (bdir / "eep_area20.bin").write_bytes(zero)
        (bdir / "eep_area20.bin.json").write_text(json.dumps({
            "sha256": hashlib.sha256(zero).hexdigest(), "bytes": len(zero)}))
        flow, ui = self.run_backup(cam, work)
        self.assertEqual(cam.opened, 1)
        self.assertEqual((bdir / "eep_area20.bin").read_bytes(), data)
        self.assertEqual(json.loads((bdir / "eep_area20.bin.json").read_text())["sha256"],
                         hashlib.sha256(data).hexdigest())
        self.assertIn("incomplete or damaged", ui.out.getvalue())

    def _slow_backup(self, work, write_result):
        cam = self.Cam(self.calibration(), fail=True)   # no quick RAM copy: use the slow word-by-word path
        ui = quiet_ui([])
        seen = []

        class SlowRunner(RecordingRunner):
            def run(self, name, args, env_extra=None):
                rc = super().run(name, args, env_extra)
                if name == "backup":
                    seen.append(args)
                    write_result(Path(args[3]))
                return rc

        flow = Flow(T, ui, cam, SlowRunner(ui, dry_run=False), dry_run=False)
        flow.serial = "TESTCAM"
        return flow, ui, seen

    def test_damaged_full_size_copy_is_removed_before_slow_resume(self):
        work = fresh("backupval")
        data = self.calibration()
        bdir = work / "TESTCAM"
        bdir.mkdir(parents=True)
        (bdir / "eep_area20.bin").write_bytes(b"\0" * 49152)
        (bdir / "eep_area20.bin.json").write_text('{"sha256": "' + "0" * 64 + '"}')
        seen = []

        def write_good(out):
            self.assertFalse(out.exists(), "a damaged full-size copy must not be passed to --resume")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            out.with_suffix(".bin.json").write_text(json.dumps({
                "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}))

        flow, ui, seen = self._slow_backup(work, write_good)
        with mock.patch.dict(os.environ, {"GX80_BACKUPDIR": str(work)}):
            flow.backup(P12)
        self.assertEqual(len(seen), 1)
        self.assertIn("--resume", seen[0])
        self.assertEqual((bdir / "eep_area20.bin").read_bytes(), data)

    def test_slow_backup_result_is_validated_before_acceptance(self):
        data = self.calibration()
        cases = {
            "zero": lambda out: (out.write_bytes(b"\0" * 49152), out.with_suffix(".bin.json").write_text(
                json.dumps({"sha256": hashlib.sha256(b"\0" * 49152).hexdigest(), "bytes": 49152}))),
            "short": lambda out: (out.write_bytes(data[:100]), out.with_suffix(".bin.json").write_text(
                json.dumps({"sha256": hashlib.sha256(data[:100]).hexdigest(), "bytes": 100}))),
            "no-sidecar": lambda out: out.write_bytes(data),
            "wrong-sidecar": lambda out: (out.write_bytes(data), out.with_suffix(".bin.json").write_text(
                json.dumps({"sha256": "0" * 64, "bytes": 49152}))),
        }
        for name, write_result in cases.items():
            with self.subTest(case=name):
                work = fresh("backupval_" + name)
                flow, ui, _ = self._slow_backup(work, write_result)
                with mock.patch.dict(os.environ, {"GX80_BACKUPDIR": str(work)}):
                    with self.assertRaises(InstallerError) as cm:
                        flow.backup(P12)
                self.assertEqual(cm.exception.code, EXIT_VERIFY, name)
                if name == "no-sidecar":
                    self.assertIn("could not be read back", str(cm.exception))
                else:
                    self.assertIn("not accepted", str(cm.exception))


class TestDemoHasNoState(FlowBase):
    def test_demo_flow_creates_no_progress_or_state(self):
        isolate_state()
        ui = quiet_ui([])
        flow = Flow(T, ui, FakeCamera(T, "stock"), RecordingRunner(ui, True), demo=True)
        self.assertIsNone(flow.progress)
        flow._step("demo step")
        flow._save("demo step done", done=True)
        self.assertFalse((state_dir() / "progress.json").exists())
        self.assertFalse((state_dir() / "installer.lock").exists())


if __name__ == "__main__":
    unittest.main()
