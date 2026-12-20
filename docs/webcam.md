# NOVA Webcam

[Home](../README.md) · [First-time installation](installation-first-time.md) · [Using NOVA](using-nova.md) · [Features](features.md) · **Webcam** · [Languages](languages.md) · [Troubleshooting](troubleshooting.md)

Turn your Lumix DMC-GX80 / GX85 / GX7 Mark II running NOVA into a **1920×1080, 30 fps USB webcam** using only the
camera's USB cable – no HDMI cable and no capture card needed.

**Tested on hardware:** I tested this on my **Lumix GX80 (region EG)** with firmware **1.2** on **Linux** and
**Windows**, and with firmware **1.3** on **Linux** (1080p 30 fps, low latency, direct OBS Virtual Camera on Windows).
The **macOS** package is built from the same sources, though I haven't been able to test it on a Mac yet.

---

## How it works

When you press **Start** in the **NOVA Webcam** app:

1. NOVA switches the camera into a virtual 1080p HDMI output (from the camera's 4K live-view sensor readout) and
   encodes each frame with the camera's own hardware JPEG encoder.
2. The computer reads the frames over the USB cable and feeds them straight into a virtual webcam on your PC –
   **OBS Virtual Camera** on Windows and macOS, **`v4l2loopback`** on Linux – plus a local MJPEG stream at
   `http://127.0.0.1:8080/` (the default port; if 8080 is busy, the app uses the next free port up to 8089 and
   shows the actual address). Untick **Virtual camera** in the app if you only want the HTTP stream.
3. When you press **Stop** (or close the app, or unplug the cable), NOVA reverts the virtual HDMI output and leaves the
   camera normal again.

## Before you start (camera checklist)

- **USB service interface enabled (`04da:2370`) – region unlock strongly recommended:** Panasonic only exposes the
  `04da:2370` USB interface when the camera is either **[region-unlocked](region-unlock.md)** (strongly recommended:
  you do it once and the camera then connects on every normal power-on, plus PAL bodies gain 30p/60p for full 30 fps
  webcam streaming) **or** started in **temporary service mode** (camera off, mode dial on **P**, hold **PLAYBACK +
  AF/AE LOCK + RIGHT arrow** while switching on).
- **NOVA running** on the camera, in a normal **recording mode** (plain live view – not playback or the camera menus).
- **HDMI cable unplugged.**
- **Video Rec Quality set to 30p or 60p** (for example **4K 30p** or **FHD 60p**).
  *Important:* if the camera's *Rec Quality* is set to a **24p** mode (such as 4K 24p), the camera runs its 4K live-view
  sensor readout at **24 fps** instead of 30 fps. On a PAL camera that has not been region-unlocked, 25p/50p modes run
  at 25 fps.
- **USB cable connected** between the camera and the computer.
- For smoother motion indoors, avoid very slow shutter speeds (for example `1/60s` or faster in `S` or `M` reduces
  motion blur).

---

## Setup by operating system

### Windows 10 / 11

1. **USB driver (once per PC):** Windows needs the **WinUSB** driver on the camera's service device (`04DA 2370`). If
   you already prepared your camera on this PC with the NOVA Installer, this is already done. Otherwise install
   [Zadig](https://zadig.akeo.ie/), switch the camera on (region-unlocked, or in temporary service mode with **PLAYBACK
   + AF/AE LOCK + RIGHT** held at power-on) with NOVA running and the USB cable connected, choose
   *Options > List All Devices*, select **`04DA 2370`**, choose **WinUSB**, and click *Install Driver* (only for that
   device).
2. **Virtual camera driver (once per PC):** Install [OBS Studio](https://obsproject.com/download). Open OBS once, click
   **Start Virtual Camera**, then **Stop Virtual Camera**, and **close OBS**.
3. **Stream:** Unpack `NOVA-Webcam-<version>-windows-x64.zip` and double-click **`NOVA-Webcam.exe`** (if SmartScreen
   warns about an unknown publisher, choose *More info > Run anyway*).
4. **Keep OBS closed** and press **Start** in NOVA Webcam.
5. In **Zoom, Google Meet, Discord, Microsoft Teams, Windows Camera**, etc., select **`OBS Virtual Camera`**.

> [!IMPORTANT]
> **Do not open OBS and click "Start Virtual Camera" while NOVA Webcam is running.** NOVA Webcam drives
> `OBS Virtual Camera` directly. Both cannot own the virtual camera at the same time.

### macOS

*(I haven't been able to test the Mac build on a Mac yet.)*

1. **No USB driver needed:** macOS accesses the camera's USB interface directly.
2. **Virtual camera driver (once per Mac):** Install [OBS Studio](https://obsproject.com/download) (version 30 or newer).
   Open OBS once, click **Start Virtual Camera**, allow the OBS camera extension in **System Settings**
   (*Privacy & Security* or *General > Login Items & Extensions*), then click **Stop Virtual Camera** and **close OBS**.
3. Unpack `NOVA-Webcam-<version>-macos-arm64.zip` (Apple Silicon) or `…-macos-x64.zip` (Intel) and double-click
   **`Fix-macOS.command`** once (clears macOS download quarantine and signs the app locally).
4. Open **`NOVA Webcam.app`**, keep OBS closed, press **Start**, and choose **`OBS Virtual Camera`** in your video app.

### Linux

1. **USB permission (once per PC):** install the udev rule `engine/udev/60-gx80-service.rules` (if you already clicked
   *Allow* in the NOVA Installer, this is already done):
   ```bash
   sudo cp engine/udev/60-gx80-service.rules /etc/udev/rules.d/
   sudo udevadm control --reload-rules && sudo udevadm trigger
   ```
   Then unplug and replug the camera.
2. **Virtual webcam (`v4l2loopback`):** install and load `v4l2loopback`:
   - Arch / Manjaro: `sudo pacman -S v4l2loopback-dkms linux-headers`
   - Debian / Ubuntu / Mint: `sudo apt install v4l2loopback-dkms linux-headers-$(uname -r)`
   - Fedora (RPM Fusion free): `sudo dnf install akmod-v4l2loopback v4l2loopback`

   Load the virtual webcam:
   ```bash
   sudo modprobe v4l2loopback devices=1 video_nr=10 card_label="GX80 Webcam" exclusive_caps=1
   ```
   (The *Set up* button inside NOVA Webcam also gives the copy-paste commands to load it automatically at boot.)
3. Unpack `NOVA-Webcam-<version>-linux-x64.tar.gz`, run **`./NOVA-Webcam`**, press **Start**, and choose
   **`GX80 Webcam`** in Zoom, Meet, Discord, OBS, etc.

---

## Using the HTTP stream (optional / Route B)

Whenever NOVA Webcam is running, it also serves the live 1080p MJPEG stream locally at:

```
http://127.0.0.1:8080/
```

This is the default address. If port 8080 is already in use, NOVA Webcam uses the next free port (8081 to 8089) and
shows the actual address in the window and in *Set up*.

This is useful if you want to pull the camera into **OBS Studio** to add overlays or colour grading (using OBS's own
Virtual Camera afterwards):

- In NOVA Webcam, untick **Virtual camera** before you press Start, so NOVA Webcam does not open a virtual camera
  itself. (Do not run both virtual cameras at the same time.)
- In OBS: *Sources > + > Media Source* → untick *Local File*, **Input:** `http://127.0.0.1:8080/` (or the address
  shown in NOVA Webcam), **Input Format:** `mpjpeg`.
- With `ffplay`, pass `-vf setpts=0` so FFmpeg does not pace the stream at its default 25 fps:
  ```bash
  ffplay -fflags nobuffer -flags low_delay -analyzeduration 0 -probesize 32 -vf setpts=0 -f mpjpeg http://127.0.0.1:8080/
  ```
- Note: opening `http://127.0.0.1:8080/` directly in a web browser works as a quick check, but browsers decode 1080p
  `multipart/x-mixed-replace` on the CPU and can use significant resources over long sessions. Use the virtual camera
  or a video player for daily use.

## Camera HUD *(experimental)*

The **Camera HUD (experimental)** checkbox overlays the camera's own on-screen display on top of the webcam picture.
The checkbox turns the overlay on or off directly for the app.

- Off by default.
- Still experimental: reading the camera's OSD buffer can occasionally stall the webcam stream on some runs. Leave it
  **off** for long calls and meetings.

## Pauses, menus and battery

- If you open the camera's menu, enter playback, or start recording to the SD card while streaming, NOVA pauses new
  frames (NOVA Webcam repeats the last frame) and resumes automatically when you return to live view.
- If the USB cable is unplugged or the computer closes unexpectedly, the camera's 10-second keep-alive watchdog stops
  the stream and reverts the virtual HDMI output automatically.
- For long sessions, a dummy battery (DC coupler) is recommended.

## Licence

**NOVA Webcam** is licensed under the **GNU General Public License v2.0** (`webcam/licenses/LICENSE.txt`) because the
Windows and macOS packages bundle `pyvirtualcam` (GPL-2.0). NOVA itself and the NOVA Installer remain under the
project's **MIT + Commons Clause** licence ([LICENSE](../LICENSE)).
