#!/usr/bin/env python3
"""Focused tests for release-tool fixes: backups, blocklists, archive limits, pinned runtime, bundling."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import make_release as mr  # noqa: E402
import nova_card as nc  # noqa: E402
import build_installers as bi  # noqa: E402


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run(fn, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = fn(argv)
    return rc, out.getvalue(), err.getvalue()


def build_fixture(root: Path) -> tuple[Path, Path]:
    b, c = root / "b", root / "card_b"
    b.mkdir(parents=True)
    c.mkdir(parents=True)
    (b / "GX80LDR_nova.BIN").write_bytes(b"NOVA-PAYLOAD" + bytes(range(256)))
    (c / "NOVALUTS.BIN").write_bytes(b"LUT-PACK" * 100)
    (c / "THEME2UI.BIN").write_bytes(b"THEME-UI" * 100)
    (c / "THEMEDCW.BIN").write_bytes(b"THEME-DCW" * 100)
    (c / "LUTS").mkdir()
    (c / "LUTS" / "V709.CUB").write_bytes(b"LUT_3D_SIZE 2\n")
    return b, c


class ReleaseCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.b, self.c = build_fixture(self.tmp / "build")
        self.out = self.tmp / "out"
        self.zip, self.digest, self.manifest = mr.make_release(
            [self.b, self.c], "1.2.3", self.out, api_level=1, build_date="2026-11-20T20:55:00Z")
        self.card = self.tmp / "card"
        (self.card / "DCIM").mkdir(parents=True)

    def tearDown(self):
        self._td.cleanup()


class TestBackupCompleteness(ReleaseCase):
    def test_success_backs_up_every_overwritten_file(self):
        old = {
            "GX80LDR.BIN": b"old payload",
            "NOVALUTS.BIN": b"old luts",
            "THEME2UI.BIN": b"old theme ui",
            "THEMEDCW.BIN": b"old theme dcw",
            "NOVA.CFG": b"my settings",
            "NOVA-MANIFEST.json": b"old manifest",
        }
        for name, data in old.items():
            (self.card / name).write_bytes(data)
        rc, out, err = run(nc.main, ["install", str(self.zip), str(self.card)])
        self.assertEqual(rc, 0, out + err)
        backups = list((self.card / "NOVA-backup").iterdir())
        self.assertEqual(len(backups), 1)
        for name, data in old.items():
            self.assertEqual((backups[0] / name).read_bytes(), data, name)

    def test_failure_message_points_to_real_backup(self):
        (self.card / "NOVALUTS.BIN").write_bytes(b"old luts")
        (self.card / "THEME2UI.BIN").write_bytes(b"old theme ui")
        real_write = nc.write_file
        calls = []

        def flaky(dst, data):
            if "NOVA-backup" not in dst.parts:
                calls.append(dst.name)
                if len(calls) == 2:
                    raise OSError("disk full")
            real_write(dst, data)

        with mock.patch.object(nc, "write_file", side_effect=flaky):
            rc, out, err = run(nc.main, ["install", str(self.zip), str(self.card)])
        self.assertEqual(rc, nc.EXIT_WRITE)
        backup_dir = next((self.card / "NOVA-backup").iterdir())
        self.assertIn(str(backup_dir), err)
        self.assertEqual((backup_dir / "NOVALUTS.BIN").read_bytes(), b"old luts")
        self.assertEqual((backup_dir / "THEME2UI.BIN").read_bytes(), b"old theme ui")

    def test_backup_copy_failure_does_not_claim_previous_files_are_saved(self):
        (self.card / "NOVALUTS.BIN").write_bytes(b"old luts")
        (self.card / "THEME2UI.BIN").write_bytes(b"old theme ui")
        calls = []

        def flaky(src, dst):
            calls.append(src.name)
            if len(calls) == 2:
                raise OSError("disk full")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())

        with mock.patch.object(nc, "copy_verified", side_effect=flaky):
            rc, out, err = run(nc.main, ["install", str(self.zip), str(self.card)])
        self.assertEqual(rc, nc.EXIT_WRITE)
        self.assertIn("backup could not be made", err)
        self.assertNotIn("previous files are in", err)

    def test_failure_without_previous_files_does_not_claim_backup(self):
        def fail(dst, data):
            raise OSError("disk full")

        with mock.patch.object(nc, "write_file", side_effect=fail):
            rc, out, err = run(nc.main, ["install", str(self.zip), str(self.card)])
        self.assertEqual(rc, nc.EXIT_WRITE)
        self.assertIn("no backup was made", err)
        self.assertNotIn("previous files are in NOVA-backup", err)
        self.assertFalse((self.card / "NOVA-backup").exists())


class TestBlocklistAndReserved(ReleaseCase):
    NOVA_CREATED = ["NOVA.RUN", "NOVA.NEW", "NOVA0000.BMP", "LOOK00.GXL", "LUT00.GX3", "UCAMSTAL.TXT"]

    def test_make_release_rejects_nova_created_extras(self):
        for name in self.NOVA_CREATED:
            extra = self.tmp / name
            extra.write_bytes(b"x")
            with self.assertRaises(mr.ReleaseError, msg=name):
                mr.make_release([self.b, self.c], "1.2.3", self.tmp / ("o-" + name), extras=[extra])

    def test_nova_card_rejects_nova_created_manifest_paths(self):
        for name in self.NOVA_CREATED + ["NOVA.CFG", "NOVACS01.BIN"]:
            with self.assertRaises(nc.NovaError, msg=name):
                nc.check_member_path(name)

    def test_reserved_root_names_rejected(self):
        for name in ("LUTS", "GX80HOLD", "NOVA-backup", "NOVA-removed"):
            extra = self.tmp / name
            extra.write_bytes(b"x")
            with self.assertRaises(mr.ReleaseError, msg=name):
                mr.make_release([self.b, self.c], "1.2.3", self.tmp / ("o-r-" + name), extras=[extra])
            with self.assertRaises(nc.NovaError, msg=name):
                nc.check_member_path(name)
        self.assertEqual(nc.check_member_path("LUTS/GOOD.CUB"), "LUTS/GOOD.CUB")

    def test_blocklist_is_case_insensitive(self):
        extra = self.tmp / "nova.run"
        extra.write_bytes(b"x")
        with self.assertRaises(mr.ReleaseError):
            mr.make_release([self.b, self.c], "1.2.3", self.tmp / "o-case", extras=[extra])
        with self.assertRaises(nc.NovaError):
            nc.check_member_path("look00.gxl")


class TestArchiveLimits(ReleaseCase):
    def test_duplicate_entries_rejected(self):
        bad = self.tmp / "dup.zip"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(self.zip) as zi, zipfile.ZipFile(bad, "w") as zo:
                for info in zi.infolist():
                    zo.writestr(info, zi.read(info.filename))
                zo.writestr("NOVALUTS.BIN", b"duplicate")
        rc, out, err = run(nc.main, ["verify", str(bad)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("duplicate", err)
        self.assertNotIn("Traceback", err)

    def test_member_limit_enforced(self):
        with mock.patch.object(nc, "MAX_ARCHIVE_MEMBERS", 5):
            rc, out, err = run(nc.main, ["verify", str(self.zip)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("too many", err)
        self.assertEqual(run(nc.main, ["verify", str(self.zip)])[0], 0)

    def test_total_uncompressed_limit_enforced(self):
        with mock.patch.object(nc, "MAX_ARCHIVE_BYTES", 10):
            rc, out, err = run(nc.main, ["verify", str(self.zip)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("too big", err)
        self.assertNotIn("Traceback", err)


class TestPinnedRuntime(unittest.TestCase):
    def test_pins_cover_all_targets(self):
        triples = {v[1] for v in bi.TARGETS.values()}
        self.assertEqual(set(bi.PBS_ASSETS), triples)
        self.assertEqual((bi.PBS_RELEASE, bi.PBS_PYTHON), ("20261201", "3.12.16"))
        for triple, (name, digest) in bi.PBS_ASSETS.items():
            self.assertIn(f"cpython-3.12.16+20261201-{triple}-install_only.tar.gz", name)
            self.assertEqual(len(digest), 64)
            int(digest, 16)

    def test_runtime_url_and_hash_are_pinned(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            payload = b"runtime-bytes"
            fake = ("asset.tar.gz", sha(payload))
            calls = []

            def fake_fetch(url, dest):
                calls.append(url)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(payload)
                return dest

            with mock.patch.dict(bi.PBS_ASSETS, {"fake-triple": fake}), \
                 mock.patch.object(bi, "fetch", side_effect=fake_fetch), \
                 mock.patch.object(bi, "CACHE", tmp):
                got = bi.python_runtime("fake-triple")
            self.assertEqual(got, tmp / "asset.tar.gz")
            self.assertEqual(calls, ["https://github.com/astral-sh/python-build-standalone/"
                                     "releases/download/20261201/asset.tar.gz"])

    def test_runtime_hash_mismatch_deletes_download(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)

            def fake_fetch(url, dest):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"tampered")
                return dest

            with mock.patch.dict(bi.PBS_ASSETS, {"fake-triple": ("asset.tar.gz", "0" * 64)}), \
                 mock.patch.object(bi, "fetch", side_effect=fake_fetch), \
                 mock.patch.object(bi, "CACHE", tmp):
                with self.assertRaises(SystemExit) as cm:
                    bi.python_runtime("fake-triple")
            self.assertIn("does not match the pinned hash", str(cm.exception))
            self.assertFalse((tmp / "asset.tar.gz").exists())


class TestBundledNova(ReleaseCase):
    def test_valid_bundle_and_matching_version(self):
        bi.validate_nova_bundle(self.zip, "1.2.3")
        side = Path(str(self.zip) + ".sha256")
        side.write_text(f"{self.digest}  {self.zip.name}\n")
        bi.validate_nova_bundle(self.zip, "1.2.3")

    def test_invalid_archive_rejected(self):
        bad = self.tmp / "NOVA-bad.zip"
        bad.write_bytes(b"not a zip")
        with self.assertRaises(SystemExit) as cm:
            bi.validate_nova_bundle(bad, "1.2.3")
        self.assertIn("invalid", str(cm.exception))

    def test_version_mismatch_rejected(self):
        with self.assertRaises(SystemExit) as cm:
            bi.validate_nova_bundle(self.zip, "1.2.4")
        self.assertIn("version 1.2.3", str(cm.exception))

    def test_sidecar_mismatch_rejected(self):
        side = Path(str(self.zip) + ".sha256")
        side.write_text(f"{'0' * 64}  {self.zip.name}\n")
        with self.assertRaises(SystemExit) as cm:
            bi.validate_nova_bundle(self.zip, "1.2.3")
        self.assertIn("does not match", str(cm.exception))
        side.write_text(f"{self.digest}  OTHER.zip\n")
        with self.assertRaises(SystemExit):
            bi.validate_nova_bundle(self.zip, "1.2.3")

    def test_tampered_archive_rejected(self):
        bad = self.tmp / "NOVA-tampered.zip"
        with zipfile.ZipFile(self.zip) as zi, zipfile.ZipFile(bad, "w") as zo:
            for info in zi.infolist():
                data = zi.read(info.filename)
                if info.filename == "NOVALUTS.BIN":
                    data = bytes([data[0] ^ 0xFF]) + data[1:]
                zo.writestr(info, data)
        with self.assertRaises(SystemExit) as cm:
            bi.validate_nova_bundle(bad, "1.2.3")
        self.assertIn("invalid", str(cm.exception))


class TestNovaCardRemoveReadme(unittest.TestCase):
    def test_remove_moves_readme_with_corrupt_or_missing_manifest(self):
        for manifest in ("corrupt", None):
            with self.subTest(manifest=manifest), tempfile.TemporaryDirectory() as td:
                card = Path(td) / "card"
                (card / "DCIM").mkdir(parents=True)
                (card / nc.PAYLOAD).write_bytes(b"payload")
                (card / nc.README_NAME).write_text("readme", encoding="utf-8")
                if manifest == "corrupt":
                    (card / nc.MANIFEST_NAME).write_text("{broken", encoding="utf-8")
                rc, out, err = run(nc.main, ["remove", str(card)])
                self.assertEqual(rc, 0, out + err)
                moved = next((card / nc.REMOVED_DIR).iterdir())
                self.assertTrue((moved / nc.README_NAME).is_file())
                self.assertFalse((card / nc.README_NAME).exists())


class TestVersionAndChecksums(unittest.TestCase):
    def test_nova_card_uses_strict_semver(self):
        for good in ("1.0.0", "1.2.3-rc.1", "2.0.0+build.5"):
            self.assertTrue(nc.SEMVER_RE.fullmatch(good), good)
        for bad in ("1.2", "v1.2.3", "01.2.3", "1.2.3-", "1.2.3-a..b", "1.2.3-01", "1.2.3\n"):
            self.assertIsNone(nc.SEMVER_RE.fullmatch(bad), bad)

    def test_validate_version(self):
        for good in ("1.0.0", "1.2.3-rc.1", "2.0.0+build.5"):
            self.assertEqual(bi.validate_version(good), good)
        for bad in ("1.2", "v1.2.3", "01.2.3", "", "x.y.z"):
            with self.assertRaises(SystemExit, msg=bad):
                bi.validate_version(bad)

    def test_main_rejects_bad_version_before_building(self):
        with mock.patch.object(bi, "package") as pkg, \
             mock.patch.object(sys, "argv", ["build_installers.py", "--version", "bad"]):
            with self.assertRaises(SystemExit) as cm:
                bi.main()
        self.assertIn("not a semantic version", str(cm.exception))
        pkg.assert_not_called()

    def test_merge_checksums_drops_previous_version_entries(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            old = tmp / "NOVA-Installer-1.0.0-linux-x64.tar.gz"
            stale = tmp / "GONE.zip"
            keep = tmp / "NOVA-Installer-1.1.0-windows-x64.zip"
            new = tmp / "NOVA-Installer-1.1.0-linux-x64.tar.gz"
            for p, data in ((old, b"old"), (keep, b"keep"), (new, b"new")):
                p.write_bytes(data)
            sums = tmp / "SHA256SUMS"
            sums.write_text(f"{'1' * 64}  {old.name}\n{'2' * 64}  {keep.name}\n"
                            f"{'3' * 64}  {stale.name}\n")
            entries = bi.merge_checksums(sums, [new], match_prefix="NOVA-Installer-1.1.0-")
            self.assertEqual(entries, {keep.name: "2" * 64, new.name: sha(b"new")})
            self.assertEqual(sums.read_text().splitlines(),
                             [f"{sha(b'new')}  {new.name}", f"{'2' * 64}  {keep.name}"])
            self.assertTrue(old.is_file())          # old archive itself is not deleted

    def test_main_uses_version_prefix_for_checksums(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            fake_made = tmp / "NOVA-Installer-1.1.0-linux-x64.tar.gz"
            fake_made.write_bytes(b"x")

            def fake_package(key, ver):
                return fake_made

            with mock.patch.object(bi, "package", side_effect=fake_package), \
                 mock.patch.object(bi, "read_engine_version", return_value="1.1.0"), \
                 mock.patch.object(bi, "OUT", tmp), \
                 mock.patch.object(bi, "WORK", tmp / "work"), \
                 mock.patch.object(bi, "merge_checksums") as merge, \
                 mock.patch.object(sys, "argv", ["build_installers.py", "--only", "linux-x64",
                                                  "--version", "1.1.0"]):
                self.assertEqual(bi.main(), 0)
            args, kwargs = merge.call_args
            self.assertEqual(args[0], tmp / "SHA256SUMS")
            self.assertEqual(args[1], [fake_made])
            self.assertEqual(kwargs, {"match_prefix": "NOVA-Installer-1.1.0-"})


class TestReadmeLuts(ReleaseCase):
    def test_include_luts_readme_matches_archive_contents(self):
        z, _, _ = mr.make_release([self.b, self.c], "1.2.3", self.tmp / "o-luts", include_luts=True,
                                  build_date="2026-11-20T20:55:00Z")
        with zipfile.ZipFile(z) as zf:
            txt = zf.read("README.txt").decode("utf-8")
            self.assertIn("LUTS/V709.CUB", zf.namelist())
        self.assertIn("includes sample LUTs", txt)
        self.assertIn("never", txt)
        self.assertNotIn("LUTS folder are not part of this archive", txt)

    def test_default_readme_without_luts_still_says_untouched(self):
        with zipfile.ZipFile(self.zip) as zf:
            txt = zf.read("README.txt").decode("utf-8")
        self.assertIn("not part of this archive", txt)
        self.assertNotIn("includes sample LUTs", txt)


if __name__ == "__main__":
    unittest.main()
