#!/usr/bin/env python3
"""Offline tests for make_release.py and nova_card.py.  Run from this folder:  python -m unittest -v"""
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import make_release as mr  # noqa: E402
import nova_card as nc  # noqa: E402
import build_installers as bi  # noqa: E402
import build_webcam as bw  # noqa: E402


def make_build(root: Path) -> tuple[Path, Path]:
    """Mimic mod/out/b16 (payload) + mod/out/card_b16 (data files)."""
    b, c = root / "b16", root / "card_b16"
    b.mkdir(parents=True)
    c.mkdir(parents=True)
    (b / "GX80LDR_nova.BIN").write_bytes(b"NOVA-PAYLOAD" + bytes(range(256)) * 8)
    (b / "nova.sym").write_text("ignored")
    (c / "NOVALUTS.BIN").write_bytes(os.urandom(4096))
    (c / "THEME2UI.BIN").write_bytes(b"theme2ui" * 50)
    (c / "THEMEDCW.BIN").write_bytes(b"themedcw" * 70)
    (c / "LUTS").mkdir()
    (c / "LUTS" / "V709.CUB").write_bytes(b"LUT_3D_SIZE 2\n")
    return b, c


def run(fn, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = fn(argv)
    return rc, out.getvalue(), err.getvalue()


def rewrite_zip(src: Path, dst: Path, change=None, drop=None):
    with zipfile.ZipFile(src) as zi, zipfile.ZipFile(dst, "w") as zo:
        for info in zi.infolist():
            if info.filename == drop:
                continue
            data = zi.read(info.filename)
            if info.filename == change:
                data = bytes([data[0] ^ 0xFF]) + data[1:]
            zo.writestr(info, data)


class Base(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.b, self.c = make_build(self.tmp / "build")
        self.out = self.tmp / "out"
        self.zip, self.digest, self.manifest = mr.make_release(
            [self.b, self.c], "1.2.3-dev", self.out, api_level=3, build_date="2026-11-20T20:55:00Z")
        self.card = self.tmp / "card"
        (self.card / "DCIM" / "100_PANA").mkdir(parents=True)
        (self.card / "DCIM" / "100_PANA" / "P1000001.JPG").write_bytes(b"photo")

    def tearDown(self):
        self._td.cleanup()


class TestDispatcherLayout(unittest.TestCase):
    """CARD=1 builds (mod/out/card_<build>/): dispatcher GX80LDR.BIN + NOVA12.BIN + NOVA13.BIN."""
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.b, self.c = make_build(self.tmp / "build")
        (self.c / "GX80LDR.BIN").write_bytes(b"DISP" * 500)          # 2000 B dispatcher
        (self.c / "NOVA12.BIN").write_bytes(b"N12" + os.urandom(3000))
        (self.c / "NOVA13.BIN").write_bytes(b"N13" + os.urandom(3000))

    def tearDown(self):
        self._td.cleanup()

    def test_card_layout(self):
        z, _, m = mr.make_release([self.c, self.b], "1.0.0-rc.1", self.tmp / "out", build_date="2026-11-22T12:00:00Z")
        with zipfile.ZipFile(z) as zf:
            names = set(zf.namelist())
            self.assertTrue({"GX80LDR.BIN", "NOVA12.BIN", "NOVA13.BIN"} <= names)
            self.assertEqual(zf.read("GX80LDR.BIN"), (self.c / "GX80LDR.BIN").read_bytes())   # the dispatcher, not the payload
        self.assertEqual(m["firmware"], ["1.2", "1.3"])

    def test_payload_as_dispatcher_refused(self):
        (self.c / "GX80LDR.BIN").write_bytes(b"x" * 5000)
        with self.assertRaises(mr.ReleaseError):
            mr.make_release([self.c], "1.0.0-rc.1", self.tmp / "out", build_date="2026-11-22T12:00:00Z")

    def test_missing_nova13_refused(self):
        (self.c / "NOVA13.BIN").unlink()
        with self.assertRaises(mr.ReleaseError):
            mr.make_release([self.c], "1.0.0-rc.1", self.tmp / "out", build_date="2026-11-22T12:00:00Z")

    def test_readme_describes_dual_firmware_layout(self):
        z, _, _ = mr.make_release([self.c], "1.0.0-rc.1", self.tmp / "out", build_date="2026-11-22T12:00:00Z")
        with zipfile.ZipFile(z) as zf:
            txt = zf.read("README.txt").decode("utf-8")
        self.assertIn("GX80LDR.BIN starts NOVA12.BIN or NOVA13.BIN", txt)
        self.assertNotIn("single-file layout", txt)
        self.assertNotIn("INSTALL-FIRST-TIME.md", txt)

    def test_install_on_card(self):
        z, _, _ = mr.make_release([self.c], "1.0.0-rc.1", self.tmp / "out", build_date="2026-11-22T12:00:00Z")
        card = self.tmp / "card"; (card / "DCIM").mkdir(parents=True)
        rc, out, err = run(nc.main, ["install", str(z), str(card)])
        self.assertEqual(rc, 0, out + err)
        for n in ("GX80LDR.BIN", "NOVA12.BIN", "NOVA13.BIN"):
            self.assertEqual((card / n).read_bytes(), (self.c / n).read_bytes())


class TestManifest(Base):
    def test_layout_and_manifest(self):
        with zipfile.ZipFile(self.zip) as zf:
            names = zf.namelist()
            self.assertEqual(names, sorted(names))
            self.assertEqual(set(names), {"GX80LDR.BIN", "NOVALUTS.BIN", "THEME2UI.BIN", "THEMEDCW.BIN",
                                          "README.txt", "NOVA-MANIFEST.json"})
            m = json.loads(zf.read("NOVA-MANIFEST.json"))
            for f in m["files"]:
                data = zf.read(f["path"])
                self.assertEqual(f["size"], len(data))
                self.assertEqual(f["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(zf.read("GX80LDR.BIN"), (self.b / "GX80LDR_nova.BIN").read_bytes())
            self.assertTrue(all(i.date_time == mr.ZIP_DATE_TIME for i in zf.infolist()))
        self.assertEqual(m["version"], "1.2.3-dev")
        self.assertEqual(m["loader_api_level"], 3)
        self.assertIsInstance(m["loader_api_level"], int)
        self.assertEqual(m["build_date"], "2026-11-20T20:55:00Z")
        self.assertEqual(self.digest, hashlib.sha256(self.zip.read_bytes()).hexdigest())
        self.assertIn(self.digest, (self.out / (self.zip.name + ".sha256")).read_text())

    def test_deterministic(self):
        os.utime(self.c / "NOVALUTS.BIN", (1, 1))  # mtimes must not matter when a date is given
        _, d2, _ = mr.make_release([self.b, self.c], "1.2.3-dev", self.tmp / "out2", api_level=3,
                                   build_date="2026-11-20T20:55:00Z")
        self.assertEqual(self.digest, d2)

    def test_luts_only_on_request(self):
        z, _, m = mr.make_release([self.b, self.c], "1.0.0", self.tmp / "o3", include_luts=True,
                                  build_date="2026-01-01T00:00:00Z")
        self.assertIn("LUTS/V709.CUB", [f["path"] for f in m["files"]])

    def test_bad_version_and_missing_required(self):
        with self.assertRaises(mr.ReleaseError):
            mr.make_release([self.b, self.c], "0.9", self.tmp / "o4")
        (self.c / "THEMEDCW.BIN").unlink()
        with self.assertRaises(mr.ReleaseError):
            mr.make_release([self.b, self.c], "0.9.0", self.tmp / "o4")

    def test_conflicting_copies_rejected(self):
        (self.b / "NOVALUTS.BIN").write_bytes(b"other")
        with self.assertRaises(mr.ReleaseError):
            mr.make_release([self.b, self.c], "0.9.0", self.tmp / "o5")

    def test_user_state_never_shipped(self):
        cfg = self.tmp / "NOVA.CFG"
        cfg.write_bytes(b"x")
        with self.assertRaises(mr.ReleaseError):
            mr.make_release([self.b, self.c], "0.9.0", self.tmp / "o6", extras=[cfg])

    def test_cli_prints_hash(self):
        rc, out, _ = run(mr.main, [str(self.b), str(self.c), "--version", "1.2.3-dev", "--api-level", "3",
                                   "--build-date", "2026-11-20T20:55:00Z", "--out", str(self.tmp / "o7")])
        self.assertEqual(rc, 0)
        self.assertIn(f"SHA-256 {self.digest}", out)


class TestExtraAndLuts(Base):
    def release(self, extras=None, include_luts=False, out="o"):
        return mr.make_release([self.b, self.c], "1.2.3", self.tmp / out, build_date="2026-11-20T20:55:00Z",
                               include_luts=include_luts, extras=extras)

    def test_extra_replacing_core_file_is_rejected(self):
        extra = self.tmp / "NOVALUTS.BIN"
        extra.write_bytes(b"not the real LUT pack")
        with self.assertRaises(mr.ReleaseError) as cm:
            self.release(extras=[extra])
        msg = str(cm.exception)
        self.assertIn("NOVALUTS.BIN", msg)
        self.assertIn(str(self.c / "NOVALUTS.BIN"), msg)       # names the file it would have replaced
        self.assertIn(str(extra), msg)

    def test_extra_with_reserved_name_is_rejected(self):
        for name in ("README.txt", "readme.TXT", "NOVA-MANIFEST.json", "nova-manifest.JSON"):
            extra = self.tmp / name
            extra.write_bytes(b"x")
            with self.assertRaises(mr.ReleaseError) as cm:
                self.release(extras=[extra], out="o-res-" + name.replace(".", "_"))
            self.assertIn("replace the release's own", str(cm.exception))

    def test_two_extras_with_the_same_name_are_rejected(self):
        a, b = self.tmp / "a", self.tmp / "b"
        a.mkdir(); b.mkdir()
        (a / "EXTRA.TXT").write_bytes(b"one")
        (b / "EXTRA.TXT").write_bytes(b"two")
        with self.assertRaises(mr.ReleaseError):
            self.release(extras=[a / "EXTRA.TXT", b / "EXTRA.TXT"], out="o-dup")

    def test_unique_extra_is_shipped(self):
        extra = self.tmp / "EXTRA.TXT"
        extra.write_bytes(b"hello")
        z, _, m = self.release(extras=[extra])
        with zipfile.ZipFile(z) as zf:
            self.assertEqual(zf.read("EXTRA.TXT"), b"hello")
        self.assertIn("EXTRA.TXT", [f["path"] for f in m["files"]])

    def test_lut_names_differing_only_in_case(self):
        # Simulate two names that differ only in case: a case-insensitive filesystem (macOS, Windows) cannot hold
        # both real files in one folder.
        lut_dir = self.c / "LUTS"
        same = b"LUT_3D_SIZE 2\n"

        class Entry:
            def __init__(self, name, data):
                self.name = name
                self.data = data

            def is_file(self):
                return True

            def read_bytes(self):
                return self.data

            def __lt__(self, other):
                return self.name < other.name

        real_iterdir = Path.iterdir

        def fake_iterdir(path):
            if path == lut_dir:
                return iter([Entry("V709.CUB", same), Entry("v709.cub", same)])
            return real_iterdir(path)

        with mock.patch.object(Path, "iterdir", fake_iterdir):
            z, _, m = self.release(include_luts=True, out="o-lut-same")
        luts = [f["path"] for f in m["files"] if f["path"].startswith("LUTS/")]
        self.assertEqual(luts, ["LUTS/V709.CUB"])             # identical files: one entry, no error

        def fake_iterdir_diff(path):
            if path == lut_dir:
                return iter([Entry("V709.CUB", same), Entry("v709.cub", same + b"# different\n")])
            return real_iterdir(path)

        with mock.patch.object(Path, "iterdir", fake_iterdir_diff):
            with self.assertRaises(mr.ReleaseError) as cm:
                self.release(include_luts=True, out="o-lut-diff")
        self.assertIn("LUTS/V709.CUB", str(cm.exception))


class TestReadmeAndDates(Base):
    def test_legacy_readme_does_not_mention_dual_layout_or_missing_file(self):
        with zipfile.ZipFile(self.zip) as zf:
            txt = zf.read("README.txt").decode("utf-8")
        self.assertNotIn("INSTALL-FIRST-TIME.md", txt)
        self.assertIn("single-file layout", txt)
        self.assertNotIn("starts NOVA12.BIN", txt)
        self.assertIn("github.com/frxncyyy/nova", txt)
        self.assertEqual(self.manifest.get("firmware"), None)

    def test_bad_source_date_epoch_is_a_clean_error(self):
        for bad in ("not-a-number", "12.5", "-5", ""):
            env = {"SOURCE_DATE_EPOCH": bad}
            with mock.patch.dict(os.environ, env):
                if bad == "":
                    continue                                      # empty means unset: uses file mtime
                with self.assertRaises(mr.ReleaseError) as cm:
                    mr.make_release([self.b, self.c], "1.0.0", self.tmp / "o-sde")
                self.assertIn("SOURCE_DATE_EPOCH", str(cm.exception))
                rc, out, err = run(mr.main, [str(self.b), str(self.c), "--version", "1.0.0",
                                              "--out", str(self.tmp / "o-sde-cli")])
                self.assertEqual(rc, 1)
                self.assertIn("SOURCE_DATE_EPOCH", err)
                self.assertNotIn("Traceback", err)

    def test_failed_write_leaves_old_release_intact_and_no_temp_file(self):
        out = self.tmp / "o-atomic"
        z, digest, _ = mr.make_release([self.b, self.c], "1.0.0", out, build_date="2026-11-20T20:55:00Z")
        before = z.read_bytes()
        before_sum = (out / (z.name + ".sha256")).read_bytes()
        with mock.patch.object(mr.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                mr.make_release([self.b, self.c], "1.0.0", out, build_date="2027-01-01T00:00:00Z")
        self.assertEqual(z.read_bytes(), before)
        self.assertEqual((out / (z.name + ".sha256")).read_bytes(), before_sum)
        self.assertEqual(list(out.glob("*.tmp")), [])


class TestChecksums(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def h(self, name: str) -> str:
        return hashlib.sha256((self.tmp / name).read_bytes()).hexdigest()

    def test_merge_keeps_other_archives_and_drops_deleted_ones(self):
        a, b, c = self.tmp / "A.tar.gz", self.tmp / "B.zip", self.tmp / "C.zip"
        for p, data in ((a, b"a"), (b, b"b"), (c, b"c")):
            p.write_bytes(data)
        sums = self.tmp / "SHA256SUMS"
        sums.write_text(f"{'0' * 64}  {a.name}\n" + f"{'1' * 64}  GONE.tar.gz\n")
        entries = bi.merge_checksums(sums, [a, b])
        lines = sums.read_text().splitlines()
        want = {a.name: self.h(a.name), b.name: self.h(b.name)}
        self.assertEqual(lines, [f"{h}  {n}" for n, h in sorted(want.items())])
        self.assertEqual(entries, {a.name: self.h(a.name), b.name: self.h(b.name)})
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])
        c.unlink()                                                     # a file that disappeared is pruned
        entries = bi.merge_checksums(sums, [])
        self.assertEqual(sorted(entries), [a.name, b.name])
        b.unlink()
        entries = bi.merge_checksums(sums, [])
        self.assertEqual(sorted(entries), [a.name])

    def test_create_when_missing_and_parse_comments_or_blank_lines(self):
        sums = self.tmp / "SHA256SUMS-webcam"
        a = self.tmp / "W1.zip"; a.write_bytes(b"w1")
        entries = bi.merge_checksums(sums, [a])
        self.assertEqual(entries, {a.name: self.h(a.name)})
        sums.write_text("\nnot-a-checksum-line\n" + sums.read_text())
        b = self.tmp / "W2.zip"; b.write_bytes(b"w2")
        entries = bi.merge_checksums(sums, [b])
        self.assertEqual(sorted(entries), [a.name, b.name])

    def test_build_webcam_write_checksums_keeps_other_targets(self):
        w1, w2 = self.tmp / "NOVA-Webcam-1.0-windows-x64.zip", self.tmp / "NOVA-Webcam-1.0-linux-x64.tar.gz"
        w1.write_bytes(b"win"); w2.write_bytes(b"lin")
        with mock.patch.object(bw, "OUT", self.tmp):
            bw.write_checksums([w1])                                   # --only win-x64 first
            bw.write_checksums([w2])                                   # then only linux-x64: win entry must stay
            lines = (self.tmp / "SHA256SUMS-webcam").read_text().splitlines()
        self.assertEqual(lines, sorted([f"{self.h(w1.name)}  {w1.name}", f"{self.h(w2.name)}  {w2.name}"]))
        w1.unlink()
        with mock.patch.object(bw, "OUT", self.tmp):
            bw.write_checksums([w2])
        self.assertEqual((self.tmp / "SHA256SUMS-webcam").read_text().splitlines(),
                         [f"{self.h(w2.name)}  {w2.name}"])


class TestVerify(Base):
    def test_ok(self):
        rc, out, _ = run(nc.main, ["verify", str(self.zip)])
        self.assertEqual(rc, 0, out)
        self.assertIn("1.2.3-dev", out)

    def test_corrupted_file(self):
        bad = self.tmp / "bad.zip"
        rewrite_zip(self.zip, bad, change="NOVALUTS.BIN")
        rc, _, err = run(nc.main, ["verify", str(bad)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("NOVALUTS.BIN", err)
        self.assertIn("corrupted", err)

    def test_missing_file(self):
        bad = self.tmp / "bad.zip"
        rewrite_zip(self.zip, bad, drop="THEME2UI.BIN")
        rc, _, err = run(nc.main, ["verify", str(bad)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("THEME2UI.BIN: MISSING", err)

    def test_missing_manifest_and_not_a_zip(self):
        bad = self.tmp / "bad.zip"
        rewrite_zip(self.zip, bad, drop="NOVA-MANIFEST.json")
        self.assertEqual(run(nc.main, ["verify", str(bad)])[0], nc.EXIT_MISMATCH)
        junk = self.tmp / "junk.zip"
        junk.write_bytes(b"not a zip")
        self.assertEqual(run(nc.main, ["verify", str(junk)])[0], nc.EXIT_MISMATCH)
        self.assertEqual(run(nc.main, ["verify", str(self.tmp / "nope.zip")])[0], nc.EXIT_USAGE)

    def test_unsafe_path_rejected(self):
        with self.assertRaises(nc.NovaError):
            nc.check_member_path("../GX80LDR.BIN")
        with self.assertRaises(nc.NovaError):
            nc.check_member_path("NOVA.CFG")

    def zip_with_manifest(self, name, mutate):
        dst = self.tmp / name
        with zipfile.ZipFile(self.zip) as zi:
            m = json.loads(zi.read("NOVA-MANIFEST.json"))
            mutate(m)
            with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
                for n in zi.namelist():
                    data = (json.dumps(m) + "\n").encode("utf-8") if n == "NOVA-MANIFEST.json" else zi.read(n)
                    zo.writestr(n, data)
        return dst

    def test_manifest_format_must_be_a_positive_integer(self):
        for fmt in (0, -1, True, False, "1", None, 2):
            m = json.loads(json.dumps(self.manifest))
            m["format"] = fmt
            with self.assertRaises(nc.NovaError, msg=repr(fmt)):
                nc.validate_manifest(m)
            bad = self.zip_with_manifest(f"fmt-{fmt!r}.zip".replace("/", "_"), lambda mm: mm.__setitem__("format", fmt))
            rc, out, err = run(nc.main, ["verify", str(bad)])
            self.assertEqual(rc, nc.EXIT_MISMATCH if fmt != 2 else nc.EXIT_USAGE, (fmt, out, err))
            self.assertNotIn("Traceback", err)

    def test_declared_size_mismatch_is_refused_without_reading_the_entry(self):
        def bump(m):
            for f in m["files"]:
                if f["path"] == "NOVALUTS.BIN":
                    f["size"] += 10
        bad = self.zip_with_manifest("size-mismatch.zip", bump)
        real_read = zipfile.ZipFile.read
        seen = []

        def spy(zself, name, *a, **k):
            seen.append(name)
            return real_read(zself, name, *a, **k)
        with mock.patch.object(zipfile.ZipFile, "read", spy):
            rc, out, err = run(nc.main, ["verify", str(bad)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("NOVALUTS.BIN", err)
        self.assertIn("size", err)
        self.assertNotIn("NOVALUTS.BIN", seen)                    # refused before decompressing it
        self.assertIn("NOVA-MANIFEST.json", seen)

    def test_encrypted_entry_is_a_clean_error(self):
        dst = self.tmp / "encrypted.zip"
        dst.write_bytes(self.zip.read_bytes())
        raw = bytearray(dst.read_bytes())
        with zipfile.ZipFile(dst) as zf:
            info = zf.getinfo("NOVALUTS.BIN")
        h = info.header_offset
        self.assertEqual(raw[h:h + 4], b"PK\x03\x04")
        raw[h + 6:h + 8] = (int.from_bytes(raw[h + 6:h + 8], "little") | 1).to_bytes(2, "little")
        pos = 0
        while True:                                                # the same flag in the central directory entry
            i = raw.find(b"PK\x01\x02", pos)
            self.assertGreaterEqual(i, 0)
            nlen = int.from_bytes(raw[i + 28:i + 30], "little")
            if bytes(raw[i + 46:i + 46 + nlen]) == b"NOVALUTS.BIN":
                raw[i + 8:i + 10] = (int.from_bytes(raw[i + 8:i + 10], "little") | 1).to_bytes(2, "little")
                break
            pos = i + 4
        dst.write_bytes(bytes(raw))
        with zipfile.ZipFile(dst) as zf:                           # Python itself now refuses to read that entry
            with self.assertRaises(RuntimeError):
                zf.read("NOVALUTS.BIN")
        rc, out, err = run(nc.main, ["verify", str(dst)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("encrypted", err)
        self.assertNotIn("Traceback", err)

    def test_zip_read_exceptions_are_clean_errors(self):
        real_read = zipfile.ZipFile.read
        for exc in (RuntimeError("File is encrypted, password required"),
                    NotImplementedError("That compression method is not supported"),
                    EOFError("truncated"),
                    ValueError("bad CRC")):
            def fake(zself, name, *a, **k):
                if name == "NOVALUTS.BIN":
                    raise exc
                return real_read(zself, name, *a, **k)
            with mock.patch.object(zipfile.ZipFile, "read", fake):
                rc, out, err = run(nc.main, ["verify", str(self.zip)])
            self.assertEqual(rc, nc.EXIT_MISMATCH, (exc, out, err))
            self.assertIn("NOVALUTS.BIN", err)
            self.assertIn("cannot be read", err)
            self.assertNotIn("Traceback", err)

    def test_oversized_manifest_is_refused(self):
        with mock.patch.object(nc, "MAX_MANIFEST_BYTES", 10):
            rc, out, err = run(nc.main, ["verify", str(self.zip)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("too big", err)


class TestCard(Base):
    def install(self, *extra):
        return run(nc.main, ["install", str(self.zip), str(self.card), *extra])

    def test_install_fresh(self):
        rc, out, err = self.install()
        self.assertEqual(rc, 0, err)
        for f in self.manifest["files"]:
            self.assertEqual(hashlib.sha256((self.card / f["path"]).read_bytes()).hexdigest(), f["sha256"])
        self.assertTrue((self.card / "NOVA-MANIFEST.json").is_file())
        self.assertFalse((self.card / "NOVA-backup").exists())  # nothing to back up
        self.assertFalse(list(self.card.glob("*.novatmp")))
        rc, out, _ = run(nc.main, ["status", str(self.card)])
        self.assertEqual(rc, 0, out)
        self.assertIn("NOVA 1.2.3-dev", out)

    def test_backup_and_user_files_kept(self):
        (self.card / "GX80LDR.BIN").write_bytes(b"old payload")
        (self.card / "NOVA.CFG").write_bytes(b"my settings")
        (self.card / "LUTS").mkdir()
        (self.card / "LUTS" / "MINE.CUB").write_bytes(b"my lut")
        rc, out, err = self.install()
        self.assertEqual(rc, 0, err)
        backups = list((self.card / "NOVA-backup").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "GX80LDR.BIN").read_bytes(), b"old payload")
        self.assertEqual((backups[0] / "NOVA.CFG").read_bytes(), b"my settings")
        self.assertEqual((self.card / "NOVA.CFG").read_bytes(), b"my settings")
        self.assertEqual((self.card / "LUTS" / "MINE.CUB").read_bytes(), b"my lut")
        self.assertEqual((self.card / "GX80LDR.BIN").read_bytes(), (self.b / "GX80LDR_nova.BIN").read_bytes())
        # second install: a new backup folder, the first one is not overwritten
        self.assertEqual(self.install()[0], 0)
        self.assertEqual(len(list((self.card / "NOVA-backup").iterdir())), 2)

    def test_sample_lut_does_not_overwrite_user_lut(self):
        z, _, _ = mr.make_release([self.b, self.c], "1.0.0", self.tmp / "o", include_luts=True,
                                  build_date="2026-01-01T00:00:00Z")
        (self.card / "LUTS").mkdir()
        (self.card / "LUTS" / "V709.CUB").write_bytes(b"user edited")
        rc, out, err = run(nc.main, ["install", str(z), str(self.card)])
        self.assertEqual(rc, 0, err)
        self.assertEqual((self.card / "LUTS" / "V709.CUB").read_bytes(), b"user edited")
        self.assertIn("kept your existing LUTS/V709.CUB", out)

    def test_install_refuses_corrupt_archive(self):
        bad = self.tmp / "bad.zip"
        rewrite_zip(self.zip, bad, change="GX80LDR.BIN")
        rc, _, _ = run(nc.main, ["install", str(bad), str(self.card)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertFalse((self.card / "GX80LDR.BIN").exists())

    def test_dcim_check(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        rc, _, err = run(nc.main, ["install", str(self.zip), str(plain)])
        self.assertEqual(rc, nc.EXIT_USAGE)
        self.assertIn("DCIM", err)
        self.assertEqual(list(plain.iterdir()), [])
        rc, _, _ = run(nc.main, ["remove", str(plain)])
        self.assertEqual(rc, nc.EXIT_USAGE)
        rc, _, err = run(nc.main, ["install", str(self.zip), str(plain), "--force"])
        self.assertEqual(rc, 0, err)
        self.assertTrue((plain / "GX80LDR.BIN").is_file())

    def test_dcim_lowercase_accepted(self):
        card2 = self.tmp / "card2"
        (card2 / "dcim").mkdir(parents=True)
        self.assertEqual(run(nc.main, ["install", str(self.zip), str(card2)])[0], 0)

    def test_status_detects_change_and_absence(self):
        rc, out, _ = run(nc.main, ["status", str(self.card)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("not installed", out)
        self.install()
        (self.card / "THEMEDCW.BIN").write_bytes(b"tampered")
        rc, out, _ = run(nc.main, ["status", str(self.card)])
        self.assertEqual(rc, nc.EXIT_MISMATCH)
        self.assertIn("CHANGED  THEMEDCW.BIN", out)

    def test_remove(self):
        self.install()
        (self.card / "NOVA.CFG").write_bytes(b"settings")
        (self.card / "NOVACS01.BIN").write_bytes(b"custom set")
        (self.card / "LUTS").mkdir()
        (self.card / "LUTS" / "MINE.CUB").write_bytes(b"lut")
        rc, out, err = run(nc.main, ["remove", str(self.card)])
        self.assertEqual(rc, 0, err)
        left = sorted(p.name for p in self.card.iterdir())
        self.assertEqual(left, ["DCIM", "LUTS", "NOVA-removed"])
        self.assertEqual((self.card / "DCIM" / "100_PANA" / "P1000001.JPG").read_bytes(), b"photo")
        self.assertEqual((self.card / "LUTS" / "MINE.CUB").read_bytes(), b"lut")
        moved = sorted(p.name for p in next((self.card / "NOVA-removed").iterdir()).iterdir())
        self.assertEqual(moved, sorted(["GX80LDR.BIN", "NOVALUTS.BIN", "THEME2UI.BIN", "THEMEDCW.BIN",
                                        "README.txt", "NOVA-MANIFEST.json", "NOVA.CFG", "NOVACS01.BIN"]))
        self.assertEqual(run(nc.main, ["remove", str(self.card)])[0], 0)  # nothing left: still fine

    def test_remove_keep_settings(self):
        self.install()
        (self.card / "NOVA.CFG").write_bytes(b"settings")
        self.assertEqual(run(nc.main, ["remove", str(self.card), "--keep-settings"])[0], 0)
        self.assertTrue((self.card / "NOVA.CFG").is_file())
        self.assertFalse((self.card / "GX80LDR.BIN").exists())


if __name__ == "__main__":
    unittest.main()
