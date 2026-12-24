"""SD card handling and everything platform-dependent, with the platform SIMULATED on this Linux PC:
card discovery on Windows (drive letters), macOS (/Volumes) and Linux (/media, /run/media), case-insensitive names,
spaces and non-ASCII characters in paths, Windows path strings, read-only and full cards, libusb lookup."""
import hashlib
import json
import os
import shutil
import unittest
import zipfile
from pathlib import Path, PureWindowsPath
from unittest import mock

from helpers import P12, P13, REPO, T, fake_profile, fresh, isolate_state, nova_release_zip, paths, quiet_ui, tree
from gx80inst import EXIT_ABORTED, EXIT_START, EXIT_VERIFY, EXIT_WRITE, InstallerError, usbshim
from gx80inst import card as cardmod

isolate_state()


def make_card(base: Path, name="CARD", dcim="DCIM"):
    c = base / name
    (c / dcim / "100_PANA").mkdir(parents=True)
    (c / dcim / "100_PANA" / "P1000001.JPG").write_bytes(b"photo")
    return c


class CardBase(unittest.TestCase):
    def setUp(self):
        self.work = fresh("card")
        self.card = make_card(self.work)
        (self.card / "OLD.BIN").write_bytes(b"old")
        self.prof = fake_profile(self.work)
        p = mock.patch.object(cardmod, "verify_package", lambda t, prof, name: {"ok": True})
        p.start()
        self.addCleanup(p.stop)


class TestCardLayouts(CardBase):
    def test_flash_key_layout(self):
        cardmod.prepare(T, self.prof, self.card, "flash:key", quiet_ui(["y"]))
        self.assertEqual(hashlib.sha256((self.card / "GX80_V12.bin").read_bytes()).hexdigest(),
                         self.prof["packages"]["key"]["sha256"])
        self.assertFalse((self.card / "OLD.BIN").exists())
        self.assertEqual(len(list((self.card / "GX80HOLD").rglob("OLD.BIN"))), 1)
        self.assertTrue((self.card / "DCIM" / "100_PANA" / "P1000001.JPG").exists())
        cardmod.check_card(T, self.prof, self.card, "flash:key", quiet_ui())

    def test_v13_card_uses_v13_name(self):
        p13 = fake_profile(self.work, P13)
        cardmod.prepare(T, p13, self.card, "flash:loader6", quiet_ui(["y"]))
        self.assertTrue((self.card / "GX80_V13.bin").is_file())
        self.assertTrue((self.card / "GX80LDR.BIN").is_file())

    def test_card_file_name_follows_the_body(self):
        from gx80inst.targets import card_file_name
        for prof0, model, want in ((P12, "DMC-GX7MK2", "GX7M2V12.bin"),
                                   (P13, "DMC-GX85", "GX85_V13.bin"),
                                   (P13, "DMC-GX80", "GX80_V13.bin")):
            prof = fake_profile(self.work, prof0)
            prof["card_name"] = card_file_name(prof, model)
            card = make_card(self.work, "CARD_" + want.split(".")[0])
            cardmod.prepare(T, prof, card, "flash:key", quiet_ui(["y"]))
            self.assertTrue((card / want).is_file(), want)
            self.assertFalse((card / "GX80LDR.BIN").exists(), "flash:key needs no test payload")
            cardmod.check_card(T, prof, card, "flash:key", quiet_ui())

    def test_final_cleanup_parks_a_file_renamed_for_another_body(self):
        for alt in ("GX85_V13.bin", "GX7M2V13.bin"):
            p13 = fake_profile(self.work, P13)
            card = make_card(self.work, "FINAL_" + alt.split(".")[0])
            cardmod.prepare(T, p13, card, "flash:loader6", quiet_ui(["y"]))
            (card / "GX80_V13.bin").rename(card / alt)
            cardmod.prepare(T, p13, card, "final", quiet_ui(["y"]))
            self.assertFalse((card / alt).exists(), alt)
            self.assertEqual(len(list((card / "GX80HOLD").rglob(alt))), 1, alt)
            self.assertFalse((card / "GX80LDR.BIN").exists(), alt)

    def test_flash_loader_layout_has_test_payload(self):
        cardmod.prepare(T, self.prof, self.card, "flash:loader6", quiet_ui(["y"]))
        self.assertEqual((self.card / "GX80LDR.BIN").read_bytes(), (REPO / "loader/payload_a.bin").read_bytes())

    def test_dry_run_changes_nothing(self):
        before = tree(self.card)
        cardmod.prepare(T, self.prof, self.card, "flash:loader6", quiet_ui([]), dry_run=True)
        self.assertEqual(tree(self.card), before)

    def test_user_says_no(self):
        before = tree(self.card)
        with self.assertRaises(InstallerError) as cm:
            cardmod.prepare(T, self.prof, self.card, "flash:key", quiet_ui(["n"]))
        self.assertEqual(cm.exception.code, EXIT_ABORTED)
        self.assertEqual(tree(self.card), before)

    def test_corrupted_copy_detected(self):
        cardmod.prepare(T, self.prof, self.card, "flash:key", quiet_ui(["y"]))
        with open(self.card / "GX80_V12.bin", "r+b") as f:
            f.write(b"X")
        with self.assertRaises(InstallerError) as cm:
            cardmod.check_card(T, self.prof, self.card, "flash:key", quiet_ui())
        self.assertEqual(cm.exception.code, EXIT_VERIFY)

    def test_final_cleanup_keeps_user_files(self):
        cardmod.prepare(T, self.prof, self.card, "flash:loader6", quiet_ui(["y"]))
        (self.card / "NOVA.CFG").write_bytes(b"cfg")
        cardmod.prepare(T, self.prof, self.card, "final", quiet_ui(["y"]))
        self.assertFalse((self.card / "GX80_V12.bin").exists())
        self.assertFalse((self.card / "GX80LDR.BIN").exists())
        self.assertTrue((self.card / "NOVA.CFG").exists())

    def test_final_leaves_a_real_nova_payload_alone(self):
        (self.card / "GX80LDR.BIN").write_bytes(b"GXLD-not-the-test-payload")
        cardmod.prepare(T, self.prof, self.card, "final", quiet_ui(["y"]))
        self.assertTrue((self.card / "GX80LDR.BIN").exists())

    @unittest.skipUnless((paths.DIST_DIR / "out" / "NOVA-0.9.0-dev.zip").is_file(), "no NOVA release zip")
    def test_final_with_nova_release(self):
        z = paths.DIST_DIR / "out" / "NOVA-0.9.0-dev.zip"
        cardmod.prepare(T, self.prof, self.card, "final", quiet_ui(["y"]), nova_zip=z)
        for n in zipfile.ZipFile(z).namelist():
            if "/" not in n and n.upper().endswith(".BIN"):
                self.assertTrue((self.card / n).exists(), n)

    def test_restore_layout(self):
        cardmod.prepare(T, self.prof, self.card, "restore", quiet_ui(["y"]))
        self.assertEqual(hashlib.sha256((self.card / "GX80_V12.bin").read_bytes()).hexdigest(),
                         self.prof["packages"]["identical"]["sha256"])


