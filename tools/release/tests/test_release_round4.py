#!/usr/bin/env python3
"""Tests for the deep code audit of the release tools: manifest hardening and clean CLI errors."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import build_installers as bi  # noqa: E402
import make_release as mr  # noqa: E402
import nova_card as nc  # noqa: E402


def run(fn, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = fn(argv)
    return rc, out.getvalue(), err.getvalue()


def make_fixture(root: Path) -> tuple[Path, Path]:
    b, c = root / "b", root / "c"
    b.mkdir(parents=True)
    c.mkdir()
    (b / "GX80LDR_nova.BIN").write_bytes(b"NOVA-PAYLOAD" + bytes(range(64)))
    (c / "NOVALUTS.BIN").write_bytes(b"LUT-PACK")
    (c / "THEME2UI.BIN").write_bytes(b"THEME-UI")
    (c / "THEMEDCW.BIN").write_bytes(b"THEME-DCW")
    return b, c


class ReleaseFixture(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.b, self.c = make_fixture(self.tmp / "build")
        self.zip, self.digest, self.manifest = mr.make_release(
            [self.b, self.c], "1.2.3", self.tmp / "out", build_date="2026-11-20T20:55:00Z")

    def tearDown(self):
        self._td.cleanup()

    def rewrite(self, name: str, mutate) -> Path:
        with zipfile.ZipFile(self.zip) as zi:
            entries = {n: zi.read(n) for n in zi.namelist()}
        m = json.loads(entries[nc.MANIFEST_NAME])
        mutate(m, entries)
        entries[nc.MANIFEST_NAME] = (json.dumps(m) + "\n").encode("utf-8")
        dst = self.tmp / name
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
            for n, data in entries.items():
                zo.writestr(n, data)
        return dst


class TestManifestValidation(ReleaseFixture):
    def test_valid_and_missing_build_date_accepted(self):
        self.assertEqual(nc.validate_manifest(self.manifest)["build_date"], "2026-11-20T20:55:00Z")
        m = json.loads(json.dumps(self.manifest))
        m.pop("build_date")
        self.assertNotIn("build_date", nc.validate_manifest(m))

    def test_invalid_build_date_rejected(self):
        for bad in (42, None, True, "", "2026-11-20", "2026-11-20 20:55:00Z", "2026-11-20T20:55:00Z\n",
                    "2026-13-01T00:00:00Z", "2026-11-20T20:55:00Z\x1b[31mFAKE\x1b[0m"):
            m = json.loads(json.dumps(self.manifest))
            m["build_date"] = bad
            with self.assertRaises(nc.NovaError, msg=repr(bad)):
                nc.validate_manifest(m)

    def test_control_characters_in_build_date_are_rejected_by_verify(self):
        bad = self.rewrite("bad-date.zip", lambda m, e: m.__setitem__("build_date", "2026-11-20T20:55:00Z\x1b[2J"))
        rc, out, err = run(nc.main, ["verify", str(bad)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("build_date", err)
        self.assertNotIn("\x1b", out + err)
        self.assertNotIn("Traceback", out + err)

    def test_luts_entries_must_use_cub_extension(self):
        for bad in ("LUTS/FOO.TXT", "LUTS/FOO.BIN", "LUTS/FOO.GX3"):
            with self.assertRaises(nc.NovaError, msg=bad):
                nc.check_member_path(bad)
            with self.assertRaises(nc.NovaError, msg=bad):
                nc.validate_manifest({"name": "NOVA", "format": 1, "version": "1.2.3", "loader_api_level": 1,
                                      "files": [{"path": "GX80LDR.BIN", "size": 1, "sha256": "0" * 64},
                                                {"path": bad, "size": 1, "sha256": "0" * 64}]})
        self.assertEqual(nc.check_member_path("LUTS/GOOD.CUB"), "LUTS/GOOD.CUB")

    def test_unlisted_archive_entry_name_is_escaped_in_error(self):
        def add_unlisted(m, entries):
            entries["EVIL\x1b[2J.TXT"] = b"x"
        bad = self.rewrite("unlisted.zip", add_unlisted)
        rc, out, err = run(nc.main, ["verify", str(bad)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("in the archive but not in the manifest", err)
        self.assertNotIn("\x1b", out + err)
        self.assertIn(repr("EVIL\x1b[2J.TXT"), err)


class TestMakeReleaseErrors(ReleaseFixture):
    def test_cli_unwritable_output_is_a_clean_error(self):
        not_a_dir = self.tmp / "file"
        not_a_dir.write_bytes(b"x")
        rc, out, err = run(mr.main, [str(self.b), str(self.c), "--version", "1.2.3", "--out", str(not_a_dir)])
        self.assertEqual(rc, 1)
        self.assertIn("make_release: ERROR:", err)
        self.assertNotIn("Traceback", out + err)


class TestChecksumMerge(unittest.TestCase):
    def test_merge_checksums_ignores_non_hex_hashes(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "BAD.zip").write_bytes(b"b")
            (tmp / "GOOD.zip").write_bytes(b"g")
            sums = tmp / "SHA256SUMS"
            sums.write_text(f"{'z' * 64}  BAD.zip\n{'A' * 64}  GOOD.zip\n")
            entries = bi.merge_checksums(sums, [])
            self.assertEqual(entries, {"GOOD.zip": "A" * 64})
            self.assertEqual(sums.read_text(), f"{'A' * 64}  GOOD.zip\n")


class TestNovaVersionOverride(unittest.TestCase):
    def test_main_passes_explicit_nova_version_and_keeps_installer_version(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            seen = []

            def fake_package(key, ver, nova_ver=None):
                seen.append((key, ver, nova_ver))
                p = out / f"NOVA-Installer-{ver}-windows-x64.zip"
                p.write_bytes(b"zip")
                return p

            engine_ver = bi.read_engine_version(bi.INSTALLER / "gx80inst" / "__init__.py")
            with mock.patch.object(bi, "OUT", out), \
                    mock.patch.object(bi, "package", side_effect=fake_package), \
                    mock.patch.object(sys, "argv", ["build_installers.py", "--only", "win-x64",
                                                    "--nova-version", "1.0.0"]):
                self.assertEqual(bi.main(), 0)
            self.assertEqual(seen, [("win-x64", engine_ver, "1.0.0")])

    def test_main_rejects_invalid_nova_version(self):
        from unittest import mock
        with mock.patch.object(sys, "argv", ["build_installers.py", "--only", "win-x64", "--nova-version", "bad"]):
            with self.assertRaises(SystemExit) as cm:
                bi.main()
        self.assertIn("not a semantic version", str(cm.exception))

    def test_package_validates_bundled_nova_against_nova_ver(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            seen = []

            def fake_build_engine(key, stage, ver=None):
                seen.append((key, ver))
                eng = stage / "engine"
                eng.mkdir(parents=True, exist_ok=True)
                (eng / "dummy").write_bytes(b"x")
                return eng

            def fake_publish(rid, out, ver=None):
                out.mkdir(parents=True, exist_ok=True)
                (out / "NOVA-Installer.exe").write_bytes(b"exe")

            with mock.patch.object(bi, "WORK", tmp / "work"), \
                    mock.patch.object(bi, "OUT", tmp / "out"), \
                    mock.patch.object(bi, "dotnet_publish", side_effect=fake_publish), \
                    mock.patch.object(bi, "build_engine", side_effect=fake_build_engine), \
                    mock.patch.object(bi, "copy_docs", lambda d: d.mkdir(parents=True, exist_ok=True)):
                dest = bi.package("win-x64", "1.0.1-rc.1", "1.0.0")
            self.assertEqual(dest.name, "NOVA-Installer-1.0.1-rc.1-windows-x64.zip")
            self.assertEqual(seen, [("win-x64", "1.0.0")])


if __name__ == "__main__":
    unittest.main()
