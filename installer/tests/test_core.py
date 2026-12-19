"""Target data, packages (both firmware versions), the v1.3 derivation, and the decision for every region/model."""
import hashlib
import json
import os
import struct
import unittest
import zipfile
import zlib
from unittest import mock

from helpers import (P12, P13, REPO, T, MemCamera, ScriptRunner, fresh, have, isolate_state, pkgmod, quiet_ui,
                     thumb_bl, paths)
from gx80inst import EXIT_OK, EXIT_REFUSED, EXIT_VERIFY, InstallerError
from gx80inst.camera import FakeCamera, collect_facts
from gx80inst.targets import Targets, decide

isolate_state()
PROFS = (P12, P13)


class TestTargetData(unittest.TestCase):
    def test_both_versions_supported(self):
        self.assertEqual(sorted(f["id"] for f in T.data["firmware"]), ["v1.2", "v1.3"])
        self.assertEqual(T.profile(0x0120)["id"], "v1.2")
        self.assertEqual(T.profile(0x0130)["id"], "v1.3")

    def test_bad_data_rejected(self):
        bad = json.loads(paths.targets_file().read_text())
        bad["firmware"][1]["routes"]["tested"]["packages"].append("nope")
        with self.assertRaises(InstallerError):
            Targets(bad)
        bad = json.loads(paths.targets_file().read_text())
        bad["firmware"][1]["version_word"] = "0x0120"
        with self.assertRaises(InstallerError):
            Targets(bad)

    def test_header_bump_per_version(self):
        for prof, old in ((P12, 0x20), (P13, 0x30)):
            data = bytearray(0x300)
            data[0x1c] = data[0x2bc] = old
            pkgmod.bump_header(prof, data)
            self.assertEqual((data[0x1c], data[0x2bc]), (old + 1, old + 1))
            with self.assertRaises(InstallerError):
                pkgmod.bump_header(prof, data)

    def test_recipe_v12_matches_flashed_report(self):
        if not (REPO / "candidates/gx80_v12_loader6_v121_report.json").exists():
            self.skipTest("research artefact not in this checkout: candidates/gx80_v12_loader6_v121_report.json")
        rep = json.loads((REPO / "candidates/gx80_v12_loader6_v121_report.json").read_text())
        want = sorted((hex(int(o, 16)), v) for o, v in rep["patches"]["program"])
        got = sorted((hex(off), b.hex()) for comp, items in pkgmod.recipe_patches(T, P12, "loader6").items()
                     for off, b in items)
        self.assertEqual(got, want)

    def test_v13_key_offset_and_descriptor_data(self):
        self.assertEqual(P13["packages"]["key"]["recipe"][0]["offset"], "0x63b9d2")
        self.assertEqual(P13["ram_key"]["key_addr"], "0x65b9d2")
        self.assertEqual(P13["ram_key"]["tool"], "builtin")


