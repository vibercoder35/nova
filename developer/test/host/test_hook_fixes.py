#!/usr/bin/env python3
"""Focused host tests for the firmware hook fixes in usbcam.c, fw.c, expo.c and g9_ae.c.

Run from developer/: python3 test/host/test_hook_fixes.py
Needs only cc and Python 3; no camera, emulator or firmware workspace.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1] / "src"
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


def compile_and_run(tmp: Path, name: str, flags: list[str], out_name: str | None = None) -> None:
    exe = tmp / (out_name or name)
    cmd = [CC, *flags, "-I" + str(SRC), "-I" + str(SRC.parent / "sdk"), "-o", str(exe), str(HERE / name)]
    r = run(cmd)
    if r.returncode != 0:
        ok(False, f"{name}: compile failed: {r.stderr[-500:]}")
        return
    r = run([str(exe)], timeout=20)
    ok(r.returncode == 0 and (r.stdout.startswith("PASS ") or "SKIP " in r.stdout),
       f"{name}: {r.returncode} {r.stdout.strip()} {r.stderr.strip()}")


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # usbcam: recording guards, heal deferral, pending start gate, a11 restore guard
        compile_and_run(tmp, "host_usbcam.c", ["-O2", "-w", "-DUCAM_HOST", "-DCUBE_HOST"])
        # g9_ae: ownership checks on remove and apply
        compile_and_run(tmp, "host_g9ae.c", ["-O2", "-w", "-no-pie"])
        # expo: MP4 box bounds, chunked hidden-FHD repair, menu-open deferral
        compile_and_run(tmp, "host_expo.c", ["-O0", "-w", "-ffunction-sections", "-fdata-sections",
                                             "-Wl,--gc-sections", "-Wl,--unresolved-symbols=ignore-all"])
        # opengate: sensor window validation and restore ownership
        compile_and_run(tmp, "host_opengate.c", ["-O2", "-w", "-no-pie", "-ffunction-sections", "-fdata-sections",
                                                 "-Wl,--gc-sections"])
        # expo c24: restore ownership incl. full-height sensor override
        compile_and_run(tmp, "host_expo_c24.c", ["-O2", "-w", "-no-pie", "-ffunction-sections", "-fdata-sections",
                                                 "-Wl,--gc-sections"])
        # fw: journal reserve, IRQ-locked key queue, legacy hook ownership (x86_64 host stubs)
        compile_and_run(tmp, "host_fw.c", ["-O0", "-w", "-no-pie", "-DUNHOOK_HOST",
                                           "-ffunction-sections", "-fdata-sections",
                                           "-Wl,--gc-sections", "-Wl,--unresolved-symbols=ignore-all"])
        # feat.c call site uses the new menu-aware c24_fix_poll signature
        r = run([CC, "-fsyntax-only", "-w", "-I" + str(SRC), "-I" + str(HERE.parents[1] / "sdk"),
                 str(SRC / "feat.c")])
        ok(r.returncode == 0, "feat.c syntax check after c24_fix_poll(open) update" + ("" if r.returncode == 0 else ": " + r.stderr[-300:]))
        # fwdisp: payload size checks (ARM assembly text cannot run on the x86 host)
        fd = (SRC / "fwdisp.c").read_text()
        ok("beq 5f" in fd and "5: movs r2, #4" in fd and "add r1, sp, #0x20" in fd and
           "lsrs r2, r5, #11" in fd and "beq 7f" in fd,
           "fwdisp: rejects short/bad-size payloads and probes EOF at the 1 MiB limit")
        feat = (SRC / "feat.c").read_text()
        ok("r == -4" in feat and "firmware hook bytes differ" in feat,
           "feat: Synchro Scan reports a foreign hook instead of success")
    if fails:
        print(f"{len(fails)} FAILED")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