class TestCardProblems(CardBase):
    def test_not_formatted_in_camera(self):
        plain = self.work / "plain"
        plain.mkdir()
        with self.assertRaises(InstallerError) as cm:
            cardmod.prepare(T, self.prof, plain, "flash:key", quiet_ui(["y"]))
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertIn("format it there", str(cm.exception))

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0,
                     "POSIX permissions only (root ignores them; Windows has no chmod 555)")
    def test_read_only_card(self):
        self.card.chmod(0o555)
        self.addCleanup(self.card.chmod, 0o755)
        with self.assertRaises(InstallerError) as cm:
            cardmod.prepare(T, self.prof, self.card, "flash:key", quiet_ui(["y"]))
        self.assertIn("LOCK", str(cm.exception))

    def test_card_full(self):
        full = shutil._ntuple_diskusage(total=64 << 20, used=63 << 20, free=1 << 20)
        with mock.patch.object(cardmod.shutil, "disk_usage", lambda p: full):
            with self.assertRaises(InstallerError) as cm:
                cardmod.prepare(T, self.prof, self.card, "flash:key", quiet_ui(["y"]))
        self.assertIn("enough free space", str(cm.exception))
        self.assertIn("1 GB", str(cm.exception))

    def test_card_path_missing(self):
        self.assertIn("not found", cardmod.check_ready(self.work / "gone", 10)[0])

    def test_lower_case_names_on_fat(self):
        """FAT/exFAT are case-insensitive: an existing lower-case dcim and gx80_v12.bin are recognised."""
        c = make_card(self.work, "LOWER", dcim="dcim")
        (c / "gx80_v12.bin").write_bytes(b"older copy")
        self.assertTrue(cardmod.has_dcim(c))
        cardmod.prepare(T, self.prof, c, "flash:key", quiet_ui(["y"]))
        names = [p.name for p in c.iterdir() if p.is_file()]
        self.assertEqual(len([n for n in names if n.upper() == "GX80_V12.BIN"]), 1)

    def test_spaces_and_non_ascii_paths(self):
        for name in ("My Card", "Kärtchen ñ 写真", "SD (E)"):
            c = make_card(self.work, name)
            cardmod.prepare(T, self.prof, c, "flash:key", quiet_ui(["y"]))
            self.assertTrue((c / "GX80_V12.bin").is_file(), name)


