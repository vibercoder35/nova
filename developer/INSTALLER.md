# The NOVA Installer, for developers

How the installer is built, what it does to a camera, the rules that keep that safe, and how to rebuild and test it.
The user guide is [docs/installation-first-time.md](../docs/installation-first-time.md); the rest of the developer
documentation is [DEVELOPERS.md](DEVELOPERS.md).

> The installer **rewrites a camera's firmware**. Keep the rules in [section 4](#4-the-safety-rules): read-only until
> the user confirms, refuse rather than guess, check every write by reading it back, and never trust a check that
> reads from a cache.

## Contents

1. [Overview](#1-overview)
2. [Repository map](#2-repository-map)
3. [What it does to a camera](#3-what-it-does-to-a-camera)
4. [The safety rules](#4-the-safety-rules)
5. [The protocol between the app and the engine](#5-the-protocol-between-the-app-and-the-engine)
6. [The app](#6-the-app)
7. [Firmware versions as data (`targets.json`)](#7-firmware-versions-as-data-targetsjson)
8. [The update's version check, and what it means for going back](#8-the-updates-version-check-and-what-it-means-for-going-back)
9. [The update files: built on the user's computer](#9-the-update-files-built-on-the-users-computer)
10. [The calibration copy](#10-the-calibration-copy)
11. [The SD card](#11-the-sd-card)
12. [Remove NOVA, repair and resume](#12-remove-nova-repair-and-resume)
13. [Building the installers](#13-building-the-installers)
14. [Tests](#14-tests)
15. [Releasing the installers](#15-releasing-the-installers)
16. [What has been tested](#16-what-has-been-tested)
17. [Lessons from the first real runs](#17-lessons-from-the-first-real-runs)

---

## 1. Overview

```
 ┌─────────────────────────┐   JSON lines on stdin/stdout    ┌──────────────────────────────────────────┐
 │ NOVA Installer (app)    │ ◄─────────────────────────────► │ engine: python -m gx80inst engine         │
 │ C# / Avalonia, native   │   screens, questions, progress  │ Python 3.12, standard library only        │
 │ one window per OS       │                                 │ (python-build-standalone, bundled)        │
 └─────────────────────────┘                                 │   flow.py     the guided installation     │
                                                             │   card.py     SD card steps               │
                                                             │   package.py  update files, signature     │
                                                             │   camera.py   USB: read, RAM key          │
                                                             └──────────┬───────────────────────────────┘
                                                                        │ ctypes + libusb-1.0 (bundled)
                                                                  camera, service interface 04DA:2370
```

- The **app** knows nothing about cameras: it shows what the engine says and sends back the user's answers. Its look
  (stages along the top, one screen at a time) is described in [6](#6-the-app).
- The **engine** is the same code that was run from the command line during the research (`python -m gx80inst wizard` is
  still the text version of the same flow). It uses only the Python standard library; the USB code is the project's
  own scripts over `ctypes`.
- Each package carries its own **Python runtime** and **libusb**, so the user installs nothing. Packages for all
  three systems are built **from Linux** ([13](#13-building-the-installers)).

Why an engine in Python and not a rewrite in C#: the flow, the update-file builder and the USB protocol were verified
bit for bit against the files flashed on a real camera; keeping that code unchanged keeps that verification.

## 2. Repository map

```
installer/
  gx80inst/              the engine (Python, standard library only)
    flow.py                the guided installation: install(), uninstall(), run_wizard(); every screen and check
    engine.py              EngineUI and run_engine(): the JSON-lines protocol of section 5
    card.py                SD card: finding, describing, listing, preparing, settling (flush + re-check + eject)
    package.py             update files: locate Panasonic's file, build, sign, verify; project key guard
    rebuild.py, aes5.py    offline package builder: UPD directory parser, pure-Python five-round AES-128-CBC codec
    camera.py              RealCamera (USB reads), FakeCamera (simulation), ScriptRunner, the built-in RAM-key writer
    targets.py             Targets (reads data/targets.json) and decide(): what a camera's facts mean
    cli.py                 command line (engine, wizard, check, verify, package, prepare-card, selftest, install)
    paths.py, state.py, ui.py, usbshim.py   folders, single-instance lock and progress, text UI, libusb lookup
  data/targets.json      the supported firmware versions and every address and hash the engine uses
  data/nova/             put exactly one NOVA-<version>.zip here before building (git-ignored)
  project/               the project files the engine runs (see below)
  licenses/              NOVA licence and THIRD-PARTY-NOTICES.txt, copied into every package
  udev/                  the Linux USB rule
  libusb-pins.txt        SHA-256 pins of the libusb wheels the build takes libusb from
  tests/                 unit tests (section 14)
app/                     the native app: App.axaml, MainWindow.axaml, ViewModels/, Engine/EngineClient.cs, assets/
tools/release/
  build_installers.py    builds the four packages (section 13)
  nova_card.py           the card tool the engine imports to put NOVA on the card
```

`installer/project/` holds what the engine runs at run time, laid out as the engine expects it (`engine/project/` in
a package): `gx80_usb_probe.py` (USB transport over ctypes), `gx80_ram_patch.py` (RAM reads), `gx80_policy_probe.py`
(the 16-bit RAM write), `gx80_pubkey_patch.py` (RAM key tool, v1.2), `gx80_backup_area.py` (word-by-word area read),
`gx80_sign.py` (ECDSA P-256 in pure Python), `keys/gx80_custom_p256.json` (**the project signing key, public on
purpose**: see [4](#4-the-safety-rules)), `loader/` (the SD loader and its test payload) and `dist/fw13/loader_v6_v13.json`.

## 3. What it does to a camera

Everything before the first confirmation only **reads**.

| # | Stage (app) | What happens | Writes |
|---|---|---|---|
| 1 | Connect | opens `04DA:2370`, reads the version word (`[0xa0002]`), model, area code, battery, the key block and loader state; `decide()` classifies the camera `stock / keyed / installed / unknown` | none |
| 2 | Back up | copies the 49 152-byte settings/calibration area to the user's computer ([10](#10-the-calibration-copy)) | none |
| 3 | Update 1 | builds the update files from Panasonic's file ([9](#9-the-update-files-built-on-the-users-computer)); prepares the card ([11](#11-the-sd-card)); the user opens the camera's update question; after the user's confirmation the engine writes the **project public key into RAM** over USB, the user chooses *Yes* on the camera and the camera flashes `key` (the official firmware plus the project key) | RAM (volatile), flash (by the camera) |
| 4 | Update 2 | same, without USB: the camera flashes `loader6` (official + key + SD loader hook) | flash (by the camera) |
| 5 | Finish | cold restart; checks the camera reads `installed`, the SD loader test passes; puts NOVA on the card; checks the card after flush | card |

The camera's own updater does the flashing, from a file on the SD card, after the user chose *Yes* on the camera.
The installer's part is: the update files, the card, the RAM key, and the checks before and after.

**The RAM key.** The stock updater verifies the package signature with Panasonic's public key. For update 1 the
engine writes the project's public key over it **in RAM only** (32 halfword writes through opcode `0x9c`), so that the
unchanged updater accepts the project-signed package. A battery pull or a restart reloads the program from flash and
removes it. Guards: the 1 KiB block must hash to the *official* block (`blocks.key.official`) before writing, and to
the expected *custom* block afterwards; any other state stops the installer with nothing written. After update 1 the
key is in flash, so update 2 needs no RAM key.

**The three packages** per firmware version (see [9](#9-the-update-files-built-on-the-users-computer)):

| package | content | used for |
|---|---|---|
| `key` | official + project public key at the key location | update 1 |
| `loader6` | official + project key + SD loader (blob at `0x3f000`, hook at one `bl`) | update 2 |
| `identical` | official firmware unchanged | **Remove NOVA** (and tests) |

All three have the header version raised by one (see [8](#8-the-updates-version-check-and-what-it-means-for-going-back)) and are signed with the project key.

## 4. The safety rules

These are enforced in code and, where marked, by a test. Break one only with a reason written next to the change.

1. **Read-only until the user confirms**, and every irreversible step is announced first. The update needs a ticked
   box and a distinct button; the text installer needs the typed word `UPDATE`. *(tests: `test_engine`, `test_flow`)*
2. **Refuse rather than guess.** Unknown firmware, an unsupported model, an unrecognised key block, a state that does
   not match the step: stop, say why, change nothing. `decide()` returns `supported` only when every identity check
   passes.
3. **Full battery or no start.** The battery code (`[0x1d7866c]` on 1.2) must read three bars before an update.
4. **Check a write by reading it back from the device, not from a cache.** The SD card is flushed, **unmounted and
   mounted again**, and every file is hashed again ([11](#11-the-sd-card)). *(tests: `TestSettleCard`)*
5. **Never unmount anything that is not the user's card.** The flush step touches only a volume whose mount point *is*
   the chosen folder and whose file system is FAT/exFAT. *(tests: `test_a_volume_that_is_not_a_card_is_never_unmounted`)*
6. **The user chooses the SD card from a list, always** (no preselection, even with one card), shown with name, size,
   free space, photos and file system, and ordinary disk file systems (NTFS, ext4, APFS, …) are never offered.
   *(tests: `TestCardChoice`, `TestCardPick`)*
7. **The window cannot be closed while the camera rewrites its firmware** (`lock` on the update screen).
8. **Never update a camera that is already installed**; an installed camera only gets what is missing (the card).
9. **One instance at a time** (`state.Lock`), and a stopped run resumes from the camera's real state, not from a
   saved step.
10. **Logs never leave the machine**; the log folder is opened by the user to send it.
11. **The project key is public on purpose.** One shared key means one package set for everyone, and the project is open
    source. After installation the camera accepts anything signed with that key; the guide says so, and
    [Remove NOVA](#12-remove-nova-repair-and-resume) closes it again. The installer checks the key file against the
    public key in `targets.json` before use and never creates a key (`gx80_sign.keyfile` would; `check_project_key`
    refuses a missing file).
12. **Nothing is written outside the user's data folder and the chosen card** (logs, the calibration copy and the built
    packages live in `%LOCALAPPDATA%\NOVA Installer`, `~/Library/Application Support/NOVA Installer`,
    `~/.local/share/nova-installer`).

## 5. The protocol between the app and the engine

`python -m gx80inst engine [--demo] [--simulate SCENARIO] [--mode install|uninstall] [--nova ZIP]`. One JSON object per
line, UTF-8, plain `\n`; **stdout carries only the protocol** (the engine redirects everything else to stderr and sets
its streams to UTF-8 itself, whatever the console's code page). The full specification is the docstring of
[`engine.py`](../installer/gx80inst/engine.py); in short:

**Engine → app**

| message | meaning |
|---|---|
| `hello` | `{"version","protocol":1}` |
| `phases` | `{"names":[…],"index":i}`: the stages along the top, and the current one (`Connect, Back up, Update 1, Update 2, Finish`; for Remove NOVA `Connect, Prepare card, Remove, Finish`) |
| `step` | `{"n","total","title"}`: the engine's own step counter (for the log) |
| `working` | `{"headline","body"}`: busy, in plain words |
| `progress` | `{"done","total"}`: determinate progress (the calibration copy only) |
| `facts` | `{"items":[["Camera","DMC-GX80"],…]}`: the strip at the bottom |
| `say`, `raw`, `title`, `box` | `say`, `raw` and `title` go to the Details pane; a `say` line starting `PROBLEM`, `STOP`, `ERROR` or `UNEXPECTED` becomes a red banner, one starting `WARNING` or with `level: "warn"` becomes a yellow banner; every non-empty `box` becomes a yellow banner; a new `step` clears the banners |
| `prompt` | a question; the engine waits for the matching `reply` |
| `done` | `{"code","result","next":[…],"help":[…],"log"}`; the engine exits |

**Prompt kinds**

| kind | reply |
|---|---|
| `screen` (`key`, `headline`, `body`, `actions[]`, `icon`, `button`, `secondary`, `style` normal/warn/danger, `checkbox`, `lock`) | `"primary"` or `"secondary"`; with `checkbox` the primary button stays disabled until it is ticked |
| `select` (`options[]`, nothing preselected, `button`, `secondary`) | the index, or `"refresh"` for the secondary button |
| `file` (`hint`, `url`) | the path, or `""` |
| `continue`, `yesno`, `wait`, `update`, `word`, `text`, `choice` | the legacy kinds used by the text flow and by simple questions |

**App → engine:** `{"t":"reply","id","value"}` and `{"t":"cancel"}`. Closing stdin counts as cancel; a cancel is
honoured at the next question, never in the middle of a step.

The flow decides whether it speaks in screens: `Flow._modern()` is true only when the UI object has `screen` (the
engine's) **and** it is not a dry run. Otherwise the original text sequence runs unchanged. This keeps the text
installer, `--dry-run` and the old tests byte-identical while the app gets structured screens. `--demo` runs the real
screens and questions against a `FakeCamera` and a stub card, writing nothing: that is how the app and the protocol are
tested without a camera.

## 6. The app

C# on .NET 8 with Avalonia 11 (Fluent theme, light and dark follow the system). `Engine/EngineClient.cs` starts the engine
(`engine/python/…/python -W ignore -m gx80inst engine`) and exchanges the JSON lines; `ViewModels/MainViewModel.cs` turns
every message into state; `MainWindow.axaml` is the single window: stages along the top, one card for the current
screen, the camera strip at the bottom, a Details drawer.

Developer aids (all off in a normal run):

| variable | effect |
|---|---|
| `GX80_ENGINE_CMD`, `GX80_ENGINE_DIR` | run the engine from a checkout instead of the bundled one (`app/run-dev.sh` sets them) |
| `GX80_DEV=1` or `GX80_AUTOSTART=demo` | show the "simulated camera" button / start the demo at once |
| `GX80_AUTOPILOT=key1,key2` | with `GX80_DEV=1`: answer simple questions automatically, except screens whose key starts with one of these words; never bypasses locked screens or confirmation screens whose primary button is disabled (screenshots without a camera) |
| `GX80_DATADIR`, `GX80_STATEDIR`, `GX80_WORKDIR`, `GX80_LOGDIR`, `GX80_BACKUPDIR` | where the engine writes |

`app/run-dev.sh [demo]` builds and runs the app against this checkout. The icon is generated by `app/assets/make_icon.py`.

## 7. Firmware versions as data (`targets.json`)

A firmware version is one entry in `data/targets.json`; adding one needs no code. Per version (`v1.2`, `v1.3`):

| field | what |
|---|---|
| `version_word` | the version in `[0xa0002]` (`0x0120`, `0x0130`) |
| `official_package` | Panasonic's file: canonical name (`GX80_Vxx.bin`), size, SHA-256, where to look, where to download. The installer uses the detected model's name first (`GX85_Vxx.bin`, `GX7M2Vxx.bin`) and accepts the other body names as a fallback; the extracted image is byte-identical |
| `identity`, `settings` | where the camera's identity and settings are read; area codes and the model they mean |
| `blocks` | SHA-256 of the 1 KiB RAM blocks that identify the state: `key` (official / custom), `hook`, `ldr`, `version` |
| `ram_key` | the key location (`0x65b8d2` on 1.2, `0x65b9d2` on 1.3) |
| `packages` | the three packages, their recipe (which bytes change), expected SHA-256 and result state |
| `header_bump` | the two bytes of the header version that are raised by one |
| `card_name` | base card file name (`GX80_V12.bin`, `GX80_V13.bin`); `decide()` replaces it with the detected model's name (`GX80_`, `GX85_` or `GX7M2` + `Vxx.bin`) |
| `calibration_ram` | where the settings area sits in RAM (`0x49000`, 49 152 bytes) |
| `restore_package` | the package that removes NOVA (`identical`) |
| `routes` | the order of the packages (`tested`: key, loader6) |

Every address was verified against the firmware image; the v1.3 values come from the verified rewrite described in
[DEVELOPERS.md §10](DEVELOPERS.md#10-firmware-versions-and-the-v13-address-map) and then **checked on a camera**: on a
stock 1.3 camera the key block hashed to `blocks.key.official` and the settings area was at `0x49000`.

## 8. The update's version check, and what it means for going back

The camera's updater compares the package's header version with the installed version (the program's own
version word) and **rejects a package that is not newer**, with `0x80000064`. Found by reading the check at `0x17cd08`
(v1.3: `0x17cd00`) and confirmed by emulating that function:

| installed | package header | result |
|---|---|---|
| `0x130` (a 1.3 camera) | `0x120`, `0x121`, `0x130` | rejected `0x80000064` |
| `0x130` | `0x131` | accepted |
| `0x120` (a 1.2 camera) | `0x121`, `0x130` | accepted |

Consequences:

- This is why every project package has its header version raised by one (`0x121` for 1.2, `0x131` for 1.3): it is
  newer than the installed version of its own series. The camera's reported version is unaffected: it comes from the
  program's content, which stays Panasonic's.
- **Remove NOVA** (`identical`) works for both versions for the same reason, and brings the camera back to the **same**
  version.
- **Going from 1.3 back to 1.2 is not offered.** A 1.2 package with header `0x131` *is* accepted by the 1.3 updater in
  the full orchestrator emulation (23 flash calls, like a real update), so a way back exists in principle, but it has
  never been run on a camera and is not integrated. The file is kept as `gx80_v12_identical_v131_signed.bin` in the
  maintainer's tree for reference.
- The boot-time update (PLAYBACK + AF/AE LOCK + UP at power-on, file `MC262e.upd`, type 3) skips this check (seen in the
  code, not tried).

The emulation is the project's own harness: the v1.3 updater orchestrator ported from the v1.2 one with every address
relocated by `fwreloc` (all high confidence), validated on four cases whose answers were known (official 1.3 accepted,
project package with the official key rejected `0x80000066`, with the project key accepted, and the same flash-call
count as a real update) before being used for the new questions. It is emulation, not hardware.

## 9. The update files: built on the user's computer

The project cannot distribute Panasonic's firmware, so the installer builds the three packages from the user's own
copy (`package.build_package`):

1. find Panasonic's file (`~/Downloads`, the data folder, or the user's choice) and check size and SHA-256
   (`.bin`, or the `.zip` that contains it). When the camera model is known, its own name is chosen first
   (`GX80_V13.bin`, `GX85_V13.bin` or `GX7M2V13.bin`); another body's name is accepted as a fallback because
   Panasonic uses the same image under all three names;
2. decrypt the `program` component (five-round AES-128-CBC, [`aes5.py`](../installer/gx80inst/aes5.py): a port of the research
   tool's C codec with 32-bit tables, ~10 s) and apply the recipe's patches (key: 64 bytes; loader6: the loader blob, its
   hooks and the key);
3. re-encrypt **only from the first changed block** (CBC leaves earlier blocks unchanged) and store the new plaintext hash
   in the directory (`rebuild.py`, a port of the research rebuild script; unchanged components are not touched);
4. raise the two header version bytes by one;
5. sign with the project key (ECDSA P-256, [`gx80_sign.py`](../installer/project/gx80_sign.py)) and recompute the outer CRC32.

Both packages of a version take about **30 seconds** together (the `program` is decrypted once and cached).

**The result is checked, not assumed:** `python -m gx80inst package --rebuild --all --firmware v1.3 --official <file>`
rebuilds every package and compares its SHA-256 with `targets.json`, which holds the hashes of the files that were
flashed on a real camera. For v1.2 and v1.3 all packages are **bit-identical** (this is also a unit test when Panasonic's
files are available). `build_missing` deletes a package whose hash is not the expected one.

## 10. The calibration copy

The camera's factory calibration (service area `0x20`, 24 576 words) is copied to the user's computer before anything
is flashed. There is no tested way to write it back; the copy is for the owner and for support.

- **Quick copy (default):** the same area sits in RAM at `0x49000` and is read with the 1 KiB block reads already used
  for the camera check: ~2 seconds. On the developer's camera (firmware 1.2) it matched the word-by-word copy to
  within one run-time byte (`0x9f52`). On firmware 1.3 the address is the same but has not yet been read on a 1.3
  camera. The read is accepted only if it looks like the calibration: the identity block (`"Panasonic"` + model) at
  `+0xBD40`, and not constant; otherwise the slow copy is used.
- **Slow copy (fallback):** opcode `0x38` word by word (`gx80_backup_area.py`): ~20 minutes, and on a real run it
  **timed out** (`libusb -7`) on the first thousand words and left the camera's USB interface needing a replug. It is
  kept only as a fallback when the quick copy fails its check. *(tests: `TestQuickBackup`)*

## 11. The SD card

**Finding.** `candidate_roots` lists mount points per system (Windows drive letters, `/Volumes`, `/media`,
`/run/media`, `/mnt`); a card is a folder with a `DCIM` folder in its top level. On Linux, when none is mounted, the
engine mounts removable FAT/exFAT volumes with `udisksctl` (minimal desktops do not).

**Choosing.** `candidate_cards` describes each volume (`describe_card`: name, size, free space, photo count, file system
from `/proc/mounts` or `GetVolumeInformationW`) and drops those on `DISK_FILESYSTEMS`. The app shows them in a drop-down
with nothing selected; *Refresh the list* re-reads.

**Writing** (`card.prepare`): the root files are moved to `GX80HOLD/<date-time>/` (never deleted), the package is written
under the file name the detected camera model looks for (`GX80_Vxx.bin` for a DMC-GX80, `GX85_Vxx.bin` for a DMC-GX85,
`GX7M2Vxx.bin` for a DMC-GX7 Mark II), and for the second update the SD loader's test file `GX80LDR.BIN`. The final
step parks a leftover package of any of the three names. Writes go through
`nova_card.write_file`: data written to a temporary name, **fsynced**, renamed, and **the directory fsynced** too.

**Settling** (`card.settle_card`). On Linux: `sync`, `udisksctl unmount`, `udisksctl mount`, hash every expected file again
(and run `nova_card status` after the NOVA install), check that no `*.novatmp` remains, then unmount and power off the
reader. A mismatch stops the installer with a message and the card is not used. macOS: `sync` + `diskutil eject`;
Windows: the Shell "Eject" verb (both written, **not yet run** on those systems). The screens then say "the card was
ejected" instead of asking the user to eject it.

*Why so much:* on 2026-11-23, with only the data flushed, the last file written (`GX80LDR.BIN`, a 24-byte test file) was
left named `GX80LDR.BIN.novatmp` on the card when it was taken out of the computer without ejecting. The camera's
SD loader could not open it (`open_rc = 0x8000000F`, which is what a missing file or an unmounted card returns) and the
post-update check failed, although the firmware was installed correctly. The file's content was correct; only the
rename had not reached the card. See [17](#17-lessons-from-the-first-real-runs).

## 12. Remove NOVA, repair and resume

**Remove NOVA** (`Flow.uninstall`, `--mode uninstall`): connect and check; if the state is `stock` there is nothing to
do; otherwise prepare the card with the `identical` package of the camera's own version (`restore`, which moves every
file in the card root to `GX80HOLD`), the user opens the update question and confirms, the camera flashes Panasonic's
firmware back, and the check requires state `stock`. No RAM key is needed: the project key is in flash, and the
header version of `identical` is newer than the installed one ([8](#8-the-updates-version-check-and-what-it-means-for-going-back)).

**Repair.** If after update 2 the SD loader test fails, the installation does **not** stop: it records that the loader
needs repair, and before the final restart `_repair_loader_card` writes the test file again with the purpose
`loader-test` (only `GX80LDR.BIN`; leftovers go to `GX80HOLD`), settles the card, and the final cold-start check
decides.

**Resume.** On a camera that is already `installed` the installer skips the updates and finishes what is left: it
repairs the loader test if needed, restarts the camera only when something was repaired, and puts NOVA on the card.

## 13. Building the installers

```sh
python3 tools/release/build_installers.py                     # all four
python3 tools/release/build_installers.py --only linux-x64    # or win-x64, osx-arm64, osx-x64
```

Needs Python 3.12+ on the build machine, the **.NET 8 SDK** and the internet (NuGet runtime packs, python-build-standalone,
the libusb wheels; cached in `tools/release/.cache`). It runs on Linux for all four targets; nothing is compiled
natively except the .NET app. Put exactly one `NOVA-<version>.zip` (and its `.sha256`) in `installer/data/nova/` first;
the build refuses a damaged archive, a mismatched `.sha256`, or a version that differs from the installer version.

What it does, per target:

1. downloads **python-build-standalone** (CPython 3.12.16, pinned release `20261201` with pinned per-file SHA-256 values
   in `build_installers.py`; it does not follow `releases/latest` or trust a remote checksum file); downloads the
   **libusb-package** wheel and checks it against `installer/libusb-pins.txt` (a file that does not match is deleted and
   the build stops); checks the bundled NOVA release zip with `nova_card.py` (archive integrity, version matches the
   installer version, and the `.sha256` sidecar if present must match);
2. assembles `engine/`: the trimmed Python runtime, `gx80inst/`, `data/` (with the NOVA zip), `project/`, `udev/`,
   `libusb/` (the library plus the wheel's licence), `docs/` (the guide and the licences), `nova_card.py`;
3. `dotnet publish -r <rid> --self-contained` of `app/`;
4. packs `NOVA-Installer-<version>-linux-x64.tar.gz`, `…-windows-x64.zip`, `…-macos-arm64.zip`, `…-macos-x64.zip` and
   writes `SHA256SUMS`.

| target | layout |
|---|---|
| Linux, Windows | `NOVA-Installer/` with the app files, `engine/`, `LICENSE.txt`, `THIRD-PARTY-NOTICES.txt`, `README.txt`, `docs/` |
| macOS | `NOVA Installer.app` (`Contents/MacOS` the app, `Contents/Resources/engine` with its bundled Python 3.12 interpreter), `Fix-macOS.command`, `README.txt`, `LICENSE.txt`, `THIRD-PARTY-NOTICES.txt`, `docs/` |

Every package carries its own Python interpreter (`engine/python/bin/python3`, or `engine/python/python.exe` on Windows);
the app needs no system Python. `check_engine` refuses to package an engine that lacks a required file or its bundled
interpreter (`REQUIRED_ENGINE_FILES`) and, on Linux, runs an import check of every module with the bundled Python. (A package without `nova_card.py` shipped once and crashed at the
card step on the first real run; this check exists because of it.)

macOS: the .NET host is not signed when built on Linux, and Apple Silicon will not run unsigned native code, so the
package ships `Fix-macOS.command` (removes the quarantine and `codesign --force --deep --sign -`, ad hoc, no account).
Signing and notarisation with a developer account would remove the step; the project has none.

The packages are **not claimed to be byte-reproducible** (zip metadata, the .NET publish output).

## 14. Tests

| Command | What |
|---|---|
| `cd installer/tests && python3 -m unittest discover -s . -t .` | everything below (~1½ min) |
| `test_core.py` | the target data, the packages of both versions, the v1.3 derivation, the decision for every region and model; **the rebuild is bit-identical** (needs Panasonic's files: `GX80_OFFICIAL_V12` / `GX80_OFFICIAL_V13` or the workspace) |
| `test_package.py` | firmware package handling: truncated files, atomic writes, atomic package build, command-line build checks and official zip safety |
| `test_flow.py` | the whole flow against a simulated camera for both versions: dry run, every confirmation, every "idiot-proof" situation, resume, the RAM-key step, the quick calibration copy, the card choice, loader repair, Remove NOVA |
| `test_hardening.py` | backup script validation, signing exit codes, card command options, demo state rules and engine warning level |
| `test_audit2_fixes.py` | regression tests for the second audit: dry-run backup safety, final-card checks, log errors, serial IDs, remount verification, card diagnostics, key and package errors, locale-safe card commands, official-file fallback and deterministic bundled NOVA selection |
| `test_audit3_fixes.py` | regression tests for the third audit: private backup files, final card and space checks, loader repair, clean error messages, key parsing, progress and lock handling, USB rule checks |
| `test_engine.py` | the protocol: a real engine process in demo mode, answered like a user; stdout is only JSON (also with a legacy console encoding); stages in order; screens structured; the update confirmation needs a tick and locks the window; declining writes nothing; Remove NOVA |
| `test_card_platform.py` | card finding per system, the libusb lookup, USB hints, the card drop-down and its filters, `settle_card` against fake `udisksctl`/`findmnt` (including "never unmount a non-card") |
| `test_cli.py` | command line, one-line results, byte-compilation under every interpreter on the machine, Python 3.8 syntax, the standard-library-only audit |
| `test_aes5.py` | the codec's known-answer vectors, the UPD parser |

Tests that need Panasonic's firmware or the RAM dumps skip when they are missing (set `GX80_REPO` to a workspace that has
`decrypted_v12/`, `dumps/` and the like, as for the other developer tests).

**App and demo.** `python -m gx80inst --log-dir /tmp/l engine --demo` runs the real screens against a simulated camera.
`app/run-dev.sh demo` shows them in the real window. `--mode uninstall --simulate installed` runs Remove NOVA.

**Windows without Windows.** Under Wine the Windows package's engine runs the whole demo, rebuilds the update files
bit-identically, and the app starts and shows its window. This caught a real defect (the engine wrote the console's code
page instead of UTF-8). It proves nothing about drivers, Windows' USB stack, SmartScreen or the Shell eject.

## 15. Releasing the installers

After the NOVA release ([tools/release/RELEASING.md](../tools/release/RELEASING.md)):

- [ ] Copy `NOVA-X.Y.Z.zip` and its `.sha256` into `installer/data/nova/` (only that one).
- [ ] `python3 tools/release/build_installers.py`; every line ends with `[build] done`.
- [ ] `sha256sum -c SHA256SUMS` in `tools/release/out/installers/`.
- [ ] Unpack the Linux package in an empty folder and run `engine/python/bin/python3 -m gx80inst selftest` (READY) and
      the package rebuild check with Panasonic's file.
- [ ] Try the Windows package on Windows and the macOS package on a Mac, with a camera that already has NOVA (the safest
      run: it only reads, then puts NOVA on the card), **before** anyone installs with it.
- [ ] Publish the four archives and `SHA256SUMS` with the release notes; put the SHA-256 of each in the notes.

## 16. What has been tested

On the developer's camera (DMC-GX80, region EG), the only camera so far:

| | Firmware 1.2 | Firmware 1.3 |
|---|---|---|
| Installation from Panasonic's stock firmware, two updates, NOVA on the card | yes (Linux app; Windows app, one run) | yes (Linux app) |
| NOVA started from the card | yes | yes (menus; a film look checked on a photo) |
| Remove NOVA, back to stock | yes (Linux app) | yes (Linux app) |
| Panasonic's own update 1.2 → 1.3 on the card | – | yes |
| Update files bit-identical to the flashed files | yes | yes (against the verified 1.3 packages, which have not been flashed by any other route) |
| All NOVA features on this version | most | **not checked** |
| Back from 1.3 to 1.2 | – | emulator only |

| Platform | Status |
|---|---|
| Linux | full runs on a real camera; the card steps, the repair and Remove NOVA included |
| Windows | one installation on 1.2 on a real camera (an earlier build of the installer); Wine for the rest. **Not yet with 1.3** |
| macOS | built, structure and architectures checked; **never run** (Gatekeeper, `Fix-macOS.command`, libusb loading, `/Volumes`, `diskutil eject`) |

Known limits: the Windows driver (WinUSB through Zadig) is a manual step; Panasonic's 1.2 download is a Windows
self-extracting `.exe` that the installer cannot open itself (Mac and Linux users need 7-Zip or The Unarchiver); the NOVA release
inside an installer is fixed at build time; the Windows and macOS card ejection is written but not run on those systems;
other regions, the GX85 and the GX7 Mark II have never been tried.

## 17. Lessons from the first real runs

Every item below was found on a real camera or a real run, not by the tests that existed, and is now covered by one.

1. **A packaging omission.** The package lacked `nova_card.py` and the card step crashed. → `REQUIRED_ENGINE_FILES` and an
   import check in the build.
2. **The slow calibration copy is unreliable.** `libusb -7` after about a thousand words, twice, and the camera's USB
   needed a replug. → the quick RAM copy, validated by the identity block, with the slow copy only as a fallback.
3. **A write that looks verified is not.** Reading a file back right after writing can come from the cache. → fsync of
   the file and of the directory, then unmount, mount again and re-hash ([11](#11-the-sd-card)).
4. **A failed check after a successful update must not be fatal.** The SD loader test failing stopped an installation
   whose firmware was fine and left the user with an error and no path. → repair and resume ([12](#12-remove-nova-repair-and-resume)).
5. **A minimal Linux desktop does not mount cards.** The installer reported "no card" with the card plugged in. → it
   mounts removable FAT/exFAT volumes itself and the user picks from a list.
6. **Automatic choices are unsafe.** With one card the installer used it; with several it could offer a disk that is not
   the camera's. → always a drop-down, nothing preselected, ordinary disk file systems filtered out.
7. **The console's code page leaks into the protocol on Windows.** `…` arrived as `0x85`. → the engine sets UTF-8 on its
   own streams.
8. **Stale packages ship stale fixes.** The Windows and macOS packages were found to be an hour older than the fixes
   after a real run. → rebuild all four after every change that touches the engine, and check the contents (a
   `grep` of the unpacked files), not the build log.
9. **A look that is "off" can be the camera's setting.** A film look appeared with a strong blue-green cast; the photo's
   maker notes showed white balance *Incandescent*. → the guide's checklist now mentions it; compare against the maker notes
   before suspecting NOVA.
