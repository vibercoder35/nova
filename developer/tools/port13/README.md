# port13: NOVA on GX80 firmware v1.3

NOVA is built per firmware version from the same sources. The v1.3 build is a mechanical, verified source-to-source
rewrite of every firmware address.

- **Build commands** (run in `developer/`):
  - `./build.sh` builds for v1.2 into `out/`.
  - `FW=13 ./build.sh` builds for v1.3 into `out/v13/`.
  - `CARD=1 ./build.sh` produces the single card layout for both firmware versions in `out/card/`.
- **Firmware check at start-up:** each binary refuses to install anything on a firmware it was not built for (fwid.h).

## Card layout (users)

| file on the card | what it is |
|---|---|
| `GX80LDR.BIN` | card dispatcher (`out/card/GX80LDR.BIN`). |
| `NOVA12.BIN` | NOVA for firmware v1.2 (= `out/GX80LDR_nova.BIN`). |
| `NOVA13.BIN` | NOVA for firmware v1.3 (= `out/v13/GX80LDR_nova.BIN`). |
| `NOVALANG.BIN`, `NOVALUTS.BIN`, … | the same data files for both versions. |

The SD loader starts `GX80LDR.BIN` at every card mount.

1. The dispatcher reads four program words to tell v1.2 from v1.3.
2. It loads the matching `NOVA1x.BIN` with that firmware's own file API.
3. It checks the payload magic, syncs the caches and starts it.

On unknown firmware, or if the file is missing, nothing is started and the camera stays stock.

Direct layout without the dispatcher: copy the matching payload as `GX80LDR.BIN`. A wrong choice is harmless, because
that NOVA identifies the firmware and stays inert (stage `NB_WRONGFW`: no hook, no patch, no file, no drawing).

## Tools

| file | purpose |
|---|---|
| `fwreloc.py ADDR…` | Relocates a v1.2 address to v1.3 and shows the evidence: shift segment, function hash match, unchanged ±16 B, literal pairs, .data layout model. Classes: `high` / `medium` / `REFUSE`. It never guesses. Model cache: `cache/fwreloc.pkl` (rebuilt automatically when the firmware images or cache version change; `--rebuild` forces it). Hand-verified exceptions: `manual_v13.tsv` (3 entries, disassembly in both images). |
| `extract_addrs.py MOD [-o x.tsv]` | Mechanical inventory of every firmware literal. Scans `src/`, `sdk/gx80.h`, `emu.py`, and `test/`, `host/`, `tools/` recursively. Kinds: `addr:*`, `enc` (original bytes, signature words, stock instruction words tied to their site), `noaddr`, `UNDECIDED`. Reviewed constants: `NONADDR`, `NONADDR_AT`. Version-independent files (`fwid.h`, `fwdisp.c`, `unhook.h`, `unhook_tab.inc`, `test/fw/`, `test/host/host_unhook.c`) and the port13 tool tests (`test/host/test_port13_fixes.py`) are skipped. |
| `mkmap.py MOD [out.tsv]` | Writes `addrmap_v12_v13.tsv`: every address with kind, v1.3 address, class, bytes in both versions, original-byte checks, users, evidence. |
| `mkv13.py SRC DST` | Writes the v1.3 tree: addresses, original-byte values that changed, layout constants (FAR 0x7dd300→0x7dd400, emulator free-RAM boundary), `sdk13/gx80.h`. Log: `V13_REWRITE.tsv`. **Exit 2 on any unverified address or UNDECIDED literal.** Called by `FW=13 ./build.sh`. |
| `mkemu13.py - WORK [--shift]` | Synthetic v1.3 RAM for the emulator, built from the v1.2 dumps. Hybrid by default: .data words never written at run time take their v1.3 initial value. |
| `mk13env.py MOD G13` | Mirror project root in which the unmodified test scripts of the v1.3 tree run against v1.3. The v1.3 images are presented as `decrypted_v12/`, the dumps are adjusted, `tmp/eveMENU/menu_model.json` is relocated, and the tree lands in `G13/mod`. |
| `matrix.py OUT [filter]` | Runs the v1.2-vs-v1.3 suite matrix. At most `MAXMINE` of its own processes, at most `MAXALL` on the machine, `nice -n 19`. Results in `OUT/summary.tsv`. |
| `static_checks.py MOD OUT` | Emulator-independent cross-checks of patch sites, called functions, RAM globals, tables, replaced instruction forms, memory map, and the v1.3 changes (`static/`). |
| `changes13.py`, `fndiff.py` | Relocation-normalised diffs of what v1.3 really changed. |
| `bindiff2.py OUT12 OUT13` | Instruction-level comparison of a v1.2 and a v1.3 build. |

## Checklist after any source change

1. `FW=13 ./build.sh`. It must print `0 unresolved`.
   - If it stops: either classify the literal in `extract_addrs.NONADDR` / `NONADDR_AT` (only for real constants), or
     verify the address and add it to `manual_v13.tsv` with the disassembly evidence.
   - Never force it.
2. `CARD=1 ./build.sh`, then `../.venv/bin/python test/fw/emu_fwcheck.py`. Expected: all PASS — the firmware check for
   all build/firmware combinations, plus the dispatcher.
3. Read `out/v13/V13_REWRITE.tsv`.
   - Every `enc` line must be an original-byte or signature check.
   - Every new `addr` line in a shifting range must be a real address.
4. `../.venv/bin/python tools/port13/static_checks.py . tools/port13/static`.
   - Expected: (a) 0 flagged; (b) only `0x3180f0` (literal-pool offset, hand-verified); (d) 0 flagged; (e) all
     "same form".
5. `../.venv/bin/python tools/port13/mk13env.py . ../tmp/port13/G13`, rebuild `G13/mod/test/hud` and `test/disp` with
   `SDK=../../sdk13`, then `../.venv/bin/python tools/port13/matrix.py ../tmp/port13/matrix`.
   - Every check that passes on v1.2 must pass on v1.3.