class TestCardDiscovery(unittest.TestCase):
    def setUp(self):
        self.work = fresh("discover")

    def test_windows_drive_letters(self):
        present = {"D:\\", "E:\\", "Z:\\"}
        roots = cardmod.candidate_roots("Windows", exists=lambda p: p in present)
        self.assertEqual([str(r) for r in roots], ["D:\\", "E:\\", "Z:\\"])
        self.assertTrue(all(isinstance(r, PureWindowsPath) for r in roots))

    def test_macos_volumes(self):
        listing = {"/Volumes": ["Macintosh HD", "LUMIX", "NO NAME"]}
        roots = cardmod.candidate_roots("Darwin", exists=lambda p: True, listdir=lambda b: listing.get(b, []))
        self.assertEqual(roots, [Path("/Volumes/LUMIX"), Path("/Volumes/NO NAME")])

    def test_linux_media_and_run_media(self):
        listing = {"/media/anna": ["LUMIX"], "/run/media/anna": ["3031-6633"], "/media": ["anna"], "/mnt": []}
        roots = cardmod.candidate_roots("Linux", user="anna", exists=lambda p: True,
                                        listdir=lambda b: listing.get(b, []))
        self.assertIn(Path("/media/anna/LUMIX"), roots)
        self.assertIn(Path("/run/media/anna/3031-6633"), roots)

    def test_find_cards_filters_by_dcim(self):
        a = make_card(self.work, "CAM")
        b = self.work / "USBSTICK"
        b.mkdir()
        self.assertEqual(cardmod.find_cards(roots=[a, b]), [a])


class TestLibusbLookup(unittest.TestCase):
    def test_bundled_library_used_when_system_has_none(self):
        fake = fresh("libusb") / "libusb-1.0.dll"
        fake.write_bytes(b"x")
        with mock.patch.dict(os.environ, {"GX80_LIBUSB": str(fake)}):
            self.assertEqual(usbshim.bundled_library(), str(fake))

    def test_missing_libusb_reported_in_plain_words(self):
        from gx80inst import cli
        ui = quiet_ui()
        with mock.patch.object(cli.usbshim, "libusb_available", lambda: None):
            code = cli.selftest(T, ui)
        self.assertEqual(code, EXIT_START)
        self.assertIn("USB library (libusb) is missing", ui.out.getvalue())

    def test_real_camera_refuses_without_libusb(self):
        from gx80inst import camera
        with mock.patch.object(camera.usbshim, "libusb_available", lambda: None):
            with self.assertRaises(InstallerError) as cm:
                camera.RealCamera(T, quiet_ui()).open()
        self.assertIn("libusb", str(cm.exception))

    def test_usb_hints_cover_platform_errors(self):
        from gx80inst.camera import usb_hint
        self.assertIn("allow USB access", usb_hint("libusb -3 (access denied)"))
        self.assertIn("Zadig", usb_hint("libusb -12"))
        self.assertIn("service-mode", usb_hint("expected exactly one 04da:2370 device, found 0"))