class TestV13LoaderStub(unittest.TestCase):
    """The v1.3 stub: same code and literals as v1.2; only the six branch targets and the hook site move."""
    V12 = json.loads((REPO / "loader/loader_v6_final.json").read_text())
    V13 = json.loads((REPO / "dist/fw13/loader_v6_v13.json").read_text())
    EXPECT = {0x31777c: 0x317850, 0x317888: 0x31795c, 0x31787a: 0x31794e, 0x43413c: 0x43423c, 0x434250: 0x434350,
              0x1a77e6: 0x1a7862}   # port13/fwreloc.py, all 'high' (dist/fw13/analysis_v13.json)

    def test_branch_targets_relocated(self):
        b12, b13 = bytes.fromhex(self.V12["blob"]), bytes.fromhex(self.V13["blob"])
        for off in (0x16, 0x26, 0x30, 0x44, 0x48, 0x5c):
            t12, t13 = thumb_bl(b12, off, 0x3f000), thumb_bl(b13, off, 0x3f000)
            self.assertEqual(self.EXPECT[t12], t13, hex(off))

    def test_only_branch_bytes_differ(self):
        b12, b13 = bytes.fromhex(self.V12["blob"]), bytes.fromhex(self.V13["blob"])
        diff = [i for i in range(len(b12)) if b12[i] != b13[i]]
        self.assertTrue(all(any(o <= i < o + 4 for o in (0x16, 0x26, 0x30, 0x44, 0x48, 0x5c)) for i in diff))
        self.assertEqual(len(b12), len(b13))

    def test_hook(self):
        hk = self.V13["hooks"][0]
        self.assertEqual(hk["addr"], "0x1a7f5c")
        self.assertEqual(thumb_bl(bytes.fromhex(hk["new"]), 0, 0x1a7f5c), 0x3f000)
        self.assertEqual(thumb_bl(bytes.fromhex(hk["old"]), 0, 0x1a7f5c), 0x1a7862)

    @unittest.skipUnless(have("decrypted_v13/program.plaintext.bin"), "decrypted v1.3 missing")
    def test_hook_site_and_free_area_in_v13_image(self):
        p = (REPO / "decrypted_v13/program.plaintext.bin").read_bytes()
        self.assertEqual(p[0x1a7f5c - 0x20000:0x1a7f60 - 0x20000].hex(), self.V13["hooks"][0]["old"])
        self.assertEqual(set(p[0x3cac8 - 0x20000:0x40000 - 0x20000]), {0xff})     # same padding as v1.2

    def test_package_diff_is_exactly_the_intended_bytes(self):
        if not (REPO / "dist/fw13/diff_loader6_vs_official.json").exists():
            self.skipTest("research artefact not in this checkout: dist/fw13/diff_loader6_vs_official.json")
        rep = json.loads((REPO / "dist/fw13/diff_loader6_vs_official.json").read_text())
        changed = {k: v["diff_runs"] for k, v in rep["components"].items() if not v["identical"]}
        self.assertEqual(changed, {"program": [["0x1f000", "0x1f07b", 124], ["0x1f100", "0x1f11f", 32],
                                               ["0x187f5c", "0x187f5f", 4], ["0x63b9d2", "0x63ba11", 64]]})
        self.assertEqual(rep["header_and_directory"], [["0x1c", "0x1c", 1], ["0x40", "0x43", 4],
                                                       ["0x220", "0x25f", 64], ["0x2bc", "0x2bc", 1],
                                                       ["0x41c", "0x43b", 32]])

    def test_analysis_found_no_problem(self):
        if not (REPO / "dist/fw13/analysis_v13.json").exists():
            self.skipTest("research artefact not in this checkout: dist/fw13/analysis_v13.json")
        a = json.loads((REPO / "dist/fw13/analysis_v13.json").read_text())
        self.assertEqual(a["problems"], [])
        self.assertTrue(all(r["unmapped"] == 0 and r["genuine_changes"] == 0 for r in a["update_path"]))
        self.assertTrue(a["official_key_same_in_v13"])
        self.assertEqual(a["emulation"]["project v1.3 package, official key"]["result"], "0x80000066")
        self.assertEqual(a["emulation"]["project v1.3 package, project key (RAM key or keyed flash)"]["result"], "0x0")
        self.assertEqual(a["emulation"]["official v1.3 package, official key"]["result"], "0x0")


@unittest.skipUnless(have("candidates/gx80_v12_loader6_v121_signed.bin", "dist/fw13/gx80_v13_loader6_v131_signed.bin"),
                     "package files missing")
class TestPackages(unittest.TestCase):
    def test_all_packages_verify(self):
        for prof in PROFS:
            for name in prof["packages"]:
                info = pkgmod.verify_package(T, prof, name)
                self.assertEqual(info["header_version"], "0x0121" if prof is P12 else "0x0131")

    def test_installed_v12_package_is_the_owners(self):
        self.assertEqual(P12["packages"]["loader6"]["sha256"][:8], "6c3448bf")

    def test_corruption_detected(self):
        for prof in PROFS:
            data = bytearray((REPO / prof["packages"]["loader6"]["file"]).read_bytes())
            data[0x100000] ^= 1
            with self.assertRaises(InstallerError) as cm:
                pkgmod.verify_package(T, prof, "loader6", bytes(data))
            self.assertEqual(cm.exception.code, EXIT_VERIFY)

    def test_foreign_signature_rejected(self):
        data = bytearray((REPO / P13["packages"]["key"]["file"]).read_bytes())
        data[0x220] ^= 1
        struct.pack_into("<I", data, 0x40, zlib.crc32(bytes(data[0x200:])) & 0xFFFFFFFF)
        p = json.loads(json.dumps(P13))
        p["packages"]["key"]["sha256"] = hashlib.sha256(data).hexdigest()
        with self.assertRaises(InstallerError) as cm:
            pkgmod.verify_package(T, p, "key", bytes(data))
        self.assertIn("signature", str(cm.exception))


