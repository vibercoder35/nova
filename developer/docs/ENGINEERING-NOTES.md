> **About this file.** This is the developers' build-by-build notebook, kept as it was written during development
> (newest first). It records memory maps, hook sites, test results and decisions. Paths such as `out/b3/`, `tmp/…`,
> `map/…` or `live/…` refer to the original working tree and are not part of this repository. For an overview start
> with [DEVELOPERS.md](../DEVELOPERS.md).
>
> **Size limit:** older entries below quote the earlier `0x910000` end limit. The current limit is `0x90a800`, where the
> warm-restart journal starts (`src/unhook.h`).

# NOVA — a run-time mod for the Lumix GX80 (firmware 1.2)

NOVA is our own program for the camera: loaded from the SD card into RAM, with its own on-screen menu, adding and
unlocking functions. It never writes flash or EEPROM; everything it changes lives in RAM and disappears when the
battery is removed.

**Status (21 November 2026): slim build s4 (`out/s4/`), tested only in emulation and on the PC — see "Slim builds s1–s4"; older notes below.** Build 3 (`out/b3/`), tested only in emulation and on the PC (see "Build 3"; build 2 notes follow). `emu.py` runs the
real ARM binary against the real firmware image (v1.2 program + postboot1) and the live RAM dumps of this camera, drives
the menu by label through the real key and touch hooks and runs the firmware's real present path (145/145 checks pass, see
`out/emu_last.txt`; about 50 minutes); `test/hud/emu_hud.py` tests the compositor alone (38/38),
`test/lut/compose_check.py` the LUT maths (65/65), `test/lut/vlog_check.py` the V-Log composition (8/8),
`test/film/verify.py` the films (`out/film_report.txt`). Build 1 ran on the camera today (menu, film loading, HUD);
`out/hw_1300/` and `out/b1/` are kept. Nothing new in build 2 has run on the camera.
First hardware tests, safest first: `TESTPLAN.md`.

## Slim builds s1–s4 (20–21 November 2026) — what changed

Emulator and PC simulator only; nothing of s1–s4 has run on the camera. Snapshots `out/s1/` … `out/s4/` (each with
NOVA.BIN, GX80LDR_nova.BIN, nova.sym, nova_payload.sym, NOTES.txt; the test flavour in `test/`). Plan: `map/nova-slim-plan.md`.

**Build flavours** (`./build.sh` builds both; `FLAVOUR=release|test ./build.sh` one):
release = `out/NOVA.BIN` (PC-loaded, 0x80c000) + `out/GX80LDR_nova.BIN` (SD-boot payload, 0x800000), no emulator hooks,
no screenshot tool; test = the same with `-DNOVA_TEST` in `out/test/` (emu.py and test/ use it: `NOVA_OUT=out/test`).

**s1 — slimming.** Removed (duplicates of camera functions, developer tools, dead code): NOVA info bar, live analysis
(histogram / waveform / clipping map, `lv_access.c`), audio meters, zebra level / peaking colours / keep-awake remnants,
intervalometer, bulb timer, bracketing+, focus nudge / stacking / position, rack focus (the lens-drive hook 0x268668 is
gone), WB shift, memory viewer, button test, camera details page (Shutter count stays in About), uptime / last action,
grain size (test), folder / file + new folder, rating stubs, restore-from-card row, "Fn button for NOVA" (merged: NOVA Fn
function "Open NOVA"), unused 84 px digit font, 20 px icon set (its two users were removed), test hooks out of the release
build, `*.orig`, `theme.c`. Kept as decided: shelf, both menus, tone tuner, accents, Texture, ALC off, 50 px font,
Ultraviolet, 4K bitrate, hidden qualities, 4K 24p, open gate, 24.00p playback fix.

**s2 — SD boot without a PC, settings saved automatically.** The loader-time entry only clears BSS, copies .data and
creates NOVA's task; the task waits for the camera (UI app 1, live-view memory mode 0x18, postboot1 present, stable 0.6 s),
then loads settings, installs the key hook (original bytes checked) and applies features. `.data` now runs outside the
file image, so a card re-insertion (the loader copies GX80LDR.BIN again over the running image) cannot reset live
variables. Crash-loop breaker: `a:\NOVA.RUN` = starting / ready / skipped (a start that never reached "ready" 10 s after
bring-up makes the next start skip NOVA entirely; the start after that runs normally and says so in the chip). Safe start:
DISP. held at the entry, or for 1 s while NOVA waits for the camera. `NOVA.CFG` is written automatically (see
"Settings file" below). PC tools: the payload serves the monitor mailbox (0x3f180: call = 1, file load = 5; the monitor's
display / key / Doom commands answer -1); use `nova_payload.sym` for symbol addresses.

**s3 — start-up indicator** (Interface: Off / LED / Screen / LED + Screen, default LED + Screen): HUD chip "NOVA ●●○
starting" with progress dots during bring-up, then "✓ NOVA ready" for 2.5 s, fade out (0.5 s), gone. LED: id 0 of
indicator_set 0x243c2e blinks during bring-up, on for 0.6 s at ready, previous state restored (which lamp id 0 is: not
verified). Nothing is shown while NOVA waits for the camera (its settings are not read yet). Shots: `out/s3/shots/`.

**s4 — languages.** Every text primitive (gfx.c, s9menu.c) translates through `tr()` (src/i18n.c): string id = FNV-1a hash
of the English text; English is built in; `a:\NOVALANG.BIN` (gen/mklang.py from `lang/<code>.txt`) holds one block per
language and only the current one is read, into the free RAM above NOVA's image. Interface > Language: Auto (follows the
camera's language byte) / English / … (19 entries). Latin-1, Latin Extended-A and Romanian are drawn by the built-in fonts
(accented letters composed from base letter + mark: +29 KB); Cyrillic / Greek glyphs come per language from the card
(Russian block 74 KB: fits the SD-boot build, not the PC-loaded NOVA.BIN, which then stays English for Russian).
Shipped: Italian, German, French, Spanish (draft, complete), Finnish, Polish, Russian (partial: labels / choices / titles,
needs review). CJK / Thai / Arabic / Persian / Hindi / Vietnamese: out of scope (no glyphs). Contact sheets
`out/s4/shots/`. How to translate: `lang/README.txt`.

