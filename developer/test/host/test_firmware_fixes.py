#!/usr/bin/env python3
"""Host tests for the on-camera C hardening fixes (items 18-25). Needs only cc and Python 3 (no numpy, no firmware).

Run from developer/:  python3 test/host/test_firmware_fixes.py
Covers: NOVALANG.BIN validation (i18n.c), bounded NOVA.CFG numbers (cfgint.h/feat.c/s9menu.c), .cube domain /
overlong lines / work bounds (cube.c, feat.c), usbcam sl_flush + pick_slot + arena_ok (usbcam.c), DMB publication
of cur_plan and the g9_camset restore protocol (source checks), build.sh compile-failure detection and out/gen
unhook table (sh syntax + stubbed toolchain run).
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEV = HERE.parents[1]
SRC = DEV / "src"
CC = os.environ.get("CC", "cc")
fails: list[str] = []


def ok(cond, msg):
    if cond:
        print("ok   " + msg)
    else:
        print("FAIL " + msg)
        fails.append(msg)


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def compile_exe(out, sources, flags=()):
    r = run([CC, "-O2", "-w", *flags, "-I" + str(SRC), "-o", str(out), *[str(s) for s in sources]])
    if r.returncode != 0:
        raise SystemExit("compile failed: %s\n%s" % (" ".join(map(str, cmd_list(out, sources, flags))), r.stderr))
    return out


def cmd_list(out, sources, flags):
    return [CC, "-O2", "-w", *flags, "-I" + str(SRC), "-o", str(out), *[str(s) for s in sources]]


# ----------------------------------------------------------------------------------------------- 19: cfgint
def test_cfgint(tmp):
    exe = compile_exe(tmp / "host_cfgint", [HERE / "host_cfgint.c"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS cfgint" in r.stdout, "cfgint: bounded numbers and canonical booleans " + r.stdout.strip())
    feat = (SRC / "feat.c").read_text()
    s9 = (SRC / "s9menu.c").read_text()
    ok('#include "cfgint.h"' in feat and "cfg_int_parse(&q, &ok)" in feat and "v * 10" not in feat,
       "feat.c cfg_parse uses cfg_int_parse (no unbounded digit loop)")
    ok('#include "cfgint.h"' in s9 and s9.count("cfg_int_parse(&v, &ok)") >= 2 and "v = v * 10" not in s9 and
       s9.count("cfg_bool_parse(v)") >= 3, "s9menu.c uses cfg_int_parse and cfg_bool_parse for s9.on/guide/bar")


# ----------------------------------------------------------------------------------------------- 22: cube
def cube_text(n, fn, header=""):
    s = header + "LUT_3D_SIZE %d\n" % n
    for b in range(n):
        for g in range(n):
            for r in range(n):
                rv, gv, bv = fn(r / (n - 1), g / (n - 1), b / (n - 1))
                s += "%.6f %.6f %.6f\n" % (rv, gv, bv)
    return s


# Reference outputs of the UNCHANGED converter on valid cubes (sha256 prefix per clip flag 0, 1, 2, 3).
CUBE_EXPECT = {
    "id2": ["45f42e09d0b3a420", "a31e3085e1735580", "6cdbd9b0bc55be8c", "3e17b73a09455f55"],
    "warm3": ["27d2525abdca2f9b", "1c877c04f20d75ff", "0a52e0512847b255", "5d3922f4fd6a06e2"],
    "grade5": ["0b8ad50e31f24dd7", "aca2ac68021a52a2", "b925be938f92753c", "66e26b580026a46f"],
    "dom": ["45f42e09d0b3a420", "a31e3085e1735580", "6cdbd9b0bc55be8c", "3e17b73a09455f55"],
}
CUBE_WORK_SIZE = 0xD200
CUBE_WORK_NEED = lambda n: 3036 + 12 * n * n


def convert(exe, tmp, name, text, flags=0, worklen=CUBE_WORK_SIZE):
    p = tmp / (name + ".cube")
    p.write_text(text)
    out = tmp / (name + ".bin")
    if out.exists():
        out.unlink()
    r = run([str(exe), str(p), str(flags), str(worklen), str(out)])
    rc = int(r.stdout.strip())
    data = out.read_bytes() if out.exists() else b""
    return rc, data


def test_cube(tmp):
    exe = compile_exe(tmp / "host_cube_fix", [HERE / "host_cube_fix.c", SRC / "cube.c"], ["-DCUBE_HOST"])
    cubes = {
        "id2": cube_text(2, lambda r, g, b: (r, g, b)),
        "warm3": cube_text(3, lambda r, g, b: (min(1, r * 1.08 + 0.02), g, b * 0.9)),
        "grade5": cube_text(5, lambda r, g, b: (min(1, 0.9 * r + 0.1 * g), min(1, g ** 0.9), max(0, b * 0.95 - 0.02 * r))),
        "dom": cube_text(3, lambda r, g, b: (r, g, b), "DOMAIN_MIN 0.0 0.0 0.0\nDOMAIN_MAX 1.0 1.0 1.0\n"),
    }
    good = True
    for name, txt in cubes.items():
        for i, fl in enumerate((0, 1, 2, 3)):
            rc, data = convert(exe, tmp, name + "_" + str(fl), txt, fl)
            h = hashlib.sha256(data).hexdigest()[:16]
            if rc != 0 or len(data) != 2187 or h != CUBE_EXPECT[name][i]:
                good = False
                print("   %s flag %d: rc=%d len=%d hash=%s want %s" % (name, fl, rc, len(data), h, CUBE_EXPECT[name][i]))
    ok(good, "cube: valid cubes produce the same tables as before (4 cubes x 4 flags)")

    rc, data = convert(exe, tmp, "rev", cube_text(2, lambda r, g, b: (r, g, b),
                                                  "DOMAIN_MIN 1.0 0.0 0.0\nDOMAIN_MAX 0.0 1.0 1.0\n"))
    ok(rc == -8 and not data, "cube: reversed domain -> CUBE_E_DOMAIN (%d)" % rc)
    rc, _ = convert(exe, tmp, "huge", cube_text(2, lambda r, g, b: (r, g, b),
                                                "DOMAIN_MIN -1e30 -1e30 -1e30\nDOMAIN_MAX 1e30 1e30 1e30\n"))
    ok(rc == -8, "cube: saturated +-2^31 domain -> CUBE_E_DOMAIN, no signed overflow (%d)" % rc)
    rc, _ = convert(exe, tmp, "mid", cube_text(2, lambda r, g, b: (r, g, b),
                                               "DOMAIN_MIN 0.0 0.0 0.0\nDOMAIN_MAX 1000.0 1000.0 1000.0\n"))
    ok(rc == -8, "cube: domain whose 255*diff overflows 32 bits -> CUBE_E_DOMAIN (%d)" % rc)
    rc, data = convert(exe, tmp, "wide100", cube_text(2, lambda r, g, b: (r, g, b),
                                                      "DOMAIN_MIN 0.0 0.0 0.0\nDOMAIN_MAX 100.0 100.0 100.0\n"))
    ok(rc == 0 and len(data) == 2187, "cube: wide but representable domain (0..100) still converts (%d)" % rc)
    overlong = "LUT_3D_SIZE 2\n" + "0 0 0" + " " * 300 + "\n" + "".join("0 0 0\n" for _ in range(7))
    rc, _ = convert(exe, tmp, "long", overlong)
    ok(rc == -10, "cube: line longer than 255 chars -> CUBE_E_LINE, not truncated and accepted (%d)" % rc)
    rc, _ = convert(exe, tmp, "shortwork", cubes["warm3"], 0, CUBE_WORK_NEED(3) - 1)
    ok(rc == -7, "cube: work buffer one byte too small -> CUBE_E_WORK (%d)" % rc)
    rc, data = convert(exe, tmp, "exactwork", cubes["warm3"], 0, CUBE_WORK_NEED(3))
    ok(rc == 0 and len(data) == 2187, "cube: exact work buffer size converts (%d)" % rc)

    feat = (SRC / "feat.c").read_text()
    ok("wl >= 2560u + CUBE_WORK_NEED(2)" in feat, "feat.c cube_cache_step checks wl before wl - 2560u")
    ok("wl < CUBE_TABLE_BYTES" in feat, "feat.c feat_lut_hw_table checks the scratch buffer size")


# ----------------------------------------------------------------------------------------------- 18: i18n
def fnv(s):
    h = 0x811C9DC5
    for b in s.encode():
        h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    return h


def pad4(b):
    return b + b"\0" * (-len(b) % 4)


def make_pack(cps, blob, glyphs=None):
    if glyphs is None:
        glyphs = [struct.pack("<IbbBBHxx", 0, 0, 0, 1, 1, 123) for _ in cps]
    return struct.pack("<II", len(cps), len(blob)) + pad4(struct.pack("<%dH" % len(cps), *cps)) + b"".join(glyphs) + pad4(blob)


def make_block(entries=None, text=b"Ciao\0", packs=None, ns=None, np=None, sb=None):
    if entries is None:
        entries = [(fnv("Hello"), 0)]
    if packs is None:
        packs = [make_pack([0x10D], b"\x0F")] + [make_pack([], b"") for _ in range(7)]
    ns = len(entries) if ns is None else ns
    np = len(packs) if np is None else np
    sb = len(text) if sb is None else sb
    blk = b"LBLK" + struct.pack("<III", ns, np, sb)
    for h, off in entries:
        blk += struct.pack("<II", h, off)
    blk += pad4(text) + b"".join(packs)
    return blk


def lang_file(blk, size=None):
    size = len(blk) if size is None else size
    hdr = b"NLNG" + struct.pack("<HH", 1, 1)
    ent = b"it\0\0" + struct.pack("<II", 8 + 44, size) + b"Italiano".ljust(32, b"\0")
    return hdr + ent + pad4(blk)


def test_i18n(tmp):
    base = [HERE / "host_i18n.c", SRC / "i18n.c"]
    exe = compile_exe(tmp / "host_i18n", base, ["-DCUBE_HOST"])
    # optional sanitizer build: proves the rejected files never read out of bounds
    san = tmp / "host_i18n_san"
    san_res = run([CC, "-O1", "-g", "-w", "-DCUBE_HOST", "-fsanitize=address,undefined", "-I" + str(SRC),
                   "-o", str(san), *map(str, base)])
    san_ok = san_res.returncode == 0
    if not san_ok:
        msg = "sanitizer build unavailable; ASan/UBSan checks skipped"
        if os.environ.get("NOVA_REQUIRE_SAN") == "1":
            ok(False, msg + ": " + san_res.stderr.strip()[:160])
        else:
            print("SKIP " + msg)
    good_pack = make_pack([0x10D], b"\x0F")
    valid_block = make_block()
    cases = {
        # name: (file bytes, want_err, want_tr, want_glyph)
        "valid": (lang_file(valid_block), "0", "Ciao", "123 15"),
        "valid_np2": (lang_file(make_block(packs=[good_pack, make_pack([], b"")])), "0", "Ciao", "123 15"),
        "glyph_off_oob": (lang_file(make_block(packs=[make_pack([0x10D], b"\xAB\xCD", [struct.pack("<IbbBBHxx", 3, 0, 0, 1, 1, 123)])])), "-5", "Hello", "none"),
        "glyph_off_end": (lang_file(make_block(packs=[make_pack([0x10D], b"\xAB\xCD", [struct.pack("<IbbBBHxx", 2, 0, 0, 1, 1, 123)])])), "-5", "Hello", "none"),
        "glyph_rle_short": (lang_file(make_block(packs=[make_pack([0x10D], b"\x80", [struct.pack("<IbbBBHxx", 0, 0, 0, 2, 2, 123)])])), "-5", "Hello", "none"),
        # a run that overshoots w*h would make the 1:1 renderers paint past the glyph cell
        "glyph_rle_long": (lang_file(make_block(packs=[make_pack([0x10D], b"\x8F", [struct.pack("<IbbBBHxx", 0, 0, 0, 2, 1, 123)])])), "-5", "Hello", "none"),
        "glyph_paint_over": (lang_file(make_block(packs=[make_pack([0x10D], b"\x41", [struct.pack("<IbbBBHxx", 0, 0, 0, 2, 1, 123)])])), "-5", "Hello", "none"),
        "glyph_valid_rle": (lang_file(make_block(packs=[make_pack([0x10D], b"\x20", [struct.pack("<IbbBBHxx", 0, 0, 0, 3, 1, 123)])])), "0", "Ciao", "123 32"),
        "pack_cp_unsorted": (lang_file(make_block(packs=[make_pack([0x110, 0x10D], b"\xAB\xCD")])), "-5", "Hello", "none"),
        "ns_wrap": (lang_file(make_block(entries=[], text=b"", packs=[], ns=0x20000000, np=0)), "-5", "Hello", "none"),
        "ns_huge": (lang_file(make_block(entries=[], text=b"", packs=[], ns=0x40000000, np=0)), "-5", "Hello", "none"),
        "sb_huge": (lang_file(make_block(entries=[], text=b"", packs=[], ns=0, np=0, sb=0xFFFFFFFD)), "-5", "Hello", "none"),
        "pool_cross": (lang_file(b"LBLK" + struct.pack("<III", 1, 0, 2) + struct.pack("<II", fnv("Hello"), 0) + b"a\0"), "-5", "Hello", "none"),
        "entry_oob": (lang_file(make_block(entries=[(fnv("Hello"), 5)], text=b"Ciao\0", packs=[])), "-5", "Hello", "none"),
        "no_nul": (lang_file(make_block(entries=[(fnv("Hello"), 0)], text=b"Ciao!", packs=[])), "-5", "Hello", "none"),
        "np9": (lang_file(make_block(entries=[], text=b"", packs=[], ns=0, np=9, sb=0)), "-5", "Hello", "none"),
        "pack_n_huge": (lang_file(make_block(entries=[], text=b"", packs=[struct.pack("<II", 0x40000000, 0)])), "-5", "Hello", "none"),
        "pack_blob_huge": (lang_file(make_block(entries=[], text=b"", packs=[struct.pack("<II", 0, 0xFFFFFFFF)])), "-5", "Hello", "none"),
        "pack_hdr_trunc": (lang_file(make_block(entries=[], text=b"", packs=[b"\0\0\0"], np=1, sb=0)), "-5", "Hello", "none"),
        "pack_cp_trunc": (lang_file(make_block(entries=[], text=b"", packs=[struct.pack("<II", 4, 0) + b"\1\0"], sb=0)), "-5", "Hello", "none"),
        "pack_glyph_trunc": (lang_file(make_block(entries=[], text=b"", packs=[struct.pack("<II", 2, 0) + struct.pack("<HH", 1, 2) + b"\0" * 12], sb=0)), "-5", "Hello", "none"),
        "pack_blob_pad_cross": (lang_file(make_block(entries=[], text=b"", packs=[struct.pack("<II", 0, 1) + b"\xAB"], sb=0)), "-5", "Hello", "none"),
        # blob too big AFTER the glyph bytes of a non-empty pack (regression: the check must use the post-glyph budget)
        "pack_blob_over_glyph": (lang_file(make_block(entries=[], text=b"", ns=0, np=1, sb=0, packs=[
            struct.pack("<II", 1, 4) + pad4(struct.pack("<H", 0x10D)) + struct.pack("<IbbBBHxx", 0, 0, 0, 1, 1, 123)])), "-5", "Hello", "none"),
        # same overrun followed by another pack: must not wrap the budget and validate the next header
        "pack_blob_underflow_next": (lang_file(make_block(entries=[], text=b"", ns=0, np=2, sb=0, packs=[
            struct.pack("<II", 1, 16) + pad4(struct.pack("<H", 0x10D)) + struct.pack("<IbbBBHxx", 0, 0, 0, 1, 1, 123),
            make_pack([], b"")])), "-5", "Hello", "none"),
    }
    for name, (blob, werr, wtr, wglyph) in cases.items():
        p = tmp / ("lang_" + name + ".bin")
        p.write_bytes(blob)
        r = run([str(exe), str(p)])
        lines = dict(l.split(" ", 1) for l in r.stdout.splitlines() if " " in l)
        got = (lines.get("err"), lines.get("tr"), lines.get("glyph"))
        ok(r.returncode == 0 and got == (werr, wtr, wglyph), "i18n %-19s -> %s" % (name, got))
        if san_ok and name in ("valid", "valid_np2", "ns_wrap", "entry_oob", "pack_glyph_trunc", "pack_blob_pad_cross",
                               "pack_blob_over_glyph", "pack_blob_underflow_next", "glyph_off_oob", "glyph_off_end",
                               "glyph_rle_short", "glyph_rle_long", "glyph_paint_over", "glyph_valid_rle", "pack_cp_unsorted"):
            rs = run([str(san), str(p)], env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"))
            ok(rs.returncode == 0, "i18n %-19s no sanitizer error" % name)
    # directory entry larger than the file: short read, clean negative error
    full = lang_file(valid_block)
    p = tmp / "lang_trunc.bin"
    p.write_bytes(full[:52] + full[52:60])
    r = run([str(exe), str(p)])
    lines = dict(l.split(" ", 1) for l in r.stdout.splitlines() if " " in l)
    ok(r.returncode == 0 and lines.get("err", "0") != "0" and lines.get("tr") == "Hello", "i18n truncated file rejected (%s)" % lines.get("err"))
    p = tmp / "lang_short.bin"
    p.write_bytes(b"LBLK")
    r = run([str(exe), str(p)])
    lines = dict(l.split(" ", 1) for l in r.stdout.splitlines() if " " in l)
    ok(r.returncode == 0 and lines.get("err", "0") != "0" and lines.get("tr") == "Hello", "i18n block shorter than 16 bytes rejected (%s)" % lines.get("err"))


# ----------------------------------------------------------------------------------------------- 23: usbcam
def test_usbcam(tmp):
    exe = compile_exe(tmp / "host_usbcam", [HERE / "host_usbcam.c"], ["-DUCAM_HOST", "-DCUBE_HOST"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS usbcam" in r.stdout,
       "usbcam: arena_ok overflow, pick_slot clamp, sl_flush underflow, lay_post posted-job count " + r.stdout.strip())


# ----------------------------------------------------------------------------------------------- 20/21/24 static
def test_source_checks(tmp):
    # Whitespace-tolerant checks: reformatting the C code must not break them, but the required order/statements
    # (a barrier before a publish, a busy check before filebuf use) must still be present.
    feat = (SRC / "feat.c").read_text()
    pub = re.search(r"DMB_ISH\(\);\s*(?:/\*[^\n]*\*/\s*)?cur_plan\s*=\s*p;", feat)
    ok(pub is not None, "feat.c: dmb ish before publishing cur_plan")
    clears = re.findall(r"DMB_ISH\(\);\s*cur_plan\s*=\s*0;", feat)
    ok(len(clears) >= 2, "feat.c: dmb ish before clearing cur_plan (off + hook failure)")
    i_hook = feat.find("void feat_ip_edit")
    hook = feat[i_hook:i_hook + 600]
    ok(re.search(r"const\s+plan\s*\*\s*p\s*=\s*cur_plan\s*;\s*DMB_ISH\(\)\s*;", hook) is not None,
       "feat.c: acquire barrier after loading cur_plan in the hook")

    g9 = (SRC / "g9_camset.c").read_text()
    ok(re.search(r"ui_wait\s*\(\s*t\s*,\s*3000u\s*,\s*&ret\s*,\s*cs_sleep\s*\)", g9) is not None
       and re.search(r"if\s*\(\s*w\s*==\s*0\s*\)\s*return\s*\(int\)\s*ret\s*;", g9) is not None,
       "g9_camset.c: restore waits for the UI job and returns its real result")
    busy_checks = re.findall(r"if\s*\(\s*restore_busy\s*\)\s*return\s+G9P_ERR_STATE\s*;", g9)
    ok(len(busy_checks) >= 3, "g9_camset.c: filebuf users refuse while the restore job owns it")
    i_job, i_sleep = g9.find("int g9cs_commit_job"), g9.find("static void cs_sleep")
    job = g9[i_job:i_sleep] if 0 <= i_job < i_sleep else ""
    ok(re.search(r"G9CS_DMB\(\);\s*restore_busy\s*=\s*0\s*;", job) is not None,
       "g9_camset.c: commit job clears restore_busy")

    ub = (SRC / "unhook.h").read_text()
    ok("#include <unhook_tab.inc>" in ub, "unhook.h includes <unhook_tab.inc> (out/gen first, committed src fallback)")
    sh = (DEV / "build.sh").read_text()
    ok("src/unhook_tab.inc" not in sh, "build.sh never writes src/unhook_tab.inc")
    ok("-Iout/gen" in sh and "out/gen/unhook_tab.inc" in sh and "out/v13/tree/out/gen/unhook_tab.inc" in sh,
       "build.sh generates the unhook table under out/gen (normal + FW=13)")
    ok('for p in $PIDS; do wait "$p" || BAD=1; done' in sh and 'if [ "$BAD" != 0 ]' in sh,
       "build.sh waits for every compile job and fails on a non-zero status")
    ok('if ! llvm-nm -u $T/nova.elf' in sh and 'if ! llvm-nm -u $T/novap.elf' in sh,
       "build.sh fails when llvm-nm itself fails (no pipeline fail-open)")
    ok('payload_ok()' in sh and 'GXLD header' in sh and 'payload_ok "$2/GX80LDR_nova.BIN"' in sh,
       "build.sh checks the SD payload magic and size")
    ok('CARD= FW=13 sh build.sh' in sh and '[ -f out/v13/GX80LDR_nova.BIN ] ||' not in sh,
       "CARD=1 always rebuilds v1.3 instead of reusing a stale payload")
    r = run(["sh", "-n", str(DEV / "build.sh")])
    ok(r.returncode == 0, "build.sh passes sh -n")
    # bounded boot note and card value checks
    boot_fn = feat[feat.find("void feat_boot_apply"):feat.find("void feat_init")]
    ok('#include "bounded.h"' in feat and 'join_boot_note(boot_note, (int)sizeof boot_note' in boot_fn and 's_cat(p' not in boot_fn,
       "feat.c boot_note uses the bounded join helper")
    ok('gxl_sat_ok(sat)' in feat and 'lut_group_safe(lut_rec[20], N_LUT_GROUPS)' in feat and 'if (v < 0) v = 0;' in feat,
       "feat.c validates LOOKnn.GXL saturation and LUT group")
    # scratch buffer ownership between the UI restore job and NOVA-task users
    ok('int g9cs_scratch_busy(void)' in g9 and 'return restore_busy;' in g9, "g9_camset.c exports scratch ownership")
    auto = feat[feat.find("void feat_autosave_tick"):feat.find("void feat_autosave_tick") + 1500]
    ok('if (g9cs_scratch_busy()) return;' in auto and auto.find("g9cs_scratch_busy") < auto.find("cfg_serialize(nova_scratch)"),
       "feat.c autosave skips nova_scratch while the UI restore job owns it")
    reset = feat[feat.find("void feat_reset_all"):feat.find("/* Start-up: settings")]
    ok('g9cs_scratch_busy()' in reset and reset.find("g9cs_scratch_busy") < reset.find("cfg_serialize(nova_scratch)")
       and 'as_init = 0' in reset, "feat.c reset skips nova_scratch while the UI restore job owns it")
    ex = (SRC / "expo.c").read_text()
    i_poll = ex.find("int c24_fix_poll(int open)")
    poll = ex[i_poll:i_poll + 2000]
    ok('g9cs_scratch_busy()' in poll and poll.find("g9cs_scratch_busy") < poll.find("c24_fix_file()"),
       "expo.c c24_fix_poll skips nova_scratch while the UI restore job owns it")
    # truncation helpers check the source byte, not unwritten buffer bytes
    gfx = (SRC / "gfx.c").read_text()
    s9 = (SRC / "s9menu.c").read_text()
    ok('((u8)s[k] & 0xc0) == 0x80) k--;' in gfx and '((u8)buf[k] & 0xc0) == 0x80) k--;' not in gfx,
       "gfx.c fit() checks s[k] for a UTF-8 continuation, not unwritten buf[k]")
    ok('((u8)s[k] & 0xc0) == 0x80) k--;' in s9 and '((u8)b[k] & 0xc0) == 0x80) k--;' not in s9,
       "s9menu.c txt_fit() checks s[k] for a UTF-8 continuation, not unwritten b[k]")
    ok('uh_ent_range_ok(a, n)' in ub and 'a + n > 0x08000000u' not in ub, "unhook.h uses the overflow-safe range check")
    i18 = (SRC / "i18n.c").read_text()
    ok('pack_glyphs_ok(p, blob)' in i18 and 'g->off > blob_len' in i18 and 'q >= end' in i18,
       "i18n.c validates glyph offsets, sorted code points and RLE stream bounds")
    mg = (SRC / "monograin.c").read_text()
    ok('pstyle_install_curve_ptr' in mg and 'p_poke32(PS_DESC_TABLE' not in mg,
       "monograin.c installs stills C/D curves through the tracked pstyle ownership API")
    gm = (SRC / "g9menu.c").read_text()
    ok('g9_night_active()' in gm and 'Hold needs Fn1 or Fn2' in gm and 'af_release()' in gm,
       "g9menu.c follows g9_night_active(), rejects unsupported hold buttons, and retries AF removal")
    uc = (SRC / "usbcam.c").read_text()
    ok('__atomic_compare_exchange_n(&lay_busy' in uc and 'lay_post_locked' in uc,
       "usbcam.c serializes lay_post across the callback and NOVA task")
    th = (SRC / "theme2.c").read_text()
    ok('scale_percent' in th and 'sat_add_i32' in th and 'sum * attr[0] * T2_TEXT_SCALE' not in th,
       "theme2.c bounds DCWF measure/path arithmetic")


def test_buildsh_failure(tmp):
    """Run build.sh in a temp copy with a stubbed toolchain where one compile fails: the build must report it."""
    work = tmp / "devcopy"
    work.mkdir()
    shutil.copy2(DEV / "build.sh", work / "build.sh")
    shutil.copytree(SRC, work / "src")
    shutil.copytree(DEV / "sdk", work / "sdk")
    for f in ("nova.ld", "nova_payload.ld"):
        shutil.copy2(DEV / f, work / f)
    fake = tmp / "fakebin"
    fake.mkdir()
    clang = fake / "clang"
    clang.write_text("""#!/bin/sh
