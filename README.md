<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/images/logo-light.svg">
    <img alt="NOVA" src="docs/images/logo-light.svg" width="420">
  </picture>
</p>

<h3 align="center">Film looks, Real-Time LUTs and cinema video for the Lumix GX80 / GX85 / GX7 Mark II</h3>

<p align="center">
  <img alt="Cameras: DMC-GX80, GX85, GX7 Mark II" src="https://img.shields.io/badge/cameras-GX80%20%7C%20GX85%20%7C%20GX7%20Mk%20II-FEB518?style=flat-square">
  <img alt="Firmware 1.2 and 1.3" src="https://img.shields.io/badge/firmware-1.2%20%C2%B7%201.3-555?style=flat-square">
  <img alt="Status: pre-release" src="https://img.shields.io/badge/status-pre--release-orange?style=flat-square">
  <img alt="Licence: MIT + Commons Clause (not for sale)" src="https://img.shields.io/badge/licence-MIT%20%2B%20Commons%20Clause-blue?style=flat-square">
</p>

<p align="center">
  <a href="#getting-started"><b>Get started</b></a> ·
  <a href="docs/features.md"><b>All features</b></a> ·
  <a href="docs/installation-first-time.md"><b>First-time install</b></a> ·
  <a href="docs/webcam.md"><b>Webcam</b></a> ·
  <a href="docs/troubleshooting.md"><b>Help</b></a> ·
  <a href="developer/DEVELOPERS.md"><b>For tinkerers</b></a>
</p>

---

**NOVA is a free add-on for the Panasonic Lumix DMC-GX80** (also sold as GX85 and GX7 Mark II). It lives on your SD
card: when the card is in the camera, NOVA starts together with the camera and adds new menus, film simulations,
LUTs and video modes. **Take the card out and you have a completely normal camera again.** NOVA never writes anything
into the camera's own memory.