### Card layout (end users, s2+)
| File | |
|---|---|
| `GX80LDR.BIN` | NOVA itself (= `out/GX80LDR_nova.BIN` renamed); started by loader v6 at every card mount |
| `NOVALUTS.BIN` | films + LUT pack (required for films / LUTs) |
| `NOVALANG.BIN` | translations (optional; without it NOVA is English) |
| `THEME2UI.BIN`, `THEMEDCW.BIN` | camera-menu theme (optional) |
| `LUTS\*.CUB` | user .cube LUTs (optional) |
| `NOVA.CFG`, `NOVA.NEW` | settings, written by NOVA (NOVA.NEW only exists for a moment during a write) |
| `NOVA.RUN` | start-up marker of the crash-loop breaker, written by NOVA |
| `NOVACSnn.BIN` | saved camera settings |
Development: the SD monitor stays `GX80LDR.BIN` and `NOVA.BIN` is loaded from the PC as before (the two cannot share the name).

### Settings file (s2)
`NOVA.CFG`, human readable `key=value`, first line `# NOVA settings v2 …`, last line `end`. Written by NOVA's task 2 s after
the last change has settled, only with the menus closed, not while recording, not within 4 s of a half / full press, only
on the shooting screen, never in a skipped or safe start; NOVA.NEW is written and read back first, then NOVA.CFG, then
NOVA.NEW is removed (a cut-off file has no `end` line and is rejected; NOVA.NEW is used if valid). Unknown keys are
ignored, a value out of range falls back to that key's default, a damaged file means defaults (with a note). Tools >
Reset NOVA settings (asks first) deletes the file. Re-applied at start-up (once, after the camera is ready): looks / films /
Real Time LUT (found again by name) / instant mode / texture, tone tuner, colour mixer, L.Mono D, 29:59 limit, overlays,
interface and S9 options, My Menu, Cinelike D / V, ALC off, EC in M, camera menu theme, language; G9 ports only with
"Apply at start-up" (as before). Video modes (open gate, 4K 24p, hidden quality, 4K bitrate, Synchro Scan, Ultraviolet)
go through the same functions and precondition checks as a manual switch-on; refused ones stay off with a note.
Not re-applied: stills grain (its hooks still wait for a film load or a Grain change by hand).

## Installer and firmware 1.3 on hardware (23-24 November 2026)

- The installer became a native app (Avalonia) over the Python engine; see [../INSTALLER.md](../INSTALLER.md).
- First real run from stock 1.2: found a missing `nova_card.py` in the package, the unreliable slow calibration read
  (replaced by the RAM copy at `0x49000`) and a last file left as `*.novatmp` (fsync of the directory, unmount/mount/re-hash).
- Windows run on 1.2 worked. Remove NOVA tested on 1.2 and 1.3 (same-version `identical` package, header +1).
- Firmware 1.3: Panasonic's official 1.2 to 1.3 update, then installer, NOVA13 start-up and a film look (Gold 200) on the
  camera. The first photo looked off only because white balance was on *Incandescent*.
- The updater rejects a package whose header version is not newer than the installed one (`0x80000064`); this is why all
  project packages carry header +1.

## Build 4 (20 November 2026, night) — what changed

Emulation and PC simulator only; nothing here has run on the camera yet. Snapshot `out/b4/`, card files `out/card_b4/`.

- **Display ownership (`src/disp.c`, `map/display-ownership.md`).** Root causes of the menu glitches: a second buffer
  swap at frame begin (0x973d88 -> 0x966cf0 -> 0x9720e4) that bypassed the old hook at 0x966d08; plane A (live histogram,
  level gauge) is a separate hardware layer above the UI plane; the firmware hides the UI plane at screen transitions.
  New design: the swap funnel 0x964408 is frozen and the visibility applier at 0x2b583c is forced while NOVA owns the
  screen; close hands back on one complete firmware frame. "Camera menu as backdrop" and "Freeze camera UI under menu"
  are gone. Adversarial test `test/disp/emu_disp.py`: old code fails 997/1000 trials, new code 0/1000.
- **Native settings from the S9 menu (`src/natmenu.c`, `map/natmenu-fix.md`).** The signature check compared two
  page-table rows whose state byte the firmware rewrites whenever its own menu opens, and cached the failure for ever;
  every commit then returned "This function is not available". Now only invariant bytes are compared and a failure is
  re-checked. Messages carry a code (E10–E24), logged in the ring `nm_diag`. Test `test/natm/test_natcommit.py`.
- **Video (`src/expo.c`, `src/opengate.c`, `map/video-fix.md`).** 4K 24.00p no longer deselects itself (the quality change
  is queued to the UI task; the check now waits for it). Full-width 23.98p gets a valid sensor drive id (0x6b5fe0), needs
  16:9, labelled "(test)". Open gate refuses unless Rec Quality is 4K 30p/25p; frozen frames at 29.97p are a readout-time
  limit (32.3 of 33.4 ms), 25p is the variant to try. Synchro Scan only in Creative Video S/M.
  Test `test/video/emu_video.py`.
- **Touch-first NOVA menu (`src/menu.c`, `src/ui.c`).** Touch on by default, 86 px rows, home tile grid, adjust sheets with
  large -/+ and hold-repeat, chip pickers, momentum scroll, edge-swipe back. Screens: `out/b4_shots/sheet.png`.
- **PC tool** `live/diag4.py`: reads `disp_st` and `nm_diag` over USB, and runs hardware check H1.
- Size 608,848 bytes, 14.9 KiB below the 0x910000 limit. `emu.py`: 201/201.

## Build 3 (19 November 2026, night) — what changed
Snapshot: `out/b3/` (NOVA.BIN, GX80LDR_nova.BIN, nova.sym), card set `out/card_b3/`. Builds 1/2 stay in `out/b1/`, `out/b2/`.
Nothing of build 3 has run on the camera. **emu.py: 201/201 pass** (145 build-1/2 checks + 56 new: Lumix grain, G9 ports, S9 menu; ~100 min under load), HUD test 38/38, LUT tests 64/64 + 8/8, grain unit test 17/17. Results: `out/emu_last.txt`, `out/b3_shots/` (simulator), `out/film_report.txt`,
`out/grain_compare.png`. Hardware order: `TESTPLAN.md` "Build 3".

