#!/usr/bin/env python3
"""Tests for the deep-audit release-tool fixes at HEAD 923515a."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import build_installers as bi  # noqa: E402
import build_webcam as bw  # noqa: E402
import make_release as mr  # noqa: E402
import nova_card as nc  # noqa: E402


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run(fn, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = fn(argv)
    return rc, out.getvalue(), err.getvalue()


def make_fixture(root: Path, luts: bool = True) -> tuple[Path, Path]:
    b, c = root / "b", root / "c"
    b.mkdir(parents=True)
    c.mkdir()
    (b / "GX80LDR_nova.BIN").write_bytes(b"NOVA-PAYLOAD" + bytes(range(64)))
    (c / "NOVALUTS.BIN").write_bytes(b"LUT-PACK")
    (c / "THEME2UI.BIN").write_bytes(b"THEME-UI")
    (c / "THEMEDCW.BIN").write_bytes(b"THEME-DCW")
    if luts:
        (c / "LUTS").mkdir()
        (c / "LUTS" / "V709.CUB").write_bytes(b"LUT_3D_SIZE 2\n")
    return b, c


def add_zip_dir(src: Path, dst: Path, name: str) -> None:
    with zipfile.ZipFile(src) as zi, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
        for info in zi.infolist():
            zo.writestr(info, zi.read(info.filename))
        di = zipfile.ZipInfo(name)
        di.external_attr = (stat.S_IFDIR | 0o755) << 16
        zo.writestr(di, b"")


class ReleaseFixture(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.b, self.c = make_fixture(self.tmp / "build")
        self.zip, self.digest, self.manifest = mr.make_release(
            [self.b, self.c], "1.2.3", self.tmp / "out", build_date="2026-11-20T20:55:00Z")

    def tearDown(self):
        self._td.cleanup()


class TestArchiveAndManifestValidation(ReleaseFixture):
    def test_directory_entries_are_rejected(self):
        for i, name in enumerate(("../../escape/", "UNLISTED/", "LUTS/")):
            bad = self.tmp / f"dir-{i}.zip"
            add_zip_dir(self.zip, bad, name)
            rc, out, err = run(nc.main, ["verify", str(bad)])
            self.assertEqual(rc, nc.EXIT_MISMATCH, (name, out, err))
            self.assertIn("directory entries", err)
            self.assertNotIn("Traceback", err)

    def test_manifest_paths_must_be_canonical(self):
        for bad in ("LUTS//A.CUB", "LUTS/./A.CUB", "./GX80LDR.BIN", "GX80LDR.BIN/",
                    "LUTS/A.CUB/", "LUTS/../GX80LDR.BIN", "LUTS\\A.CUB"):
            with self.assertRaises(nc.NovaError, msg=bad):
                nc.check_member_path(bad)
        for good in ("GX80LDR.BIN", "README.txt", "LUTS/A.CUB"):
            self.assertEqual(nc.check_member_path(good), good)

    def test_manifest_trailing_newlines_and_bad_firmware_rejected(self):
        for field, value in (("version", "1.2.3\n"),
                             ("files", [{"path": nc.PAYLOAD, "size": 1, "sha256": "0" * 64 + "\n"}]),
                             ("firmware", 42), ("firmware", True), ("firmware", ""), ("firmware", []),
                             ("firmware", ["1.2", ""]), ("firmware", ["1.2", 3])):
            m = json.loads(json.dumps(self.manifest))
            m[field] = value
            with self.assertRaises(nc.NovaError, msg=(field, value)):
                nc.validate_manifest(m)
        for fw in ("1.2", ["1.2", "1.3"]):
            m = json.loads(json.dumps(self.manifest))
            m["firmware"] = fw
            self.assertEqual(nc.validate_manifest(m)["firmware"], fw)

    def test_dos_reserved_names_are_rejected(self):
        for name in ("CON.TXT", "NUL.BIN", "PRN.CUB", "COM1.BIN", "AUX.CUB", "LPT9.CUB", "CON"):
            with self.assertRaises(nc.NovaError, msg=name):
                nc.check_member_path(name)
            with self.assertRaises(nc.NovaError, msg="LUTS/" + name):
                nc.check_member_path("LUTS/" + name)
        self.assertEqual(nc.check_member_path("CONSOLE.BIN"), "CONSOLE.BIN")

    def test_write_file_removes_temp_file_on_failure(self):
        dst = self.tmp / "card" / "GX80LDR.BIN"
        with mock.patch.object(nc.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                nc.write_file(dst, b"data")
        self.assertFalse(dst.exists())
        self.assertEqual(list(dst.parent.glob("*.novatmp")), [])


class TestMakeReleaseValidation(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def test_trailing_newlines_and_non_padded_dates_are_rejected(self):
        with self.assertRaises(mr.ReleaseError):
            mr.check_version("1.2.3\n")
        with self.assertRaises(SystemExit):
            bi.validate_version("1.2.3\n")
        for bad in ("2026-1-2T3:4:5Z", "2026-11-20T21:55:00Z\n", "2026-11-20 21:55:00Z",
                    "2026-13-01T00:00:00Z"):
            with self.assertRaises(mr.ReleaseError, msg=bad):
                mr.check_build_date(bad)
        self.assertEqual(mr.check_build_date("2026-11-20T21:55:00Z"), "2026-11-20T21:55:00Z")
        self.assertFalse(mr.is_83("A.BIN\n"))

    def test_include_luts_without_files_is_an_error(self):
        b, c = make_fixture(self.tmp / "noluts", luts=False)
        with self.assertRaises(mr.ReleaseError) as cm:
            mr.make_release([b, c], "1.0.0", self.tmp / "out", include_luts=True,
                            build_date="2026-11-20T20:55:00Z")
        self.assertIn("no LUTS/*.CUB", str(cm.exception))

    def test_extra_dos_reserved_name_is_rejected(self):
        b, c = make_fixture(self.tmp / "dos")

        class ReservedExtra:
            name = "CON.TXT"

            def is_file(self):
                return True

        extra = ReservedExtra()                             # Windows cannot create a real file with this name
        with self.assertRaises(mr.ReleaseError) as cm:
            mr.make_release([b, c], "1.0.0", self.tmp / "out", extras=[extra],
                            build_date="2026-11-20T20:55:00Z")
        self.assertIn("reserved device name", str(cm.exception))


class TestBuildToolVersions(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def test_dotnet_publish_passes_version_properties(self):
        for mod, project in ((bi, "Gx80Installer.csproj"), (bw, "NOVA-Webcam.csproj")):
            with mock.patch.object(mod.shutil, "which", return_value="/usr/bin/dotnet"), \
                    mock.patch.object(mod.subprocess, "run") as proc:
                mod.dotnet_publish("linux-x64", self.tmp / "out", "2.3.4")
            cmd = proc.call_args.args[0]
            self.assertIn(str(mod.APP / project), cmd)
            self.assertIn("-p:Version=2.3.4", cmd)
            self.assertIn("-p:InformationalVersion=2.3.4", cmd)
            self.assertTrue(proc.call_args.kwargs["check"])

    def test_version_must_match_engine_source(self):
        with mock.patch.object(bi, "read_engine_version", return_value="1.0.0"), \
                mock.patch.object(bi, "package") as pkg, \
                mock.patch.object(sys, "argv", ["build_installers.py", "--version", "2.0.0"]):
            with self.assertRaises(SystemExit) as cm:
                bi.main()
            self.assertIn("does not match", str(cm.exception))
            pkg.assert_not_called()
        with mock.patch.object(bw, "read_engine_version", return_value="1.0.0"), \
                mock.patch.object(bw, "package") as pkg, \
                mock.patch.object(sys, "argv", ["build_webcam.py", "--version", "2.0.0"]):
            with self.assertRaises(SystemExit) as cm:
                bw.main()
            self.assertIn("does not match", str(cm.exception))
            pkg.assert_not_called()

    def test_default_version_comes_from_engine(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(bi, "read_engine_version", return_value="1.2.3"), \
                mock.patch.object(bi, "package", return_value=Path(td) / "pkg") as pkg, \
                mock.patch.object(bi, "OUT", Path(td)), mock.patch.object(bi, "WORK", Path(td) / "w"), \
                mock.patch.object(bi, "merge_checksums"), \
                mock.patch.object(sys, "argv", ["build_installers.py", "--only", "linux-x64"]):
            self.assertEqual(bi.main(), 0)
        pkg.assert_called_once_with("linux-x64", "1.2.3")


class TestEngineChecks(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def make_installer_engine(self) -> Path:
        eng = self.tmp / "eng-installer"
        for rel in bi.REQUIRED_ENGINE_FILES:
            p = eng / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
        for p in (bi.INSTALLER / "gx80inst").glob("*.py"):
            dst = eng / "gx80inst" / p.name
            if not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text("x")
        (eng / "libusb" / "libusb-1.0.so").write_bytes(b"lib")
        return eng

    def make_webcam_engine(self) -> Path:
        eng = self.tmp / "eng-webcam"
        for rel in bw.REQUIRED:
            p = eng / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
        for site in (eng / "python" / "Lib" / "site-packages",
                     eng / "python" / "lib" / "python3.12" / "site-packages"):
            for mod in ("numpy", "PIL", "simplejpeg", "pyvirtualcam"):
                p = site / mod / "__init__.py"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x")
        (eng / "libusb" / "libusb-1.0.so").write_bytes(b"lib")
        return eng

    def test_webcam_engine_requires_bundled_packages(self):
        eng = self.make_webcam_engine()
        py = bi.engine_python("linux-x64", eng)
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_bytes(b"python")
        for site in (eng / "python" / "lib" / "python3.12" / "site-packages",
                     eng / "python" / "Lib" / "site-packages"):
            (site / "PIL" / "__init__.py").unlink()
        with self.assertRaises(SystemExit) as cm:
            bw.check_engine("linux-x64", eng)
        self.assertIn("PIL", str(cm.exception))
        (eng / "python" / "python.exe").write_bytes(b"python")
        (eng / "python" / "Lib" / "site-packages" / "pyvirtualcam" / "__init__.py").unlink()
        with self.assertRaises(SystemExit) as cm:
            bw.check_engine("win-x64", eng)
        self.assertIn("pyvirtualcam", str(cm.exception))

    def test_installer_engine_requires_every_engine_module(self):
        eng = self.make_installer_engine()
        py = bi.engine_python("win-x64", eng)
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_bytes(b"python")
        bi.check_engine("win-x64", eng)
        (eng / "gx80inst" / "aes5.py").unlink()
        with self.assertRaises(SystemExit) as cm:
            bi.check_engine("win-x64", eng)
        self.assertIn("gx80inst/aes5.py", str(cm.exception))

    def test_copy_docs_rejects_a_missing_guide(self):
        for mod in (bi, bw):
            with mock.patch.object(mod, "DOC_SOURCES", {"GUIDE.md": self.tmp / "does-not-exist.md"}):
                with self.assertRaises(SystemExit) as cm:
                    mod.copy_docs(self.tmp / "docs-out")
            self.assertIn("does-not-exist.md", str(cm.exception))

    def test_fetch_removes_partial_download_on_failure(self):
        class Broken:
            def __init__(self):
                self.calls = 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                self.calls += 1
                if self.calls == 1:
                    return b"part"
                raise OSError("connection lost")

        cache = self.tmp / "cache"
        with mock.patch.object(bi.urllib.request, "urlopen", return_value=Broken()):
            with self.assertRaises(OSError):
                bi.fetch("https://example.invalid/file.bin", cache / "file.bin")
        self.assertFalse((cache / "file.bin").exists())
        self.assertEqual(list(cache.glob("*.part")), [])

    def test_write_zip_and_targz_use_a_temp_file_and_clean_up(self):
        root = self.tmp / "root"
        root.mkdir()
        (root / "a.txt").write_text("x")
        z, t = self.tmp / "out.zip", self.tmp / "out.tar.gz"
        bi.write_zip(root, z)
        bi.write_targz(root, t, "top")
        with zipfile.ZipFile(z) as zf:
            self.assertEqual(zf.namelist(), ["a.txt"])
        self.assertEqual([p.name for p in self.tmp.glob("*.tmp")], [])
        with mock.patch.object(bi.zipfile, "ZipFile", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                bi.write_zip(root, self.tmp / "bad.zip")
        self.assertFalse((self.tmp / "bad.zip").exists())
        self.assertEqual([p.name for p in self.tmp.glob("*.tmp")], [])

    def test_merge_checksums_rejects_path_like_names(self):
        (self.tmp / "A.zip").write_bytes(b"a")
        (self.tmp / "outside.zip").write_bytes(b"o")
        (self.tmp / "sub").mkdir()
        (self.tmp / "sub" / "B.zip").write_bytes(b"b")
        sums = self.tmp / "SHA256SUMS"
        sums.write_text(f"{'0' * 64}  A.zip\n{'1' * 64}  ../outside.zip\n{'2' * 64}  sub/B.zip\n")
        entries = bi.merge_checksums(sums, [])
        self.assertEqual(list(entries), ["A.zip"])
        self.assertEqual(sums.read_text(), f"{'0' * 64}  A.zip\n")

    def test_installer_engine_requires_python_for_every_target(self):
        for key in bi.TARGETS:
            eng = self.make_installer_engine()
            with self.assertRaises(SystemExit) as cm:
                bi.check_engine(key, eng)
            self.assertIn("Python interpreter", str(cm.exception))
            py = bi.engine_python(key, eng)
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_bytes(b"python")
            if key != "linux-x64":
                bi.check_engine(key, eng)
            for p in list(self.tmp.glob("eng-installer")):
                if p.is_dir():
                    import shutil
                    shutil.rmtree(p)

    def test_webcam_engine_requires_python_for_every_target(self):
        for key in bi.TARGETS:
            eng = self.make_webcam_engine()
            with self.assertRaises(SystemExit) as cm:
                bw.check_engine(key, eng)
            self.assertIn("Python interpreter", str(cm.exception))
            py = bi.engine_python(key, eng)
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_bytes(b"python")
            if key != "linux-x64":
                bw.check_engine(key, eng)
            for p in list(self.tmp.glob("eng-webcam")):
                if p.is_dir():
                    import shutil
                    shutil.rmtree(p)

    def test_installer_import_check_imports_every_module_and_fails_on_broken_cli(self):
        import os
        import shutil
        eng = self.make_installer_engine()
        shutil.rmtree(eng / "gx80inst")
        shutil.copytree(bi.INSTALLER / "gx80inst", eng / "gx80inst", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(ROOT / "nova_card.py", eng / "nova_card.py")
        py = bi.engine_python("linux-x64", eng)
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_bytes(b"python")
        real_run = bi.subprocess.run

        def fake_run(cmd, **kw):
            env = dict(os.environ)
            env.update(kw.get("env") or {})
            kw["env"] = env
            return real_run([sys.executable] + list(cmd[1:]), **kw)

        with mock.patch.object(bi.subprocess, "run", side_effect=fake_run) as proc:
            bi.check_engine("linux-x64", eng)
        self.assertIn("gx80inst.cli", proc.call_args.args[0][-1])
        (eng / "gx80inst" / "cli.py").write_text("raise RuntimeError('broken cli')\n", encoding="utf-8")
        with mock.patch.object(bi.subprocess, "run", side_effect=fake_run):
            with self.assertRaises(SystemExit) as cm:
                bi.check_engine("linux-x64", eng)
        self.assertIn("fails its import check", str(cm.exception))

    def test_installer_import_check_sets_no_bytecode_and_cleans_cache(self):
        eng = self.make_installer_engine()
        py = bi.engine_python("linux-x64", eng)
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_bytes(b"python")
        cache = eng / "gx80inst" / "__pycache__"
        cache.mkdir()
        (cache / "x.pyc").write_bytes(b"cache")
        with mock.patch.object(bi.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="imports ok", stderr="")) as proc:
            bi.check_engine("linux-x64", eng)
        self.assertEqual(proc.call_args.kwargs["env"].get("PYTHONDONTWRITEBYTECODE"), "1")
        self.assertFalse(cache.exists())
        with mock.patch.object(bi.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="imports ok", stderr="boom")):
            with self.assertRaises(SystemExit) as cm:
                bi.check_engine("linux-x64", eng)
        self.assertIn("fails its import check", str(cm.exception))

    def test_webcam_checks_require_libusb_library(self):
        eng = self.make_webcam_engine()
        (eng / "libusb" / "libusb-1.0.so").unlink()
        py = bi.engine_python("win-x64", eng)
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_bytes(b"python")
        with self.assertRaises(SystemExit) as cm:
            bw.check_engine("win-x64", eng)
        self.assertIn("no libusb library", str(cm.exception))

    def test_webcam_checks_check_returncode_and_no_bytecode(self):
        eng = self.make_webcam_engine()
        py = bi.engine_python("linux-x64", eng)
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_bytes(b"python")
        cache = eng / "gx80webcam" / "__pycache__"
        cache.mkdir()
        (cache / "x.pyc").write_bytes(b"cache")
        ok = SimpleNamespace(returncode=0, stdout="imports ok", stderr="")
        selfcheck = SimpleNamespace(returncode=0, stdout="NOVA Webcam check -> OK", stderr="")
        with mock.patch.object(bw.subprocess, "run", side_effect=[ok, selfcheck]) as proc:
            bw.check_engine("linux-x64", eng)
        for call in proc.call_args_list:
            self.assertEqual(call.kwargs["env"].get("PYTHONDONTWRITEBYTECODE"), "1")
        self.assertFalse(cache.exists())
        bad = SimpleNamespace(returncode=1, stdout="-> OK", stderr="boom")
        with mock.patch.object(bw.subprocess, "run", side_effect=[ok, bad]):
            with self.assertRaises(SystemExit) as cm:
                bw.check_engine("linux-x64", eng)
        self.assertIn("self check fails", str(cm.exception))


class TestLibusbWheelVerification(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.filename = "libusb_package-1.0.26.4-py3-none-manylinux2014_x86_64.whl"
        self.wheel = self.tmp / "wheel.whl"
        with zipfile.ZipFile(self.wheel, "w") as z:
            z.writestr("libusb-1.0.so", b"libusb")
            z.writestr("libusb_package-1.0.26.4.dist-info/licenses/LICENSE", b"licence")
        self.wheel_bytes = self.wheel.read_bytes()
        self.digest = sha(self.wheel_bytes)
        self.installer = self.tmp / "installer"
        self.installer.mkdir()
        (self.installer / "libusb-pins.txt").write_text(f"sha256:{self.digest}\n")

    def tearDown(self):
        self._td.cleanup()

    def meta(self):
        return {"urls": [{"filename": self.filename, "url": "https://example.invalid/wheel.whl",
                          "digests": {"sha256": self.digest}}]}

    def test_library_and_licence_use_verified_wheel(self):
        def fake_fetch(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(self.wheel_bytes)
            return dest

        with mock.patch.object(bi, "INSTALLER", self.installer), mock.patch.object(bi, "CACHE", self.tmp / "cache"), \
                mock.patch.object(bi, "getjson", return_value=self.meta()), \
                mock.patch.object(bi, "fetch", side_effect=fake_fetch):
            self.assertEqual(bi.libusb_library("manylinux2014_x86_64", "libusb-1.0.so"), (b"libusb", "libusb-1.0.so"))
            self.assertEqual(bi.libusb_wrapper_licence("manylinux2014_x86_64"), b"licence")

    def test_licence_rejects_corrupted_wheel(self):
        def bad_fetch(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"tampered")
            return dest

        with mock.patch.object(bi, "INSTALLER", self.installer), mock.patch.object(bi, "CACHE", self.tmp / "cache"), \
                mock.patch.object(bi, "getjson", return_value=self.meta()), \
                mock.patch.object(bi, "fetch", side_effect=bad_fetch):
            with self.assertRaises(SystemExit) as cm:
                bi.libusb_wrapper_licence("manylinux2014_x86_64")
        self.assertIn("hash-checked", str(cm.exception))
        self.assertFalse((self.tmp / "cache" / self.filename).exists())

    def test_missing_tag_is_a_clean_error(self):
        meta = {"urls": [{"filename": "other-1.0-py3-none-any.whl", "url": "https://example.invalid/other.whl",
                          "digests": {"sha256": self.digest}}]}
        with mock.patch.object(bi, "INSTALLER", self.installer), mock.patch.object(bi, "CACHE", self.tmp / "cache"), \
                mock.patch.object(bi, "getjson", return_value=meta):
            with self.assertRaises(SystemExit) as cm:
                bi.libusb_wrapper_licence("manylinux2014_x86_64")
        self.assertIn("no libusb-package", str(cm.exception))


class TestPackageLayouts(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def fake_app(self, icon: str) -> Path:
        app = self.tmp / "fake-app"
        (app / "assets").mkdir(parents=True)
        (app / "assets" / icon).write_bytes(b"icon")
        return app

    def docs(self, name: str) -> dict[str, Path]:
        p = self.tmp / name
        p.write_text("guide")
        return {"GUIDE.md": p}

    def licenses(self) -> dict[str, Path]:
        out = {}
        for n in ("LICENSE.txt", "THIRD-PARTY-NOTICES.txt"):
            p = self.tmp / n
            p.write_text(n)
            out[n] = p
        return out

    def test_installer_macos_package_has_root_docs(self):
        app = self.fake_app("icon.icns")
        work, out = self.tmp / "work", self.tmp / "out"

        def fake_build_engine(key, stage, ver=None):
            eng = stage / "engine"
            eng.mkdir(parents=True)
            (eng / "dummy").write_text("x")
            return eng

        with mock.patch.object(bi, "APP", app), mock.patch.object(bi, "WORK", work), mock.patch.object(bi, "OUT", out), \
                mock.patch.object(bi, "DOC_SOURCES", self.docs("INSTALL.md")), \
                mock.patch.object(bi, "LICENSES", self.licenses()), \
                mock.patch.object(bi, "build_engine", side_effect=fake_build_engine), \
                mock.patch.object(bi, "dotnet_publish") as publish:
            dest = bi.package("osx-arm64", "1.0.0")
        with zipfile.ZipFile(dest) as z:
            names = set(z.namelist())
            self.assertIn("docs/GUIDE.md", names)
            self.assertIn("Fix-macOS.command", names)
            mode = (z.getinfo("Fix-macOS.command").external_attr >> 16) & 0o777
        self.assertEqual(mode, 0o755)
        publish.assert_called_once_with("osx-arm64", work / "osx-arm64" / "NOVA Installer.app" / "Contents" / "MacOS", "1.0.0")

    def test_webcam_macos_package_has_root_docs(self):
        app = self.fake_app("icon.icns")
        work, out = self.tmp / "work", self.tmp / "out"

        def fake_build_engine(key, stage):
            eng = stage / "engine"
            eng.mkdir(parents=True)
            (eng / "dummy").write_text("x")
            return eng

        with mock.patch.object(bw, "APP", app), mock.patch.object(bw, "WORK", work), mock.patch.object(bw, "OUT", out), \
                mock.patch.object(bw, "DOC_SOURCES", self.docs("WEBCAM.md")), \
                mock.patch.object(bw, "LICENSES", self.licenses()), \
                mock.patch.object(bw, "build_engine", side_effect=fake_build_engine), \
                mock.patch.object(bw, "dotnet_publish") as publish:
            dest = bw.package("osx-arm64", "1.0.0")
        with zipfile.ZipFile(dest) as z:
            names = set(z.namelist())
            self.assertIn("docs/GUIDE.md", names)
            self.assertIn("Fix-macOS.command", names)
            mode = (z.getinfo("Fix-macOS.command").external_attr >> 16) & 0o777
        self.assertEqual(mode, 0o755)
        publish.assert_called_once_with("osx-arm64", work / "osx-arm64" / "NOVA Webcam.app" / "Contents" / "MacOS", "1.0.0")

    def test_webcam_build_cleans_staging_and_keeps_on_request(self):
        work, out = self.tmp / "work", self.tmp / "out"
        for extra in ([], ["--keep-stage"]):
            if work.exists():
                import shutil
                shutil.rmtree(work)
            work.mkdir()
            (work / "junk").write_text("x")
            argv = ["build_webcam.py", "--only", "linux-x64", "--version", "1.0.0"] + extra
            with mock.patch.object(bw, "WORK", work), mock.patch.object(bw, "OUT", out), \
                    mock.patch.object(bw, "read_engine_version", return_value="1.0.0"), \
                    mock.patch.object(bw, "package", return_value=self.tmp / "pkg") as pkg, \
                    mock.patch.object(bw, "write_checksums"), mock.patch.object(sys, "argv", argv):
                self.assertEqual(bw.main(), 0)
            self.assertEqual(work.exists(), bool(extra), extra)

    def test_importing_webcam_builder_does_not_replace_installer_mode_for(self):
        self.assertEqual(bi.mode_for.__module__, "build_installers")
        root = self.tmp / "root"
        root.mkdir()
        (root / "x").write_text("x")
        dest = self.tmp / "x.zip"
        bi.write_zip(root, dest, mode_fn=lambda p, rel: 0o700)
        with zipfile.ZipFile(dest) as z:
            info = z.getinfo("x")
        self.assertEqual((info.external_attr >> 16) & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