> [!IMPORTANT]
> **NOVA is pre-release software.** I have tested the current release (**[v1.0.0](https://github.com/frxncyyy/nova/releases/tag/v1.0.0)**)
> in an emulator, in the PC simulator, and on my own **Lumix GX80 (region EG)** running firmware **1.2 and 1.3**.
> I tested the Linux installer, Remove NOVA, and the 1080p USB webcam; Windows was tested once with firmware 1.2, and
> macOS has not been run on a real Mac. I did not check every NOVA feature on firmware 1.3. The full test status is in
> [What has been tested](developer/INSTALLER.md#16-what-has-been-tested). Read
> [Safety and limitations](#safety-and-limitations) before you use it.

## A look inside

<table>
  <tr>
    <td width="33%"><img src="docs/images/screens/home.png" alt="NOVA home screen with large touch tiles"><br><sub><b>NOVA home</b>: big touch tiles</sub></td>
    <td width="33%"><img src="docs/images/screens/film-shelf.png" alt="Film shelf with film canisters"><br><sub><b>Film shelf</b>: pick a film like a roll</sub></td>
    <td width="33%"><img src="docs/images/screens/film-detail.png" alt="Film detail with tone curve and colour chart"><br><sub><b>Film detail</b>: curve and colour chart</sub></td>
  </tr>
  <tr>
    <td><img src="docs/images/screens/lut-vlog.png" alt="Real-Time LUT list with live colour preview"><br><sub><b>Real-Time LUTs</b> with preview</sub></td>
    <td><img src="docs/images/screens/video.png" alt="Video page with 29:59 limit, hidden quality, 4K bitrate and open gate"><br><sub><b>Video</b>: open gate, 4K 24p, bitrate</sub></td>
    <td><img src="docs/images/screens/adjust-sheet.png" alt="Touch adjust sheet with large minus and plus buttons"><br><sub><b>Touch sheets</b>: large − / + and slider</sub></td>
  </tr>
  <tr>
    <td><img src="docs/images/screens/s9-photo.png" alt="Lumix S9-style menu, Photo tab"><br><sub><b>S9-style menu</b> for all camera settings</sub></td>
    <td><img src="docs/images/screens/s9-mymenu.png" alt="My Menu in the S9-style menu"><br><sub><b>My Menu</b>: your favourite settings</sub></td>
    <td><img src="docs/images/screens/s9-nova.png" alt="NOVA tab inside the S9-style menu"><br><sub><b>NOVA tab</b> inside the S9 menu</sub></td>
  </tr>
</table>

More screens: [docs/features.md](docs/features.md) and [docs/images/screens](docs/images/screens).

## What you get

> Items marked **(experimental)** are new and have not been fully tested on a camera yet.

### Looks for photographers

- **Film simulations** – 82 film stocks on a shelf of film canisters (colour negative, slide, black & white,
  cinema, creative) plus 14 Lumix looks. Each film is a real 3D colour table; set its strength, choose other scans
  of the same stock, and see its tone curve and a colour chart before you load it.
- **Film WB** – applies each film's characteristic white-balance shift (for example warm golden tones on Gold 200 or
  cool tungsten balance on CineStill 800T) before the LUT so Auto WB does not wash it out, with manual **WB warmth**
  and **WB tint** sliders.
- **Film grain for photos** – *Film default / Off / Low / Standard / High*, with a **fine film grain** or
  the camera's own "Rough" grain. JPEG only, RAW stays untouched.
- **Real-Time LUTs** (called *Live LUT* in the menu) – like the LUTs on newer Lumix cameras: 300+ built-in LUTs and
  **your own `.cube` files** from the card, with a base (camera style or V-Log L), opacity and a live preview.
- **V-Log L** – the real V-Log L curve, plus *V-Log L (709 colour)*, with the matching LUT loaded automatically.
- **Cinelike D and Cinelike V** – the camera's hidden picture styles, added to its own Photo Style menu.
- **L.Monochrome D** – Panasonic's L.Monochrome D black-and-white curve.
- **Tone tuner and colour mixer** – contrast, shadows, highlights, midtones and levels with a live curve; saturation
  and hue for eight colour bands.
- **Texture** for video and live view (less noise reduction, more detail). **(experimental)**

### Video

- **Open gate 4:3 24p** – 3328×2496 from almost the whole sensor (crop 1.11).
- **True 4K 24.00p** (crop) and **full-width 23.98p / 24.00p**, with a fix so the camera can play the 24.00p files
  back.
- **Higher 4K bitrates** – 125, 150 or 200 Mbps (needs a fast V60 card). **(experimental)**
- **Hidden Full HD qualities** – FHD 200 Mbps ALL-Intra (60p / 30p / 24p), 100 and 50 Mbps, HD 720 60p.
- **No 29:59 recording limit.**
- **Synchro Scan** in 0.1 Hz steps, to remove banding from screens and lights.
- **Auto level control off** for the microphone, and a **red frame while recording**.
- **Frame guides** (2.39:1, 2:1, 1.85:1, 16:9, 4:3, 1:1, 4:5, 9:16), darkening outside the frame, safe areas.

### Exposure and handling

- **Exposure compensation in M** (useful with Auto ISO).
- **Minimum shutter speed** and **Auto ISO lower / upper limits** for photo and video.
- **Exposure offset** per metering mode, **AF point scope**, **night mode** (red screen) for monitor and viewfinder.
- **NOVA Fn** – put one of 32 NOVA functions on an Fn button: one-press white balance, one-press Photo Style,
  operation lock and more.
- **Save camera settings** to the card and check them later.

### Menus

- **NOVA's own touch menu** – large tiles, big buttons, drag to scroll, swipe from the left edge to go back,
  *Peek* (DISP.) to see the picture while you adjust.
- **Lumix S9-style menu** – one modern menu for all 145 camera settings and NOVA, with **My Menu**.
- **Camera menu theme** – gives the camera's own menus the look of recent Lumix cameras.
- **Languages** – English built in; Italian, German, French and Spanish complete; Finnish, Polish, Russian,
  Portuguese and Dutch partly translated. [More](docs/languages.md)
- **Start-up indicator** – a small chip and/or the camera's lamp shows that NOVA is starting and when it is ready.
- **Settings are saved automatically** on the card.
- **Shutter count** in *About*.

### Connectivity

- **USB webcam (1080p, 30 fps)** – turn your GX80 into a crisp 1920×1080 webcam over its own USB cable with the
  standalone **NOVA Webcam** app (Windows, macOS and Linux; OBS Virtual Camera on Windows/macOS, `v4l2loopback` on
  Linux, plus a local HTTP MJPEG stream). Optional camera HUD overlay **(experimental)**. Guide:
  **[docs/webcam.md](docs/webcam.md)**.

Every feature, with screenshots: **[docs/features.md](docs/features.md)**.

## How it works

```
  ┌──────────────┐      ┌──────────────────────┐      ┌───────────────────────────┐
  │ Switch the   │      │ The camera finds     │      │ NOVA adds its menus,      │
  │ camera on    │ ───▶ │ NOVA on the SD card  │ ───▶ │ films, LUTs and video     │
  │              │      │ and loads it in RAM  │      │ modes while you shoot     │
  └──────────────┘      └──────────────────────┘      └───────────────────────────┘

          Card out  ──▶  the camera starts exactly as it left the factory.
```

In plain words:

1. **Once**, the camera gets a small preparation (a slightly modified Panasonic firmware). From then on, every time
   it starts it looks for a file called `GX80LDR.BIN` on the SD card.
2. **That file is NOVA.** The camera copies it into its working memory (RAM) and runs it next to the normal camera
   software.
3. **NOVA only changes things in RAM**, the memory that is cleared when the camera is switched off. Nothing NOVA does
   is stored inside the camera. Your NOVA settings live in a small text file on the card.
4. **No card, no NOVA.** Without the file, the camera simply starts as a normal GX80.

NOVA also protects itself: if a start ever goes wrong, the next start skips NOVA automatically, and you can always
skip it by holding **DISP.** while switching on.

## Getting started

**1. Prepare the camera (only once).**
Download the **NOVA Installer** for your computer (Windows, macOS or Linux; [Download](#download)) and follow the
**[first-time installation guide](docs/installation-first-time.md)**. The installer is a normal program: it shows one
screen at a time and tells you what to do. It takes about 30 minutes, needs a USB cable, a fully charged battery and
Panasonic's firmware file, and is done only once per camera. Nothing else to install.

> [!TIP]
> **USB connection & region unlock (strongly recommended):** On a stock camera, Panasonic hides the USB service
> interface (`04da:2370`) on normal boots. To connect the camera to the installer (or to **NOVA Webcam**), you must
> either start it in **temporary service mode** (mode dial on **P**, hold **PLAYBACK + AF/AE LOCK + RIGHT** while
> switching on) **or** perform the one-time **[region unlock](docs/region-unlock.md)**. Doing the region unlock once is
> **strongly recommended**: it keeps `04da:2370` enabled on every normal start (simplifying installation, troubleshooting
> and plug-and-play NOVA Webcam use) and unlocks 30p/60p on PAL bodies for 30 fps webcam streaming.

**2. NOVA goes on the SD card.**
The installer puts NOVA on the card at the end. (To copy it by hand instead: download the NOVA release, unpack it and
copy **all files** to the **top level of the SD card**, next to the `DCIM` folder.)

**3. Switch on.**
A small *"NOVA starting… ✓ NOVA ready"* chip appears for a moment.

<p>
  <img src="docs/images/screens/startup-sequence.png" alt="Start-up indicator: NOVA starting, then NOVA ready" width="300">
</p>

**Opening NOVA**

| You want to… | Do this |
|---|---|
| open **NOVA's menu** | **hold MENU/SET** for a moment |
| open the **S9-style menu** | short press of **MENU/SET** (when *Interface > Menu style* is *Lumix S9*) |
| open the **normal camera menu** | short press of **MENU/SET** (when Menu style is *NOVA*, the default) |
| start **without NOVA** once | hold **DISP.** while switching on |

The full user guide: **[docs/using-nova.md](docs/using-nova.md)**.

## Updating

Download the new release and **drag its files onto the SD card**, replacing the old ones. That's all: your settings
(`NOVA.CFG`) and your own LUTs (`LUTS` folder) are not part of the release, so they stay. You never need the
installer again for updates. Details: [docs/using-nova.md#updating](docs/using-nova.md#updating).

## Download

Download **[NOVA 1.0.0](https://github.com/frxncyyy/nova/releases/tag/v1.0.0)** from the
[Releases page](https://github.com/frxncyyy/nova/releases): `NOVA-1.0.0.zip` (NOVA itself, for updates), the
**NOVA Installer** for your computer (`NOVA-Installer-1.0.0-windows-x64.zip`, `…-macos-arm64.zip` for Apple Silicon,
`…-macos-x64.zip` for Intel Macs, `…-linux-x64.tar.gz`), the standalone **NOVA Webcam** app
(`NOVA-Webcam-1.0.0-…`) and the optional card helper
[`nova_card.py`](tools/release/nova_card.py) (standard Python; checks or copies a release onto the SD card).
The archives have their SHA-256 in `NOVA-1.0.0.zip.sha256`, `SHA256SUMS` and `SHA256SUMS-webcam`.

## Safety and limitations

Please read this – it is short.

- **Unofficial.** NOVA is a community project. It is **not made, endorsed or supported by Panasonic** and is not
  affiliated with Panasonic in any way. "Panasonic" and "Lumix" are trademarks of Panasonic Holdings Corporation.
- **No warranty.** NOVA comes **without any warranty**. You use it at your own risk. It may affect your manufacturer
  warranty.
- **The one risky moment is the first-time preparation.** The camera rewrites its firmware twice; if it loses power
  during that, it may not start again. The guide explains how to avoid that. Everything after that runs from the card.
  The same goes for **Remove NOVA**, which puts Panasonic's firmware back in one update.
- **NOVA itself does not write into the camera.** It changes things only in RAM, so a switch-off (or taking the
  battery out) clears everything.
- **A few features are still experimental** (marked above). The video modes push the camera beyond what Panasonic
  tested; use a fast card and check your clips before an important shoot.
- **Firmware version matters.** NOVA is made for firmware **1.2** and **1.3** (one card works for both; each build
  refuses to run on a version it was not made for). I tested installation, startup and Remove NOVA on both firmware
  1.2 and 1.3 with my **Lumix GX80 (region EG)**; I did not check every NOVA feature on firmware 1.3. See
  [What has been tested](developer/INSTALLER.md#16-what-has-been-tested).
- **macOS is not tested yet.** I have tested the installer and NOVA Webcam on Windows and Linux with my GX80, but I
  haven't been able to test the Mac builds on a Mac yet.

## FAQ

<details>
<summary><b>Do I need to region-unlock my camera?</b></summary>

It is not strictly required, but **I strongly recommend doing it** ([docs/region-unlock.md](docs/region-unlock.md)).
On a stock camera, Panasonic hides the USB service interface (`04da:2370`) on normal boots, so you otherwise have to
start the camera in temporary service mode (**PLAYBACK + AF/AE LOCK + RIGHT** on mode dial **P**) every time you use
the installer or **NOVA Webcam**. Doing the region unlock once keeps USB access available on every normal power-on
(making installation, troubleshooting and webcam use plug-and-play) and unlocks 30p/60p on PAL bodies for 30 fps
webcam streaming.
</details>

<details>
<summary><b>Will NOVA brick my camera?</b></summary>

NOVA itself runs only in RAM and is gone when the camera is switched off. The first-time preparation is the only
step that changes the camera's firmware; follow the guide carefully (full battery, do not touch anything during the
update).
</details>

<details>
<summary><b>How do I remove NOVA?</b></summary>

Take the card out, or delete `GX80LDR.BIN` from it. The camera then starts without NOVA. To put **Panasonic's own
firmware back** (so the camera no longer accepts NOVA-signed files), open the installer and choose **Remove NOVA**: it
is one firmware update, which I tested on my GX80 (region EG) for both 1.2 and 1.3 – see
[Removing NOVA](docs/installation-first-time.md#removing-nova).
</details>

<details>
<summary><b>Where do I get Panasonic's firmware file?</b></summary>

The installer needs it to build the update files, and I cannot distribute Panasonic's firmware directly. Download it from
[Panasonic's support page](https://av.jpn.support.panasonic.com/support/global/cs/dsc/) for your camera model: `GX80_V12.bin` /
`GX80_V13.bin` for the DMC-GX80, `GX85_V12.bin` / `GX85_V13.bin` for the DMC-GX85, and `GX7M2V12.bin` / `GX7M2V13.bin`
for the DMC-GX7 Mark II (Panasonic uses the same image under these names; the 1.3 download is a `.zip` the installer
reads as it is). Put it in your Downloads folder and the installer finds it; it checks that the file is exactly
Panasonic's. If you cannot find 1.2, update the camera to 1.3 first.
</details>

<details>
<summary><b>Do my photos and videos change if I don't use any NOVA feature?</b></summary>

No. NOVA only changes something when you switch a feature on.
</details>

<details>
<summary><b>Which SD card do I need?</b></summary>

Any card works for photos and the normal video modes. For the higher 4K bitrates and the 200 Mbps Full HD modes use a
**V60 or faster** card.
</details>

<details>
<summary><b>Can I use my own LUTs?</b></summary>

Yes. Create a `LUTS` folder on the card and copy your `.cube` files into it, renamed to short names with the extension
`.CUB` (for example `K2383.CUB`). See [docs/features.md#real-time-luts](docs/features.md#real-time-luts).
</details>

<details>
<summary><b>NOVA does not start. What now?</b></summary>

See **[docs/troubleshooting.md](docs/troubleshooting.md)**. The most common cause: the files are in a folder instead
of at the top level of the card.
</details>

## For tinkerers

NOVA is written in C for the camera's ARM processor and comes with a **PC simulator** (all the screenshots on this
page come from it), an **emulator test suite** that runs NOVA against the real firmware, and tools for LUTs,
translations and releases. Start here: **[developer/DEVELOPERS.md](developer/DEVELOPERS.md)**.

```
docs/        user guide, screenshots, logo
developer/   NOVA source code, generators, simulator, tests, developer docs
installer/   the installer's engine (Python, standard library only) and the project files it carries
app/         the native installer app (Windows, macOS, Linux; C# / Avalonia)
webcam/      the native NOVA Webcam app and its Python engine (GPL-2.0)
tools/       release packaging, installer / webcam build scripts, card helper
site/        the project website
```

## A gift to the community

NOVA was designed and tested for the **Lumix DMC-GX80** and its regional twins, the **GX85** and the **GX7 Mark II**.
It is not meant for other models as it is. If you would like to bring NOVA to another Panasonic camera, please do:
I would be more than happy to see someone take that on, and everything you need to start is in this repository.

NOVA is my gift to the community: it is open and free, and it must stay that way. Use it however you like – for
your own photos, for paid work, change it, share it, port it, build on it. **The one thing you may not do is sell it**:
nobody may charge for NOVA. The licence is
[MIT with the Commons Clause](LICENSE); keep the licence text with any copy you share. Third-party data and fonts
listed below keep their own licences.

## Credits and licences

- **NOVA and NOVA Installer** (camera code, installer, tools, documentation, website):
  [MIT + Commons Clause](LICENSE) – free to use and share, not for sale.
- **NOVA Webcam** (`webcam/`, `tools/release/build_webcam.py`): [GNU General Public License v2.0](webcam/licenses/LICENSE.txt)
  (because the Windows and macOS packages bundle `pyvirtualcam`). NOVA itself and the NOVA Installer keep their own
  licence above.
- **Lumix G9**: several NOVA features – the fine film grain, the L.Monochrome D curve and the exposure and handling
  tools – were studied from the Lumix G9 firmware and ported to the GX80. Many thanks to the
  [lumix-g9-firmware](https://github.com/flwrgirl/lumix-g9-firmware) project, whose work made this possible.
- **Film emulation LUTs**: the [Film-Luts](https://github.com/YahiaAngelo/Film-Luts) collection (MIT, Yahia 2024), derived from Pat David's
  film HaldCLUTs (CC BY-SA) as distributed with G'MIC / RawTherapee.
- **Kodak Gold 200, UltraMax 400, CineStill 800T / 50D looks**: [t3mujinpack](https://github.com/t3mujinpack/t3mujinpack)
  (MIT, © 2017 João Almeida); the licence travels with the data in `developer/gen/films_src/t3mujinpack/`.
- **Look recipes**: [caduceus-ep7](https://cakelesscoder.github.io/caduceus-ep7/) (Apache-2.0),
  [mfilm-canon-film-simulation](https://github.com/HNGSeries/mfilm-canon-film-simulation) (see its repository).
- **Fonts**: Barlow (SIL OFL 1.1), Noto Sans (SIL OFL), Material Symbols (Apache-2.0).
- Film and brand names only identify the stock a look approximates; NOVA is not affiliated with or endorsed by Kodak,
  Fujifilm, CineStill or other trademark owners.
- Details: [developer/DEVELOPERS.md#12-licences-of-bundled-data](developer/DEVELOPERS.md#12-licences-of-bundled-data).

<p align="center"><sub>NOVA is an unofficial community project. Not affiliated with Panasonic. No warranty.</sub></p>