class TestOfficialFile(unittest.TestCase):
    def setUp(self):
        # Tests with synthetic search paths must not be overridden by a host GX80_OFFICIAL_* variable.
        p = mock.patch.dict(os.environ, {"GX80_OFFICIAL_V12": "", "GX80_OFFICIAL_V13": ""})
        p.start()
        self.addCleanup(p.stop)

    def test_missing_official_file_explains_what_to_download(self):
        p = json.loads(json.dumps(P13))
        p["official_package"]["search"] = ["tmp/dist_work/tests/nowhere/GX80_V13.bin"]
        with self.assertRaises(InstallerError) as cm:
            pkgmod.find_official(p)
        msg = str(cm.exception)
        for s in ("GX80_V13.bin", "GX85_V13.bin", "GX7M2V13.bin", "firmware", "75681792",
                  P13["official_package"]["sha256"], "panasonic"):
            self.assertIn(s, msg)

    def test_official_file_for_another_body_is_accepted(self):
        work = fresh("officialbodies")
        fwdir = work / "firmware"
        fwdir.mkdir()
        data = b"same official image for every body" * 100
        p = json.loads(json.dumps(P13))
        p["official_package"].update(size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                                     search=[str(fwdir / "GX80_V13.zip")])
        with zipfile.ZipFile(fwdir / "GX85_V13.zip", "w") as zf:
            zf.writestr("GX85_V13.bin", data)
        self.assertEqual(pkgmod.find_official(p).read_bytes(), data)      # found under the GX85 zip name
        (fwdir / "GX7M2V13.bin").write_bytes(data)
        self.assertEqual(pkgmod.find_official(p, str(fwdir / "GX7M2V13.bin")).read_bytes(), data)
        self.assertEqual(set(pkgmod.official_names(p)), {"GX80_V13.bin", "GX85_V13.bin", "GX7M2V13.bin"})

    def test_official_candidates_prefer_the_detected_models_file(self):
        work = fresh("officialorder")
        fwdir = work / "firmware"
        for card, want in (("GX80_V13.bin", "GX80_V13.zip"), ("GX85_V13.bin", "GX85_V13.zip"),
                           ("GX7M2V13.bin", "GX7M2V13.zip")):
            p = json.loads(json.dumps(P13))
            p["card_name"] = card
            p["official_package"]["search"] = [str(fwdir / "first" / "GX80_V13.zip"),
                                               str(fwdir / "second" / "GX80_V13.zip")]
            got = [c for c in pkgmod.official_candidates(p) if c.parent.parent == fwdir]
            names = [f"{c.parent.name}/{c.name}" for c in got]
            self.assertEqual(names[:2], [f"first/{want}", f"second/{want}"], (card, names))
            self.assertEqual(len(names), 6)

    def test_official_zip_selected_and_unpacked_for_detected_model(self):
        work = fresh("officialpick")
        fwdir = work / "firmware"
        fwdir.mkdir()
        images = {}
        for stem in ("GX80_V13", "GX85_V13", "GX7M2V13"):
            data = (stem + " official image ").encode() * 100
            images[stem] = data
            with zipfile.ZipFile(fwdir / f"{stem}.zip", "w") as zf:
                zf.writestr(f"{stem}.bin", data)
        for stem in ("GX80_V13", "GX85_V13", "GX7M2V13"):
            p = json.loads(json.dumps(P13))
            p["card_name"] = f"{stem}.bin"
            p["official_package"].update(size=len(images[stem]), sha256=hashlib.sha256(images[stem]).hexdigest(),
                                         search=[str(fwdir / "GX80_V13.zip")])
            p["official_package"].pop("zip_sha256", None)      # synthetic archive, not Panasonic's canonical one
            got = pkgmod.find_official(p)
            self.assertEqual(got.name, f"{stem}.bin")
            self.assertEqual(got.read_bytes(), images[stem])

    @unittest.skipUnless(all(have(f"firmware/{n}") for n in                             ("GX80_V13.zip", "GX85_V13.zip", "GX7M2V13.zip")),
                         "downloaded Panasonic firmware files missing")
    def test_downloaded_official_files_match_each_detected_model(self):
        for card in ("GX80_V13.bin", "GX85_V13.bin", "GX7M2V13.bin"):
            p = json.loads(json.dumps(P13))
            p["card_name"] = card
            got = pkgmod.find_official(p)
            self.assertEqual(got.name, card)
            self.assertEqual(pkgmod.sha_file(got), P13["official_package"]["sha256"])

    @unittest.skipUnless(have("firmware/GX80_V13.zip"), "official v1.3 zip missing")
    def test_official_zip_accepted(self):
        p = json.loads(json.dumps(P13))
        p["official_package"]["search"] = ["firmware/GX80_V13.zip"]
        self.assertEqual(pkgmod.sha_file(pkgmod.find_official(p)), P13["official_package"]["sha256"])

    def test_wrong_file_rejected(self):
        bad = paths.work_dir() / "tests" / "GX80_V13.bin"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_bytes(b"not firmware")
        p = json.loads(json.dumps(P13))
        p["official_package"]["search"] = [str(bad)]
        with self.assertRaises(InstallerError) as cm:
            pkgmod.find_official(p)
        self.assertEqual(cm.exception.code, EXIT_VERIFY)