- **S9-style menu** (`src/s9menu.c`, `src/natmenu.c` + `natmenu_table.inc`, pass eveS9UI / eveMENU, `tmp/eveS9UI/SPEC.md`):
  Interface → *Menu style* = Lumix S9. A short MENU press on the shooting screen (app 1) opens the S9 menu instead of the
  camera's; **holding MENU still opens NOVA's own menu** (the combo "Hold MENU" is decided on release; with another combo
  key, MENU opens the S9 menu on press). Tabs Photo / Video / Custom / Setup / **NOVA** / My Menu / Playback, all 145
  native items (158 placements, 84 set in NOVA's pop-up through the firmware's level-2 commit in the UI task, 61 handed
  over to the firmware's own screens and back to the same row), greyed rows refuse, the menu-exit re-apply path
  (0x3cf4e4) runs on close after changes. NOVA tab: Film Simulation, Real Time LUT, Video, Exposure & Focus, Overlays,
  Interface, Tools (rows straight from pages.c, so every build-2/3 item is there); G9-port rows also sit in their S9
  places (`src/s9place.inc`). My Menu (add / sorting / delete / display) persists in NOVA.CFG **on close**: only the
  `s9.*` lines are re-written, every other line stays as it was (`s9.on`, `s9.guide`, `s9.bar`, `s9.myflags`, `s9.my`).
  Selection bar: the S9 manual-art yellow **#F4D426** (SPEC.md §3) by default, the real-S9 amber #FEB518 as option
  "S9 selection colour". Differences from the simulator-only version: theme2 keeps its full 120 KiB pool (in FAR; the
  S9 pass's 16-byte "token pool" is gone), the close sequence and backdrop logic of fw.c step aside during a hand-over
  (otherwise the firmware screen would have been held invisible for 1.5 s and a backdrop half-press could have closed
  it), values are re-read right after a commit, NOVA.CFG buffers grew 2 → 4 KiB (2 KiB was nearly full).
- **Lumix (G9) grain** as the stills grain (`src/g9grain.c`, type row "Grain type: Lumix (G9) / Rough", default Lumix;
  cfg `grain_type`): see "Grain" below.
- **Grain (build 3)**: the G9's Grain Effect, measured rather than assumed: its kernel builder (0x0641241a, run in
  Unicorn) gives a **3×3** kernel ([1 5 1; 5 40 5; 1 5 1]/64 for the classes used here), not the separable 5×5 the G9
  port had guessed (that differed by up to 9 codes). NOVA runs it in column strips (≤ 2400 px) with a 3-row ring, noise
  from a hash of (seed, x, y) through a 1024-entry table of exact normal quantiles, luma only (chroma copied), inside the
  grain worker hook (0xe36c6, bl at 0xe3b52 → `nova_g9_blend`): **8,492 B of static BSS**, no lease. Equivalence: the
  streamed result equals a full-frame reference (noise plane → 2-D convolution → the bit-exact G9 amplitude stage) with
  max difference 0 over 8 frame sizes and the 3 owner photos (`test/grain/test_g9g.py`, `out/grain_compare.png`); the
  image processor's rounding ((s+32)>>6 vs s>>6) is the only unknown, ±1 code; the noise itself cannot be bit-exact (the
  G9 seeds from its clock). Cost: 41.6 instructions / pixel in Unicorn → 658 M for 4592×3448 = **0.66 s at 1 GHz, IPC
  1.0 (0.82 s at IPC 0.8, 1.10 s at 0.6)**, plus the native Rough stage that still runs first. Default **Lumix** (safe in
  emulation, < 1.5 s). Bursts: the request stubs count requests (`grain_req`); a backlog at a shot's first band keeps
  Rough until a 1.5 s idle gap. RAW untouched (only the band outputs D/Dc are written; checked in emulation over 64 MiB).
  Still depends on the untested forced-Rough path (N10).
