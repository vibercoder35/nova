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


if __name__ == "__main__":
    unittest.main()