class TestNovaReleaseVersion(unittest.TestCase):
    def make_zip(self, name="NOVA-x.zip", **kw):
        return nova_release_zip(fresh("novazip") / name, **kw)

    def test_untagged_release_is_v12_only(self):
        z = self.make_zip(version="0.9.0")
        cardmod.nova_release_matches(P12, z)
        with self.assertRaises(InstallerError) as cm:
            cardmod.nova_release_matches(P13, z)
        self.assertIn("firmware 1.3", str(cm.exception))

    def test_dispatcher_release_both_firmwares(self):
        z = self.make_zip(version="1.0.0-rc.1", firmware=["1.2", "1.3"])
        cardmod.nova_release_matches(P12, z)
        cardmod.nova_release_matches(P13, z)

    def test_shipped_release_is_a_dispatcher_release(self):
        import json
        from gx80inst import paths
        z = paths.bundled_nova()
        if z is None:
            self.skipTest("no NOVA release shipped in installer/data/nova/")
        with zipfile.ZipFile(z) as f:
            m = json.loads(f.read("NOVA-MANIFEST.json"))
            names = set(f.namelist())
        self.assertTrue({"GX80LDR.BIN", "NOVA12.BIN", "NOVA13.BIN"} <= names)
        cardmod.nova_release_matches(P12, z)
        cardmod.nova_release_matches(P13, z)

    def test_tagged_v13_release(self):
        z = self.make_zip(version="1.0.0", firmware="1.3")
        cardmod.nova_release_matches(P13, z)
        with self.assertRaises(InstallerError):
            cardmod.nova_release_matches(P12, z)

    def test_malformed_manifest_is_a_clean_release_error(self):
        work = fresh("novazip_bad")
        for content in ("[]", "null", '{"name": "NOVA"}', '{"name": "NOVA", "format": 1, "version": "1.0.0"}'):
            z = work / ("bad-" + str(abs(hash(content))) + ".zip")
            with zipfile.ZipFile(z, "w") as f:
                f.writestr("NOVA-MANIFEST.json", content)
            with self.assertRaises(InstallerError) as cm:
                cardmod.nova_release_matches(P12, z)
            self.assertEqual(cm.exception.code, EXIT_START, content)
            self.assertIn("not a NOVA release", str(cm.exception), content)

    def test_bad_firmware_field_is_rejected(self):
        for fw in ([], ["1.2", 3], {"1.2": True}, "", 12):
            z = self.make_zip(version="1.0.0", firmware=fw)
            with self.assertRaises(InstallerError) as cm:
                cardmod.nova_release_matches(P12, z)
            self.assertIn("invalid firmware", str(cm.exception))

    def test_corrupt_or_unsafe_release_archive_is_rejected_early(self):
        z = self.make_zip(version="1.0.0", firmware="1.2")
        with zipfile.ZipFile(z) as f:
            names = f.namelist()
            data = {n: f.read(n) for n in names}
        bad = fresh("novazip_corrupt") / "NOVA-bad.zip"
        with zipfile.ZipFile(bad, "w") as f:
            for n, d in data.items():
                f.writestr(n, d[:-1] if n == "GX80LDR.BIN" else d)
        with self.assertRaises(InstallerError):
            cardmod.nova_release_matches(P12, bad)
        dup = fresh("novazip_dup") / "NOVA-dup.zip"
        with zipfile.ZipFile(dup, "w") as f:
            for n, d in data.items():
                f.writestr(n, d)
            f.writestr("GX80LDR.BIN", b"other")
        with self.assertRaises(InstallerError):
            cardmod.nova_release_matches(P12, dup)

    def test_reserved_and_nova_created_names_are_rejected(self):
        work = fresh("novazip_reserved")
        for name in ("GX80HOLD", "LUTS", "NOVA.RUN", "LOOK00.GXL"):
            z = nova_release_zip(work / ("NOVA-" + name.replace(".", "_") + ".zip"), firmware="1.2",
                                 extra_files={name: b"x"})
            with self.assertRaises(InstallerError) as cm:
                cardmod.nova_release_matches(P12, z)
            self.assertEqual(cm.exception.code, EXIT_START, name)
            self.assertIn("not a NOVA release", str(cm.exception), name)


class TestMountRemovables(unittest.TestCase):
    """Linux: an unmounted camera card is found in `lsblk -J` output and mounted by the installer."""
    LSBLK = json.dumps({"blockdevices": [
        {"name": "/dev/nvme0n1", "path": "/dev/nvme0n1", "rm": False, "fstype": None, "type": "disk", "children": [
            {"name": "/dev/nvme0n1p1", "path": "/dev/nvme0n1p1", "rm": False, "fstype": "vfat", "mountpoint": "/boot"}]},
        {"name": "/dev/sda", "path": "/dev/sda", "rm": True, "fstype": None, "type": "disk", "children": [
            {"name": "/dev/sda1", "path": "/dev/sda1", "rm": True, "fstype": "exfat", "mountpoint": None}]},
        {"name": "/dev/sdb", "path": "/dev/sdb", "rm": "1", "fstype": "vfat", "mountpoints": ["/run/media/u/OTHER"]},
        {"name": "/dev/sdc", "path": "/dev/sdc", "rm": True, "fstype": "ntfs", "mountpoint": None},
    ]})

    def test_only_unmounted_removable_fat_volumes_are_picked(self):
        from gx80inst import card as cardmod
        self.assertEqual(cardmod.unmounted_removables(self.LSBLK), ["/dev/sda1"])

    def test_garbage_input_is_harmless(self):
        from gx80inst import card as cardmod
        self.assertEqual(cardmod.unmounted_removables("not json"), [])
        self.assertEqual(cardmod.unmounted_removables("{}"), [])

    def test_mounts_with_udisksctl_and_only_on_linux(self):
        from unittest import mock
        from gx80inst import card as cardmod
        calls = []

        class R:
            def __init__(self, out="", rc=0):
                self.stdout, self.returncode = out, rc

        def run(cmd, **kw):
            calls.append(cmd)
            return R(self.LSBLK) if cmd[0] == "lsblk" else R("Mounted /dev/sda1", 0)

        with mock.patch("platform.system", return_value="Linux"):
            got = cardmod.mount_removables(run=run, which=lambda n: "/usr/bin/" + n)
        self.assertEqual(got, ["/dev/sda1"])
        self.assertIn(["udisksctl", "mount", "-b", "/dev/sda1", "--no-user-interaction"], calls)
        with mock.patch("platform.system", return_value="Windows"):
            self.assertEqual(cardmod.mount_removables(run=run, which=lambda n: "x"), [])
        with mock.patch("platform.system", return_value="Linux"):
            self.assertEqual(cardmod.mount_removables(run=run, which=lambda n: None), [], "no udisksctl: do nothing")


