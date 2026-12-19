"""Focused tests for firmware package handling: truncated files, atomic writes, the atomic package build and
`package --build` replacing a damaged existing file."""
import copy
import hashlib
import os
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import P12, P13, T, RecordingRunner, fresh, isolate_state, paths, pkgmod, quiet_ui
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

        data = copy.deepcopy(T.data)
        prof = next(f for f in data["firmware"] if f["id"] == "v1.2")
        for n in files:
            prof["packages"][n]["sha256"] = hashlib.sha256(good[n]).hexdigest()
        from gx80inst.targets import Targets
        t = Targets(data)
        args = SimpleNamespace(firmware="v1.2", all=False, build=True, route=None, force=False, official=None,
                               keep=False, dry_run=False, rebuild=False)
        ui = quiet_ui([])
        with mock.patch.object(cli, "package_path", lambda p, n: files[n]), \
                mock.patch.object(cli, "verify_package", verify), \
                mock.patch.object(cli, "build_package", build):
            rc = cli.cmd_package(t, ui, args)
        self.assertEqual(rc, EXIT_OK)
        self.assertEqual(sorted(built), sorted(files))
        for n in files:
            self.assertEqual(files[n].read_bytes(), good[n])
        self.assertIn("failed its check", ui.out.getvalue())


class TestOfficialZipSafety(unittest.TestCase):
    """Official firmware zip unpacking: bounded, duplicate-safe, hash-checked and atomic."""

    def setUp(self):
        # Synthetic zip tests must not be overridden by a host GX80_OFFICIAL_* variable.
        p = mock.patch.dict(os.environ, {"GX80_OFFICIAL_V12": "", "GX80_OFFICIAL_V13": ""})
        p.start()
        self.addCleanup(p.stop)

    def profile(self, work, data, search, zip_sha=None):
        prof = copy.deepcopy(P13)
        prof["card_name"] = "GX80_V13.bin"
        prof["official_package"].update(name="GX80_V13.bin", size=len(data),
                                         sha256=hashlib.sha256(data).hexdigest(), search=[str(search)])
        if zip_sha is None:
            prof["official_package"].pop("zip_sha256", None)
        else:
            prof["official_package"]["zip_sha256"] = zip_sha
        return prof

    def test_valid_zip_is_unpacked_atomically_over_a_stale_partial(self):
        work = fresh("officialzip_ok")
        data = b"official image content" * 20
        z = work / "GX80_V13.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("GX80_V13.bin", data)
        wd = work / "work"
        dst = wd / "official" / "GX80_V13.bin"
        dst.parent.mkdir(parents=True)
        dst.write_bytes(b"stale partial")
        with mock.patch.dict(os.environ, {"GX80_WORKDIR": str(wd)}):
            got = pkgmod.find_official(self.profile(work, data, z))
        self.assertEqual(got, dst)
        self.assertEqual(dst.read_bytes(), data)
        self.assertEqual(sorted(p.name for p in dst.parent.iterdir()), ["GX80_V13.bin"])

    def test_corrupt_member_hash_is_rejected_and_leaves_no_file_or_temp(self):
        work = fresh("officialzip_badhash")
        data = b"official image content" * 20
        bad = b"X" * len(data)
        z = work / "GX80_V13.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("GX80_V13.bin", bad)
        wd = work / "work"
        with mock.patch.dict(os.environ, {"GX80_WORKDIR": str(wd)}):
            with self.assertRaises(InstallerError) as cm:
                pkgmod.find_official(self.profile(work, data, z))
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        dst = wd / "official" / "GX80_V13.bin"
        self.assertFalse(dst.exists())
        self.assertEqual(list(dst.parent.iterdir()), [])

    def test_member_larger_than_expected_is_rejected(self):
        work = fresh("officialzip_big")
        data = b"small"
        z = work / "GX80_V13.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("GX80_V13.bin", b"x" * 5000)
        wd = work / "work"
        with mock.patch.dict(os.environ, {"GX80_WORKDIR": str(wd)}):
            with self.assertRaises(InstallerError) as cm:
                pkgmod.find_official(self.profile(work, data, z))
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertFalse((wd / "official" / "GX80_V13.bin").exists())

    def test_duplicate_entry_names_are_rejected(self):
        work = fresh("officialzip_dup")
        data = b"official image content" * 20
        z = work / "GX80_V13.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("GX80_V13.bin", data)
            zf.writestr("GX80_V13.bin", data)
        with mock.patch.dict(os.environ, {"GX80_WORKDIR": str(work / "work")}):
            with self.assertRaises(InstallerError) as cm:
                pkgmod.find_official(self.profile(work, data, z))
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertIn("duplicate", str(cm.exception))

    def test_archive_member_count_limit_is_enforced(self):
        work = fresh("officialzip_many")
        data = b"official image content" * 20
        z = work / "GX80_V13.zip"
        with zipfile.ZipFile(z, "w") as zf:
            for i in range(pkgmod.MAX_ZIP_MEMBERS + 1):
                zf.writestr(f"EXTRA{i}.TXT", b"x")
            zf.writestr("GX80_V13.bin", data)
        with mock.patch.dict(os.environ, {"GX80_WORKDIR": str(work / "work")}):
            with self.assertRaises(InstallerError) as cm:
                pkgmod.find_official(self.profile(work, data, z))
        self.assertIn("too many archive entries", str(cm.exception))

    def test_canonical_zip_hash_is_checked_and_other_body_zip_uses_inner_hash(self):
        work = fresh("officialzip_sha")
        data = b"official image content" * 20
        for name, accept in (("GX80_V13.zip", False), ("GX85_V13.zip", True)):
            sub = work / name.replace(".", "_")
            sub.mkdir()
            z = sub / name
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr("GX80_V13.bin", data)
            with mock.patch.dict(os.environ, {"GX80_WORKDIR": str(work / ("work_" + name))}):
                if accept:
                    self.assertEqual(pkgmod.find_official(self.profile(work, data, z, zip_sha="0" * 64)).read_bytes(), data)
                else:
                    with self.assertRaises(InstallerError) as cm:
                        pkgmod.find_official(self.profile(work, data, z, zip_sha="0" * 64))
                    self.assertEqual(cm.exception.code, EXIT_VERIFY)
                    self.assertIn("archive SHA-256", str(cm.exception))

    def test_corrupt_zip_and_missing_file_message(self):
        work = fresh("officialzip_corrupt")
        z = work / "GX80_V13.zip"
        z.write_bytes(b"not a zip")
        with mock.patch.dict(os.environ, {"GX80_WORKDIR": str(work / "work")}):
            with self.assertRaises(InstallerError) as cm:
                pkgmod.find_official(self.profile(work, b"x", z))
        self.assertEqual(cm.exception.code, EXIT_VERIFY)
        self.assertIn("not a valid zip archive", str(cm.exception))
        msg = pkgmod.official_missing_text(P13)
        self.assertIn("Downloads", msg)
        self.assertIn("read-only", msg)
        self.assertNotIn(str(paths.repo_root() / "firmware"), msg)


if __name__ == "__main__":
    unittest.main()
