#!/usr/bin/env python3
"""Tests for the second audit's release-tool hardening: durable backups, clean errors and webcam builds."""
from __future__ import annotations

import contextlib
import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import build_webcam as bw  # noqa: E402
import nova_card as nc  # noqa: E402


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run(fn, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = fn(argv)
    return rc, out.getvalue(), err.getvalue()


class TestNovaCardDurability(unittest.TestCase):
    def test_copy_verified_fsyncs_file_and_directory(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            src = tmp / "src.bin"
            dst = tmp / "backup" / "dst.bin"
            src.write_bytes(b"backup-data" * 100)
            with mock.patch.object(nc.os, "fsync") as fsync, mock.patch.object(nc, "fsync_dir") as fdir:
                nc.copy_verified(src, dst)
            self.assertEqual(dst.read_bytes(), src.read_bytes())
            fsync.assert_called()                      # the temp file was flushed before the rename
            fdir.assert_called_once_with(dst.parent)   # the directory entry was flushed after the rename

    def test_remove_fsyncs_the_moved_folder_and_card_root(self):
        with tempfile.TemporaryDirectory() as td:
            card = Path(td) / "card"
            (card / "DCIM").mkdir(parents=True)
            (card / nc.PAYLOAD).write_bytes(b"old-payload")
            with mock.patch.object(nc, "fsync_dir") as fdir:
                rc, out, err = run(nc.main, ["remove", str(card)])
            self.assertEqual(rc, 0, out + err)
            called = [c.args[0] for c in fdir.call_args_list]
            self.assertIn(card, called)
            self.assertTrue(any(p.parent.parent == card and p.parent.name == nc.REMOVED_DIR for p in called), called)


class TestNovaCardValidationAndErrors(unittest.TestCase):
    def manifest(self, size):
        return {"name": "NOVA", "format": 1, "version": "1.2.3", "loader_api_level": 1,
                "files": [{"path": nc.PAYLOAD, "size": size, "sha256": "0" * 64}]}

    def test_manifest_size_rejects_boolean(self):
        with self.assertRaises(nc.NovaError) as cm:
            nc.validate_manifest(self.manifest(True))
        self.assertIn("bad size", str(cm.exception))
        with self.assertRaises(nc.NovaError):
            nc.validate_manifest(self.manifest(False))
        self.assertEqual(nc.validate_manifest(self.manifest(10))["files"][0]["size"], 10)

    def test_card_read_oserror_is_a_clean_error_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as td:
            card = Path(td) / "card"
            (card / "DCIM").mkdir(parents=True)
            (card / nc.MANIFEST_NAME).mkdir()        # directory where a file is expected
            rc, out, err = run(nc.main, ["status", str(card)])
        self.assertEqual(rc, nc.EXIT_WRITE)
        self.assertIn("ERROR:", err)
        self.assertNotIn("Traceback", out + err)


class TestWebcamBuild(unittest.TestCase):
    def test_invalid_version_is_rejected_before_packaging(self):
        with mock.patch.object(bw, "package") as pkg, \
                mock.patch.object(sys, "argv", ["build_webcam.py", "--version", "bad/../ver"]):
            with self.assertRaises(SystemExit) as cm:
                bw.main()
        self.assertIn("not a semantic version", str(cm.exception))
        pkg.assert_not_called()

    def test_valid_version_reaches_package_and_checksums(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(bw, "read_engine_version", return_value="2.3.4"), \
                mock.patch.object(bw, "WORK", Path(td) / "work"), \
                mock.patch.object(bw, "package") as pkg, \
                mock.patch.object(bw, "write_checksums") as sums, \
                mock.patch.object(sys, "argv", ["build_webcam.py", "--only", "linux-x64", "--version", "2.3.4"]):
            pkg.return_value = Path("out/NOVA-Webcam-2.3.4-linux-x64.tar.gz")
            self.assertEqual(bw.main(), 0)
        pkg.assert_called_once_with("linux-x64", "2.3.4")
        sums.assert_called_once_with([pkg.return_value], "2.3.4")

    def test_checksum_update_drops_other_versions_but_keeps_current_targets(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            old = tmp / "NOVA-Webcam-1.0.0-linux-x64.tar.gz"
            keep = tmp / "NOVA-Webcam-1.1.0-windows-x64.zip"
            new = tmp / "NOVA-Webcam-1.1.0-linux-x64.tar.gz"
            for p, data in ((old, b"old"), (keep, b"keep"), (new, b"new")):
                p.write_bytes(data)
            sums = tmp / "SHA256SUMS-webcam"
            sums.write_text(f"{'1' * 64}  {old.name}\n{'2' * 64}  {keep.name}\n")
            with mock.patch.object(bw, "OUT", tmp):
                got = bw.write_checksums([new], "1.1.0")
            self.assertEqual(got, sums)
            entries = dict(line.split()[::-1] for line in sums.read_text().splitlines())
            self.assertEqual(entries, {keep.name: "2" * 64, new.name: sha(b"new")})


if __name__ == "__main__":
    unittest.main()
