# Releasing NOVA (maintainer checklist)

Version numbers follow semantic versioning: `MAJOR.MINOR.PATCH`, with pre-releases like `0.9.0-dev`
or `1.0.0-rc.1`. Raise `--api-level` whenever the payload needs a newer loader on the camera
(the integer `loader_api_level` in `NOVA-MANIFEST.json`), and mention it in the changelog.

## 1. Build
- [ ] Clean build of the firmware (`cd developer && VERSION=X.Y.Z CARD=1 ./build.sh`): `developer/out/GX80LDR_nova.BIN`
      (and `NOVA.BIN`), and `developer/out/card/GX80LDR.BIN` (dispatcher) + `NOVA12.BIN` + `NOVA13.BIN`.
      `build.sh` does **not** make the card data files.
- [ ] Put the card data files in `developer/out/`: `NOVALUTS.BIN`, `THEME2UI.BIN` and `THEMEDCW.BIN` are
      ready-made files shipped in the release archive (there is no build step for them in this repository; see
      [DEVELOPERS.md §7](../../developer/DEVELOPERS.md#7-card-data-files)). Build `NOVALANG.BIN` from the
      translations with `python3 gen/mklang.py` (optional; it is shipped only when present).
- [ ] Test the build on a real camera: cold start, hold-MENU NOVA menu, S9 menu, a LUT from `LUTS\`,
      4K 24.00p and open-gate recording on a V60 card, webcam mode, DISP-at-power-on skip,
      start with the card removed (stock).
- [ ] Update with an existing `NOVA.CFG` from the previous release: settings still load.

## 2. Tests
- [ ] `cd tools/release && python3 -m unittest discover -s . -t .` passes.

## 3. Package
- [ ] Update `CHANGELOG.md` (move items from Unreleased, set the date, api level).
- [ ] Build the archive (fixed build date makes it reproducible):
      ```
      cd tools/release
      python3 make_release.py ../../developer/out ../../developer/out/card \
          --version X.Y.Z --api-level N --build-date YYYY-MM-DDTHH:MM:SSZ --out out
      ```
      `--include-luts` ships every `LUTS/*.CUB` file found in the build folders passed on the command line
      (for example `developer/out/LUTS`); it does not select a sample subset, and the build fails when no
      `LUTS/*.CUB` file exists. `--extra FILE` adds one card-root
      file (repeatable); extra names must be 8.3 names and must not collide with reserved names such as `LUTS`
      or `GX80HOLD`.
- [ ] Note the printed SHA-256 (also in `out/NOVA-X.Y.Z.zip.sha256`).
- [ ] Rebuild once more with the same arguments and confirm the identical SHA-256.
- [ ] `python3 nova_card.py verify out/NOVA-X.Y.Z.zip`
- [ ] `python3 nova_card.py install out/NOVA-X.Y.Z.zip <real card>`, then `status`, then boot the camera.
- [ ] Unpack the zip by hand onto a second card and boot it (the manual path must work too).

## 4. Tag
- [ ] Commit the changelog; tag `vX.Y.Z` (signed tag if possible) on the commit the build came from.
- [ ] Record the tag, the build command and the SHA-256 in the release notes.

## 5. Publish
- [ ] Bump `__version__` in `installer/gx80inst/__init__.py` and `webcam/engine/gx80webcam/__init__.py` to `X.Y.Z`.
      Do this before building: both build scripts reject a `--version` that does not match the engine version.
- [ ] Build and publish the installers that carry this release: [developer/INSTALLER.md §15](../../developer/INSTALLER.md#15-releasing-the-installers) (four archives + `SHA256SUMS`).
- [ ] Build the NOVA Webcam packages with the same version: `python3 tools/release/build_webcam.py --version X.Y.Z`;
      check `sha256sum -c SHA256SUMS-webcam` in `tools/release/out/installers/`; upload the four
      `NOVA-Webcam-X.Y.Z-*` archives and `SHA256SUMS-webcam` to the release.
- [ ] Upload `NOVA-X.Y.Z.zip`, `NOVA-X.Y.Z.zip.sha256`, `nova_card.py` and `README.md`.
- [ ] Put the SHA-256 in the release notes and the changelog, so users can compare it.
- [ ] Announce; link `docs/installation-first-time.md` for new users.
