# NOVA for developers

Welcome, tinkerer. This page explains how NOVA is put together, how to build it, how to see it on your PC without a
camera, how to run the tests, and how to add a language or make a release.

> NOVA runs code inside someone's camera. Keep the project's rules: **never write flash or EEPROM, check the original
> bytes before every patch, refuse rather than guess**, and keep the user able to get a stock camera by removing the
> card.

---

## Contents

**Installer:** see [INSTALLER.md](INSTALLER.md) (architecture, protocol, safety rules, build, tests).

1. [Repository map](#1-repository-map)
2. [Requirements](#2-requirements)
3. [Building NOVA](#3-building-nova)
4. [The PC simulator](#4-the-pc-simulator)
5. [Architecture](#5-architecture)
6. [Tests](#6-tests)
7. [Card data files](#7-card-data-files)
8. [Adding or improving a language](#8-adding-or-improving-a-language)
9. [Making a release](#9-making-a-release)
10. [Firmware versions and the v1.3 address map](#10-firmware-versions-and-the-v13-address-map)
11. [Publishing the website](#11-publishing-the-website)
12. [Licences of bundled data](#12-licences-of-bundled-data)
13. [What is not in this repository](#13-what-is-not-in-this-repository)

---

## 1. Repository map

```
developer/
  build.sh            builds NOVA (release + test flavour; FW=13 for firmware v1.3; CARD=1 for the dual-firmware card)
  nova.ld             linker script: NOVA.BIN at 0x80c000 (PC-loaded development build)
  nova_payload.ld     linker script: GX80LDR_nova.BIN at 0x800000 (the SD-boot payload users get)
  fwdisp.ld           linker script of the tiny card dispatcher (src/fwdisp.c)
  sdk/gx80.h          firmware entry points and kernel API used by NOVA (v1.2 addresses)
  src/                NOVA itself (C + one assembly file); some files are generated, see below
  gen/                generators for fonts/icons, looks, films, LUT pack, strings, languages, S9 data
  lang/               translations (one text file per language) -> NOVALANG.BIN
  host/               PC simulator (sim.c + mocks) and screenshot scripts
  test/               emulator and host tests
  tools/              cube2gx3.py (.cube -> 9x9x9 table), mklook.py (card looks), port13/ (v1.3 port tools)
  emu.py              the big Unicorn scenario test: the real NOVA binary against the real firmware
  TESTPLAN.md         hardware test plan (safest steps first)
  docs/DESIGN.md      design notes of NOVA's own menu (M-Film style)
  docs/ENGINEERING-NOTES.md   my build-by-build engineering notebook (memory maps, hook sites, decisions)
installer/            installer engine (Python, standard library only), project files, tests: see INSTALLER.md
app/                  native installer app (C# / Avalonia 11, .NET 8; Windows, macOS, Linux)
tools/release/        make_release.py, build_installers.py, build_webcam.py, nova_card.py, test_dist.py, test_site.py, tests/, RELEASING.md, CHANGELOG.md
docs/                 user guide and images
site/                 static project website
```

Everything in `developer/` is run **from `developer/`**.

## 2. Requirements

| For | You need |
|---|---|
| building NOVA | `clang`, `ld.lld`, `llvm-objcopy`, `llvm-nm` (tested with clang/LLD **22.1.8**; target `armv7a-none-eabi`), `sh` |
| the PC simulator | a C compiler (`cc`), Python 3 with **Pillow** for the screenshot scripts |
| generators | Python 3 with **Pillow** and **numpy**; Noto Sans and Material Symbols fonts for `gen/mkassets.py` (paths at its top) |
| emulator tests | Python 3 with **unicorn** (2.x), **capstone**, **numpy**, **Pillow**, **rawpy** (only `test/film/verify.py`), and a [firmware workspace](#61-the-firmware-workspace-bring-your-own) |
| installer engine / release tools | Python 3.8+, standard library only (the packages bundle their own Python 3.12 and libusb) |
| building the installer packages | Python 3.12+, the **.NET 8 SDK**, internet (NuGet, python-build-standalone, libusb wheels): `tools/release/build_installers.py`, all four targets from Linux |

On Arch Linux: `pacman -S clang lld llvm python-pillow python-numpy`, then `pip install unicorn capstone` in a venv.

## 3. Building NOVA

```sh
cd developer
./build.sh
```

Output (`developer/out/`, ignored by git):

| File | What |
|---|---|
| `GX80LDR_nova.BIN` | **the SD-boot payload** – users copy it to the card as `GX80LDR.BIN` |
| `NOVA.BIN` | development build, loaded from a PC through the SD monitor (linked at 0x80c000) |
| `nova.sym`, `nova_payload.sym` | symbol tables |
| `test/…` | the same with `-DNOVA_TEST`: emulator entry points kept, screenshot tool in the menu |

The build prints the image end (`_end`); it **must stay below `0x90a800`** (the warm-restart journal of `src/unhook.h`
starts there `0x90a800..0x90ff00`). The linker script `nova.ld` asserts this limit for both flavours. The build was tested
with **clang 22.1.8**. Clang 18.1.3 makes a larger image and already fails the `0x90a800` assert on the unmodified baseline, so use clang 22.1.8 or a newer version. Options:

| Variable | Effect |
|---|---|
| `FLAVOUR=release` / `FLAVOUR=test` | build only one flavour |
| `FW=13` | build for firmware **v1.3** into `out/v13/` (see [section 10](#10-firmware-versions-and-the-v13-address-map)) |
| `CARD=1` | also build the dual-firmware card: `out/card/GX80LDR.BIN` (dispatcher) + `NOVA12.BIN` + `NOVA13.BIN`. Cannot be combined with `FLAVOUR=test`; it needs both release payloads and stops with an error |
| `VERSION=X.Y.Z` | version shown in About (default `1.0.0`); release builds pass the release version |
| `KEEP=1` | keep the `.elf` files |
| `S9=0` | build without the S9-style menu (comparison only) |
| `SDK=…` | another SDK header directory (default `sdk`) |

The build compiles only `src/`; the generated sources (`assets.c`, `looks.c`, `filmdb.c`, `lutgroups.h`,
`vlogluts.h`, `s9names.inc`, `natmenu_table.inc`, …) are committed, so you do not need the generators' inputs to
build.

## 4. The PC simulator

`host/sim.c` runs NOVA's real menu code (menu, pages, features, S9 menu, renderer, films, LUT maths, i18n) on the PC
with the camera side stubbed (`host/nm_mock.c` stands in for the camera's native menu). It writes PPM screenshots.

Build (from `developer/`):

```sh
cc -O2 -w -DCUBE_HOST -o host/sim host/sim.c host/nm_mock.c src/gfx.c src/menu.c src/pages.c src/feat.c \
   src/looks.c src/assets.c src/lut3d.c src/cube.c src/opengate.c src/ui.c src/can.c src/filmdb.c src/lutc.c \
   src/g9menu.c src/s9menu.c src/i18n.c
```

Run: `host/sim <outdir> "<script>"`. The script is a list of tokens, for example
`host/sim out/sim "T1 M1 !video"` (Video page, touch mode, save `video.ppm`). The most useful tokens
(full list at the top of `host/sim.c`):

| Token | Meaning |
|---|---|
| `U D L R S B` | up, down, left, right, SET, back |
| `H` / `O` | half-press (close) / short MENU press |
| `P` | DISP. (peek) |
| `T<n>` | jump to tab *n* of NOVA's menu (1 Video, 2 Exposure, 4 Overlays, 5 Interface, 6 Tools) |
| `b<n>` / `Q` | run *n* frames / until nothing moves |
| `!name` / `@name` | save a screenshot after 12 frames / now |
| `M1` / `M0` | touch / key input mode |
| `t<x>,<y>`, `d<x0>,<y0>,<x1>,<y1>[,<ms>]`, `h<x>,<y>,<ms>` | tap, drag, press and hold |
| `E1` / `E0` | S9-style menu option on / off |
| `Z<tab>,<sub>,<row>,<focus>` | jump inside the S9 menu |
| `Y<key>` | add an item to My Menu |
| `Zl<n>` | NOVA language (2 Italian, 3 German, 4 French, 5 Spanish, …) |
| `Zi`, `Zp<n>`, `Zr` | start-up indicator stages |
| `#1` | draw the touch targets on screenshots |

Screenshot scripts:

| Script | Writes |
|---|---|
| `python3 host/readme_shots.py` | every screenshot of the README, user guide and website (`../docs/images/screens/`) |
| `python3 host/langshots.py it de` | contact sheets per language (`out/s4/shots/`) |
| `python3 host/bootshots.py` | the start-up indicator sequence |
| `python3 host/s9shots.py [filter]` | ~120 S9-menu scenarios (`out/b3_shots/`; comparisons need S9 reference images that are not included) |

Film and LUT previews need `out/NOVALUTS.BIN`, other languages need `out/NOVALANG.BIN` (see
[section 7](#7-card-data-files)). `sim` also reads `../decrypted_v12/program.plaintext.bin` if present (a few
values of camera settings); without it those show defaults.

## 5. Architecture

### 5.1 Start-up: loader → payload → task

```
camera power-on
  └─ camera firmware (prepared once: accepts project-signed firmware + SD loader v6)
       └─ at every card mount: loads a:\GX80LDR.BIN to 0x800000, checks the 'GXLD' header, jumps to +8
            └─ nova_entry()                       src/fw.c   (loader context: tiny and fast)
                 · firmware check (src/fwid.h)    wrong firmware -> stay inert (stage NB_WRONGFW)
                 · safe start: DISP. held?        -> skip NOVA
                 · crash-loop breaker (a:\NOVA.RUN = starting / ready / skipped)
                 · clear BSS, copy .data, create NOVA's task (priority 150, 32 KiB stack)
            └─ nova_task()
                 · waits for the camera: UI app 1, live-view memory mode 0x18, postboot1 present, stable 0.6 s
                 · loads NOVA.CFG, installs the key hook (original bytes checked), applies features
                 · start-up indicator, then the main loop: menu, timers, HUD, autosave, webcam
```

With `CARD=1` the card's `GX80LDR.BIN` is a small **dispatcher** (`src/fwdisp.c`): it reads four program words to
tell v1.2 from v1.3 and loads `NOVA12.BIN` or `NOVA13.BIN`.

Everything NOVA changes is in RAM. Code patches stay inside one cache line, check their original bytes first
(refuse otherwise) and invalidate the instruction caches of all four cores. Hooks are installed only when a feature
needs them; the table of hook sites is in [docs/ENGINEERING-NOTES.md](docs/ENGINEERING-NOTES.md) ("How it runs on the
camera").

### 5.2 Modules

| Area | Files |
|---|---|
| platform layer, hooks, task, entry | `fw.c`, `tramp.S`, `plat.h`, `fwid.h`, `boot.h` |
| display ownership (who presents frames while NOVA's menu is open) | `disp.c` |
| HUD compositor (status chip, frame guides, recording frame) | `hud.c`, `ovl.c` |
| renderer and design system | `gfx.c`, `ui.c`, `assets.c` (generated fonts/icons) |
| NOVA's own menu | `menu.c` (engine), `pages.c` (content), `can.c` (film canisters), `filmdb.c` (shelf data) |
| S9-style menu and native settings bridge | `s9menu.c`, `natmenu.c`, `natmenu_table.inc`, `s9place.inc`, `s9names.inc` |
| features | `feat.c` (looks, Live LUT, video options, autosave), `expo.c` (4K 24p, Synchro Scan, EC in M), `opengate.c`, `usbcam.c` |
| colour | `looks.c`, `pstyle.c` (photo-style rows), `lut3d.c` (register encoders), `lutc.c` (LUT maths), `cube.c` (.cube), `vlogluts.h`, `lmonod.inc`, `monograin.c` |
| grain | `grain.c` (camera's Rough stage), `g9grain.c` (fine film grain) |
| exposure and handling tools | `g9_ae.c`, `g9_night.c`, `g9_afscope.c`, `g9_fnx.c`, `g9_camset.c`, `g9_folder.c`, `g9_rating.c`, `g9menu.c` |
| camera-menu theme | `theme2.c`, `theme2_layout.inc` |
| translations | `i18n.c` |

### 5.3 Display ownership and the HUD

NOVA draws its menu with the CPU into the camera's on-screen-display buffers, band by band (138 KiB band buffer).
While the menu is open NOVA **owns the screen**: the firmware's buffer-swap funnel is frozen and its visibility
applier is forced, so no half-drawn or firmware frame can appear; closing hands the screen back on one complete
firmware frame (`disp.c`). Every render is gated against the firmware's present path.

With the menu closed, overlays (status chip, frame guides, darkening tiles, safe area, red recording frame,
start-up indicator) are **HUD elements** composited by a hook in the firmware's own present path, only into areas
where the firmware shows nothing (`hud.c`, `ovl.c`). NOVA never overwrites firmware pixels.

### 5.4 Native menu bridge (S9-style menu)

The S9 menu (`s9menu.c`) shows all 145 native camera settings (158 placements). 84 are set directly in NOVA's pop-up
through the firmware's level-2 commit, run in the UI task (`natmenu.c`); 61 are handed over to the firmware's own
screens and come back to the same row. Only invariant bytes of the firmware's page tables are compared before a
commit; failures carry a code (E10–E24) logged in `nm_diag`. The menu-exit re-apply path runs on close after changes.
My Menu persists in `NOVA.CFG` (`s9.*` lines).

### 5.5 Film and LUT pipeline

The camera has **one hardware 3D LUT** (9×9×9, YCbCr) in its colour stage. NOVA edits the register image in the
image-engine hook before every hardware push (mode 7, flags 0x07 absolute). At load time it composes:

```
T = LiveLUT( film(x) )            film = the look; a Live LUT with base "camera style" goes on top
T = LiveLUT( lift(x) )            Live LUT with base "V-Log L": V-Log L record on every style row + lift
```

Strength / opacity blend towards the identity first. Composition, blending, luma curves and pixel apply are
integer routines in `lutc.c`, tested against a float reference (`test/lut/compose_check.py`). Films come from
`NOVALUTS.BIN` (326 tables), read with one seek; `.cube` files from `a:\LUTS\` are converted on the camera
(`cube.c`, 2..65 nodes, trilinear).

**Film WB (`wb_scale3` in `lut3d.c`, `film_wb_of` in `feat.c`):** before applying the 3D LUT, NOVA optionally scales
the camera's linear RGB white-balance gains in the register image (`+0x10`, `+0x2e`, `+0x44`, hardware Bayer channel
order `B, Gb, Gr, R`) from the untouched builder copy at `+0x4c..+0x52` (idempotent across cached re-pushes such as
half-shutter AF). Each characteristic stock has a warm/cool + tint offset (`Film WB`, on by default) plus manual
`WB warmth` (`-12..+12`) and `WB tint` (`-12..+12`) controls saved in `NOVA.CFG`.

### 5.6 Video: open gate, 4K 24p, bitrate

- **Open gate** (`opengate.c`): all-or-nothing set of original-byte-checked patches: camera id / engine key 0x94,
  AAC, aspect, window, the 24p full-height sensor set (sensor mode 1, timing row 21) and the case-5 sensor window;
  capture request = `og_win_w × og_win_h` (default **4128×3096**, the largest clean window: 307 Mpx/s, crop 1.11;
  larger windows showed a bottom band from pipeline throughput). Needs Rec Quality 4K 24p + Aspect 4:3, refused while
  recording, without MP4 or with 4K Photo.
- **4K 24p** (`expo.c`): 24.00p crop, 23.98p / 24.00p full width; the quality change is queued to the UI task;
  includes the in-camera playback fix for 24.00p files.
- **4K bitrate** (`feat.c br_apply`): raises entry words w5 / w15 and the cap word **w17** (the firmware caps the
  target at `w17 × 48 Mbps`; leaving w17 = 2 halved every rate-control value, which explained an earlier 54 Mbps
  result), and scales the per-mode rate records. Only applied when the entry holds the expected stock values; "Camera"
  restores them byte for byte.

### 5.7 Translations (i18n)

Every text primitive translates through `tr()` (`i18n.c`). A string's id is the **FNV-1a hash of its English text**,
so there are no id constants and a changed English text falls back to English instead of a stale translation.
`NOVALANG.BIN` holds one block per language; only the current one is read, into free RAM above NOVA's image.
Latin-1, Latin Extended-A and Romanian are drawn by the built-in fonts (accents composed); Cyrillic / Greek glyphs
come with the language block (Russian: 74 KB, fits the SD-boot payload, not the PC-loaded `NOVA.BIN`).

### 5.8 Settings and autosave

`NOVA.CFG` is human-readable `key=value`, first line `# NOVA settings v2 …`, last line `end`. NOVA's task writes it
2 s after the last change has settled – only with the menus closed, not while recording, not within 4 s of a shutter
press, on the shooting screen, never in a skipped or safe start. It writes `NOVA.NEW`, reads it back, then `NOVA.CFG`,
then removes `NOVA.NEW`. Unknown keys are ignored, out-of-range values fall back to defaults, a damaged file means
defaults. Video modes are re-applied through the same precondition checks as a manual switch-on.

### 5.9 Memory

NOVA's image and BSS live between 0x80c000 (payload: 0x800000) and **0x90a800** (the warm-restart journal starts there),
below the PC tools' scratch area; a NOLOAD `FAR` region
0x7dd300..0x800000 (free tail of the firmware image) holds the theme pool and LUT work tables. The 4 extra film-label
slots are leased from a firmware memory pool only while the menu is open; the webcam ring lives in the R1 arena.
Details and history: [docs/ENGINEERING-NOTES.md](docs/ENGINEERING-NOTES.md).

## 6. Tests

### 6.1 The firmware workspace (bring your own)

The emulator tests run NOVA against the **real camera firmware and RAM dumps**. These are Panasonic's code and a
specific camera's memory, so **they are not in this repository**. Provide your own decrypted firmware images and RAM
dumps arranged like this:

```
<workspace>/
  decrypted_v12/          program, postboot1, postboot2, osdover (.plaintext.bin) of firmware 1.2
  decrypted_v12loader/    program.plaintext.bin with the SD loader
  decrypted_v13/          the same for firmware 1.3 (port13 tools only)
  dumps/                  live_data_1d00000.bin, live_heap_2100000.bin, live_3a00000.bin, gx80_mem_22m.bin,
                          shots/… (a few MP4 headers for test/video)
  tmp/dayVLOG/out/        VLOGL_LIFT.GX3, VLOGL_VGO.GX3, records.json   (V-Log tables measured on the camera)
  tmp/eveMENU/            natmenu_index.json, menu_model.json, strings_en_it.json, avail.json   (native menu model)
  .venv/                  optional: Python with unicorn, capstone, numpy, Pillow
```

Then either **set `GX80_ROOT=<workspace>`**, or put (or symlink) these folders **into the repository root** – they
are git-ignored there. `emu.py` and the tests look in `GX80_ROOT` first, then walk up from `developer/`.

### 6.2 Test list

| Command (from `developer/`) | What | Needs | Time |
|---|---|---|---|
| `python3 test/lut/compose_check.py` | LUT maths of `lutc.c` against a float reference | numpy, `out/NOVALUTS.BIN` | seconds |
| `python3 test/lut/vlog_check.py` | V-Log base composition of `cube.c` | numpy | seconds |
| `cd ../tools/release && python3 -m unittest discover -s . -t .` | release archive, installer and webcam build tools, card helper, website and user-doc checks | – | seconds |
| `dotnet run --project ../app/tests/Gx80Installer.Tests.csproj -c Release`, `dotnet run --project ../webcam/app/tests/NovaWebcam.Tests.csproj -c Release`, `sh ../app/tests/test_dev_scripts.sh` | installer app, webcam app and development-script checks (run from `developer/`) | .NET 8 SDK, `sh` | seconds |
| `cd ../webcam/tests && python3 -m unittest discover -s . -t .` | NOVA Webcam engine and protocol tests (need numpy + Pillow; those tests skip cleanly without them) | numpy, Pillow | seconds |
| `NOVA_REQUIRE_SAN=1 python3 test/host/test_firmware_fixes.py`; `python3 test/host/test_core_fixes.py`; `python3 test/host/test_hook_fixes.py`; `python3 test/host/test_port13_fixes.py` | host tests of the on-camera C code: config and `.cube` parsing, `NOVALANG.BIN` validation, USB webcam logic, `build.sh` failure handling, theme/menu/wrap/HUD fixes, hook/restore ownership, and port13/generator helpers. `NOVA_REQUIRE_SAN=1` fails instead of skipping when the ASan/UBSan build is unavailable | `cc` (ASan/UBSan for the first script) | seconds |
| `cd ../installer/tests && python3 -m unittest discover -s . -t .` | installer engine: flow, protocol, card handling, Remove NOVA, codec (simulated camera; 150+ tests) | Panasonic's firmware / workspace for the package tests (`GX80_REPO`), otherwise those skip | ~1½ min |
| `sh test/hud/build.sh && python3 test/hud/emu_hud.py` | the HUD compositor alone | workspace | minutes |
| `python3 test/boot/emu_boot.py [--bin]` | SD-boot start-up, crash-loop breaker, safe start, autosave, indicator, languages | workspace | minutes |
| `python3 test/natm/test_natcommit.py`, `test_s9handover.py` | native settings commit / hand-over | workspace | minutes |
| `python3 test/video/emu_video.py` | open gate, 4K 24p, bitrate | workspace | minutes |
| `sh test/disp/build.sh && python3 test/disp/emu_disp.py new 300 160 11` | display-ownership race test (`old` needs the pre-fix sources) | workspace | long |
| `python3 test/fw/emu_fwcheck.py` | firmware check of every build/firmware combination + dispatcher (after `CARD=1 ./build.sh`) | workspace with v1.3 | minutes |
| `python3 emu.py [outdir]` (`--payload`, `--s9`, `--g9p`, …) | the full scenario test of the whole binary | workspace | ~1 hour, CPU-heavy |
| `python3 test/film/verify.py`, `test/grain/test_g9g.py` | film accuracy (ΔE) and grain equivalence against its reference | Film-Luts clone, test photos, rawpy (`verify.py`), G9 reference code | long |

Results of the last full run (21 November 2026, slim build s4): `emu.py` 189/189, `emu.py --payload` 189/189,
`emu_boot.py` 39/39, `emu_video.py` 47/47, `emu_hud.py` 42/42, `test_natcommit.py` 19/19, `test_s9handover.py` 8/8,
`emu_disp.py` 0/300 violations.

Before any change goes to a camera, follow [TESTPLAN.md](TESTPLAN.md) (safest steps first).

## 7. Card data files

| File | Made by | Notes |
|---|---|---|
| `GX80LDR.BIN` | `./build.sh` (`out/GX80LDR_nova.BIN`) | or the dispatcher from `CARD=1` |
| `NOVALANG.BIN` | `python3 gen/mklang.py` | from `lang/*.txt`; self-contained |
| `NOVALUTS.BIN` | `python3 gen/mkluts.py` | needs a clone of [Film-Luts](https://github.com/YahiaAngelo/Film-Luts), the Panasonic V-Log→V709 LUT and (optionally) test photos for the fit weighting, paths at the top of the script (ready-made file is shipped in every release archive) |
| `THEME2UI.BIN`, `THEMEDCW.BIN` | – | camera-menu theme images and typeface (ready-made files are shipped in every release archive; the generator is not in this repository) |

Other generators (all write into `src/`; their outputs are committed): `gen/mkassets.py` (fonts, icons;
`resident.json`), `gen/mklooks.py` (looks; reads the firmware image), `gen/mkfilms.py` (shelf), `gen/mkvlog.py`,
`gen/mks9data.py` (S9 names, simulator mock data; reads `tmp/eveMENU`), `gen/mks9picto.py` / `gen/s9icons.py` (S9
pictograms), `gen/mkstrings.py` (refreshes `lang/en.txt` from the sources), `gen/t3mujin.py` (evaluates the
t3mujinpack styles in `gen/films_src/`).

## 8. Adding or improving a language

1. Copy `lang/it.txt` to `lang/<code>.txt` (codes: `it de fr es pt nl sv da nb fi pl cs hu ro tr ru uk el`, see
   `LANGS[]` in `src/i18n.c`) and set `@code`, `@name`, `@status`.
2. Translate: each English line is followed by `= translation`. Keep the camera's own terms, keep it short.
3. `python3 gen/mklang.py` → `out/NOVALANG.BIN`. It reports missing and stale lines.
4. Look at it: `python3 host/langshots.py <code>` → contact sheets in `out/s4/shots/`.
5. If a letter is missing from the fonts: `python3 gen/mkassets.py` (Latin) – Cyrillic/Greek packs are generated
   automatically.

After changing UI strings in `src/`, run `python3 gen/mkstrings.py` to refresh `lang/en.txt`. Full rules:
[lang/README.txt](lang/README.txt).

## 9. Making a release

The checklist is [tools/release/RELEASING.md](../tools/release/RELEASING.md); in short:

```sh
cd developer && CARD=1 ./build.sh && python3 gen/mklang.py
# firmware outputs: developer/out/ (NOVA.BIN, GX80LDR_nova.BIN) and developer/out/card/
# (GX80LDR.BIN dispatcher, NOVA12.BIN, NOVA13.BIN)
# data: out/NOVALANG.BIN comes from gen/mklang.py; copy ready-made NOVALUTS.BIN, THEME2UI.BIN
# and THEMEDCW.BIN from the shipped release archive (see §7)
cd ../tools/release
python3 make_release.py ../../developer/out ../../developer/out/card \
    --version X.Y.Z --api-level 1 --build-date YYYY-MM-DDTHH:MM:SSZ --out out
python3 nova_card.py verify out/NOVA-X.Y.Z.zip
```

The archive is reproducible (fixed timestamps; same inputs → same SHA-256) and supports both the dual-firmware card
dispatcher (`CARD=1`: `GX80LDR.BIN` + `NOVA12.BIN` + `NOVA13.BIN`) and legacy single-payload builds. Then build the
installers that carry it (`python3 tools/release/build_installers.py`; see
[INSTALLER.md §13–15](INSTALLER.md#13-building-the-installers)) and the standalone **NOVA Webcam** packages
(`python3 tools/release/build_webcam.py`, GPL-2.0 because of `pyvirtualcam`). Update
[CHANGELOG.md](../tools/release/CHANGELOG.md), tag `vX.Y.Z`, upload the archives and their checksum files.

## 10. Firmware versions and the v1.3 address map

NOVA is built per firmware version from the same sources. Firmware v1.3 is v1.2 recompiled with about a dozen small
edits: the program is shifted in about 20 piecewise-constant steps; postboot modules and resources are unmoved; RAM
is unmoved except the program's `.data` (+4…+0x10). So the v1.3 build is a **mechanical, verified rewrite of every
firmware address**:

```sh
FW=13 ./build.sh          # -> out/v13/ ; stops on any unverified address ("0 unresolved" required)
CARD=1 ./build.sh         # -> out/card/: dispatcher + NOVA12.BIN + NOVA13.BIN
```

`FW=13` runs `tools/port13/mkv13.py`, which inventories every firmware literal (`extract_addrs.py`), relocates it
(`fwreloc.py`: shift segment, function-hash match, unchanged context, literal pairs; classes high / medium /
REFUSE – it never guesses), re-takes the original-byte checks from the v1.3 image, writes the v1.3 tree to
`out/v13/tree` and logs every change in `V13_REWRITE.tsv`. Hand-verified exceptions are in
`tools/port13/manual_v13.tsv`; the full address map is `tools/port13/addrmap_v12_v13.tsv`. Each binary refuses to
install anything on a firmware it was not built for (`src/fwid.h`).

`FW=13` needs `decrypted_v12/` and `decrypted_v13/` in the [firmware workspace](#61-the-firmware-workspace-bring-your-own)
and builds a model cache (`tools/port13/cache/`, git-ignored) on first use. Status: verified statically and in the
emulator. On a real **Lumix GX80 (region EG)** running firmware 1.3, installation, startup and Remove NOVA were tested;
not every NOVA feature was checked. The current test table is in [INSTALLER.md §16](INSTALLER.md#16-what-has-been-tested).
Details and the checklist after a source change: [tools/port13/README.md](tools/port13/README.md).

## 11. Publishing the website

The site in [`site/`](../site/) is plain HTML/CSS with a few lines of JavaScript – no build step, no trackers.
Preview it locally with `python3 -m http.server -d site 8000`.

There is no deployment workflow. To publish the site, copy the `site/` folder to any static web host.

## 12. Licences of bundled data

- **Film emulation LUTs** (in `NOVALUTS.BIN`): Film-Luts collection (MIT, Yahia 2024), derived from Pat David's film
  HaldCLUTs (CC BY-SA) as distributed with G'MIC / RawTherapee.
- **t3mujinpack** (Kodak Gold 200, Kodak Ultra Max 400, CineStill 800T, CineStill 50D; shelf names Golden 200,
  Max 400, Tungsten 800, Daylight 50; pack records 311, 312, 314, 315): film emulation styles for darktable, MIT
  License, © 2017 João Almeida, https://github.com/t3mujinpack/t3mujinpack (downloaded 2026-11-19). The unmodified
  style files, LICENSE.txt and SOURCES.txt are in `gen/films_src/t3mujinpack/`; `gen/t3mujin.py` evaluates them and is
  checked against the pack's own HaldCLUTs (ΔE00 0.06 mean). The MIT notice must stay with the data.
- Stocks without a redistributable source are **NOVA recipe LUTs**, labelled "recipe": Fuji Classic Neg, Kodak
  Vision3 250D / 500T, Fuji Eterna, bleach bypass, Aerochrome (Faux IR), Linear, Night.
- **Look recipes**: caduceus-ep7 (Apache-2.0), mfilm-canon-film-simulation (see its repository).
- **Fonts**: Barlow / Barlow Condensed (SIL OFL 1.1, `gen/fonts/OFL.txt`), Noto Sans (OFL), Material Symbols
  (Apache-2.0). The S9 menu pictograms are decoded from the camera's firmware at build time (see `gen/s9picto.png`);
  the tab icons are redrawn.
- Film and brand names identify the stock a look approximates; NOVA and these packs are not affiliated with or
  endorsed by Kodak, Fujifilm, CineStill or other trademark owners.
- Checked and **not** used: G'MIC film CLUTs, G'MIC "Creative" bleach-bypass CLUTs, Juan Melara's Kodak 5207 / 5219
  LUTs, agx-emulsion / spektrafilm, commercial Vision3 / Gold packs (see ENGINEERING-NOTES for the reasons).

## 13. What is not in this repository

| Not included | Why |
|---|---|
| Firmware images, decrypted firmware, RAM dumps | Panasonic's code / one camera's memory: bring your own ([6.1](#61-the-firmware-workspace-bring-your-own)) |
| Signed firmware packages | never distributed: the installer builds them on the user's computer from Panasonic's own file |
| The SD loader *sources* | the compiled loader blob is in `installer/project/loader/`; sources are not published in this repository |
| (Included on purpose) the project signing key, `installer/project/keys/gx80_custom_p256.json` | one shared key means one set of packages for everyone; the project is open source. Cameras with NOVA installed accept anything signed with it (see the user guide's security note) |
| Research notes (`map/*.md`, referred to in code comments) | internal reverse-engineering notes, not published in this repository |
| PC development tools over USB (`live/nova.py` loader, diagnostics) | developer-only, depend on the research tree |
| Build outputs (`out/`), emulator logs and snapshots | generated |

### Changes made when this repository was assembled

The sources come from the project's working tree; only paths changed:

- `build.sh`: `SDK` defaults to `sdk` (was `../loader/sdk`), the v1.3 rewriter is `tools/port13/mkv13.py` (was
  `../port13/mkv13.py`), Python is `$PY` or `python3`.
- `test/hud/build.sh`, `test/disp/build.sh`: `SDK` defaults to `../../sdk`.
- `tools/port13/*.py`: the workspace root comes from `GX80_ROOT` (default: the repository root) instead of an absolute
  path; `extract_addrs.py` reads `sdk/gx80.h` and skips `tools/port13/` itself; `matrix.py`'s v1.2 tree is this
  `developer/` folder.
- Tests and generators that had an absolute path now use `GX80_ROOT` (default: the repository root).
- `host/*shots.py`: scratch output under `out/sim/` (was `../tmp/…`).
- `installer/gx80inst/paths.py`: the repository root is the installer's parent; `nova_card.py` is found in
  `tools/release/`; one test (`test_flow.py`) takes the v1.3 image from the workspace root.
- `host/readme_shots.py` is new (renders the documentation screenshots).
