# SPDX-License-Identifier: GPL-2.0-only
"""User-facing texts: setup guides per OS and friendly explanations of engine errors."""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass

from . import paths

STREAM_HOST, STREAM_PORT = "127.0.0.1", 8080
OBS_URL = "https://obsproject.com/download"
ZADIG_URL = "https://zadig.akeo.ie/"
MODPROBE = 'sudo modprobe v4l2loopback devices=1 video_nr=10 card_label="GX80 Webcam" exclusive_caps=1'


def stream_url(port: int = STREAM_PORT) -> str:
    return "http://%s:%d/" % (STREAM_HOST, port)


def os_name(platform: str | None = None) -> str:
    p = platform or sys.platform
    return "windows" if p == "win32" else "macos" if p == "darwin" else "linux"


# ------------------------------------------------------------------------------------------- Linux
INSTALL_CMDS = {
    "arch": "sudo pacman -S v4l2loopback-dkms linux-headers",
    "debian": 'sudo apt install v4l2loopback-dkms linux-headers-$(uname -r)',
    "fedora": "sudo dnf install akmod-v4l2loopback v4l2loopback   # needs the RPM Fusion 'free' repository; reboot after",
}
PERSIST_CMDS = (
    "echo v4l2loopback | sudo tee /etc/modules-load.d/v4l2loopback.conf\n"
    "echo 'options v4l2loopback devices=1 video_nr=10 card_label=\"GX80 Webcam\" exclusive_caps=1' "
    "| sudo tee /etc/modprobe.d/v4l2loopback.conf"
)


def v4l2loopback_help(distro: str = "other", module_loaded: bool = False) -> str:
    order = [distro] + [d for d in ("arch", "debian", "fedora") if d != distro]
    lines = ["Linux shows the GX80 to other apps through the v4l2loopback kernel module (a virtual webcam)."]
    if module_loaded:
        lines += ["", "v4l2loopback is loaded, but no loopback video device was found. Reload it:",
                  "  sudo modprobe -r v4l2loopback", "  " + MODPROBE]
    else:
        lines += ["", "1. Install it (once):"]
        names = {"arch": "Arch / Manjaro", "debian": "Debian / Ubuntu / Mint", "fedora": "Fedora"}
        for d in order:
            if d in INSTALL_CMDS:
                lines.append("   %-22s %s" % (names[d] + ":", INSTALL_CMDS[d]))
        lines += ["   (Secure Boot: the DKMS module may have to be signed/enrolled; see your distribution's docs.)",
                  "", "2. Load it (after every reboot, unless you do step 3):", "   " + MODPROBE]
    lines += ["", "3. Optional - load it automatically at boot:", "   " + PERSIST_CMDS.replace("\n", "\n   "),
              "", "Then press Start again. The webcam is called \"GX80 Webcam\" in Zoom, Meet, OBS, ..."]
    return "\n".join(lines)


def udev_help() -> str:
    rule = paths.udev_rule()
    if rule:
        src, note = str(rule), ""
    else:                                                 # dev copy without engine/udev: keep the command copyable
        src = "/path/to/60-gx80-service.rules"
        note = "The file 60-gx80-service.rules is in the NOVA Installer folder (engine/udev).\n"
    return ("Linux needs a udev rule so that you may use the camera's USB connection (04da:2370) without root.\n"
            "The NOVA Installer offers it the first time you run it (button Allow). To add it by hand:\n"
            + note +
            "  sudo cp '%s' /etc/udev/rules.d/\n"
            "  sudo udevadm control --reload-rules && sudo udevadm trigger\n"
            "Then unplug and replug the camera." % src)


# ------------------------------------------------------------------------------------------- Windows / macOS
def zadig_help() -> str:
    return ("Windows needs the WinUSB driver for the camera's service connection (once per PC):\n"
            "  install Zadig (zadig.akeo.ie), switch the camera on with NOVA running and connect it,\n"
            "  Options > List All Devices, pick the device with ID 04DA 2370, choose WinUSB, Install Driver.\n"
            "Only for that device. Details: 'Windows 10 / 11' in the NOVA Webcam guide (docs/webcam.md).")


