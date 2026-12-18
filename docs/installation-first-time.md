# Preparing your Lumix GX80 / GX85 / GX7 Mark II for NOVA (first-time installation)

[Home](../README.md) · **First-time installation** · [Using NOVA](using-nova.md) · [Features](features.md) · [Troubleshooting](troubleshooting.md)

> **Unofficial community modification. No warranty. Not affiliated with Panasonic.**
> This replaces your camera's firmware with a modified firmware made by the NOVA project. It is not made, endorsed or
> supported by Panasonic. "Panasonic" and "Lumix" are trademarks of Panasonic Holdings Corporation. There is **no
> warranty of any kind**; if your camera is damaged, nobody is responsible but you. It may void your warranty.

**Licence:** NOVA and this installer are free to use and share, and not for sale (MIT with the Commons Clause). The
full text is in `LICENSE.txt` in the installer folder; third-party components are listed in `THIRD-PARTY-NOTICES.txt`.

You do this **once per camera**, with the camera connected to a computer. After that you never need the computer for
NOVA again: NOVA and its updates are plain files on the SD card (see [After installing](#after-installing)).

---

## In one paragraph

The **NOVA Installer** is a normal program for Windows, macOS and Linux. It walks you through the installation one
screen at a time and puts the NOVA project's firmware on your camera: Panasonic's own firmware (1.2 or 1.3, whichever
your camera has) with three small changes: (1) the camera accepts firmware files signed with the NOVA project's key
instead of Panasonic's, (2) when it starts, the camera runs a file called `GX80LDR.BIN` from the SD card if there is
one (that file is NOVA), (3) nothing else. You do not choose anything: the installer finds out which camera and
firmware you have. You do not install Python or anything else: the program carries what it needs. The same program
also **removes** NOVA and puts Panasonic's firmware back: choose **Remove NOVA** on the first screen
([Removing NOVA](#removing-nova)).

## Which cameras

| Camera | |
|---|---|
| DMC-GX80, DMC-GX85, DMC-GX7 Mark II with Panasonic firmware **1.2** | Supported. Tested on my Lumix GX80 (region EG); most features were checked. |
| The same cameras with Panasonic firmware **1.3** | Supported. Tested on my Lumix GX80 (region EG): installation, startup and Remove NOVA. Not every NOVA feature was checked. |
| Any other firmware version | First update the camera to Panasonic's official 1.3 the normal way, then run the installer. |
| Any region | Accepted. So far I have only tested it on my European **EG** GX80; the installer tells you if yours is the first of its region. |

You can see the firmware version on the camera: **MENU > Setup > Version Disp.** You do not need to: the installer
reads it, and refuses anything it cannot identify.

## The risks, plainly

- **While the camera rewrites its firmware it must not lose power.** If the battery runs out or is taken out, or the
  camera is switched off during that time, it may never start again, and **no way to repair it without Panasonic
  service is known.** The installer only starts when the camera reports a full battery.
- The camera rewrites its firmware **twice** during the installation (and once when you remove NOVA).
- So far I have tested this on my own **Lumix GX80 (region EG)**, on both firmware 1.2 and 1.3.
- Going back to Panasonic's firmware is done by the installer ([Removing NOVA](#removing-nova)), and I tested it on my
  GX80 for both versions. It rewrites the firmware once, with the same risk.

### Security: please read

- After installation your camera accepts **any firmware file signed with the NOVA project key**. That key is public,
  so **anyone can make such a file**. Install only files from sources you trust, and **compare their SHA-256 hash with
  the one published in the official repository**. The installer checks the files it installs.
- There are **no automatic or over-the-air updates**. Nothing changes unless you put a file on the card yourself and
  confirm an update on the camera.
- A `GX80LDR.BIN` on the card runs with full access to the camera at every start. Use only official NOVA releases.
- Removing NOVA ([below](#removing-nova)) closes this again: the camera then accepts only Panasonic's own firmware.

---

## What you need

- The camera, its **fully charged** battery (charge until the charger light goes out) and its USB cable.
- Its SD card, **formatted in the camera** (MENU > Setup > Format; this erases the card) with **one photo taken**
  afterwards, and at least 1 GB in size. A card reader on the computer.
- **Panasonic's firmware file** for your camera model and version, which the installer asks for and checks (it must
  be the genuine file, byte for byte). The file name depends on the model: `GX80_V12.bin` / `GX80_V13.bin` for the
  DMC-GX80, `GX85_V12.bin` / `GX85_V13.bin` for the DMC-GX85, and `GX7M2V12.bin` / `GX7M2V13.bin` for the DMC-GX7
  Mark II. Panasonic uses the same firmware image under these three names. Get it from
  [Panasonic's support page](https://av.jpn.support.panasonic.com/support/global/cs/dsc/). The 1.3 download is a `.zip`
  (`GX80_V13.zip`, `GX85_V13.zip` or `GX7M2V13.zip`) that the installer reads directly. For 1.2, unpack Panasonic's
  download for your model (for the DMC-GX80 it is a Windows self-extracting `GX80_V12.exe`) to get the `.bin`; on Mac
  and Linux, use 7-Zip or The Unarchiver. If you cannot find version 1.2 there, update the camera to Panasonic's 1.3
  first. I cannot distribute Panasonic's firmware directly. Save the file in your **Downloads** folder with its
  original name and the installer finds it by itself.
- The installer for your computer: `NOVA-Installer-<version>-windows-x64.zip`, `…-macos-arm64.zip` (Apple Silicon:
  M1 and later), `…-macos-x64.zip` (Intel Mac) or `…-linux-x64.tar.gz`, from the
  [Releases page](https://github.com/frxncyyy/nova/releases). Check its SHA-256 against `SHA256SUMS`.

### Before connecting: service mode or region unlock (strongly recommended)

On a stock camera, Panasonic hides the USB service interface (`04da:2370`) that the installer needs. You have two ways
to expose it:

1. **Region unlock ([region-unlock.md](region-unlock.md)) – strongly recommended:** a quick button sequence you do
   once. After that, the camera exposes `04da:2370` automatically on every normal power-on. This simplifies
   installation and any future troubleshooting (no need to repeat the button combo at every restart), lets **NOVA
   Webcam** connect automatically without holding buttons each time, and unlocks 30p/60p on PAL bodies so the webcam
   can run at a full 30 fps.
2. **Temporary service mode (each time):** if you prefer not to region-unlock, switch the camera **OFF**, turn the mode
   dial to **P**, hold **PLAYBACK + AF/AE LOCK + RIGHT arrow** together, and switch the camera **ON** while holding
   them. That enables `04da:2370` for that session only.

### Windows 10 / 11
1. Unzip the file anywhere you can write (for example Documents) and double-click **`NOVA-Installer.exe`**.
   If SmartScreen warns about an unknown publisher: *More info > Run anyway* (the program is not code-signed).
2. The camera's service connection needs the **WinUSB** driver. Install [Zadig](https://zadig.akeo.ie/), switch the
   camera on (region-unlocked, or in temporary service mode with mode dial **P** and **PLAYBACK + AF/AE LOCK + RIGHT**
   held at power-on; USB cable straight into the computer), choose *Options > List All Devices*, select the device with
   ID **04DA 2370**, choose **WinUSB**, click *Install Driver*. Only for that device, once.

### macOS
1. Unzip the file. Double-click **`Fix-macOS.command`** once (it removes the download quarantine and signs the app
   on your Mac, no account needed). If macOS refuses to open the script: right-click it, choose *Open*.
2. Open **NOVA Installer**. *(I haven't been able to test the Mac build on a real Mac yet: see
   [What has been tested](#what-has-been-tested).)*

### Linux
1. Unpack the archive and run **`NOVA-Installer`** (double-click, or `./NOVA-Installer` in a terminal).
2. The first time, the installer asks to allow USB access to the camera. Press **Allow**; your system asks for the
   password once. (It installs a small udev rule, `60-gx80-service.rules`.)

---

## What happens

The window shows five stages along the top (**Connect, Back up, Update 1, Update 2, Finish**) and, below, exactly what
to do now: one screen at a time, with a numbered list and one big button. Technical details are under **Details**.
Press **Install NOVA** on the first screen to start.

1. **Connect.** Plug the USB cable into the camera and straight into the computer (not a hub) and turn the mode dial to
   **P**. If you already did the [region unlock](region-unlock.md), just switch the camera on normally. Otherwise, start
   it in temporary service mode (hold **PLAYBACK + AF/AE LOCK + RIGHT arrow** while switching on – the installer also
   reminds you if it cannot see the camera). It then reads the model, firmware and battery and shows them at the bottom;
   if something is not right it says what and how to fix it, and nothing has been changed.
2. **Back up.** The installer reads (does not change) the camera's factory calibration and keeps a copy on your
   computer. It takes a few seconds. Keep that file private.
3. **Update 1.** It asks for Panasonic's firmware file if it has not found it (drop it on the window or choose it) and
   builds the update files from it (about half a minute). Then it asks for the SD card in the computer: **you choose
   the card from a list** (name, size, free space and number of photos are shown, so that no other disk can be picked
   by mistake). It prepares the card, checks it again after unmounting and mounting it, and ejects it. Put it back in
   the camera, take the battery out for 10 seconds, switch on and press **PLAYBACK**: the camera asks whether to
   update the firmware. **Do not answer it yet.** Tick the box, press **Start the update**, and only then choose
   **Yes** on the camera. A progress bar fills and the camera restarts by itself.
   **Do not touch anything until it has restarted.**
4. **Update 2.** The same way. This one needs no USB cable during the update; the installer tells you when to unplug.
5. **Finish.** One last restart of the camera; the installer checks everything, puts NOVA on the card and tells you
   what to do next.

**How to check it worked:** the last screen says **All done**, with a green tick on every stage.

**If anything goes wrong**, the installer stops and says what happened and what to do next. If you close the window
or pull the cable, just start it again: it looks at the camera before doing anything. It never updates an
already-installed camera again, and it refuses to run twice at the same time. If the camera is already installed but
the card is not finished (for example NOVA is not on it yet), starting the installer again finishes what is left.

**Send the log file** when you ask for help: the last screen has **Open the log folder**. Logs, the calibration
copy and the files built for the update are kept in your user folder (Windows: `%LOCALAPPDATA%\NOVA Installer`;
macOS: `~/Library/Application Support/NOVA Installer`; Linux: `~/.local/share/nova-installer`).

### Region unlock (strongly recommended)
If your camera has not been region-unlocked yet (mine was already unlocked), follow [region-unlock.md](region-unlock.md).
Doing it once keeps the `04da:2370` USB interface available on every normal boot (making installation, troubleshooting,
and NOVA Webcam much easier) and unlocks 30p/60p on PAL bodies. The camera and NOVA still work without it if you use
the temporary service-mode combo whenever you need USB access.

---

## Removing NOVA

Open the installer and press **Remove NOVA** on the first screen. It puts Panasonic's own firmware back, so that the
camera is exactly as Panasonic made it and accepts Panasonic's own update files again.

- It writes a copy of Panasonic's firmware of **the same version** (1.2 stays 1.2, 1.3 stays 1.3) in **one** firmware
  update. It is the same kind of update as in the installation, with the same power-loss risk and the same screens:
  connect, prepare the card, update, check.
- It needs the same things as installing: a full battery, the SD card and Panasonic's firmware file for your version.
- If the camera already has Panasonic's firmware, it says so and changes nothing.
- It does **not** go from 1.3 back to 1.2. The camera's update code only accepts an update file that is marked as
  newer than the software already in the camera. NOVA's 1.2 package can be marked that way, and that worked in a
  computer emulator, but it has never been tried on a camera, so the installer does not offer it.
- Your photos, settings and the calibration copy are not touched. NOVA's files on the card are moved to a `GX80HOLD`
  folder, not deleted.

To only switch NOVA off for now, you do not need this: take the card out, or delete or rename `GX80LDR.BIN` on it.

---

## What has been tested

| | Status |
|---|---|
| Firmware 1.2, Lumix GX80 (region EG) | installed from Panasonic's stock firmware, most NOVA features tested from the card, and removed back to stock several times on my GX80 |
| Firmware 1.3, Lumix GX80 (region EG) | updated to Panasonic's official 1.3, installed NOVA, checked the menus and one film look on a photo, and ran **Remove NOVA** back to stock 1.3 on my GX80; not every NOVA feature was checked |
| Update files built on your computer | rebuilt from Panasonic's file and compared byte for byte with the files I flashed on my GX80: identical for both 1.2 and 1.3 (the installer builds them locally and verifies them before use) |
| Regions other than EG, GX85 and GX7 Mark II | not tested by me yet; according to Panasonic's service manual the same firmware serves all of them |
| The installer on Linux | full installation, card steps and Remove NOVA on my GX80 (1.2 and 1.3) |
| The installer on Windows | one installation tested on Windows with my GX80 on firmware 1.2 (an earlier build); not yet tested with 1.3 |
| The installer on macOS | built, but I don't own a Mac to test it on yet |

### First run on your camera: what to watch
- At the camera check: model, region and firmware are shown and there is no problem message.
- At each update: the camera asks to update **after you press PLAYBACK**; if it does not, stop (nothing was changed).
- During the bar: it fills completely and the camera restarts by itself. If it stops early or shows an error, leave
  the camera until nothing moves, then tell the installer what you saw.
- Before shooting, check **white balance**: a preset such as Incandescent left on from an earlier shot gives a strong
  colour cast that has nothing to do with NOVA's film looks.
- Region other than EG, or a Mac: you are among the first. Go slowly; read every message.

---

## After installing

1. NOVA is already on the card: the installer puts the NOVA release it carries on the card at the end (it works on
   firmware 1.2 and 1.3). Take the card out of the computer (the installer has already ejected it safely) and put it in
   the camera. To copy the files by hand instead, see [Using NOVA](using-nova.md).
2. Switch on. NOVA starts from the card.
3. **Updating NOVA means replacing those files on the card** with the files of a newer release. You never need this
   installer again for that.

---

## For developers

How the installer is built, how to rebuild it, the protocol between the app and its engine and the safety rules:
[developer/INSTALLER.md](../developer/INSTALLER.md).
