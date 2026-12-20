#!/usr/bin/env python3
"""Focused host tests for firmware core fixes (theme2 DCW/font, g9_camset ownership, UTF-8 decoders,
menu activation, wrap buffers, HUD chip locking)."""
from __future__ import annotations

import os
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_firmware_fixes as tff  # noqa: E402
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


def build(tmp: Path, name: str, sources, flags=()):
    exe = tmp / name
    cmd = [CC, "-O2", "-w", *flags, "-I" + str(SRC), "-o", str(exe), *[str(s) for s in sources]]
    r = run(cmd)
    if r.returncode != 0:
        raise SystemExit("compile failed: %s\n%s" % (" ".join(map(str, cmd)), r.stderr))
    return exe


def test_theme2(tmp: Path):
    exe = build(tmp, "host_theme2", [HERE / "host_theme2.c"],
                ["-I" + str(DEV / "sdk"), "-no-pie", "-DT2_POOL_BYTES=4096",
                 "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS theme2" in r.stdout, "theme2: DCWF validation and font hook removal " +
       (r.stdout + r.stderr).strip().splitlines()[-1])


def test_g9cam(tmp: Path):
    exe = build(tmp, "host_g9cam", [HERE / "host_g9cam.c"],
                ["-I" + str(DEV / "sdk"), "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS g9cam" in r.stdout, "g9_camset: queued restore timeout/ownership " +
       (r.stdout + r.stderr).strip().splitlines()[-1])


def test_decoders(tmp: Path):
    exe = build(tmp, "host_gfxfit", [HERE / "host_gfxfit.c"],
                ["-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS gfxfit" in r.stdout, "gfx: UTF-8 decoder bounds and fit " +
       (r.stdout + r.stderr).strip().splitlines()[-1])
    exe = build(tmp, "host_s9ref", [HERE / "host_s9ref.c"],
                ["-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS s9ref" in r.stdout, "s9menu: UTF-8 decoder bounds and nv[] lookup " +
       (r.stdout + r.stderr).strip().splitlines()[-1])
    exe = build(tmp, "host_g9menu_fn", [HERE / "host_g9menu_fn.c"],
                ["-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS g9menufn" in r.stdout, "g9menu: AF scope init failure is reported " +
       (r.stdout + r.stderr).strip().splitlines()[-1])


def test_i18n_utf8(tmp: Path):
    exe = build(tmp, "host_i18n_dec", [HERE / "host_i18n_dec.c"],
                ["-DCUBE_HOST", "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS i18n_dec" in r.stdout, "i18n: can_draw stops safely on malformed UTF-8 " +
       (r.stdout + r.stderr).strip().splitlines()[-1])
    loader = build(tmp, "host_i18n", [HERE / "host_i18n.c", SRC / "i18n.c"], ["-DCUBE_HOST"])
    cases = {
        "valid": (tff.lang_file(tff.make_block()), "0", "Ciao"),
        "bad_utf8": (tff.lang_file(tff.make_block(text=b"Ciao\xe2\0")), "-5", "Hello"),
        "continuation_offset": (tff.lang_file(tff.make_block(entries=[(tff.fnv("Hello"), 1)], text=b"\xc3\xa9\0")), "-5", "Hello"),
        "unsorted_ids": (tff.lang_file(tff.make_block(entries=[(0x50000000, 0), (1, 0)])), "-5", "Hello"),
        "sorted_ids": (tff.lang_file(tff.make_block(entries=[(1, 0), (tff.fnv("Hello"), 0)])), "0", "Ciao"),
        "bad_4byte": (tff.lang_file(tff.make_block(text=b"Ciao\xf4\x90\x80\x80\0")), "-5", "Hello"),
    }
    for name, (blob, werr, wtr) in cases.items():
        p = tmp / ("lang_utf8_" + name + ".bin")
        p.write_bytes(blob)
        rr = run([str(loader), str(p)])
        lines = dict(l.split(" ", 1) for l in rr.stdout.splitlines() if " " in l)
        got = (lines.get("err"), lines.get("tr"))
        ok(rr.returncode == 0 and got == (werr, wtr), "i18n loader %-18s -> %s" % (name, got))


def test_i18n_retry(tmp: Path):
    exe = build(tmp, "host_i18n_retry", [HERE / "host_i18n_retry.c"],
                ["-DCUBE_HOST", "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    p = tmp / "lang_retry.bin"
    p.write_bytes(tff.lang_file(tff.make_block()))
    r = run([str(exe), str(p)])
    ok(r.returncode == 0 and "PASS i18n_retry" in r.stdout,
       "i18n: reloads a language after an initial load error " + (r.stdout + r.stderr).strip().splitlines()[-1])


def test_g9_extra(tmp: Path):
    sdk = ["-I" + str(DEV / "sdk")]
    exe = build(tmp, "host_g9night", [HERE / "host_g9night.c"],
                [*sdk, "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS g9night" in r.stdout,
       "g9_night: stock table validation before snapshot " + (r.stdout + r.stderr).strip().splitlines()[-1])
    exe = build(tmp, "host_g9afscope", [HERE / "host_g9afscope.c"],
                [*sdk, "-no-pie", "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS g9afscope" in r.stdout,
       "g9_afscope: failed removal keeps state for retry " + (r.stdout + r.stderr).strip().splitlines()[-1])
    exe = build(tmp, "host_pstyle", [HERE / "host_pstyle.c"],
                [*sdk, "-no-pie", "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS pstyle" in r.stdout,
       "pstyle: row/family restore leaves foreign pointers/bytes untouched " + (r.stdout + r.stderr).strip().splitlines()[-1])
    exe = build(tmp, "host_g9rating", [HERE / "host_g9rating.c"],
                ["-DG9R_HOST", "-no-pie", "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS g9rating" in r.stdout,
       "g9_rating: DCF path and XMP get/set parser " + (r.stdout + r.stderr).strip().splitlines()[-1])
    exe = build(tmp, "host_g9folder", [HERE / "host_g9folder.c"],
                [*sdk, "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS g9folder" in r.stdout,
       "g9_folder: signature check and next-file name " + (r.stdout + r.stderr).strip().splitlines()[-1])


def test_source_audit_fixes(tmp: Path):
    _ = tmp
    menu = (SRC / "menu.c").read_text()
    ok("s_cat(b, look_get(f)->name)" not in menu and "if (f > 0 && f <= look_count())" in menu,
       "menu: loading screen guards look_get(0)")
    ok("value_text(const item *it, char *b, int cap)" in menu and "s_cat_n(sub, sizeof sub" in menu and
       "s_cat_n(t, sizeof t" in menu, "menu: translation appends are bounded")
    feat = (SRC / "feat.c").read_text()
    ok("int feat_chip_text(char *b, int cap)" in feat and "s_cat_n(b, cap" in feat,
       "feat: chip text takes a capacity and appends bounded")
    ovl = (SRC / "ovl.c").read_text()
    ok("feat_chip_text(t, (int)sizeof t)" in ovl and "chip_txt[sizeof chip_txt - 1] = 0" in ovl,
       "ovl: chip copy and compare are bounded")
    pages = (SRC / "pages.c").read_text()
    ok('NOVA_VERSION "1.0.0"' in pages and 'NOVA_FW == 13' in pages and '"1.3 + loader v6"' in pages,
       "pages: About firmware/version derive from the build")
    build = (DEV / "build.sh").read_text()
    ok("VERSION=${VERSION:-1.0.0}" in build and "-DNOVA_VERSION=" in build,
       "build: VERSION define reaches the firmware About text")
    expo = (SRC / "expo.c").read_text()
    ok("restore_if_ours" in expo and "c24_fw_full" in expo and "return -4;" in expo,
       "expo: c24 drains only owned patches and sscan rejects a foreign hook")
    pstyle = (SRC / "pstyle.c").read_text()
    ok("cur == mine0 || cur == mine1" in pstyle and "family_edit_all" not in pstyle and "fam_touch" in pstyle,
       "pstyle: row/family restore checks ownership")
    feat = (SRC / "feat.c").read_text()
    ok("pstyle_family_copy_rom" in feat and "pstyle_family_set16" in feat,
       "feat: family edits go through pstyle ownership helpers")
    og = (SRC / "opengate.c").read_text()
    ok("og_restore_list" in og and "fh_ours" in og and "og_fh_n > 0u" in og,
       "opengate: restore checks ownership and rejects zero fh_n")


def test_audit_core_fixes(tmp: Path):
    _ = tmp
    fw = (SRC / "fw.c").read_text()
    i_uh = fw.find("(fw == 12 || fw == 13) ? uh_run(fw) : 0")
    i_bss = fw.find("for (u32 *p = __bss_start")
    ok(0 <= i_uh < i_bss and "if (uh < 0) return 1;" in fw[i_uh:i_bss],
       "fw.c: wrong-firmware entry unhooks firmware 12/13 before resetting BSS and refuses a live task")
    gate_checks = {
        "p_fread": r"int p_fread\([^)]*\)\s*\{[^}]{0,220}if \(!nova_fs_ok\(\)\) return -1;",
        "p_fseek": r"int p_fseek\([^)]*\)\s*\{[^}]{0,220}if \(!nova_fs_ok\(\) \|\| !g_stream_open\) return -1;",
        "p_fsize": r"int p_fsize\([^)]*\)\s*\{[^}]{0,220}if \(!nova_fs_ok\(\) \|\| !g_stream_open\) return -1;",
    }
    for fn, pat in gate_checks.items():
        ok(re.search(pat, fw, re.S) is not None, "fw.c: %s checks the recording/card gate" % fn)
    fc = fw[fw.find("void p_fclose"):fw.find("/* fs_seek")]
    ok("nova_fs_ok" not in fc, "fw.c: p_fclose stays ungated so callers can release a stream")

    feat = (SRC / "feat.c").read_text()
    defaults = feat[feat.find("void feat_defaults"):feat.find("char nova_scratch")]
    ok("n_base = 0" in defaults and "stash_on = 0" in defaults and "look_stash = 0" in defaults,
       "feat.c: defaults clear card LUT base overrides and the V-Log film stash")
    ok("X(lut_opacity, ui_lut_strength, 0, 100, 100)" in feat,
       "feat.c: Live LUT opacity is a saved/reset setting")
    sel = feat[feat.find("void feat_lut_select"):feat.find("void feat_lut_set_base")]
    ok("if (!stash_on) { look_stash = cfg.look; stash_on = 1; }" in sel and "} else if (stash_on) {" in sel
       and "was && stash_on" not in sel,
       "feat.c: V-Log stash survives a missing/reindexed card LUT")
    eng = feat[feat.find("void feat_apply_engine"):feat.find("int feat_hw_table")]
    ok("if (stash_on) { cfg.look = look_stash; stash_on = 0; restore_film = 1; }" in eng
       and "film_load(cfg.look, cfg.film_var)" in eng,
       "feat.c: failed LUT load restores the stashed film and its table")
    apply_fn = feat[feat.find("void feat_apply_look"):feat.find("/* ---------- stills grain")]
    ok("int lut_lost = lut_prepare();" in apply_fn
       and apply_fn.find("lut_prepare()") < apply_fn.find("pstyle_restore_all_rows()")
       and "static int lut_prepare(void)" in feat,
       "feat.c: feat_apply_look validates/loads the LUT before restoring and installing style rows")
    boot_fn = feat[feat.find("void feat_boot_apply"):feat.find("void feat_init")]
    ok("if (cfg.touch && p_touch_enable(1) < 0)" in boot_fn and "cfg.touch = 0" in boot_fn,
       "feat.c: a failed touch hook at boot clears cfg.touch and reports it")

    menu = (SRC / "menu.c").read_text()
    lm = menu[menu.find("static void list_move"):menu.find("/* momentum")]
    ok("if (L.n <= 0) return;" in lm and lm.find("if (L.n <= 0) return;") < lm.find("% L.n"),
       "menu.c: list_move refuses an empty list before modulo")
    ovl = (SRC / "ovl.c").read_text()
    ok("if (r != -4) refused = r;" in ovl, "ovl.c: a transient no-surface HUD failure is not latched")
    build = (DEV / "build.sh").read_text()
    ok('case "$FW" in 12|13)' in build and "FW must be 12 or 13" in build and
       'if [ -n "$CARD" ] && [ "$FW" = 13 ]' in build and
       build.find('if [ -n "$CARD" ] && [ "$FW" = 13 ]') < build.find("rm -rf out/card"),
       "build.sh: FW is validated and CARD=1 FW=13 is rejected before deleting out/card")


def test_buildsh_guards(tmp: Path):
    work = tff._dev_copy(tmp, "devcopy_guards")
    stale = work / "out" / "card" / "NOVA12.BIN"
    stale.parent.mkdir(parents=True); stale.write_bytes(b"stale")
    fake = tmp / "fakebin_guards"
    tff._stub_toolchain(fake, tff._clang_ok_body())
    env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ.get("PATH", ""), CARD="1", FW="13",
               PY=sys.executable, GX80_ROOT=str(tmp / "no_firmware_workspace"))
    r = run(["sh", str(work / "build.sh")], cwd=str(work), env=env)
    ok(r.returncode != 0 and "FW=13" in (r.stdout + r.stderr) and stale.exists(),
       "build.sh rejects CARD=1 FW=13 before deleting out/card (rc=%d, %r)" %
       (r.returncode, (r.stdout + r.stderr).strip()[-100:]))
    env2 = dict(env, CARD="", FW="14")
    r2 = run(["sh", str(work / "build.sh")], cwd=str(work), env=env2)
    ok(r2.returncode != 0 and "FW must be 12 or 13" in (r2.stdout + r2.stderr),
       "build.sh rejects an unknown FW value (rc=%d, %r)" % (r2.returncode, (r2.stdout + r2.stderr).strip()[-100:]))


def test_wrap(tmp: Path):
    flags = ["-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"]
    exe = build(tmp, "host_wrap", [HERE / "host_wrap.c"], flags)
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS wrap" in r.stdout, "pages/ui: word wrap stays in bounds " +
       (r.stdout + r.stderr).strip().splitlines()[-1])


def test_menu_lut(tmp: Path):
    """Real menu.c via the simulator sources: Live LUT group jumps and film detail cache refresh."""
    sys.path.insert(0, str(DEV / "host"))
    import sim_sources
    exe = tmp / "host_menu"
    srcs = [HERE / "host_menu.c"] + [DEV / s for s in sim_sources.SIM_SOURCES if s != "host/sim.c"]
    cmd = [CC, "-O2", "-w", "-DCUBE_HOST", "-I" + str(SRC), "-I" + str(DEV / "sdk"), "-o", str(exe)] + \
          [str(s) for s in srcs]
    r = run(cmd)
    if r.returncode != 0:
        ok(False, "menu host test compile failed: " + r.stderr.strip()[-300:]); return
    work = tmp / "menuwork"
    (work / "out").mkdir(parents=True)
    rec_size = 2212

    def rec(name, group, table=None):
        b = bytearray(rec_size)
        nb = name.encode()[:19]; b[:len(nb)] = nb; b[20] = group
        if table is not None:
            b[24:24 + 2187] = table
        return bytes(b)

    table = bytes((255 - ((i // 3) * 255) // 728) & 255 for i in range(2187))   # inverted grey ramp
    recs = [rec("FILL %02d" % i, 9) for i in range(60)]
    recs[0] = rec("PACK ALPHA", 0); recs[1] = rec("PACK ALPHA 2", 0)
    recs[2] = rec("PACK BETA", 1); recs[3] = rec("PACK BETA 2", 1)
    recs[48] = rec("Kodak Portra 400", 8, table); recs[49] = rec("Kodak Portra 400 NC", 8, table)
    (work / "out" / "NOVALUTS.BIN").write_bytes(b"NLUT" + struct.pack("<HH", len(recs), rec_size) + b"".join(recs))
    r = run([str(exe)], cwd=str(work), timeout=60)
    tail = " | ".join(l for l in r.stdout.splitlines() if l.startswith("FAIL")) or (r.stdout + r.stderr).strip()[-160:]
    ok(r.returncode == 0 and "PASS menu" in r.stdout,
       "menu: Live LUT group jumps and film detail cache refresh " + tail)


def test_hud(tmp: Path):
    exe = build(tmp, "host_hud", [HERE / "host_hud.c"],
                ["-I" + str(DEV / "sdk"), "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS hud" in r.stdout, "hud: swap lock and single-buffer chip " +
       (r.stdout + r.stderr).strip().splitlines()[-1])


def main():
    with tempfile.TemporaryDirectory(prefix="nova_core_host_") as d:
        tmp = Path(d)
        for fn in (test_theme2, test_g9cam, test_decoders, test_i18n_utf8, test_i18n_retry, test_g9_extra,
                   test_source_audit_fixes, test_audit_core_fixes, test_buildsh_guards, test_wrap, test_hud,
                   test_menu_lut):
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
