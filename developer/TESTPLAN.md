# NOVA — hardware tests (RAM only, over USB)

> **Historical test plans.** The lists below record checks from earlier builds. Paths use the current repository layout
> (`developer/out`, `developer/out/card`, `tools/release`). For the current hardware test status, see
> [INSTALLER.md §16](INSTALLER.md#16-what-has-been-tested).

## Release candidate rc1 (22 November 2026) — release checks on the camera, safest first

Card: `developer/out/card_rc1/` (`GX80LDR.BIN` dispatcher + `NOVA12.BIN` + `NOVA13.BIN` + `NOVALUTS.BIN` + `NOVALANG.BIN` +
`THEME2UI.BIN` + `THEMEDCW.BIN`), or the release zip from `tools/release/make_release.py` unpacked to the card root. Compile/link
only; nothing in rc1 is new code except the rename of the grain type (Lumix), the translations and a glyph fallback
(Russian semi-bold 20 px letters drawn from the medium 20 px pack).

| # | Step | Expected | If not |
|---|---|---|---|
| R1 | Cold start (battery in), then 5 power cycles | chip "NOVA ready"; About shows the build; no skip | NOVA.RUN content; card dispatcher |
| R2 | Interface > Language: Russian, then German, then Auto | Russian labels incl. bold titles (Cyrillic, no boxes); German help lines; Auto follows the camera | language not loaded: note the chip message (block does not fit) |
| R3 | Photo > Grain type | choices "Lumix" / "Rough"; help mentions no other camera model | — |
| R4 | Live LUT > On the card: a `.CUB` from `LUTS\` | listed, loads, base V-Log L | "Could not read that LUT" |
| R5 | Video > Hidden quality FHD 30p 100M, record 10 s; Camera menu again | records; help text "Records fine; clips play on a computer, not in the camera"; file plays on a PC | quality back to 4K at REC: note vq_dbg |
| R6 | Tools > USB webcam with the GX80 Webcam app, 5 min; HUD row stays Off | 1920x1080 ~30 fps, no stall, no `UCAMSTAL.TXT` | copy `UCAMSTAL.TXT` |
| R7 | Exposure & Focus > Exposure comp. in M; M mode + Auto ISO | rear dial changes EC | — |
| R8 | 4K 24p 24.00p crop, 1 min; play it in camera | plays (playback fix) | — |
| R9 | Settings: change three rows, power off/on | values kept (NOVA.CFG) | — |
| R10 | (1.0) Video > 4K bitrate (experimental) 150 Mbps, 4K 30p, record 30 s; power off/on | records (V60 card), or the recording stops: then Camera, battery pull if blocked (known issue); after the restart the row shows Camera | recording died within 3 s: the row must be back on Camera with a note |

## Firmware v1.3 (port13, 21 November 2026) — historical first-session plan, safest first

These builds were verified by static cross-checks and in the emulator before the first camera session. Later sessions
checked installation, startup and Remove NOVA on a GX80 (region EG) with firmware 1.3; not every NOVA feature was
checked there. See [INSTALLER.md §16](INSTALLER.md#16-what-has-been-tested) for the current status. NOVA never writes
flash or EEPROM. Removing the card always gives a stock camera. Note the result of each step before going on.

Builds: `out/v13/` (`FW=13 ./build.sh`) and `out/card/` (`CARD=1 ./build.sh`: `GX80LDR.BIN` dispatcher + `NOVA12.BIN` +
`NOVA13.BIN`). Firmware check: every build reads four program words at start-up (src/fwid.h). On a firmware it was not
built for, it stays inert (stage 10 `NB_WRONGFW`, no hook, no patch, no file, no drawing).

0. **Confirm the firmware:** the camera's Version Disp. must say 1.3. If the body still has 1.2, use the s4 list below.
1. **Wrong build on purpose (harmless by design):**
   - Put the v1.2 payload (`out/GX80LDR_nova.BIN` as `GX80LDR.BIN`) on the card with whatever SD loader the v1.3 body
     has, and power on in shooting mode.
   - Expect a completely stock camera: no chip, no lamp, MENU opens the camera menu, no NOVA.RUN / NOVA.CFG written.
   - If PC access is available: `nova_boot.stage` = 10 and `nova_boot.why` = 0x4657000d.
   - This proves the firmware check on real hardware before any v1.3 hook is installed.
2. **v1.3 build, safe start first:**
   - Copy `out/v13/GX80LDR_nova.BIN` as `GX80LDR.BIN` (+ NOVALUTS.BIN, NOVALANG.BIN).
   - Power on holding DISP. until live view has appeared. Expect no NOVA (as s4 step 6).
   - Then power on normally. Expect the start-up chip "NOVA ●●● starting" → "✓ NOVA ready", and NOVA.RUN `starting` →
     `ready`. Hold MENU: NOVA opens; About shows the shutter count.
3. **The hooks one at a time.** Each one already did its original-byte check against the v1.3 image:
   - (a) key hook: menu navigation;
   - (b) touch: tap rows;
   - (c) HUD / display funnel: frame guide, chip;
   - (d) the UI-task hook: change a native setting from the S9 menu (e.g. Quality) and check the camera shows it;
   - (e) image-processing hook: Live LUT on/off.

   If a step fails, NOVA.RUN keeps `starting` and the next power-on is skipped automatically (crash-loop breaker).
   b19: NOVA.RUN says `ready` about 2 s after the bring-up. Switching off at any time after that (also before the
   diagnostic stage READY at +10 s) must NOT make the next start skip.
4. **Read-only information:** exposure/battery/card fields of the HUD and About.
   - These read three globals that moved in v1.3: card state +4, lens/mode +8, LED +8.
   - Compare with the camera's own display.
5. **Settings writers:**
   - Photo style / Cinelike D/V in the native menu (style list 0x61fc3a in v1.3).
   - WB/EC from NOVA rows.
   - Custom-set save/restore (g9_camset). Back up NOVA.CFG and the camera settings first. Its validity check 0x3181c4 is
     unchanged except for a literal-pool offset, and the new v1.3 helper beside it is not called by NOVA.
   - Folder/file numbering (g9_folder).
6. **Video tables:** 4K 24p crop / full width (expo.c tables at +0x100 / +0x108 in v1.3), open gate (opengate.c sites).
   4K bitrate (experimental) at 200 Mbps. Record 10 s each; check the files on a PC.
7. **Card re-insertion, 20 power cycles, playback, recording** — as s4 steps 8–9.
8. **Card dispatcher** (the layout for users):
   - `out/card/GX80LDR.BIN` + `NOVA12.BIN` + `NOVA13.BIN` on one card.
   - On the v1.3 body it must start NOVA13 (About shows the build; or `nova_boot.flags` bits 8..15 = 13).
   - Re-insert the card while NOVA runs: NOVA keeps running.
   - The same card on a v1.2 body starts NOVA12.

## Slim s4 (21 November 2026) — first camera session, safest first

Everything below is verified only in the emulator / PC simulator. Keep a card with the old SD monitor as GX80LDR.BIN at
hand: removing the card (or renaming GX80LDR.BIN) always gives a stock camera; NOVA never writes flash or EEPROM.

1. **PC-loaded NOVA.BIN (release), monitor as GX80LDR.BIN, camera in live view** — `live/nova.py load`. Expect: within
   ~1 s the chip "NOVA ●●● starting" then "✓ NOVA ready" for 2.5 s at TOP CENTRE (b19), fading out; the top status lamp
   (id 1) blinks 3 times and is lit 0.8 s. Hold MENU: NOVA opens; About shows Shutter count. Removed
   rows are gone (Exposure & Focus has EC in M + G9 rows only; Overlays has no histogram).
2. **Autosave**: change Frame guide and Accent colour, close the menu, wait 3 s, then power-cycle and load again. Expect
   NOVA.CFG on the card (readable, ends with `end`), no NOVA.NEW left, both settings back after the reload. Record a short
   clip right after a change: the file must be written only after recording stopped.
3. **Languages**: copy out/NOVALANG.BIN to the card. Interface > Language > Italiano: both menus Italian (accents
   correct, e.g. "Qualità", "Più"); Auto with the camera's language set to Deutsch: NOVA in German. Russian needs the
   SD-boot build (step 5): with NOVA.BIN it stays English (a note says "Russian"). Check nothing overlaps (long German
   rows are cut with "…").
4. (No "payload by hand" step: GX80LDR_nova.BIN is linked at 0x800000, where the SD monitor itself runs; loading it
   with the monitor would overwrite the monitor while it executes. The payload's start-up is covered in the emulator by
   test/boot/emu_boot.py and `emu.py --payload`; on the camera the first payload test is the cold boot below.)
5. **Cold boot from the card**: GX80LDR_nova.BIN renamed to GX80LDR.BIN (+ NOVALUTS.BIN, NOVALANG.BIN), power on in
   shooting mode. Expect normal camera start, then (once live view runs) the indicator; NOVA works as in step 1; settings
   from NOVA.CFG are back. Power on in playback: NOVA waits (no indicator) until you switch to shooting.
6. **Safe start**: power on holding DISP. (keep holding until live view appears, ≥1 s). Expect: no indicator, no NOVA
   (MENU opens the camera menu), NOVA.RUN unchanged. Next normal power-on: NOVA starts.
7. **Crash-loop breaker** (simulated): with the card in a PC, write `starting` into NOVA.RUN, then power on. Expect: no
   NOVA this time (no chip, no lamp), NOVA.RUN = `skipped`; next power-on NOVA starts and shows "NOVA skipped the last start…".
8. **Card re-insertion while NOVA runs**: open / close the card door with the camera on. Expect NOVA keeps running, its
   settings unchanged (the re-copy only rewrites code and the .data initialiser).
9. 20 power cycles + playback + recording a clip: no crash, NOVA.RUN always `ready`.
10. Then the older lists below (video modes, LUTs, S9 menu) as before.

## Build 4 — first session (20 November 2026)

Rows N1, B1 and B6 below describe the old backdrop/hold design and no longer apply. Use `NOVA_OUT=.../developer/out/b4/`.

| # | Step | Expect | If not |
|---|---|---|---|
| D1 | Load; histogram and level gauge on; open/close NOVA 20 times, peek in between | no firmware element over NOVA, no flash of the camera menu, NOVA never vanishes | `live/diag4.py disp`: which `v_*` counter is non-zero |
| D2 | `live/diag4.py h1` with the menu closed, while touching the screen | 50/50 ok | F must be taken from the shadow 0x1d93640 (map/display-ownership.md H1) |
| D3 | `live/diag4.py disp` after D1 | violations 0, bypass path seen, owns == releases | send the output |
| M1 | Open the camera's own menu once, close it; short MENU (S9 menu); change Metering Mode, Picture Quality, one Setup item | values change and stay | note the code "(Exx)"; `live/diag4.py nm` |
| V1 | Video > 4K 24.00p on, close the menu | stays on; 0x01f601a3 = 0x27 | note the message shown |
| V2 | System Frequency 50 Hz, 4K 25p, open gate on, record 30 s | no frozen frames (`tmp/night4/video/scratch/slices.py`) | 30p limit is also the limit at 25p |
| V3 | Stock 4K Photo 4:3 clip, run slices.py on it | tells whether the stock camera skips too | - |
| V4 | Aspect 16:9, 23.98p full width (test) | clean live view; 0x6b5fe0 = 0x40000024 | switch it off; report |

## Build 3 — what to test, safest first (then the build-2 list below; run phases A and B first)
Build 3 = `out/b3/` (card set `out/card_b3/`, symbols `out/b3/nova.sym`). Copy the **build-3 NOVALUTS.BIN** (records
311/312/314/315 changed). Nothing of build 3 has run on the camera. Test hooks readable by the PC tools: `s9_test_misc`
is code, so use the data symbols `s9_enabled`, `s9_bar`, `nova_g9_cfg` (grain), `grain_req`.

| # | Step | Expected | If not |
|---|---|---|---|
| S1 | Build-2 N1 first (20 open/close with hold MENU, NOVA's own menu) | as build 2 | stop |
| S2 | NOVA → Interface → Menu style = Lumix S9: the S9 menu appears at once (yellow bar). Half-press closes. Short MENU on the shooting screen opens it; hold MENU opens NOVA's own menu; 10× open/close with short MENU | camera menu never flashes; `nova_diag` opens = closes | Menu style = NOVA (or delete the `s9.on=1` line in NOVA.CFG) |
| S3 | Navigate: ◀ to sub-tabs / main tabs, ▲▼ and both dials, all 7 tabs, page tabs of Custom / Setup; DISP. help on 3 rows | as the S9; greyed rows grey | screenshot (Tools → Screenshot) |
| S4 | **Harmless setting**: Setup → Beep (volume) and Custom → Monitor/Display (Photo) → Guide Line: change in the S9 menu, close, open the camera's own menu (hold MENU → Menu style… or set Menu style NOVA, then MENU) and read the value there; change it back the same way | the camera's menu shows the new value; changes survive a power cycle like any camera setting | value not taken: tell me which row |
| S5 | **Hand-over**: Photo → Image Quality 1 → Photo Style → MENU/SET: the camera's own Photo Style screen opens; change nothing, back out with Fn2/MENU | the S9 menu re-opens on the Photo Style row | stuck in the camera screen: half-press; no return within 2 s: note `nova_diag` |
| S6 | My Menu → Edit My Menu → Add Metering Mode; close; power-cycle; reload NOVA; My Menu shows it; Delete it | `s9.my=` line in NOVA.CFG | — |
| S7 | Hand-over of an action with its own dialog: Setup → Format → **No** | dialog, back to the S9 menu | — |
| S8 | Lumix grain (after build-2 N10 passed): Grain Standard, type Lumix, ONE JPEG ISO 200; then RAW+JPEG; then Low / High; then a 3-frame AEB; a 10-frame H burst last | fine grain on the JPEG (compare `out/grain_compare.png` at 100 %), RAW clean, ~0.7–1.1 s extra per JPEG; burst frames get Rough or none | restart: Grain type Rough, tell me the step |
| S9 | Films: Golden 200, Max 400, Tungsten 800, Daylight 50 (now t3mujinpack) vs `out/films_sheet_COLOUR.png` | look as on the sheet | — |
| S10 | G9 ports, safest first: (1) read the original bytes of every site (0x467358 6 B, 0x12f9f2 4 B, 0x145876 4 B, 0x130904 4 B, 0x1d75f44 table, 0x1f6028f Fn copy) before touching anything; (2) Setup → Folder / file (read-only); (3) Save / restore camera settings → Save to card + Check file (file write only); (4) Min. shutter speed 1/250 + ISO Auto 100..6400 in P with Auto ISO, half-press indoors; restore to Off/defaults and re-read the bytes; (5) Night mode: register dump, then Monitor in red ON / OFF; (6) NOVA Fn A = one-press WB Daylight on Fn3, press it; (7) AF point scope in MF; (8) Exposure offset adjust +1 EV multi (code hook 0x130904), compare a P exposure with / without | each step exactly reversible; original bytes back after Off | restart: that feature stays off; tell me the step |

Rating (last shot) and Restore from card are **cut** in this build (rows say "not in this build"; `-DG9P_RATING` / `-DG9P_RESTORE`
bring them back): note for later that the folder page treats `0x03e213e0` as the next file number and rating as the last
shot — one of them is off by one; read it once on the camera after a shot.


## Build 2 — what to test, safest first (the build-1 phases below still apply; run A and B first)
Build 2 = `out/b2/` (card set `out/card_b2/`). Copy the **build-2 NOVALUTS.BIN** (326 records): films look up their
LUT by record index and name. New reads for the PC tools (symbols in `out/b2/nova.sym`):
- `nova_diag` (menu sequence): u32 magic 0x47414944 'DIAG', opens, closes, first_ms_last, first_ms_max, quiet_waits,
  quiet_ms_max, quiet_timeouts, renders, render_ms_max, bd_menu, bd_half, close_hold_ms_last, holds_on, holds_off,
  ev_n, then 32 events {u32 t_ms, u16 code, u16 arg} (ring, index ev_n & 31). Codes: 1 open, 2 first frame (arg ms),
  3 hold on, 4 hold off, 5 MENU for the camera, 6 half-press for the camera, 7 camera app changed (arg app), 8 close,
  9 buffers cleared, 10 close hold ended (arg app), 11 peek (arg on), 12 quiet-wait timeout.
- `ST` (HUD stats) gained 4 words after `hidden_reason`: held_skips, gate_skips, mf_presents, **mf_bad** (presents while
  NOVA's menu was open that did not carry NOVA's frame: must stay 0).
- `nova_lease_stats`: pool-3 leases granted, refused, released, last largest free block.

| # | Step | Expected | If not |
|---|---|---|---|
| N1 | Phase A (A0–A3) and B1/B6/B7 with build 2; open/close NOVA 20 times (backdrop on and off, peek in between). Read `nova_diag`, `ST` | never a frame of the camera menu or a half menu; `mf_bad` 0, `quiet_timeouts` 0, opens = closes; on close the live-view screen comes back within ~1.5 s | send me `nova_diag` (whole 0x140 bytes) + `ST`: the event ring shows where it went wrong |
| N2 | `nova_lease_stats` after opening the menu: granted 1; shelf shows the side canisters | refused > 0: the shelf shows only the middle canister (by design); note `[3]` (largest free block) | — |
| N3 | **Films** (data + 3D LUT, both proven): Film Simulation → Golden 200, Portrait 400, Velvia, Tri-X, L.Monochrome D; JPEG + live view each; compare with `out/films_sheet.png` | clearly the film's look; L.Mono D = bright mono | look weak / wrong colour: photo of the same scene with film off, tell me which film |
| N4 | Film detail: curve and chart change per film; Fine-tune → Strength 100 → 50 → 0 (0 = Standard look); Film variant ◂▸ | smooth fade, variant name shown | — |
| N5 | Film + Live LUT "Teal & Orange" (camera-style base): both visible; Live LUT off → film alone; V-Log card LUT → film put aside (D2c) | as described | — |
| N6 | Fine-tune → L.Monochrome D in Photo Style ON, camera Photo Style = L.Monochrome; shoot; OFF | brighter mid-tones than stock L.Monochrome; OFF = stock | — |
| N7 | Overlays: Frame guide 2.39:1 + Outside the frame 60 %, Safe area 90 %; DISP. through the info styles | bars darken the cropped area; where camera info is, a tile leaves a gap (never covers it) | flicker: E3 (phase B) |
| N8 | Exposure & Focus → Exposure comp. in M ON; M + Auto ISO; rear-dial click to EC, ±1 EV (map/expo-timing.md §3.4) | Auto ISO moves 1/3 stop per click; OFF = EC back to 0 | — |
| N9 | Video → 4K 24p = 24.00p (crop), MP4, not recording; re-enter movie mode; record 5 min of a clock (expo-timing §4.2) | 7200 ± 1 frames, audio in sync | live view freezes: battery out |
| N10 | **Grain** (code patches in the still path; grain-stage.md §4): film with default grain or Grain = Standard; ONE JPEG at ISO 200 and 3200; then High; then Grain size Fine / Coarse; then a 10-frame H burst last | visible grain on JPEG only (RAW untouched); Exif may say Rough Monochrome; burst: check every frame + status word 0x01fb00bc | restart or no grain: Grain Off, tell me which step |
| N11 | Fine-tune → Texture (video / live) Standard at ISO 3200 | finer noise visible in live view and video (sensor noise, not film grain) | — |
| N12 | Video → Synchro Scan (Creative Video M, 4K30, 1/50): ON, then peek on Frequency and turn the dial 49.9…50.3 Hz filming a 50 Hz light (expo-timing §4.5); chip shows "SS 50.00 Hz" | banding rolls and stops | restart: hook problem, leave off |
| N13 | Video → 4K 24p = 23.98p / 24.00p full width (16:9 aspect): record; then Off; Open gate refused while on | file 3840×2160, full-width FOV; Off restores | freeze: battery out |
| N14 | Tools → USB webcam (plain live view, recording mode, no HDMI cable); on the PC the GX80 Webcam app (`webcam/app`), Start (map/webcam.md) | 1920x1080 at ~30 fps in the app preview and in the virtual camera; HUD row Off = stable mode | error code in the status line (map/webcam.md §5); `a:\\UCAMSTAL.TXT` after a stall |


Nothing here writes flash or EEPROM. Way out at any point: remove the battery. If the camera restarts by itself, a hook
faulted: note the last step, remove the battery, continue with that feature left off. Everything below ran only in
emulation (`emu.py`, `test/hud/emu_hud.py`); `out/hw_1300/` is the last build that ran on the camera.

**Card:** `GX80LDR.BIN` (monitor, unchanged), `NOVA.BIN`, `NOVALUTS.BIN`, `THEME2UI.BIN`, `THEMEDCW.BIN`, folder
`LUTS\` with one or two small `.cube` files under 8.3 names (e.g. `LUTS\WARM.CUB`), optionally `LOOK01.GXL`,
`LUT01.GX3`. For phase A also a `NOVA.CFG` containing exactly:
```
splash=0
hud=0
backdrop=0
```
(`hold_ui` is not a saved setting; it starts on. With `backdrop=0` the menu still holds the present once open.)

Before starting: battery out and in (clean RAM), power on in recording mode (P), USB connected, Sleep Mode off.
Symbols for the reads below: `out/nova.sym` (`ST` = HUD statistics: presents, swaps, composed, skipped_hidden,
skipped_nolock, yields, task_writes, sync_ms_max; `hud_hold_flag`; `ovl_counts`; `nova_S`).

## Phase A — no NOVA code in any firmware task except the proven key hook
| # | Step | Expected | If not |
|---|---|---|---|
| A0 | `python live/mon.py status` | monitor alive | card / loader problem |
| A1 | **E1 buffer roles** (reads only, before loading NOVA): rd `[0x3dc3058+0x2c]` (expect 0x3dc2fa8), then 20× while touching the screen / changing a value: `surf+0xe`, `+0x10`, `+0x14`, shadow `0x1d93640` | shadow == (idx == 1 ? [+0x10] : [+0x14]) every time | note values: HUD front/back rule is wrong — stop before phase B |
| A2 | `python live/nova.py load` with the phase-A NOVA.CFG | entry returns a task id; `hook_ok 1`; **rd 4 bytes at 0x966d08 = `10 b5 0b f0`** (HUD not installed: no chip, no splash) | entry < 0: `-100` = DISP held |
| A3 | Press buttons normally (arrows, MENU short, half-press) | camera behaves as always; MENU tap opens the camera menu with a slight delay | key hook problem → battery |

## Phase B — the HUD compositor (present hook pb1 0x966d08), experiments E2–E5 of map/native-overlays.md
| # | Step | Expected | If not |
|---|---|---|---|
| B1 | Hold MENU ~0.6 s (backdrop off) | NOVA opens; 0x966d08 now holds a b.w (HUD installed); `hud_hold_flag` = 1 shortly after; no flicker | restart = hook problem: battery, stop the HUD tests |
| B2 | Fn2 closes NOVA. **E2**: rd `ST` presents/swaps, wait 10 s idle, rd again; repeat with AF tracking / rec timer running | counts grow (≈1/s idle, faster when animated) | 0: the firmware presents through another path; note it |
| B3 | **E5 smoke test**: Overlays → Frame guide 2.39:1, close NOVA | two guide lines (segments) over live view; rotate the dial, open/close the camera menu, Q.MENU, playback: lines never flicker, vanish under the camera's menus and return; `ST.yields` counts while menus are up; segments over native info show gaps exactly there | lines flicker at each firmware repaint → E3 |
| B4 | **E3 GPU sync**: rd `ST.sync_ms_max`; call `hud_set_sync(0)` and change shutter speed repeatedly; then `hud_set_sync(1)` | no flicker either way; keep sync on | flicker with sync on: eglWaitClient does not wait (map §7.1) |
| B5 | **E4 partial vs full redraw**: write 0xff0000ff into a 32×32 block at (32,200) of BOTH buffers, wait 5 s changing exposure, rd the block | still there = partial redraw; zero = full redraw (cost only) | — |
| B6 | Interface → Camera menu as backdrop ON; close and reopen NOVA several times | **no frame of the camera menu is ever visible**, the camera's live histogram is gone under NOVA; on close the camera menu is left by a half-press | a flash of the camera menu = menu-frame copy late: rd `hud_menu_frame_copies()` (should grow by 1–20 per open) |
| B7 | Peek: DISP in a settings page | only the bottom strip, live view visible above it (the old menu must not stay behind the strip) | — |
| B8 | Power-cycle with the switch (warm restart), `nova.py load` again | entry works, menu opens | — |

## Phase C — data patches (photo style; method proven last night) — checks of map/photo-style-apply.md §6
| # | Step | Expected | If not |
|---|---|---|---|
| C1 | Before: rd `0x0206fc5c` (0), `0x0206ed68` (row, Standard 1), byte `0x0206ef54` (family), `0x0206ed94` (0x0059963c); hook bytes `0x00a2ff2c` = `30 b5 4f f6 ff 75 04 46`, `0x00a324d8` = `70 b5 06 46` | as listed | different firmware state: stop phase C |
| C2 | Film Simulation → shelf → a colour film (e.g. Portrait 400) → SET; RAW+JPEG | picture changes within a frame without touching the camera menu (refresh word consumed: `0x0206fc5c` reads 0, `0x0206ed94` ≠ 0x0059963c); colour changes too | colour unchanged: switch "Look colour" off in Fine-tune, tell me |
| C3 | SET again (unload); compare `0x0059a254..+0x13e` with the ROM bytes, rd row 1 A `0x00599e38` = 0x0059963c | camera style back, bytes identical | — |
| C4 | Film detail (PLAY) → Fine-tune → Tone tuner → Contrast +20 | curve changes immediately, back to 0 restores | — |
| C5 | Repeat C2 in Creative Video mode and while recording; ISO L.100 (row should become 0x13) | same behaviour | note |

## Phase D — Live LUT (image-engine hook; 3D LUT with flags 0x07 proven on the camera)
| # | Step | Expected | If not |
|---|---|---|---|
| D1 | Live LUT → a film stock; Strength 100 → 50 → 0 | effect fades smoothly to none at 0 %; About → Camera details → Image engine frames counts | — |
| D2 | Live LUT → "On the card" → the `.cube` from `LUTS\` (a V-Log LUT, e.g. a Panasonic or Resolve V-Log→709 LUT; row tagged V-LOG) | picture flat for a frame, then the LUT's look: NOVA set the V-Log L curve itself (the film on the shelf is put aside); Opacity 0 % = plain V-Log L; a 65-node cube takes a moment | "Could not read that LUT": file size / node count |
| D2b | Input base → Camera style on that LUT; then back to V-Log L; LUT Off | camera style: the LUT on top of the film again; Off: the previous film exactly as before | — |
| D2c | With a V-Log-base LUT on, load a film from the shelf | the LUT switches off, the film is in (as Lumix does on a Photo Style change) | — |
| D3 | Film Simulation → V-Log L, expose at **−1 2/3 EV** | flat V-Log L picture with V-Gamut LUT (Live LUT shows "V-Log L V-Gamut" active) | — |
| D4 | V-Log L (709 colour), then a normal film | LUT switches to "V-Log L lift", then back to the LUT you had chosen before | — |

## Phase E — overlays as HUD elements
| # | Step | Expected | If not |
|---|---|---|---|
| E-1 | Exposure: Interval 5 s, Shots 3 → Intervalometer Start | three photos; the chip counts "Shot n/3 · next" | no photo: full-press bit differs |
| E-2 | Interface → NOVA info bar on; camera DISP. to the screen without info | bar at the bottom (mode / shutter / aperture / EC / counter / battery); with camera info on it hides | — |
| E-3 | Interface → Red frame while recording; record 5 s | red 4-px frame in the margin, gone at stop | — |
| E-4 | A film loaded, Status chip on | chip with the film name in a free area (moves with DISP. styles) | screenshot each DISP. style: slot table may need fixing (map §7.5) |

## Phase F — native UI integration
| # | Step | Expected | If not |
|---|---|---|---|
| F1 | Fine-tune → Cinelike D / V in Photo Style ON; open the camera's Photo Style | two extra entries **named** Cinelike D / V with their icons; selecting them changes the picture | switch off before leaving the style selected (persists in settings) |
| F2 | Interface → Touch control ON; tap tiles, rows, the back button, swipe lists | menu follows the finger; camera ignores touches under the menu | restart: touch hook wrong |
| F3 | Camera menu theme, levels in order (map/native-theme2.md §7): 1 S9 colours → open MENU, restore; 2 + flat images (open Format dialog, Q.MENU, back button); 3 + black background (all tabs, pop-ups); 4 + typeface (`theme2_font_state()` = 2; menu, help text, a dialog, German; restore → stock text); 5 + rows (8 rows, scroll across pages, touch a row, sub-list). Screenshot each | as described, Stock restores everything | garbled: back to Stock, tell me the level |

## Phase G — video patches (open gate per map/open-gate.md §6)
| # | Step | Expected | If not |
|---|---|---|---|
| G1 | Remove 29:59 limit; record | remaining time no longer capped | — |
| G2 | Hidden quality FHD 100M, re-enter movie mode, record 5 s; then 200M ALL-I; then 60p 50M. After each clip wait ~5 s (repair), copy to a PC | bitrate ≈ 100 / 200 / 50 Mbps; LPCM audio; file opens in ffprobe / a PC player without errors; in camera the clip shows "cannot be played" (accepted, by design) | "recording cancelled": card or mode; quality back to 4K at REC: validator patches not applied (vq_dbg[6]); PC tool errors: repair did not run (fhd_fix_dbg) |
| G3 | Open gate: first read the five sites (0x2809fc `0a 20`, 0x32b4b4 `78 24`, 0x2d7404 `7c 28`, 0x36bc7a `4a 28`, 0x36bc7e `4b 28`); zero-risk FOV check (stock 4K vs 4K Photo 16:9 vs 4:3) | — | — |
| G4 | Aspect Ratio 4:3, MP4 4K 30p, not 4K Photo, E-stab off, no HDMI → Video → Open gate 4:3 → re-enter movie mode; record 10 s; reads of §6.3 during recording | file 3328×2496, SEI "MDPM", plays in camera | band / wrong size: note the reads |
| G5 | Aspect 16:9 → Open gate 16:9 full width; record | circles round, FOV ≈ photo 16:9 | — |
| G6 | Open gate Off (stop recording first), re-read the five sites, record a normal 4K clip | originals back | — |

## Phase H — riskiest last
| # | Step | Expected | If not |
|---|---|---|---|
| H1 | Focus (MF): Nudge farther / nearer | focus moves a little per press | restart: lens hook wrong; leave off |
| H2 | Overlays → Histogram (capture service) | scope element top right, follows the scene; a half-press stops it (the camera needs the memory) | "capture refused" or restart: note it |
| H3 | **E6 histogram plane** (map §4): call `0x2b59ca(0, 13, 0xfe, 0xd55af)` → the camera's live histogram disappears; restore `0x2b59ca(0, 13, 0xff, 0xd55af)` | as described | — |
| H5 | Tools → Save settings, power-cycle, load again | settings come back | file write problem |

Order matters: phase A touches only the key hook (proven). Phase B installs the one new hook every later overlay and
the menu's frame handling depend on; if B fails, set `splash=0 hud=0` and keep overlays off — the menu still works
without the HUD (it then writes both buffers as before). Phases C–D use proven mechanisms; F–H install new hooks.
