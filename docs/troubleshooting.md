# Troubleshooting

[Home](../README.md) · [First-time installation](installation-first-time.md) · [Using NOVA](using-nova.md) · [Features](features.md) · [Webcam](webcam.md) · **Troubleshooting**

## NOVA does not appear when I switch on

- Is `GX80LDR.BIN` at the **top level** of the card, next to `DCIM` – not inside a folder like `NOVA-1.0.0\`?
- Is the name exactly `GX80LDR.BIN`? Some computers hide extensions, so it may really be `GX80LDR.BIN.bin`.
- Were you holding **DISP.** while switching on? That skips NOVA for one start.
- Is *Interface > Start-up indicator* set to *Off*? Then NOVA starts silently – hold MENU/SET to check.
- Run `python nova_card.py status <card>`: it reports missing or damaged files. Reinstall if it does.
- NOVA only works on a camera that was **prepared once** – see the [first-time installation](installation-first-time.md).
- NOVA must match your camera's **firmware version** (MENU > Setup > Version Disp.). A NOVA built for another version
  stays switched off on purpose.

## NOVA was skipped after a failed start

If a start with NOVA does not finish – the camera froze, or the battery was pulled – the **next** start skips NOVA,
so the camera starts normally. This is a safety feature.

- Switch off and on again: NOVA tries again (and says so in the chip).
- If it keeps happening, reinstall with `nova_card.py install`, then reset the settings (delete `NOVA.CFG`).
- Please report it, with the NOVA version (`nova_card.py status`) and what you did just before.

## NOVA is in English although I chose another language

- `NOVALANG.BIN` must be on the card (top level).
- *Interface > Language* = *Auto* follows the camera. If the camera's language is not translated yet, NOVA shows
  English. Pick a language by hand.

## A video mode will not switch on

NOVA explains the reason in a short message. The usual ones:

- **Open gate** needs *Rec Quality* = 4K 24p and *Aspect Ratio* = 4:3, and does not work with 4K Photo.
- **4K 24p** needs *Rec Quality* = 4K 24p first; the full-width variants need *Aspect Ratio* 16:9.
- Open gate, 4K 24p and hidden quality cannot be combined.
- Nothing can be switched while recording, or without MP4.
- **Synchro Scan** works in Creative Video mode (S or M).

## Recording stops, or the high-bitrate modes fail

The card is probably too slow. Use a **V60 or faster** card from a reputable brand, formatted **in the camera**, not
almost full, and not a counterfeit (fake cards report more speed and space than they have).

## My own LUT is not listed

- The folder must be called `LUTS`, at the top level of the card.
- File names must be short: up to 8 characters plus `.CUB` (the camera cannot list long names).
- The file must be a standard 3D `.cube` LUT (2 to 65 points per side).

## `nova_card.py` says the folder "does not look like a camera SD card"

Point it at the card's top folder (`E:\`, `/Volumes/LUMIX`, …). On a brand-new card take one photo first so the
`DCIM` folder exists, or add `--force` if you are sure.

## I want my camera back exactly as before

To switch NOVA off for now, take the card out or delete `GX80LDR.BIN`. To put Panasonic's firmware back for good, open
the installer and choose **Remove NOVA**: see [Removing NOVA](installation-first-time.md#removing-nova).

## The installer or NOVA Webcam cannot find my camera

- On a stock (non-region-unlocked) camera, Panasonic hides the `04da:2370` USB interface on normal starts. You must
  either:
  - start the camera in **temporary service mode**: switch it **off**, turn the mode dial to **P**, hold **PLAYBACK +
    AF/AE LOCK + RIGHT arrow**, and switch it **on** while holding them; **or**
  - do the one-time **[region unlock](region-unlock.md)** *(strongly recommended)* so `04da:2370` is always available
    on normal starts – this avoids repeating the button combo during installation, troubleshooting, and **NOVA Webcam**
    sessions.
- Plug the USB cable **straight into the computer** (not a hub) with the mode dial on **P** (or any shooting mode for
  NOVA Webcam).
- **Windows:** the camera needs the **WinUSB** driver once: install [Zadig](https://zadig.akeo.ie/), pick the device
  **04DA 2370** (*Options > List All Devices*) and install **WinUSB** for it.
- **Linux:** press **Allow** when the installer asks for USB access (it installs one small udev rule). If you pressed
  *Not now*, start the installer again.
- **macOS:** nothing to install. If the camera stops answering, unplug the cable and plug it in again.
- If it said **"The camera stopped answering"**, unplug the USB cable, plug it in again and press *Try again*. Taking
  the cable out while the installer was only reading is harmless.

## The installer cannot find my SD card

- The card must be in the **computer** (card reader), not in the camera, at the steps that say so.
- It must have been **formatted in the camera** with one photo taken (the installer needs the `DCIM` folder).
- The installer lists only cards: volumes with a `DCIM` folder that are not ordinary disks (NTFS, ext4 and similar are
  never offered). Press **Refresh the list** after inserting the card.
- **Linux:** if your desktop does not mount cards by itself, the installer mounts it for you. If it still does not
  show, mount the card by hand once and press *Refresh the list*.

## The installer says it needs Panasonic's firmware file

It builds the update files from Panasonic's own firmware, which I cannot distribute directly. Download the file for
your camera model and version from [Panasonic's support page](https://av.jpn.support.panasonic.com/support/global/cs/dsc/):
DMC-GX80 uses `GX80_V12.bin` / `GX80_V13.bin`, DMC-GX85 uses `GX85_V12.bin` / `GX85_V13.bin`, and DMC-GX7 Mark II
uses `GX7M2V12.bin` / `GX7M2V13.bin`. The 1.3 download is a `.zip` that works as it is; for 1.2, unpack the download
for your model to get the `.bin`. Save it in **Downloads** and press *Choose the file…* (or drop it on the window).
The installer checks that it is exactly Panasonic's file; a different or damaged file is refused.

## The installer stopped at "SD loader test"

After the second update the installer checks that the camera runs a test file from the SD card. If that check fails,
the firmware is installed, but the card did not have the file in a state the camera could read (this was seen once,
when a card was taken out of the computer without being ejected). The installer now repairs it by itself: it writes
the file again, checks the card after unmounting and mounting it, ejects it and asks for one more restart. If you see
this and it does not repair, send the log.

## I closed the installer in the middle

Start it again. It looks at the camera first and continues from where the camera really is. If the firmware is
already installed it only finishes the card.

## macOS says the app cannot be opened

The app is not signed by Apple. Double-click **`Fix-macOS.command`** next to it once (it removes the download
quarantine and signs the app on your Mac), or right-click the app and choose *Open*.

## My photos have a strong green, blue or orange cast

Check the camera's **white balance**. A preset such as *Incandescent* left on from an earlier shot makes everything
under daylight or office lights look blue-green, and film looks cannot hide it. Set it to *Auto* and shoot again.

## Still stuck?

Open an issue on [GitHub Issues](https://github.com/frxncyyy/nova/issues) with your camera model, firmware version,
NOVA version and what you see.
