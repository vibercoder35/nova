"""Focused tests for firmware package handling: truncated files, atomic writes, the atomic package build and
`package --build` replacing a damaged existing file."""
import hashlib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import P12, T, RecordingRunner, fresh, isolate_state, pkgmod, quiet_ui
from gx80inst import EXIT_OK, EXIT_START, EXIT_VERIFY, InstallerError, aes5, rebuild as rebuildmod
from gx80inst import cli

isolate_state()


class TestVerifyPackageShortInput(unittest.TestCase):
    """A truncated or corrupted file must fail as a clean verification error, never with struct.error."""

    def test_truncated_files_raise_clean_verify_error(self):
        lengths = [0, 1, 5, 27, 28, 29, 48, 0x3f, 0x40, 0x41, 0x43, 0x44] + list(range(0x45, 0x264, 13)) + [0x25f, 0x260, 0x263]
        for n in lengths:
            with self.subTest(n=n):
                with self.assertRaises(InstallerError) as cm:
                    pkgmod.verify_package(T, P12, "key", b"\0" * n)
                self.assertEqual(cm.exception.code, EXIT_VERIFY)
                self.assertIn("failed verification", str(cm.exception))

    def test_truncated_real_package_raises_clean_verify_error(self):
        if not (pkgmod.package_path(P12, "key").is_file()):
            self.skipTest("package file missing")
        data = pkgmod.package_path(P12, "key").read_bytes()
        for n in (0, 48, 0x263, len(data) - 1):
            with self.subTest(n=n):
                with self.assertRaises(InstallerError) as cm:
                    pkgmod.verify_package(T, P12, "key", data[:n])
                self.assertEqual(cm.exception.code, EXIT_VERIFY)


class TestAtomicWrite(unittest.TestCase):
    def test_replaces_the_file_and_leaves_no_temp_file(self):
        d = fresh("atomic")
        p = d / "out.bin"
        p.write_bytes(b"old")
        pkgmod.atomic_write_bytes(p, b"new data")
        self.assertEqual(p.read_bytes(), b"new data")
        self.assertEqual([x.name for x in d.iterdir()], ["out.bin"])

    def test_failed_replace_keeps_the_old_file_and_removes_the_temp(self):
        d = fresh("atomic")
        p = d / "out.bin"
        p.write_bytes(b"old")
        with mock.patch.object(pkgmod.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                pkgmod.atomic_write_bytes(p, b"new data")
        self.assertEqual(p.read_bytes(), b"old")
        self.assertEqual([x.name for x in d.iterdir()], ["out.bin"])

    def test_creates_a_missing_parent_folder(self):
        d = fresh("atomic")
        p = d / "sub" / "dir" / "out.bin"
        pkgmod.atomic_write_bytes(p, b"x")
        self.assertEqual(p.read_bytes(), b"x")


class TestBuildPackageWritesAtomically(unittest.TestCase):
    def build(self, out, sign=b"SIGNED", sign_error=None):
        ui = quiet_ui([])
        runner = RecordingRunner(ui, dry_run=False)
        official = fresh("official") / "GX80_V12.bin"
        official.write_bytes(b"OFFICIAL FIRMWARE")
        patches = [
            mock.patch.object(pkgmod, "check_project_key", lambda t: Path("unused-key.json")),
            mock.patch.object(pkgmod, "find_official", lambda p, o=None: official),
            mock.patch.object(pkgmod, "recipe_patches", lambda t, p, n: {}),
            mock.patch.object(pkgmod, "bump_header", lambda p, d: None),
            mock.patch.object(pkgmod, "_sign_in_process", lambda t, kp, data: sign),
            mock.patch.object(aes5, "selftest", lambda: True),
            mock.patch.object(rebuildmod, "rebuild", lambda fw, p, progress=None: bytes(fw)),
        ]
        if sign_error:
            patches[4] = mock.patch.object(pkgmod, "_sign_in_process", side_effect=sign_error)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return pkgmod.build_package(T, P12, "identical", out, runner, ui)

    def test_success_writes_the_package_and_leaves_no_temp_file(self):
        d = fresh("buildpkg")
        out = d / "identical.bin"
        out.write_bytes(b"partial old build")
        got = self.build(out)
        self.assertEqual(got, hashlib.sha256(b"SIGNED").hexdigest())
        self.assertEqual(out.read_bytes(), b"SIGNED")
        self.assertEqual([x.name for x in d.iterdir()], ["identical.bin"])

    def test_failure_while_signing_leaves_no_final_or_temp_file(self):
        d = fresh("buildpkg")
        out = d / "identical.bin"
        with self.assertRaises(RuntimeError):
            self.build(out, sign_error=RuntimeError("signing failed"))
        self.assertFalse(out.exists())
        self.assertEqual(list(d.iterdir()), [])


class TestPackageBuildCli(unittest.TestCase):
    def test_damaged_existing_package_is_rebuilt(self):
        work = fresh("cmdpkg")
        files = {n: work / f"{n}.bin" for n in P12["packages"]}
        for p in files.values():
            p.write_bytes(b"damaged")
        good = {n: f"good {n}".encode() for n in files}
        built = []

        def verify(t, prof, n, data=None):
            if data is None:
                data = files[n].read_bytes()
            if data != good[n]:
                raise InstallerError(f"package {n}.bin failed verification: SHA-256 differs", EXIT_VERIFY)
            return {"path": str(files[n]), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                    "header_version": "0x0121", "signature": "valid (project key)"}

        def build(t, prof, n, out, runner, ui, official=None, keep=False):
            built.append(n)
            pkgmod.atomic_write_bytes(out, good[n])
            return hashlib.sha256(good[n]).hexdigest()

        args = SimpleNamespace(firmware="v1.2", all=False, build=True, route=None, force=False, official=None,
                               keep=False, dry_run=False, rebuild=False)
        ui = quiet_ui([])
        with mock.patch.object(cli, "package_path", lambda p, n: files[n]), \
                mock.patch.object(cli, "verify_package", verify), \
                mock.patch.object(cli, "build_package", build):
            rc = cli.cmd_package(T, ui, args)
        self.assertEqual(rc, EXIT_OK)
        self.assertEqual(sorted(built), sorted(files))
        for n in files:
            self.assertEqual(files[n].read_bytes(), good[n])
        self.assertIn("failed its check", ui.out.getvalue())


if __name__ == "__main__":
    unittest.main()