def obs_help(platform: str | None = None, have_pyvirtualcam: bool = False, port: int = STREAM_PORT) -> str:
    osn = os_name(platform)
    url = stream_url(port)
    direct = ["Route A - direct (simplest):",
              "  1. Install OBS Studio%s from obsproject.com." % (" 30 or newer" if osn == "macos" else ""),
              "  2. Start OBS once, click 'Start Virtual Camera', then 'Stop Virtual Camera', close OBS.",
              ]
    if osn == "macos":
        direct.append("     macOS asks to allow the OBS camera extension: allow it in System Settings\n"
                      "     (Privacy & Security, or General > Login Items & Extensions).")
    direct += ["  3. Keep OBS CLOSED and press Start here. NOVA Webcam drives 'OBS Virtual Camera' directly.",
               "  4. In Zoom, Meet, Discord, Teams or Windows Camera, choose 'OBS Virtual Camera'.",
               "  (Do not click 'Start Virtual Camera' inside OBS while NOVA Webcam is running - both use the same virtual camera.)"]
    if not have_pyvirtualcam:
        direct.insert(1, "  (Not available in this copy: the optional 'pyvirtualcam' package is missing.)")
    via = ["Route B - through OBS (lets you add overlays):",
           "  1. In NOVA Webcam, untick 'Virtual camera', then press Start here. The picture is served at %s" % url,
           "  2. In OBS: Sources > + > Media Source, untick 'Local File', Input: %s," % url,
           "     Input Format: mpjpeg  (or: Browser Source with that URL, 1280x720).",
           "  3. Click 'Start Virtual Camera' in OBS. Apps then see 'OBS Virtual Camera'.",
           "  (Do not run route A and route B at the same time.)"]
    return "\n".join(direct + [""] + via)


def setup_guide(platform: str | None = None, distro: str = "other", loopback_loaded: bool = False,
                have_pyvirtualcam: bool = False, port: int = STREAM_PORT) -> str:
    osn = os_name(platform)
    head = ("GX80 Webcam turns the camera into a webcam. Before you start: the camera runs NOVA, is in\n"
            "recording mode and is connected with its USB cable.\n")
    if osn == "linux":
        body = [v4l2loopback_help(distro, loopback_loaded), "", udev_help(), "",
                "Without v4l2loopback the picture is still available at %s (OBS Media Source / browser)."
                % stream_url(port)]
    elif osn == "windows":
        body = [zadig_help(), "", obs_help(platform, have_pyvirtualcam, port)]
    else:
        body = ["macOS opens the camera's USB connection directly; no driver is needed.", "",
                obs_help(platform, have_pyvirtualcam, port)]
    tail = ["", "Tips: set the camera's video Rec Quality to a 30p or 60p mode (e.g. 4K 30p or FHD 60p) for a steady 30 fps\n"
            "(24p modes run the live view at 24 fps). If the camera refuses the stream: plain live view (not playback or the\n"
            "menus), HDMI cable unplugged."]
    return head + "\n" + "\n".join(body + tail)


# ------------------------------------------------------------------------------------------- engine errors
@dataclass
class Problem:
    kind: str                  # refused | not_found | no_permission | claim | no_libusb | no_nova | no_ack | no_frame | cam_stopped | lost | other
    title: str
    text: str
    offer_res: str | None = None    # a resolution the user could retry with (none since b25: the webcam is 1080p only)


