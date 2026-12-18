#!/usr/bin/env python3
"""Focused host tests for firmware core fixes (theme2 DCW/font, g9_camset ownership, UTF-8 decoders,
menu activation, wrap buffers, HUD chip locking)."""
from __future__ import annotations

import os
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


def test_wrap(tmp: Path):
    flags = ["-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"]
    exe = build(tmp, "host_wrap", [HERE / "host_wrap.c"], flags)
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS wrap" in r.stdout, "pages/ui: word wrap stays in bounds " +
       (r.stdout + r.stderr).strip().splitlines()[-1])


def test_hud(tmp: Path):
    exe = build(tmp, "host_hud", [HERE / "host_hud.c"],
                ["-I" + str(DEV / "sdk"), "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"])
    r = run([str(exe)])
    ok(r.returncode == 0 and "PASS hud" in r.stdout, "hud: swap lock and single-buffer chip " +
       (r.stdout + r.stderr).strip().splitlines()[-1])


def main():
    with tempfile.TemporaryDirectory(prefix="nova_core_host_") as d:
        tmp = Path(d)
        for fn in (test_theme2, test_g9cam, test_decoders, test_i18n_utf8, test_wrap, test_hud):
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