class TestKeyGuard(unittest.TestCase):
    def test_missing_key_is_never_created(self):
        d = json.loads(paths.targets_file().read_text())
        d["project_key"]["path"] = "tmp/dist_work/tests/no_such_key.json"
        p = REPO / d["project_key"]["path"]
        p.unlink(missing_ok=True)
        with self.assertRaises(InstallerError):
            pkgmod.check_project_key(Targets(d))
        self.assertFalse(p.exists())

    @unittest.skipUnless(have("keys/gx80_custom_p256.json"), "project key missing")
    def test_project_key_matches_camera(self):
        self.assertTrue(pkgmod.check_project_key(T).is_file())


@unittest.skipUnless(not pkgmod.rebuild_prerequisites() and have("keys/gx80_custom_p256.json"),
                     "rebuild toolchain (maintainer, Linux) not available")
class TestRebuildSelfTest(unittest.TestCase):
    def test_rebuild_is_bit_identical_both_versions(self):
        for prof in PROFS:
            try:
                pkgmod.find_official(prof)
            except InstallerError:
                self.skipTest(f"official file for {prof['id']} not available")
            ui = quiet_ui()
            ok = pkgmod.rebuild_selftest(T, prof, list(prof["packages"]), ScriptRunner(ui, False), ui)
            self.assertTrue(ok, ui.out.getvalue()[-2000:])


KNOWN = {int(k, 16): v for k, v in P12["areas"]["known"].items()}
UNNAMED = [0x10d, 0x114, 0x117, 0x118, 0x119, 0x120, 0x121]    # handled by the firmware, no name (HIDDEN section 5)


class TestDecisionRegionsModels(unittest.TestCase):
    def test_every_named_region_accepted_on_both_versions(self):
        for fw in ("v1.2", "v1.3"):
            for code, info in KNOWN.items():
                model = {"GX85": "DMC-GX85", "GX7MK2": "DMC-GX7MK2"}.get(info["model"], "DMC-GX80")
                for retail in ("", ",retail"):
                    d = decide(T, FakeCamera(T, f"stock,fw={fw},area={code:#x},model={model}{retail}").facts())
                    self.assertTrue(d.supported, (fw, hex(code), d.reasons))
                    self.assertEqual(d.area_tested, code == 0x102)
                    self.assertEqual(d.unrestricted, retail == "")

    def test_unnamed_region_codes_refused(self):
        for code in UNNAMED + [0x000, 0xfff]:
            d = decide(T, FakeCamera(T, f"stock,area={code:#x}").facts())
            self.assertFalse(d.supported, hex(code))
            self.assertEqual(d.exit_code, EXIT_REFUSED)

    def test_model_names(self):
        for m in ("DMC-GX80", "DMC-GX85", "DMC-GX7MK2"):
            self.assertTrue(decide(T, FakeCamera(T, f"stock,model={m}").facts()).supported, m)
        for m in ("DMC-GX9", "DC-GX9", "DMC-GX8", "DMC-GM5", ""):
            d = decide(T, FakeCamera(T, f"stock,model={m}").facts())
            self.assertFalse(d.supported, m)
            self.assertEqual(d.exit_code, EXIT_REFUSED)

    def test_versions(self):
        self.assertEqual(decide(T, FakeCamera(T, "stock,fw=v1.3").facts()).profile["id"], "v1.3")
        for v in (0x0100, 0x0110, 0x0140, 0x0121, 0xffff):
            d = decide(T, FakeCamera(T, f"version={v:#06x}").facts())
            self.assertEqual(d.exit_code, EXIT_REFUSED, hex(v))
            self.assertIn("official firmware 1.3", d.reasons[0])

    def test_states_and_problems(self):
        for fw in ("v1.2", "v1.3"):
            self.assertEqual(decide(T, FakeCamera(T, f"keyed,fw={fw}").facts()).state, "keyed")
            d = decide(T, FakeCamera(T, f"installed,fw={fw}").facts())
            self.assertEqual((d.state, d.loader_ok), ("installed", True))
            self.assertEqual(decide(T, FakeCamera(T, f"modified,fw={fw}").facts()).exit_code, EXIT_VERIFY)
            self.assertEqual(decide(T, FakeCamera(T, f"weird,fw={fw}").facts()).state, "unknown")
            self.assertFalse(decide(T, FakeCamera(T, f"lowbatt,fw={fw}").facts()).battery_ok)
            self.assertEqual(decide(T, FakeCamera(T, f"unreadable-area,fw={fw}").facts()).exit_code, EXIT_REFUSED)

    def test_v12_blocks_never_match_a_v13_camera(self):
        f = FakeCamera(T, "stock,fw=v1.3").facts()
        self.assertNotEqual(f.blocks["key"], P12["blocks"]["key"]["official"])