def explain(exc: BaseException, res: str = "", fallback_res: str | None = None, platform: str | None = None,
            usb_state: str = "unknown", during_stream: bool = False) -> Problem:
    """Turn an exception from gx80cam (UsbError, SystemExit, OSError, ...) into a friendly Problem."""
    osn = os_name(platform)
    msg = str(exc.code if isinstance(exc, SystemExit) and exc.code is not None else exc)
    low = msg.lower()
    if "refused start" in low:
        offer = fallback_res if fallback_res and res and res != fallback_res else None
        if re.search(r"error -(?:1|2)\b", low):       # UCAM_E_STATE (-1) / UCAM_E_BUSY (-2) after the start retries
            return Problem("refused", "The camera is busy",
                           "The camera is still busy (%s).\nWait a moment, close the NOVA menu and the camera's Wi-Fi live "
                           "view if it is on, then press Start again." % msg, offer)
        txt = ("The camera did not accept %s (%s).\n"
               "It needs the current NOVA release, plain live view in a recording mode (not playback or the menus) and no "
               "HDMI cable." % (res or "the stream", msg))
        if offer:
            txt += "\nTry %s - it always works." % offer
        return Problem("refused", "The camera refused this resolution", txt, offer)
    if isinstance(exc, OSError) and ("usb" in low or "libusb" in low or "cannot load" in low):
        txt = "The USB library (libusb-1.0) could not be loaded: %s\n" % msg
        txt += {"linux": "Install it: Arch 'sudo pacman -S libusb', Debian/Ubuntu 'sudo apt install libusb-1.0-0'.",
                "windows": "Use the packaged GX80 Webcam app, or 'pip install libusb-package' next to Python.",
                "macos": "Use the packaged GX80 Webcam app, or 'pip install libusb-package' (or 'brew install libusb')."}[osn]
        return Problem("no_libusb", "USB library missing", txt)
    if "not found (or no permission" in low:
        if osn == "linux" and usb_state == "no_permission":
            return Problem("no_permission", "No permission for the camera's USB port", udev_help())
        base = ("The camera was not found on USB. Check: camera switched on, NOVA running, recording mode,\n"
                "USB cable connected (try another port/cable).")
        if osn == "windows":
            return Problem("not_found", "Camera not found (driver?)", base + "\n\n" + zadig_help())
        if osn == "linux":
            return Problem("not_found", "Camera not found", base + "\n\nIf it is connected: " + udev_help())
        return Problem("not_found", "Camera not found", base)
    if "claim_interface" in low:
        txt = ("Another program is using the camera's USB connection (the NOVA installer, a monitor tool,\n"
               "or a second copy of this app). Close it and press Start again.")
        if osn == "windows":
            txt += "\n\nIf nothing else is running, the driver may be wrong:\n" + zadig_help()
        return Problem("claim", "Camera is busy", txt)
    if "usbcam header not found" in low:
        return Problem("no_nova", "NOVA webcam module not running",
                       "The camera answers, but NOVA's webcam module is not active.\n"
                       "Start NOVA on the camera (with the webcam feature) and press Start again.")
    if "did not acknowledge" in low:
        return Problem("no_ack", "The camera did not respond",
                       "NOVA did not answer the start command. Put the camera in recording mode with live view\n"
                       "on the screen, wait a few seconds and press Start again.")
    if "the webcam needs nova" in low:
        return Problem("no_nova", "NOVA on the card is too old",
                       "This version of NOVA Webcam needs a newer NOVA on the card.\n"
                       "Update NOVA on the SD card to the current release, then press Start again.")
    if "no frame for" in low or " frame (state" in low:
        return Problem("no_frame", "The camera gave no picture",
                       "The camera is connected, but it did not send a picture. Check that the camera is in recording\n"
                       "mode with live view on the screen (not playback, a menu or a recording), and unplug HDMI.\n"
                       "Then press Start again.\nDetails: %s" % msg)
    if "camera stopped the stream" in low:
        m = re.search(r"error (-?\d+)", low)
        code = int(m.group(1)) if m else None
        hints = {
            -4: ("The camera is not in recording mode",
                 "Put the camera in recording mode with live view on the screen, then press Start again."),
            -5: ("The camera is not in plain live view",
                 "Close the camera menu or playback view, go back to plain live view in recording mode, then press Start again."),
            -7: ("The camera stopped sending frames",
                 "The camera is on, but it sent no frame. Press Start again. If it happens again, reconnect the USB cable."),
            -8: ("The camera did not switch to HD output",
                 "The HDMI output did not become HD. Press Start again. If it happens again, unplug HDMI and use plain live view."),
            -9: ("The HDMI output changed",
                 "The HDMI output changed or was unplugged during the stream. Plug the cable back in (or leave it\n"
                 "unplugged), then press Start again."),
            -10: ("The camera left the webcam mode",
                  "You opened the camera's menu, playback or changed the mode dial. Close it and press Start again."),
            -11: ("The camera stopped the stream", "The PC stopped answering the camera. Press Start again."),
            -12: ("The camera could not keep up",
                  "Encoding was too slow, so the camera stopped before it could hang. Press Start again."),
        }
        if code in hints:
            return Problem("cam_stopped", hints[code][0], hints[code][1])
        return Problem("cam_stopped", "The camera stopped the stream",
                       "The camera stopped the stream (%s).\nPress Start again." % msg)
    if during_stream:
        return Problem("lost", "Connection to the camera lost",
                       "The stream stopped: %s\nCheck the cable and that the camera is still on, then press Start." % msg)
    return Problem("other", "Could not start", msg)