class TestCardChoice(unittest.TestCase):
    """What the user sees to pick the camera's card, and which volumes are never offered."""

    def make_card(self, name, photos=3):
        base = fresh("cardchoice") / name
        (base / "DCIM" / "100_PANA").mkdir(parents=True)
        for i in range(photos):
            (base / "DCIM" / "100_PANA" / f"P10000{i}.JPG").write_bytes(b"x" * 100)
        (base / "DCIM" / ".hidden").write_bytes(b"x")
        return base

    def test_describe_counts_photos_and_names_the_volume(self):
        card = self.make_card("LUMIX", photos=3)
        esc = str(card).replace(" ", "\\040")
        info = cardmod.describe_card(card, system="Linux", mounts_text=f"/dev/sda1 {esc} exfat rw 0 0\n")
        self.assertEqual((info["name"], info["photos"], info["fs"]), ("LUMIX", 3, "exfat"))
        line = cardmod.card_label(info)
        for part in ("LUMIX", "3 photos", "exfat", str(card)):
            self.assertIn(part, line)
        one = self.make_card("ONE", photos=1)
        self.assertIn("1 photo ", cardmod.card_label(cardmod.describe_card(one, system="Linux", mounts_text="")))

    def test_disks_with_ordinary_file_systems_are_never_offered(self):
        sd, disk = self.make_card("LUMIX"), self.make_card("DATA")
        sd_esc = str(sd).replace(" ", "\\040")
        disk_esc = str(disk).replace(" ", "\\040")
        mounts = f"/dev/sda1 {sd_esc} exfat rw 0 0\n/dev/nvme0n1p5 {disk_esc} ntfs3 rw 0 0\n"
        got = cardmod.candidate_cards(lambda: [sd, disk], system="Linux", mounts_text=mounts)
        self.assertEqual([i["path"] for i in got], [str(sd)])

    def test_a_volume_whose_file_system_is_unknown_is_still_offered(self):
        sd = self.make_card("LUMIX")
        got = cardmod.candidate_cards(lambda: [sd], system="Linux", mounts_text="")
        self.assertEqual(len(got), 1)

    def test_space_in_the_mount_point_is_decoded(self):
        card = self.make_card("MY CARD")
        text = f"/dev/sda1 {str(card).replace(' ', chr(92) + '040')} vfat rw 0 0\n"
        self.assertEqual(cardmod.filesystem_of(card, "Linux", text), "vfat")

    def test_darwin_diskutil_detects_disk_filesystems(self):
        import subprocess
        sd, disk = self.make_card("LUMIX"), self.make_card("DATA")

        def fake_run(cmd, **kw):
            self.assertEqual(cmd[:2], ["diskutil", "info"])
            target = cmd[-1]
            body = ("   Device Node:               /dev/disk4s1\n"
                    "   File System Personality:   " + ("APFS" if target == str(disk) else "ExFAT") + "\n"
                    "   Type (Bundle):             " + ("apfs" if target == str(disk) else "exfat") + "\n")
            return subprocess.CompletedProcess(cmd, 0, body, "")

        with mock.patch.object(cardmod.subprocess, "run", side_effect=fake_run):
            self.assertEqual(cardmod.filesystem_of(sd, "Darwin"), "exfat")
            self.assertEqual(cardmod.filesystem_of(disk, "Darwin"), "apfs")
            got = cardmod.candidate_cards(lambda: [sd, disk], system="Darwin")
            self.assertEqual([i["path"] for i in got], [str(sd)], "a macOS disk volume must not be offered")
        with mock.patch.object(cardmod.subprocess, "run", side_effect=OSError("diskutil missing")):
            self.assertIsNone(cardmod.filesystem_of(sd, "Darwin"))


