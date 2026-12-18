# Changelog

All notable changes to NOVA are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and NOVA uses
[Semantic Versioning](https://semver.org/). Each release lists the archive's SHA-256 and the
loader API level it requires.

## [Unreleased]

### Fixed
- **NOVA Installer on GX85 / GX7 Mark II**: write the firmware update on the SD card under the detected camera model's
  file name (`GX80_Vxx.bin`, `GX85_Vxx.bin` or `GX7M2Vxx.bin`) for install and Remove NOVA, use Panasonic's official
  download for the detected model first (other body names are accepted as a fallback), and park any of those file
  names at the final card cleanup. Panasonic uses the same image for all three.

## [1.0.0] - 2026-12-02

Initial public release.

Archive: `NOVA-1.0.0.zip`, SHA-256 `844a89cff973cfb0728ef96784239b20aaf9ec9bffdf9740c5217d0f8461cc8c`, loader API level `1`

### Added
- **Film simulations, LUTs & V-Log L**: real-time film looks with fine grain, user `.cube` 3D LUTs (`LUTS\*.CUB`),
  V-Log L, and **Film WB** (`Film WB`, `WB warmth`, `WB tint`) for characteristic per-film linear white-balance shifts
  before the 3D LUT so Auto WB does not wash out warm/tungsten stocks
- **Video & handling**: 4K 24.00p, open gate 4:3 24p, higher 4K bitrates, hidden Full HD qualities, 29:59 recording
  limit removal, Synchro Scan, Lumix-S9-style settings menu with My Menu, touch menu, and exposure/handling features
  ported from the Lumix G9
- **NOVA Installer**: native app for Windows, macOS and Linux – guided first-time installation for firmware 1.2 and 1.3,
  one screen at a time; builds the update files on the user's computer from Panasonic's own file; **Remove NOVA** puts
  Panasonic's firmware back (same version), verified on a Lumix GX80 (region EG) for firmware 1.2 and 1.3
- **NOVA Webcam**: standalone native app (`webcam/`, GPL-2.0) and camera-side 1080p 30 fps virtual HDMI MJPEG mode over
  USB (OBS Virtual Camera on Windows/macOS via `pyvirtualcam`, `v4l2loopback` on Linux, plus local HTTP MJPEG stream;
  verified on real GX80 hardware on firmware 1.2 and 1.3 on Linux and Windows)
- **Dual-firmware SD card packaging** (`CARD=1`: `GX80LDR.BIN` dispatcher + `NOVA12.BIN` + `NOVA13.BIN`), warm-restart
  unhook journal (`src/unhook.h`, `tools/mksites.py`), `nova_card.py` install / verify / status / remove helper, and
  five UI languages (`NOVALANG.BIN`: English, Italian, German, French, Spanish)
- **Quick calibration backup** (~2 s instead of a slow word-by-word read), safe card flush/re-mount/verify/eject flow,
  automatic repair of the SD loader test file, bundled Python and libusb inside the installer engine, and published
  project signing key
- Documentation and website (`docs/webcam.md`, `docs/region-unlock.md`, `developer/INSTALLER.md`,
  `tools/release/build_installers.py`, `tools/release/build_webcam.py`, `site/`)