for a in "$@"; do case "$a" in */feat.c) echo "fake clang: forced failure" >&2; exit 1;; esac; done
prev=""; for a in "$@"; do if [ "$prev" = "-o" ]; then : > "$a"; fi; prev="$a"; done
exit 0
""")
    ld = fake / "ld.lld"
    ld.write_text("#!/bin/sh\nexit 0\n")
    objcopy = fake / "llvm-objcopy"
    objcopy.write_text('#!/bin/sh\nfor a in "$@"; do out="$a"; done\n: > "$out"\n')
    nm = fake / "llvm-nm"
    nm.write_text("#!/bin/sh\nexit 0\n")
    for p in (clang, ld, objcopy, nm):
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ.get("PATH", ""), FLAVOUR="release", PY=sys.executable)
    r = run(["sh", str(work / "build.sh")], cwd=str(work), env=env)
    ok(r.returncode != 0 and "compile failed" in r.stdout, "build.sh stops when one parallel compile fails (rc=%d, %r)" %
       (r.returncode, r.stdout.strip()[-80:]))


def _stub_toolchain(fake: Path, clang_body: str, nm_body: str = "#!/bin/sh\nexit 0\n",
                    objcopy_body: str = '#!/bin/sh\nfor a in "$@"; do out="$a"; done\nprintf "GXLD\\0\\0\\0\\0" > "$out"\n') -> None:
    fake.mkdir(parents=True, exist_ok=True)
    files = {
        "clang": clang_body,
        "ld.lld": "#!/bin/sh\nexit 0\n",
        "llvm-objcopy": objcopy_body,
        "llvm-nm": nm_body,
    }
    for name, body in files.items():
        p = fake / name
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _dev_copy(tmp: Path, name: str) -> Path:
    work = tmp / name
    work.mkdir()
    shutil.copy2(DEV / "build.sh", work / "build.sh")
    shutil.copytree(SRC, work / "src")
    shutil.copytree(DEV / "sdk", work / "sdk")
    for f in ("nova.ld", "nova_payload.ld"):
        shutil.copy2(DEV / f, work / f)
    return work


def test_buildsh_no_stale_generated_table(tmp):
    """Without decrypted firmware images, build.sh must drop a stale out/gen/unhook_tab.inc from an earlier run so
    the committed table in src/ is the one compiled in."""
    work = _dev_copy(tmp, "devcopy_nostale")
    (work / "out" / "gen").mkdir(parents=True)
    stale = work / "out" / "gen" / "unhook_tab.inc"
    stale.write_text("/* stale generated table: must not be used without firmware images */\n")
    fake = tmp / "fakebin_ok"
    _stub_toolchain(fake, '#!/bin/sh\nprev=""; for a in "$@"; do if [ "$prev" = "-o" ]; then : > "$a"; fi; prev="$a"; done\nexit 0\n')
    env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ.get("PATH", ""), FLAVOUR="release",
               PY=sys.executable, GX80_ROOT=str(tmp / "no_firmware_workspace"))
    r = run(["sh", str(work / "build.sh")], cwd=str(work), env=env)
    ok(r.returncode == 0, "build.sh succeeds with a stubbed toolchain and no firmware images (rc=%d, %r)" %
       (r.returncode, (r.stdout + r.stderr).strip()[-120:]))
    ok(not stale.exists(), "build.sh removes a stale out/gen/unhook_tab.inc when no firmware images are present")


def _clang_ok_body():
    return '#!/bin/sh\nprev=""; for a in "$@"; do if [ "$prev" = "-o" ]; then : > "$a"; fi; prev="$a"; done\nexit 0\n'


def test_buildsh_undefined_and_magic(tmp):
    """A failing llvm-nm must not pass the undefined check, and a payload without the GXLD header must fail."""
    # llvm-nm fails for -u (stderr only): the check must stop the build
    work = _dev_copy(tmp, "devcopy_nm")
    fake = tmp / "fakebin_nm"
    _stub_toolchain(fake, _clang_ok_body(), nm_body='#!/bin/sh\nfor a in "$@"; do if [ "$a" = "-u" ]; then echo boom >&2; exit 2; fi; done\nexit 0\n')
    env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ.get("PATH", ""), FLAVOUR="release",
               PY=sys.executable, GX80_ROOT=str(tmp / "no_firmware_workspace"))
    r = run(["sh", str(work / "build.sh")], cwd=str(work), env=env)
    ok(r.returncode != 0 and "llvm-nm failed" in r.stdout, "build.sh stops when llvm-nm fails (rc=%d, %r)" %
       (r.returncode, (r.stdout + r.stderr).strip()[-100:]))
    # llvm-nm -u prints a symbol: the undefined check must fail
    work2 = _dev_copy(tmp, "devcopy_undef")
    fake2 = tmp / "fakebin_undef"
    _stub_toolchain(fake2, _clang_ok_body(), nm_body='#!/bin/sh\nfor a in "$@"; do if [ "$a" = "-u" ]; then echo "U missing_symbol"; fi; done\nexit 0\n')
    env2 = dict(env, PATH=str(fake2) + os.pathsep + os.environ.get("PATH", ""))
    r2 = run(["sh", str(work2 / "build.sh")], cwd=str(work2), env=env2)
    ok(r2.returncode != 0 and "UNDEFINED SYMBOLS" in r2.stdout, "build.sh stops on undefined symbols (rc=%d)" % r2.returncode)
    # payload with a bad GXLD magic must fail
    work3 = _dev_copy(tmp, "devcopy_magic")
    fake3 = tmp / "fakebin_magic"
    _stub_toolchain(fake3, _clang_ok_body(), objcopy_body='#!/bin/sh\nfor a in "$@"; do out="$a"; done\nprintf "BAD!" > "$out"\n')
    env3 = dict(env, PATH=str(fake3) + os.pathsep + os.environ.get("PATH", ""))
    r3 = run(["sh", str(work3 / "build.sh")], cwd=str(work3), env=env3)
    ok(r3.returncode != 0 and "no GXLD header" in (r3.stdout + r3.stderr), "build.sh rejects a payload without GXLD magic (rc=%d)" % r3.returncode)


def test_buildsh_card_rejects_test_flavour(tmp):
    work = _dev_copy(tmp, "devcopy_card")
    stale = work / "out" / "card" / "NOVA12.BIN"
    stale.parent.mkdir(parents=True); stale.write_bytes(b"stale")
    fake = tmp / "fakebin_card"
    _stub_toolchain(fake, _clang_ok_body())
    env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ.get("PATH", ""), CARD="1", FLAVOUR="test",
               PY=sys.executable, GX80_ROOT=str(tmp / "no_firmware_workspace"))
    r = run(["sh", str(work / "build.sh")], cwd=str(work), env=env)
    ok(r.returncode != 0 and "FLAVOUR=test" in (r.stdout + r.stderr),
       "CARD=1 rejects FLAVOUR=test instead of packing stale release payloads (rc=%d, %r)" % (r.returncode, (r.stdout + r.stderr).strip()[-100:]))
    ok(not (work / "out" / "card").exists(), "CARD=1 removes stale out/card before validating the flavour")


def test_port13_skips_and_guard(tmp):
    port = DEV / "tools" / "port13"
    sys.path.insert(0, str(port))
    import extract_addrs as X
    rows, texts, files = X.collect(str(DEV))
    rels = {rel for _, rel in files}
    ok("src/unhook.h" not in rels and "src/unhook_tab.inc" not in rels and
       not any(r["file"] in ("src/unhook.h", "src/unhook_tab.inc") for r in rows),
       "port13 collect skips version-independent unhook.h and unhook_tab.inc")
    import mkv13
    src = tmp / "mkvsrc"; (src / "src").mkdir(parents=True); (src / "sdk").mkdir()
    uh = "/* 0x123456 hook */\n#define K 0x150000u\n"
    ut = "static const unsigned val[] = { 0x123456u, 0x150000u };\n"
    (src / "src" / "unhook.h").write_text(uh); (src / "src" / "unhook_tab.inc").write_text(ut)
    (src / "sdk" / "gx80.h").write_text("/* empty */\n")
    dst = tmp / "mkvdst"
    try:
        mkv13.rewrite(str(src), str(dst), R=object())
        same = (dst / "src" / "unhook.h").read_text() == uh and (dst / "src" / "unhook_tab.inc").read_text() == ut
    except SystemExit:
        same = False
    ok(same, "mkv13 leaves version-independent unhook files byte-identical")
    refused = 0
    for bad in (src, src.parent, Path("/")):
        try:
            mkv13.check_destination(str(src), str(bad))
        except SystemExit:
            refused += 1
    ok(refused == 3, "mkv13 refuses source, ancestor and filesystem-root destinations")
    try:
        mkv13.check_destination(str(src), str(src / "out" / "v13" / "tree")); nested_ok = True
    except SystemExit:
        nested_ok = False
    ok(nested_ok, "mkv13 allows the normal out/v13/tree destination inside the source")


def test_simulator_build(tmp):
    sys.path.insert(0, str(DEV / "host"))
    import sim_sources
    exe = tmp / "host_sim"
    cmd = [CC, "-O2", "-w", "-DCUBE_HOST", "-I" + str(SRC), "-I" + str(DEV / "sdk"), "-o", str(exe)] + \
          [str(DEV / s) for s in sim_sources.SIM_SOURCES]
    r = run(cmd)
    ok(r.returncode == 0 and exe.exists(), "PC simulator build links with the shared source list" +
       ("" if r.returncode == 0 else ": " + r.stderr.strip()[-200:]))


def test_aux_build_scripts_nm_failure(tmp):
    work = tmp / "auxbuild"
    for rel in ("test/hud", "test/disp", "src", "sdk", "old"):
        (work / rel).mkdir(parents=True, exist_ok=True)
    shutil.copy2(DEV / "test" / "hud" / "build.sh", work / "test" / "hud" / "build.sh")
    shutil.copy2(DEV / "test" / "disp" / "build.sh", work / "test" / "disp" / "build.sh")
    for rel in ("test/hud/stub.c", "test/disp/stub_new.c", "test/disp/stub_old.c", "src/hud.c", "src/disp.c", "old/hud.c"):
        (work / rel).write_text("")
    fake = tmp / "fakebin_aux"
    _stub_toolchain(fake, _clang_ok_body(), nm_body='#!/bin/sh\necho "fake llvm-nm failure" >&2\nexit 2\n')
    env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ.get("PATH", ""), SDK="../../sdk", OLD=str(work / "old"))
    r = run(["sh", "build.sh"], cwd=str(work / "test" / "hud"), env=env)
    ok(r.returncode != 0 and "llvm-nm failed" in (r.stdout + r.stderr),
       "hud build script fails when llvm-nm fails (rc=%d)" % r.returncode)
    r = run(["sh", "build.sh"], cwd=str(work / "test" / "disp"), env=env)
    ok(r.returncode != 0 and "llvm-nm failed" in (r.stdout + r.stderr),
       "disp build script fails when llvm-nm fails (rc=%d)" % r.returncode)


def test_fhd_repair_bounds(tmp):
    tool = DEV / "tools" / "fhd_repair.py"
    bad1 = tmp / "bad1.mp4"
    bad1.write_bytes(struct.pack(">I4s", 8, b"ftyp") + struct.pack(">I4s", 8, b"moov"))
    r = run([sys.executable, str(tool), str(bad1), str(tmp / "out1.mp4")], timeout=10)
    ok(r.returncode != 0 and "no LPCM" in r.stderr and "Traceback" not in r.stderr,
       "fhd_repair rejects an MP4 with no audio track cleanly")
    moov_payload = struct.pack(">I4s", 0, b"trak")
    bad2 = tmp / "bad2.mp4"
    bad2.write_bytes(struct.pack(">I4s", 8, b"ftyp") +
                     struct.pack(">I4s", 8 + len(moov_payload), b"moov") + moov_payload)
    r = run([sys.executable, str(tool), str(bad2), str(tmp / "out2.mp4")], timeout=10)
    ok(r.returncode != 0 and "invalid trak box size" in r.stderr and "Traceback" not in r.stderr,
       "fhd_repair rejects a zero-size trak box without looping")


def test_host_bins(tmp):
    """New focused host executables for theme2, bounded, hud, unhook, g9_ae, sscan, s9 ref lookup, gfx fit."""
    inc = ["-I" + str(SRC)]
    gc = ["-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"]
    bins = [
        ("host_bounded", [HERE / "host_bounded.c"], inc, "PASS bounded"),
        ("host_unhook", [HERE / "host_unhook.c"], inc, "PASS unhook"),
        ("host_theme2", [HERE / "host_theme2.c"], inc + ["-no-pie", "-DT2_POOL_BYTES=4096"], "PASS theme2"),
        ("host_hud", [HERE / "host_hud.c"], inc + ["-I" + str(DEV / "sdk")] + gc, "PASS hud"),
        ("host_g9cam", [HERE / "host_g9cam.c"], inc + ["-I" + str(DEV / "sdk")] + gc, "PASS g9cam"),
        ("host_g9ae", [HERE / "host_g9ae.c"], inc + ["-no-pie"] + gc, "PASS g9ae"),
        ("host_sscan", [HERE / "host_sscan.c"], inc + ["-no-pie"] + gc, "PASS sscan"),
        ("host_s9ref", [HERE / "host_s9ref.c"], inc + gc, "PASS s9ref"),
        ("host_s9fit", [HERE / "host_s9fit.c", SRC / "assets.c"], inc + gc, "PASS s9fit"),
        ("host_gfxfit", [HERE / "host_gfxfit.c"], inc + gc, "PASS gfxfit"),
    ]
    for name, sources, flags, want in bins:
        try:
            exe = tmp / name
            r = run([CC, "-O2", "-w", *flags, "-o", str(exe), *[str(s) for s in sources]])
            if r.returncode != 0:
                ok(False, "%s compile failed: %s" % (name, r.stderr.strip()[:200]))
                continue
            rr = run([str(exe)])
            ok(rr.returncode == 0 and want in rr.stdout, "%s: %s" % (name, (rr.stdout + rr.stderr).strip()[-160:]))
        except Exception as e:  # noqa: BLE001
            ok(False, "%s raised %r" % (name, e))


def main():
    with tempfile.TemporaryDirectory(prefix="nova_fw_host_") as d:
        tmp = Path(d)
        for fn in (test_cfgint, test_cube, test_i18n, test_usbcam, test_source_checks, test_buildsh_failure,
                   test_buildsh_no_stale_generated_table, test_buildsh_undefined_and_magic,
                   test_buildsh_card_rejects_test_flavour, test_port13_skips_and_guard, test_simulator_build,
                   test_aux_build_scripts_nm_failure, test_fhd_repair_bounds, test_host_bins):
            try:
                fn(tmp)
            except Exception as e:  # noqa: BLE001
                ok(False, "%s raised %r" % (fn.__name__, e))
    print()
    if fails:
        print("%d FAILED" % len(fails))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