class TestSettleCard(unittest.TestCase):
    """The card is flushed, mounted again and CHECKED, so that a write that never reached it is caught (2026-11-23:
    the rename of GX80LDR.BIN was lost and the camera's loader could not find the file)."""

    class R:
        def __init__(self, out="", rc=0):
            self.stdout, self.returncode = out, rc

    def setup_card(self, files=None, leftover=False):
        base = fresh("settle")
        post = base / "after-remount"
        post.mkdir(parents=True)
        (post / "DCIM").mkdir()
        files = files or {"GX80LDR.BIN": b"payload", "GX80_V12.bin": b"package"}
        for n, d in files.items():
            (post / (n + ".novatmp" if leftover else n)).write_bytes(d)
        expected = [(n, hashlib.sha256(d).hexdigest()) for n, d in files.items()]
        card = base / "card"
        card.mkdir()
        return card, post, expected

    def runner(self, post, card, fstype="exfat", target=None, unmount_rc=0, calls=None):
        calls = calls if calls is not None else []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[0] == "findmnt":
                if "--source" in cmd:
                    return self.R(f'SOURCE="/dev/sdz1" TARGET="{post}" FSTYPE="{fstype}"')
                return self.R(f'SOURCE="/dev/sdz1" TARGET="{target or card}" FSTYPE="{fstype}"')
            if cmd[0] == "lsblk":
                return self.R("1 usb" if "RM,TRAN" in cmd else "sdz")
            if cmd[:2] == ["udisksctl", "unmount"]:
                return self.R("", unmount_rc)
            if cmd[:2] == ["udisksctl", "mount"]:
                return self.R(f"Mounted /dev/sdz1 at {post}.")
            return self.R("")
        return run, calls

    def settle(self, card, expected, run, system="Linux"):
        return cardmod.settle_card(card, expected, quiet_ui([]), run=run, which=lambda n: "/usr/bin/" + n, system=system)

    def test_files_present_after_remount_then_the_card_is_ejected(self):
        card, post, expected = self.setup_card()
        run, calls = self.runner(post, card)
        self.assertEqual(self.settle(card, expected, run), "ejected")
        verbs = [c[1] for c in calls if c[0] == "udisksctl"]
        self.assertEqual(verbs, ["unmount", "mount", "unmount", "power-off"])
        self.assertIn(["udisksctl", "power-off", "-b", "/dev/sdz", "--no-user-interaction"], calls)

    def test_a_rename_that_never_reached_the_card_is_caught(self):
        card, post, expected = self.setup_card(leftover=True)         # only 'GX80LDR.BIN.novatmp' is there
        run, _ = self.runner(post, card)
        with self.assertRaises(InstallerError) as cm:
            self.settle(card, expected, run)
        self.assertEqual(cm.exception.code, EXIT_WRITE)
        self.assertIn("not on the card", str(cm.exception))
        self.assertIn("leftover", str(cm.exception))

    def test_a_changed_file_is_caught(self):
        card, post, expected = self.setup_card()
        (post / "GX80LDR.BIN").write_bytes(b"other")
        run, _ = self.runner(post, card)
        with self.assertRaises(InstallerError):
            self.settle(card, expected, run)

    def test_a_volume_that_is_not_a_card_is_never_unmounted(self):
        for fstype in ("ntfs", "ext4", "btrfs"):
            card, post, expected = self.setup_card()
            run, calls = self.runner(post, card, fstype=fstype)
            self.assertEqual(self.settle(card, expected, run), "synced", fstype)
            self.assertFalse([c for c in calls if c[0] == "udisksctl"], f"{fstype}: nothing may be unmounted")

    def test_a_folder_inside_a_volume_is_never_unmounted(self):
        card, post, expected = self.setup_card()
        run, calls = self.runner(post, card, target="/home")          # the card path is not the mount point
        self.assertEqual(self.settle(card, expected, run), "synced")
        self.assertFalse([c for c in calls if c[0] == "udisksctl"])

    def test_a_busy_card_is_only_synced(self):
        card, post, expected = self.setup_card()
        run, calls = self.runner(post, card, unmount_rc=1)
        self.assertEqual(self.settle(card, expected, run), "synced")
        self.assertFalse([c for c in calls if c[:2] == ["udisksctl", "power-off"]])

    def test_linux_final_unmount_failure_is_retried_and_reported(self):
        card, post, expected = self.setup_card()
        base_run, calls = self.runner(post, card)
        counts = {"unmount": 0}

        def run(cmd, **kw):
            if cmd[:2] == ["udisksctl", "unmount"]:
                counts["unmount"] += 1
                calls.append(cmd)
                return self.R("The device is busy", 1 if counts["unmount"] >= 2 else 0)
            return base_run(cmd, **kw)

        ui = quiet_ui([])
        got = cardmod.settle_card(card, expected, ui, run=run, which=lambda n: "/usr/bin/" + n, system="Linux")
        self.assertEqual(got, "synced")
        self.assertEqual(counts["unmount"], 3, "initial unmount plus one retry after verified remount")
        self.assertIn("could not be unmounted", ui.out.getvalue())
        self.assertIn("busy", ui.out.getvalue())
        self.assertFalse([c for c in calls if c[:2] == ["udisksctl", "power-off"]],
                         "a mounted card must not be powered off")

    def test_linux_final_unmount_retry_can_succeed(self):
        card, post, expected = self.setup_card()
        base_run, calls = self.runner(post, card)
        counts = {"unmount": 0}

        def run(cmd, **kw):
            if cmd[:2] == ["udisksctl", "unmount"]:
                counts["unmount"] += 1
                calls.append(cmd)
                return self.R("", 1 if counts["unmount"] == 2 else 0)
            return base_run(cmd, **kw)

        got = cardmod.settle_card(card, expected, quiet_ui([]), run=run, which=lambda n: "/usr/bin/" + n,
                                  system="Linux")
        self.assertEqual(got, "ejected")
        self.assertIn(["udisksctl", "power-off", "-b", "/dev/sdz", "--no-user-interaction"], calls)

    def test_a_card_that_cannot_be_mounted_again_is_not_claimed_as_checked(self):
        card, post, expected = self.setup_card()
        run, _ = self.runner(post, card)

        def no_mount(cmd, **kw):                   # mount fails after the unmount
            if cmd[:2] == ["udisksctl", "mount"]:
                return self.R("", 1)
            return run(cmd, **kw)
        ui = quiet_ui([])
        got = cardmod.settle_card(card, expected, ui, run=no_mount, which=lambda n: "/usr/bin/" + n, system="Linux")
        self.assertEqual(got, "synced")
        self.assertIn("could not be mounted again", ui.out.getvalue())

    @staticmethod
    def copy_to_card(card, post):
        for p in post.iterdir():
            if p.is_file():
                (card / p.name).write_bytes(p.read_bytes())

    def darwin_runner(self, calls, info="Device Node: /dev/disk4s1", unmount_rc=0, mount_rc=0, eject_rc=0):
        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[:2] == ["diskutil", "info"]:
                return self.R(info or "", 0 if info else 1)
            if cmd[:2] == ["diskutil", "unmount"]:
                return self.R("", unmount_rc)
            if cmd[:2] == ["diskutil", "mount"]:
                return self.R("", mount_rc)
            if cmd[:2] == ["diskutil", "eject"]:
                return self.R("", eject_rc)
            return self.R("", 1)
        return run

    def settle_sys(self, card, expected, run, system, ui=None):
        return cardmod.settle_card(card, expected, ui or quiet_ui([]), run=run, which=lambda n: "/usr/bin/" + n,
                                   system=system)

    def test_macos_unmounts_mounts_checks_and_ejects(self):
        card, post, expected = self.setup_card()
        self.copy_to_card(card, post)
        calls, ui = [], quiet_ui([])
        self.assertEqual(self.settle_sys(card, expected, self.darwin_runner(calls), "Darwin", ui), "ejected")
        self.assertEqual([c[:2] for c in calls], [["diskutil", "info"], ["diskutil", "unmount"],
                                                  ["diskutil", "mount"], ["diskutil", "eject"]])
        self.assertIn("/dev/disk4s1", calls[1])
        self.assertIn("checked again", ui.out.getvalue())

    def test_macos_changed_file_after_remount_is_caught(self):
        card, post, expected = self.setup_card()
        self.copy_to_card(card, post)
        (card / "GX80LDR.BIN").write_bytes(b"changed")
        calls = []
        with self.assertRaises(InstallerError) as cm:
            self.settle_sys(card, expected, self.darwin_runner(calls), "Darwin")
        self.assertEqual(cm.exception.code, EXIT_WRITE)
        self.assertIn("GX80LDR.BIN", str(cm.exception))
        self.assertNotIn(["diskutil", "eject", "/dev/disk4s1"], calls)

    def test_macos_without_a_device_node_only_syncs(self):
        card, post, expected = self.setup_card()
        calls = []
        got = self.settle_sys(card, expected, self.darwin_runner(calls, info=None), "Darwin")
        self.assertEqual(got, "synced", "no verification, so no 'checked again / ejected' claim")
        self.assertEqual(calls, [["diskutil", "info", "-plist", str(card)], ["diskutil", "eject", str(card)]])

    def test_macos_unmount_failure_only_syncs(self):
        card, post, expected = self.setup_card()
        calls = []
        self.assertEqual(self.settle_sys(card, expected, self.darwin_runner(calls, unmount_rc=1), "Darwin"), "synced")
        self.assertFalse([c for c in calls if c[:2] == ["diskutil", "mount"]])

    def test_macos_remount_failure_does_not_claim_verified(self):
        card, post, expected = self.setup_card()
        calls, ui = [], quiet_ui([])
        got = self.settle_sys(card, expected, self.darwin_runner(calls, mount_rc=1), "Darwin", ui)
        self.assertEqual(got, "synced")
        self.assertIn("could not be mounted again", ui.out.getvalue())

    def test_macos_eject_failure_after_verified_check_returns_synced(self):
        card, post, expected = self.setup_card()
        self.copy_to_card(card, post)
        calls, ui = [], quiet_ui([])
        got = self.settle_sys(card, expected, self.darwin_runner(calls, eject_rc=1), "Darwin", ui)
        self.assertEqual(got, "synced")
        self.assertIn("checked again", ui.out.getvalue())

    def test_windows_never_claims_ejected_without_recheck(self):
        card = Path("E:/")                     # a Windows drive path (only used to detect the drive letter)
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return self.R("", 0)
        with mock.patch.object(cardmod, "filesystem_of", return_value="exfat"), \
                mock.patch.object(cardmod, "windows_volume_removable", return_value=True), \
                mock.patch.object(cardmod.os.path, "isdir", return_value=False):
            got = self.settle_sys(card, [("GX80LDR.BIN", "0" * 64)], run, "Windows")
        self.assertEqual(got, "synced")
        self.assertTrue(any(c[0] == "powershell" for c in calls))

    def test_verify_card_files_reports_each_problem_in_plain_words(self):
        card, post, expected = self.setup_card(leftover=True)
        probs = cardmod.verify_card_files(post, expected)
        self.assertEqual(len(probs), 4, probs)                        # 2 files missing + 2 leftovers