@unittest.skipUnless(have("decrypted_v12/program.plaintext.bin", "decrypted_v13/program.plaintext.bin",
                          "dumps/gx80_mem_22m.bin", "dumps/live_data_1d00000.bin"), "images/dumps missing")
class TestReplayOwnerCamera(unittest.TestCase):
    """SIMULATION from recorded memory of the owner's camera (v1.2 dumps); v1.3 = synthetic (see MemCamera)."""

    def test_owner_camera_v12_stock(self):
        d = decide(T, collect_facts(MemCamera("v1.2"), T))
        self.assertTrue(d.supported, d.reasons)
        self.assertEqual((d.state, d.area_name, d.unrestricted, d.battery_ok), ("stock", "EG", True, True))

    def test_installed_both_versions(self):
        for fw in ("v1.2", "v1.3"):
            d = decide(T, collect_facts(MemCamera(fw, installed=True), T))
            self.assertTrue(d.supported, (fw, d.reasons))
            self.assertEqual((d.state, d.loader_ok), ("installed", True), fw)

    def test_v13_stock_synthetic(self):
        d = decide(T, collect_facts(MemCamera("v1.3"), T))
        self.assertTrue(d.supported, d.reasons)
        self.assertEqual(d.profile["id"], "v1.3")

    def test_retail_pal_reported_restricted(self):
        d = decide(T, collect_facts(MemCamera("v1.2", retail_pal=True), T))
        self.assertTrue(d.supported)
        self.assertFalse(d.unrestricted)

    def test_unknown_version_reads_nothing_else(self):
        cam = MemCamera("v1.2")
        cam.prog = cam.prog[:0x80002] + b"\x10\x01" + cam.prog[0x80004:]
        f = collect_facts(cam, T)
        self.assertEqual(cam.reads, [T.version_word_addr])
        self.assertEqual(decide(T, f).exit_code, EXIT_REFUSED)


class TestBodyFileNames(unittest.TestCase):
    """Each body's camera only looks for Panasonic's firmware file named for its own model."""

    def test_card_file_name_follows_model(self):
        from gx80inst.targets import card_file_name
        for prof, v in ((P12, "V12"), (P13, "V13")):
            for model, pre in (("DMC-GX80", "GX80_"), ("DMC-GX85", "GX85_"), ("DMC-GX7MK2", "GX7M2")):
                self.assertEqual(card_file_name(prof, model), f"{pre}{v}.bin")
        self.assertEqual(card_file_name(P13, "DMC-GX9"), "GX80_V13.bin")

    def test_card_file_names_cover_every_body(self):
        from gx80inst.targets import card_file_names
        for prof, v in ((P12, "V12"), (P13, "V13")):
            self.assertEqual(card_file_names(prof), {f"GX80_{v}.bin", f"GX85_{v}.bin", f"GX7M2{v}.bin"})

    def test_decision_profile_carries_the_body_card_name(self):
        for fw, model, want in (("v1.2", "DMC-GX85", "GX85_V12.bin"), ("v1.3", "DMC-GX7MK2", "GX7M2V13.bin"),
                                ("v1.3", "DMC-GX80", "GX80_V13.bin")):
            d = decide(T, FakeCamera(T, f"stock,fw={fw},model={model}").facts())
            self.assertTrue(d.supported, (fw, model, d.reasons))
            self.assertEqual(d.profile["card_name"], want)
        self.assertEqual(P13["card_name"], "GX80_V13.bin")      # the shared profile is not changed


if __name__ == "__main__":
    unittest.main()