- **G9 feature ports** (`src/g9_*.c`, `src/g9menu.c`, map/g9-ports.md): Min. shutter speed and ISO Auto lower/upper
  limit (photo: Auto-ISO table 0x467358 + 4-byte patch 0x12f9f2) and upper limit (video: movw 0x145876), Exposure
  offset adjust per metering mode (b.w hook 0x130904), Night mode monitor / LVF (firmware LCD/LVF table 0x1d75f44 +
  chroma gain register), AF point scope (Fn function + settings), **NOVA Fn**: two assignments A/B (physical Fn1–4 /
  Touch Fn5–9 → one of 32 NOVA functions: AF point scope, night mode, 11 one-press WB, 10 one-press Photo Styles, video
  record, rec/playback, operation lock, rating) on the firmware's two spare Fn codes 0x63/0x64 in the RAM copy of the
  Fn table only (camera settings never written), the key filter in `key_after` (operation lock), Save camera settings
  to `NOVACSnn.BIN` + Check, Folder / file info + New folder (the camera's own dialog). Nothing is patched at start-up
  unless "Apply at start-up" (`g9_boot`) is on. **Cut**: Rating (last shot) and Restore from card (rows stay, say "not
  in this build"; `-DG9P_RATING` / `-DG9P_RESTORE`). Rows are in NOVA's menu and in their S9 places (`src/s9place.inc`).
- **Films**: Kodak Gold 200, UltraMax 400, CineStill 800T / 50D now come from t3mujinpack (MIT) instead of recipes; the
  other 8 recipes are labelled "recipe"; the 13 "subtle" stocks are subtle in the source cubes too (our table keeps
  0.92–1.03× of the source's effect). `out/film_report.txt`.

### Memory (build 3)
| Range | Content | Size |
|---|---|---|
| 0x7dd300..0x7ff790 | FAR (NOLOAD): theme2 pool (full 120 KiB, as build 2) + LUT tables | 137.1 KiB of 139.25 |
| 0x80c000..0x899338 | NOVA.BIN (text, rodata, data; + S9 menu 35 KB code, S9 glyphs 71 KB, natmenu 22 KB, G9 ports ~31 KB, Lumix grain ~5 KB) | 564.8 KiB |
| 0x899338..0x90425c | NOVA BSS (band 138 KiB, HUD sprites 72 KiB, stack 32 KiB, label slot 0 24 KiB, theme2 journal 16 KiB, S9 ~15 KiB, grain ring 8.3 KiB, camset 6 KiB, shared file scratch 6 KiB, …) | 427.8 KiB |
| 0x90425c..0x910000 | **free: 48,548 B = 47.4 KiB** (≥ 40 KiB rule) | |
Freed for it: theme2 journal 1600 → 1024 entries (level 5 needs 706; -9 KiB), one 6 KiB file scratch shared by NOVA.CFG
save/load, the S9 My-Menu persist and the camset verify buffer (all in NOVA's task; -12 KiB). Standalone payload
(GX80LDR_nova.BIN at 0x800000) `_end` 0x8f825c.

## Build 2 (19 November 2026, night) — what changed
Snapshot: `out/b2/` (NOVA.BIN, GX80LDR_nova.BIN, nova.sym), card set `out/card_b2/`. Build 1 stays in `out/b1/`.
Nothing of build 2 has run on the camera; results: `out/emu_last.txt`, `out/film_report.txt`, `out/b2_shots/`.

- **Films are real film emulations.** Every colour and B&W film on the shelf is now a 3D LUT on a neutral base: 69
  films map by stock name to a Film-Luts LUT (13³ cubes; converted to the camera's 9×9×9 YCbCr table with a
  least-squares fit of the node values instead of point sampling: mean ΔE2000 to the source 1.43 → 0.77), 12 stocks
  the collection does not have (Kodak Gold 200, UltraMax 400, Classic Neg, CineStill 800T / 50D, Vision3 250D / 500T,
  Eterna, Bleach Bypass, Aerochrome, Linear, Night) are generated recipe LUTs (group "NOVA recipes"), 6 were dropped
  (Colour 200, Cuban Neg, Atrophy, Cross Process, Dye Print, Tungsten 400 M), plus L.Monochrome D. The base is the Standard tone record on every style row + the Standard colour family. Loading a film = base + LUT
  (flags 0x07); Strength 0..100 blends the LUT toward the identity (0 = plain Standard). One canister per stock (96 looks: 82
  films + 14 Lumix styles; the "M"/"P" duplicates of build 1 were merged, renames in `out/film_report.txt` /
  `gen/mkfilms.py`); other scans of the same stock are **variants** (Fine-tune → Film variant). The film detail
  screen computes its tone curve (Standard → LUT luma) and a 24-patch colour chart from the film's own table, read
  from NOVALUTS.BIN with one seek (`fs_seek` 0x317902). Offline proof: `test/film/verify.py` renders the Film-Luts
  test image and an owner photo (P1830518.RW2 developed with rawpy: the vlog_day JPEGs are V-Log shots) through the
  source cube / recipe and through our 9³ table exactly as the camera applies
  it (BT.601 full range, trilinear, nodes 0,32,…,224,255, value v = code 4v, 224+(v−56)·31/7 above node 7) and reports
  ΔE2000 per film; contact sheet `out/films_sheet.png`. Every film changes the picture by mean ΔE > 4 (median colour
  negative 5.8, slide 5.2, B&W 16.8, cine 6.9; Golden 200 9.5; the old recipes: median tone change 6.8 points); source
  vs camera table median 0.81 (worst 1.72). Ektar, Velvia 100 and Precisa were below 4 and use "Boost" records (the
  LUT's effect × 1.35–1.5; the plain LUT is variant 1). On the owner's 27 photos (`dumps/shots/filmtest/dev`, 600 px)
  + the test image: source vs camera table median mean ΔE 0.86, worst mean 1.73 (Portrait 400 NC), worst p95 3.70
  (Cine Flat) — all films below mean 2.5 / p95 6; the fit is weighted with 15,000 photo pixels (even photos; odd photos
  held out: 0.93 → 0.80). Film vs original on these (often dark, low-chroma) photos: colour median 5.25, slide 3.99, B&W
  9.7, cine 6.5; 13 subtle stocks (most slides, Super 200, Street 200) stay below 4 on this set by nature and were not
  exaggerated. Per-shelf sheets: `out/films_sheet_{COLOUR,SLIDE,BW,CINE,CREATIVE}.png` (3 owner photos each).
- **One LUT, composed.** The hardware has one 3D LUT, so at load time NOVA composes: **T = LiveLUT(film(x))** — the film
  is the look, a Live LUT with base "Camera style" goes on top (what a Lumix user expects from a Real Time LUT over a
  Photo Style); its opacity blends it toward the identity first. A Live LUT with base "V-Log L" replaces the film as
  before (film put aside, comes back when the LUT goes off). Generic integer routines in `src/lutc.c` (composition,
  strength/blend, luma curve, pixel apply; 32-bit maths only), tested against a float reference by
  `test/lut/compose_check.py` (identity laws exact, composition ≤ 1 LSB on ≤ 4 of 2187 values).
- **Grain (photos)**: Film default / Off / Low / Standard / High (+ experimental size), the firmware's own Rough
  Monochrome grain stage enabled for any style by two 4-byte BL patches (`src/grain.c`, map/grain-stage.md). Stock
  defaults per film (Tri-X high, Portra low, slide films off, …, `looks.c`). JPEG only (RAW untouched); caveats shown
  in the help text: long bursts may lose it (the buffer planner is not told), Exif may record Rough Monochrome, 4K-Photo
  extraction / in-camera RAW processing are not covered. The hooks are installed only after the user loads a film or
  touches Grain in the session, never at start-up from NOVA.CFG.
  *Lumix grain (the G9's Grain Effect, `tmp/g9/port/g9grain.c`) is NOT in this build:* the hook contract is now
  established (worker 0xe36c6, bl 0xe31d2 at 0xe3b52, bit-exact in emulation, `tmp/build2/g9hook/`), but it needs
  186 KiB of work memory in the capture context (no safe home yet: the R1 arena is re-laid during capture), costs an
  estimated 1.5–3 s per 16 MP still at priority 44 on core 1, and depends on the still-untested forced-Rough path.
  Planned as an experimental option after N10 has passed on the camera.
- **Texture (video / live)**: honest name for the sensor-noise surrogate (`mg_grain_edit`: NR index down, detail gain
  up, per frame in the image-engine hook): not film grain, ISO dependent.
- **L.Monochrome D**: Panasonic's real curve (G9 v2.7 record converted for the GX80, `src/lmonod.inc` from
  `tmp/g9/port/lmonod_g9.inc`) as a film on the B&W shelf (record + the pack's mono LUT) and as "L.Monochrome D in Photo
  Style": the camera's own L.Monochrome rows 0x29..0x2c get the L.Mono D records (A + stills C/D). A separate native
  list entry is not possible with the Cinelike mechanism: Cinelike works because styles 8/9 exist in the firmware
  with their own rows and strings; there is no L.Mono D style value, row or string in the GX80, so the entry keeps the
  name "L.Monochrome" (Filter Effect / Color Tone keep working: same mono 3D-LUT modes).
- **Video**: 4K 24p (24.00p crop; 23.98p / 24.00p full width) from `src/expo.c` (map/expo-timing.md), mutually
  exclusive with Open gate (same readout row id 0x0d) and Hidden quality (both select qids), refused while recording /
  without MP4, with a message. **Synchro Scan** (Creative Video): on/off + frequency in 0.1 Hz steps, tunable with the
  dial in peek mode (in peek the dial now changes the selected value), shown in the HUD chip ("SS 50.00 Hz").
  **Exposure comp. in M** (Exposure & Focus): the capability bit, polled.
- **USB webcam** (Tools): start/stop + status line with frame counter (`src/usbcam.c`, map/webcam.md), `ucam_init()`
  at start, `ucam_poll()` in NOVA's loop; PC daemon `live/gx80cam.py`. Exclusive with live analysis. The 3×48 KiB
  JPEG ring moved out of NOVA's image into the R1 arena (0x0c400000, memory mode 0x18 checked at start and before every
  frame; when the camera takes the memory back the stream stops with error −5). A PTP tether design from the G9
  pass (`tmp/g9/port/ptp_tether.c`) exists: **planned, not integrated**.
- **Overlays**: "Outside the frame" darkening implemented as solid HUD tiles (one colour, no sprite memory; a tile
  that would cover native info yields alone, so the bar has a gap there); Safe area (90 % / 80 %) as solid line
  segments. Thirds and centre mark were removed (the camera has Guide Line and Center Marker).
- **DOOM and Snake removed** (owner's decision, to save space): Tools rows, the game runner in fw.c (arena loader,
  setjmp/longjmp trampolines, key/touch ownership while playing), emu.py's `--doom` pass.
- **Menu glitch fixed** (see "Menu frame sequence" below), with counters (`nova_diag`, `ST`) and an emulator check that
  fails on a single wrongly presented frame.

### Memory (build 2)
Build 1 ended at 0x90921c (27.5 KiB below the 0x910000 limit). Analysis (map/system-api.md §2, RAM dumps, static scan
of program + postboot1/2/5 + loader3 for literals/movw-movt into the range; summary in this README):
- **FAR region 0x7dd300..0x800000 (139.25 KiB)**: the tail of the program file after its .data init image (file content
  ends at 0x7dd2dc, all 0xFF up to 0x920000 in the file and in all dumps), never referenced by the firmware, below the SD
  monitor. NOVA uses it as a NOLOAD section (`FAR` in plat.h, `.far` in nova.ld): not in NOVA.BIN, contents undefined
  at start (code initialises before use), present in every mode, survives warm restarts like the rest of this RAM.
  Holds the theme2 pool (120 KiB: images / font the firmware's UI draws from while the theme is on) and the LUT work
  tables (Live LUT, mix, film, composed, two previews, two file-record buffers: 7 × 2.2 KiB).
- **Firmware pool 3 (lease)**: the 4 extra film-label slots of the shelf (96,240 B) come from µITRON variable pool 3
  (0x48400 B at 0x02e2baa0, ~0x47d50 free in live view; owner: postboot2's movie/playback engine, which allocates
  objects > 0xff bytes there) only while NOVA's menu is open: `ref_mpl` 0x33c68 first (largest free block ≥ lease +
  128 KiB, else refused), `pget_mpl` 0x2ea1c (never blocks), `rel_mpl` 0x2f244 on close; never while recording; pool
  memory is static (outside the mode-dependent R1 area); after a warm restart the pools are re-created, so the
  pointer is forgotten, not freed. Refused → the shelf draws only the middle canister (slot 0 stays in the image).
  `nova_lease_stats` = granted / refused / released / last largest block.
- **R1 arena**: the USB webcam's 144 KiB JPEG ring at 0x0c400000, only in memory mode 0x18, checked per frame.
- Looks: 96 looks without per-look 144-byte family arrays (pointer to shared tables): `looks` 23 KiB → ~7 KiB.
- HUD: 120 elements (was 48) for darkening tiles / safe-area segments, solid elements need no sprite memory.

| Range | Content | Size |
|---|---|---|
| 0x7dd300..0x7ff790 | FAR (NOLOAD): theme2 pool + LUT tables | 137.1 KiB used of 139.25 |
| 0x800000..0x80c000 | SD monitor (GX80LDR.BIN) | — |
| 0x80c000..0x86e22c | NOVA.BIN (text, rodata, data) | 392.5 KiB |
| 0x86e22c..0x8d345c | NOVA BSS (band buffer 138 KiB, HUD sprites 72 KiB, task stack 32 KiB, label slot 0 24 KiB, HUD elements 15 KiB, …) | 404.5 KiB |
| 0x8d345c..0x910000 | **free: 248,740 B = 242.9 KiB** (the S9 menu module needs ~134 KB; theme2's 120 KiB pool is already in FAR) | |
| 0x910000..0x920000 | PC tools scratch | 64 KiB |
| pool 3 (while the menu is open) | label slots 1..4 | 94 KiB |
| 0x0c400000 (mode 0x18 only) | webcam ring | 144 KiB |

### Menu frame sequence (build 2)
Camera report: "the menu sometimes glitches"; camera stats presents 1973 / composed 1232 / skipped_hidden 143 /
yields 487. Races found in build 1:
1. *Render vs swap*: NOVA draws into the displayed buffer band by band (25–100 ms on the camera); the GUI task could
   present in the middle: either the half-drawn buffer became the back buffer and was overdrawn by the firmware, or
   (before the copy mode was "ready") a firmware frame of the camera screen / camera menu was swapped in — and with the
   present held, the next NOVA redraw could be up to 1 s away. 2. *Hold engage*: `hud_hold(1)` did not wait for a
   present already past the flag check, so a swap could follow the hold. 3. *Close*: the hold was released before both
   buffers were cleared, so the GPU could be drawing into a buffer NOVA was erasing, and the camera menu (left by the
   half-press a moment later) was presented again. 4. Leftover menu pixels made HUD elements yield (the high `yields`).
Fix: the tramp brackets every present with `hud_enter()`/`hud_leave()` (`hud_inflight`); NOVA raises the hold or the
**render gate** first and then waits until no present runs (Dekker order with DMB; `present_quiet()` sleeps 1 ms
steps, ≤ 200 ms). Every render is gated (presents that start during it are skipped as when held), copy mode is on from
the first moment the menu is open, the camera menu is requested only after NOVA's first complete frame, and close =
hold + wait, clear both buffers, copy mode off, half-press, keep holding until the camera is back on its shooting
screen (≤ 1.5 s), release. `emu.py` now (a) compares every frame the firmware swaps while the menu frame mode is on
with the frame on screen (must be identical) and (b) pre-empts NOVA's task in the middle of its band writes to run a
firmware present (3 open/close cycles) and counts every menu band NOVA writes into a buffer that is not on screen.
Negative control (this build with the render gate removed): 375 of 1618 bands written off-screen → FAIL; with the gate:
0, and the pre-empted presents are skipped (gate_skips).

## What it does

| Area | Feature | Mechanism | Foundation |
|---|---|---|---|
| Menu | Own menu (M-Film style, `DESIGN.md`): home, film shelf, film detail, Live LUT browser with preview, settings pages, pickers, toasts, touch | CPU drawing into the camera's OSD buffers, band by band (138 KiB buffer); while open the firmware's present is held, and until it is, the HUD copies NOVA's frame into every frame the firmware presents | OSD drawing verified on camera (Doom); menu-frame copy emulated |
| Menu | Open with a held button (MENU / DISP. / Fn1); a short press keeps its camera function | key-scan hook: the bit is hidden while held, replayed on early release | key hook verified on camera |
| Menu | Peek mode (DISP.): the menu shrinks to one line so the picture stays visible while adjusting | drawing | — |
| Menu | Safe start: hold DISP. while the card mounts and NOVA does not start | entry check | new |
| Looks | **Build 2:** 82 shelf films, each a film-emulation 3D LUT on a Standard base (+ variants), and 14 Lumix-style looks (tone record + colour family) — see "Build 2" | Standard tone record + family on every style, film LUT through the image-engine hook (composed with a camera-style Live LUT) | tone path and 3D LUT (0x07) **verified on camera**; composition emulated |
| Looks | **V-Log L** (true V-Log L record `vlogl_TRUE_lift`, stored byte-exact) + V-Gamut LUT, and **V-Log L (709 colour)** + black-lift LUT: the companion LUT is loaded with the film (built-in tables, `src/vlogluts.h`) and the user's own LUT comes back when another film is loaded; card looks named `VLogL…` get the lift LUT (`…VG…`: V-Gamut). Expose at −1 2/3 EV | tone record + Live LUT | curve and LUT measured on camera (dayVLOG); combination emulated |
| Looks | Cinelike D / V (firmware's hidden styles 8 / 9), HLG-like, Like709 | same | — |
| Looks | Strength (blend with the camera curve), saturation, tone tuner (contrast, shadows, highlights, midtones, black / white level) with live curve preview | integer maths on the curve knots | same |
| Looks | **Live LUT**: 311 pack LUTs + 2 built-in V-Log LUTs + `a:\\LUTnn.GX3` + standard `.cube` files from `a:\\LUTS\\` (converted on the camera, 2..65 nodes), working like Lumix **Real Time LUTs** (S5 II / S9): LUT + **base** + **opacity**. Built-in LUTs are Rec.709 LUTs (base camera style: on top of the selected Photo Style or film); card LUTs default to base **V-Log L** (switchable per file in the Live LUT screen, kept in NOVA.CFG as `lutbase.NAME=0/1`): NOVA installs the V-Log L record on every style row and sends T(node) = LUT(lift(node)) — the record outputs V-Log without its 12.5 % black lift, the LUT expects real V-Log (lift: Y' = 32 + 0.875 Y, chroma × 0.875; `.cube` sampled at the lifted points in cube.c, `.GX3` resampled, integer trilinear). Opacity blends towards the base alone (plain lift table / identity). Loading a film while a V-Log-base LUT is on switches the LUT off; switching the LUT off brings the previous film back. Screen: "On the card" first, then "Built-in", each row tagged V-LOG / 709; the preview renders the chart through the whole chain | image-engine hook edits the register image before every hardware push (mode 7, flags **0x07 absolute** — with 0x05 the camera applied only the chroma part, hardware result) | 3D LUT verified on camera (live view and JPEG) with 0x07; .cube listing / conversion, base composition (≤1 LSB against a float reference, `test/lut/vlog_check.py`, 4 cubes) and opacity emulated |
| Looks | Apply instantly (tone and saturation written into every frame), white-balance shift | image-engine hook | encoders verified in emulation |
| Video | Remove the 29:59 limit | 4-byte RAM patch inside the limit predicate (0xbe240, one cache line) | code read end to end; patched function executed in the emulator |
| Video | Hidden quality: FHD 200 Mbps ALL-Intra (60 / 30 / 24p), FHD 100 / 50 Mbps, 720/60p (C4K and 24.00p left out: no matching sensor readout) | writes the quality id the menu filters out; restored when switched off | encoder tables and key chain decoded; sensor/encoder support unknown |
| Video | 4K bitrate 125 / 150 / 200 Mbps | encoder table in RAM (peak and target) | table decoded; hardware limit unknown |
| Video | Open gate: 4K 30p/25p as 4:3 3328×2496 (OG_43) or 16:9 from the full sensor width (OG_FW169) | five 2-byte code patches (`opengate.c`, `map/open-gate.md`): camera id 0x0a→0x0d, engine key 0x7c, 4K-Photo marker, MP4 aspect list; all-or-nothing with original-byte checks; refused while recording, without MP4, with the 4K-Photo flag or when the camera's Aspect Ratio does not match | patches emulated; effect on the camera unknown |
| Exposure | Intervalometer (interval, count, start delay, focus time) and bulb timer | presses half / full shutter through the key hook | half-press bit verified on camera; full-press bit 0x02 likely |
| Exposure | Bracketing+ (3–15 frames, up to 3 EV steps) | firmware's exposure-compensation setter, run in the UI task, + key hook | setter found statically, untested |
| Focus | Nudge, focus stacking (steps after every intervalometer shot), rack focus (timed pull) | hook in the lens task feeding relative moves, as the firmware does itself | static, untested |
| Overlays | **HUD**: every live-view overlay is a native-like element composited by the firmware's own present into free screen areas only (`hud.c`, `ovl.c`, `map/native-overlays.md`): status chip (look / start-up message / messages while closed / intervalometer), info bar, red recording frame, frame guides (2.39, 2:1, 1.85, 16:9, 4:3, 1:1, 4:5, 9:16, as segments that yield where native elements are), scope (histogram / waveform / clipping map side by side), audio meters (only with `meters=1` in NOVA.CFG: the menu item was removed, the camera has its own) | present hook 0x966d08 + ownership guard: NOVA never overwrites firmware pixels | compositor emulated with the real present path; never run on camera. Build 2: darkening outside the frame and safe area as solid HUD tiles/segments (thirds, centre mark: camera's own) |
| Overlays | Zebra at any level 0–109 %, alternative peaking colours | display-engine function / colour table | static, untested |
| Interface | Status chip in live view, start-up message, keep-awake, freeze the camera UI under the menu | drawing; power-save inhibit flag; hook on the firmware's present | flags found statically |
| Tools | Screenshot to BMP, save / load settings (`NOVA.CFG`), button test, memory viewer, camera details (shutter count, power-on count, lens, focus position, region) | file API; RAM reads | file read verified; write untested |
| Looks | Colour mixer: saturation and hue for eight colour bands | 16-sector corrector tables of the colour family | gains certain, hue units guessed |
| Looks | Looks and LUTs from the card: `LOOKnn.GXL` (tools/mklook.py), `LUTnn.GX3` (tools/cube2gx3.py) | file read | emulated |
| Looks | Cinelike D / V in the camera's own Photo Style menu, with their names and icons | repoints the allowed-style and menu-value lists (native.c) + entry hooks on the two label lookups 0xa2ff2c / 0xa324d8 (pstyle.c) | emulated; the choice persists in camera settings |
| Video | Automatic level control off, audio peak meters | codec enable flag in RAM; running peak values | static |
| Overlays | Histogram, waveform, clipping map (data) | frames from the firmware's capture service (the one behind Wi-Fi live view) into our RAM | route never exercised; riskiest feature (emu.py models it at the platform layer) |
| Interface | NOVA info bar (mode, shutter, aperture, compensation, counter, battery; shown only while the camera's own info display is off), red frame while recording | HUD elements; reads the settings working copies | in P/A/S the shown shutter/aperture may be the setting, not the metered value |
| Interface | Touch control of the menu; dials scroll the menu | touch-record hook in task 14; dial deltas in the key struct | static |
| Interface | An Fn button opens NOVA | Fn executor hook + spare function code in the working copy of the Fn table | static; nothing persists |
| Interface | Camera menu theme "S9" in the camera's OWN menus, five levels: colours, + flat images, + black background, + typeface (Noto Sans through the DynaComware engine, installed in the UI task), + S9 row layout | `theme2.c` (`map/native-theme2.md`): journalled palette / style-table words, re-pointed images from `THEME2UI.BIN`, font blob `THEMEDCW.BIN` + two code words, layout immediates; exact restore | all five levels and the restore emulated on the real resources (0 changed bytes after restore) |

Items shown as "soon" in the menu are placeholders: luminance level, focus trap, EEPROM backup
launcher, event-log viewer.

## Layout

```
src/      (build 2: lutc.c LUT maths, grain.c stills grain, monograin.c + lmonod.inc L.Mono D / texture, expo.c 4K 24p /
          Synchro Scan / EC in M, usbcam.c USB webcam)
          plat.h (platform interface), fw.c (camera side: platform layer, key / touch / focus / image-engine hooks, task,
          entry), tramp.S (trampolines), hud.c (HUD compositor: present hook 0x966d08, ownership guard, layout),
          ovl.c (the overlays as HUD elements, sprite memory), gfx.c (renderer: bands or any sprite rect, OSD conversion),
          menu.c (menu engine), ui.c (design system), can.c (film canisters), filmdb.c (shelf data, generated),
          pages.c (menu content), feat.c (features, HUD element drawing, Live LUT), lut3d.c (register-image encoders),
          cube.c (.cube listing and conversion), pstyle.c (photo-style rows / families / refresh / names),
          opengate.c, native.c (UI-task calls, Cinelike lists, Fn button), theme2.c (+ theme2_layout.inc),
          lv_access.c (live-view capture), gx80_state.h (shooting state), looks.c / assets.c / lutgroups.h /
          vlogluts.h (generated). theme.c is the old theme, not built.
gen/      mkassets.py (fonts, icons), mklooks.py + looks_lib.py (look library), mkfilms.py (shelf labels),
          mkluts.py (Live LUT pack), mkvlog.py (built-in V-Log LUTs from tmp/dayVLOG/out)
host/     sim.c: PC simulator of the menu and the HUD elements (same sources), writes screenshots
tools/    mklook.py (.GXL look files), cube2gx3.py (.cube -> 9^3 table, with preview)
test/hud/ the compositor's own Unicorn test against mod/src/hud.c (build.sh, emu_hud.py)
test/lut/ vlog_check.py: cube.c's V-Log base composition against a float reference (host build); compose_check.py: lutc.c
test/film/ verify.py: per-film ΔE (33³ cube vs camera 9³ table, film vs original), contact sheet out/films_sheet.png
emu.py    Unicorn scenario test of the whole binary against the real firmware image and RAM dumps
out/      NOVA.BIN (+ nova.sym), GX80LDR_nova.BIN (standalone payload), NOVALUTS.BIN, THEME2UI.BIN, THEMEDCW.BIN,
          emu/ (emulator screenshots), emu_last.txt, sim/, hw_1300/ (the build that last ran on the camera: keep)
```

Build: `./build.sh` (clang, ld.lld). Simulator: `cc -O2 -w -DCUBE_HOST -o host/sim host/sim.c src/gfx.c src/menu.c
src/pages.c src/feat.c src/looks.c src/assets.c src/lut3d.c src/cube.c src/opengate.c src/ui.c src/can.c src/filmdb.c src/lutc.c src/g9menu.c host/nm_mock.c src/s9menu.c src/i18n.c` (s4: + i18n.c; `host/bootshots.py` = start-up indicator shots, `host/langshots.py <codes>` = language contact sheets, sim commands `Zl<n>` language, `Zi/Zp<n>/Zr` indicator stages) (G9P: g9menu.c; the g9_*.c modules are stubbed on the PC; S9: natmenu mocked by host/nm_mock.c; `python3 host/s9shots.py` builds it and writes `out/b3_shots/`),
then `host/sim out/sim "<keys>"` (U D L R S B H X P, `!name` saves a screenshot). Emulator: `emu.py [outdir]`
(build 3: about 70 minutes under load; `--s9`, `--grain`, `--g9p` run start-up + one build-3 block; `--build2` runs only start-up, the menu sequence and the build-2 block, ~15 minutes, for development). HUD test: `test/hud/build.sh && test/hud/emu_hud.py`. s2+: `test/boot/emu_boot.py` = SD-boot payload start-up, crash-loop breaker, safe start, NOVA.CFG autosave, indicator, languages (`--bin` = NOVA.BIN); `emu.py --payload` runs the whole scenario on the payload.

## How it runs on the camera

- `NOVA.BIN` is linked at `0x80c000` (free tail of the firmware image, next to the SD monitor at `0x800000`); `_end`
  must stay below `0x90a800` (the warm-restart journal starts there; see "Memory" below for the build-2 map and headroom).
  `live/nova.py load` makes the
  monitor read it from the card, flushes caches and calls the entry.
- `GX80LDR_nova.BIN` is the same code linked at `0x800000` with the loader header and its own USB mailbox. **Not installed.**
- One task (priority 150, own 32 KiB stack) draws, runs timers and feeds the HUD. Code patches stay inside one cache
  line, check their original bytes first (refuse otherwise), and invalidate the instruction caches of all four cores.
  Hooks and patches, each installed only when its feature needs it:

| Site | What | When |
|---|---|---|
| `0x1651da` key scan | key hook (bl) | always |
| pb1 `0x966d08` UI present | HUD compositor `hud_tramp` (b.w): composites overlay sprites into the back buffer, holds the present while the menu is open, copies NOVA's menu frame while the camera menu opens behind it | first overlay or first menu open |
| `0xe6842` image-engine push | Live LUT, instant tone / saturation, WB shift | while one of them is on |
| `0x268668` lens drive | focus nudge / rack / stacking | first focus action |
| `0x182408` touch (task 14) | touch control | option on |
| `0xa355c` UI message loop | calls in the UI task (zebra, bracketing EC, Cinelike fallback, theme2 typeface) | first use |
| `0x217e3a` Fn executor | Fn button opens NOVA | option on |
| pb1 `0xa2ff2c`, `0xa324d8` | Cinelike D / V names and icons (pstyle.c) | with Cinelike in Photo Style |
| `0xbe240` | 29:59 limit | option on |
| `0x2809fc`, `0x32b4b4`, `0x2d7404`, `0x36bc7a`, `0x36bc7e` | open gate (2 bytes each) | option on |
| `0x126694`, `0x24a324` (+ `0xe3762` size) | stills grain: BL to NOVA's stubs in the two development-request builders (grain.c) | Grain ≠ Off, after a film load / Grain change by hand |
| `0x28498e` | Synchro Scan: b.w to `sscan_entry` (Tv → integration lines) | Synchro Scan on |
| `0x280a00` (code) + data `0x01d792b0`, `0x6ba306..0x6ba420`, `0x6b5a28..0x6ba8d8` | 4K 24p (expo.c, all-or-nothing, originals checked) | 4K 24p ≠ Off |
| data `0x01f56a5e` bit 4 | EC in M (capability record of the M mode) | option on |
| data `0x0200d140` | USB webcam: WLV encoder frame callback → `ucam_jpeg_cb` | webcam running |
| pb1 `0x95d144`, `0x93d5c4` + layout words | theme2 typeface / S9 layout (theme2.c) | theme levels 4 / 5 |
| data | photo-style tone rows `0x599e1c`, families `0x59a254`, refresh word `0x0206fc5c`, palette / widget / image tables (theme2), quality id, encoder table, peaking colours, ALC, power-save flag | per feature |

- HUD memory: chip 176×28 and info bar 320×28 + 160×28 in BSS (71.75 KiB), recording frame and guide segments share
  three tiny sprites (3.7 KiB), darkening tiles and safe-area segments are solid elements (no sprite memory), the scope (256×100) and audio meters (32×72) borrow the menu's band buffer while the
  menu is closed (handed back under the compositor lock before the menu draws).
- If the task disappears (warm restart), the key hook notices within 1.5 s, stops touching buttons, releases the
  present and suspends the HUD (the hook erases NOVA's pixels). A second entry re-installs what the firmware reloaded.
- A fault inside any hook restarts the camera (loader3 resets on aborts); remove the battery to clear RAM.

## Card files

| File | Purpose |
|---|---|
| `GX80LDR.BIN` | SD monitor (unchanged, proven); started by the in-flash loader |
| `NOVA.BIN` | NOVA, loaded on request by `live/nova.py load` |
| `NOVALUTS.BIN` | Live LUT pack + film LUTs (build 2: 326 × 9³ tables; films refer to records by index and name — use the build-2 file) |
| `LUTS\*.CUB` | standard `.cube` 3D LUTs (8.3 names only: the firmware's directory API does not list long names), converted on the camera |
| `LUT01.GX3` .. `LUT16.GX3` | single 9³ tables from `tools/cube2gx3.py` |
| `LOOK01.GXL` .. `LOOK12.GXL` | looks from `tools/mklook.py` (name starting `VLogL`: loads the V-Log lift LUT with it) |
| `THEME2UI.BIN`, `THEMEDCW.BIN` | camera-menu theme: S9 images, Noto Sans outlines (levels 2+ / 4+) |
| `NOVA.CFG` | settings, written by NOVA |
| `hold/GX80LDR_nova.BIN` | standalone NOVA, for later |

`THEME_UI.BIN` / `THEMEFNT.BIN` belonged to the old theme (theme.c) and are no longer read.

## Licences of bundled data

Film emulation LUTs: Film-Luts collection (MIT, Yahia 2024), derived from Pat David's film HaldCLUTs (CC BY-SA) as
distributed with G'MIC / RawTherapee. (unchanged)
**Build 3:** four films come from **t3mujinpack** (film emulation styles for darktable, MIT License, Copyright (c) 2017
João Almeida; https://github.com/t3mujinpack/t3mujinpack, downloaded 2026-11-19): Kodak Gold 200, Kodak Ultra Max 400,
CineStill 800T and CineStill 50D (shelf: Golden 200, Max 400, Tungsten 800, Daylight 50; pack records 311, 312, 314,
315). The unmodified style files, the pack's LICENSE.txt and SOURCES.txt are in `gen/films_src/t3mujinpack/`;
`gen/t3mujin.py` evaluates the styles (one darktable Lab tone-curve module each) and is checked against the pack's own
darktable-exported HaldCLUTs (ΔE00 0.06 mean on a 17³ grid). The MIT notice must stay with the data (it does:
LICENSE.txt). t3mujinpack's author names G'MIC's film emulation as a main reference; the Gold / UltraMax / CineStill
styles are his own (there is no G'MIC LUT for these stocks).
Stocks without a redistributable source remain NOVA recipe LUTs and are labelled "recipe" on the shelf (kind "Recipe")
and in their descriptions: Fuji Classic Neg, Kodak Vision3 250D / 500T, Fuji Eterna, bleach bypass, Aerochrome (Faux IR),
Linear, Night.
Checked and not used: G'MIC film CLUTs (same Pat David / Juan Melara / Sowerby set as Film-Luts; no Gold, UltraMax,
Vision3, Eterna, CineStill; the CLUT files carry no explicit licence beyond G'MIC's CeCILL software licence); G'MIC
"Creative" pack bleach-bypass CLUTs (origin and licence unclear); Juan Melara's free Kodak 5207 / 5219 negative LUTs
(no licence stated, log-encoded input); agx-emulsion / spektrafilm spectral simulations (GPL-3 code; would have to be
run, profiles partly estimated); commercial Vision3 / Gold packs (not redistributable).
Film and brand names identify the stock a look approximates; NOVA and these packs are not affiliated with or endorsed
by Kodak, Fujifilm, CineStill or the other trademark owners.

Look recipes: caduceus-ep7 (Apache-2.0), mfilm-canon-film-simulation (see its repository). (unchanged)

Fonts: Noto Sans (OFL), Material Symbols (Apache-2.0); S9 menu pictograms are the camera's own glyphs (decoded from osddata at build time), the tab icons are redrawn. Keep attributions if any of this is published.