class TestNovaReleaseCheckedBeforeCardChanges(unittest.TestCase):
    def test_wrong_firmware_release_fails_before_the_card_is_touched(self):
        work = fresh("novafirst")
        card = make_card(work)
        (card / "OLD.BIN").write_bytes(b"old")
        prof = fake_profile(work, P12)
        z = nova_release_zip(work / "NOVA-1.3.zip", firmware="1.3", version="1.3.0")
        before = tree(card)
        with mock.patch.object(cardmod, "verify_package", lambda t, p, n: {"ok": True}):
            with self.assertRaises(InstallerError) as cm:
                cardmod.prepare(T, prof, card, "final", quiet_ui(["y"]), nova_zip=z)
        self.assertEqual(cm.exception.code, EXIT_START)
        self.assertEqual(tree(card), before, "nothing on the card may change when the release does not fit")
        self.assertIn("Nothing was changed", str(cm.exception))
        self.assertNotIn("left without NOVA", str(cm.exception))


class TestLoaderTestCard(unittest.TestCase):
    """Purpose 'loader-test': repair the card for the camera's SD loader."""

    def test_writes_only_the_test_file_and_parks_a_leftover(self):
        card = fresh("loadertest") / "CARD"
        (card / "DCIM").mkdir(parents=True)
        (card / "GX80LDR.BIN.novatmp").write_bytes(b"x" * 24)
        (card / "NOTES.TXT").write_bytes(b"keep me")
        ui = quiet_ui([])
        with mock.patch.object(cardmod, "settle_card", lambda *a, **k: "synced"):
            cardmod.prepare(T, P12, card, "loader-test", ui, confirm=False)
        names = sorted(p.name for p in card.iterdir() if p.is_file())
        self.assertEqual(names, ["GX80LDR.BIN", "NOTES.TXT"], "other files stay where they are")
        self.assertEqual((card / "GX80LDR.BIN").read_bytes(), cardmod.test_payload(P12))
        hold = list((card / "GX80HOLD").iterdir())
        self.assertEqual(len(hold), 1)
        self.assertEqual([p.name for p in hold[0].iterdir()], ["GX80LDR.BIN.novatmp"])

    def test_existing_loader_file_is_preserved_in_hold(self):
        card = fresh("loadertest_existing") / "CARD"
        (card / "DCIM").mkdir(parents=True)
        (card / "GX80LDR.BIN").write_bytes(b"existing loader file")
        with mock.patch.object(cardmod, "settle_card", lambda *a, **k: "synced"):
            cardmod.prepare(T, P12, card, "loader-test", quiet_ui([]), confirm=False)
        self.assertEqual((card / "GX80LDR.BIN").read_bytes(), cardmod.test_payload(P12))
        saved = list((card / "GX80HOLD").rglob("GX80LDR.BIN"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_bytes(), b"existing loader file")


if __name__ == "__main__":
    unittest.main()
