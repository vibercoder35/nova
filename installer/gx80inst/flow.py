"""The guided installation. Everything is detected automatically; the user only does physical things (cable,
battery, card, buttons) and confirms each irreversible step once. Read-only checks before and after every step.
--dry-run walks the same steps against a simulated camera and changes nothing anywhere."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Callable, Optional

from . import (EXIT_ABORTED, EXIT_OK, EXIT_REFUSED, EXIT_START, EXIT_VERIFY, EXIT_WRITE, InstallerError, paths)
from . import card as cardmod
from .camera import CameraNotFound, CameraSetupError
from .package import atomic_write_bytes, check_project_key, package_path, verify_package
from .state import Progress
from .targets import CameraFacts, Decision, Targets, decide, h, parse_identity

DISCLAIMER = [
    "Unofficial community project. No warranty. Not made or supported by Panasonic.",
    "The camera's firmware will be replaced. If the camera loses power while it writes",
    "its firmware, it may never start again, and no repair method is known.",
]

CONNECT = ("Connect the camera to this computer with its USB cable (straight into the computer, not a hub). "
           "Turn the mode dial to P. Switch the camera on.")
SERVICE_START = ("The camera was not found. Switch the camera OFF. Then hold down these three buttons together: "
                 "PLAYBACK, AF/AE LOCK and the RIGHT arrow, and switch the camera ON while holding them. "
                 "Let go when the screen comes on.")

SERVICE_ACTIONS = ["Switch the camera off.",
                   "Hold down PLAYBACK, AF/AE LOCK and the RIGHT arrow together.",
                   "Switch the camera on while holding them, and let go when the screen comes on."]

STATE_TEXT = {"stock": "Panasonic firmware, nothing installed yet",
              "keyed": "first update done, second update still to do",
              "installed": "project firmware installed",
              "unknown": "changed in a way the installer does not know"}
CALIBRATION_BYTES = 49152


def _calibration_backup_ok(data: bytes) -> bool:
    """A complete, non-empty settings-area copy with the camera's identity block."""
    if len(data) != CALIBRATION_BYTES or len(set(data)) < 3:
        return False
    man, model = parse_identity(data[0xBD40:0xBD70])
    return man == "Panasonic" and bool(model)


def describe(ui, d: Decision, facts: Optional[CameraFacts]) -> None:
    ui.title("Camera check (nothing is changed)")
    for n in d.notes:
        ui.say("  " + n)
    if d.state != "n/a":
        ui.say(f"  firmware: {STATE_TEXT[d.state]}")
    if d.loader_ok is not None:
        ui.say("  SD loader test: " + ("passed" if d.loader_ok else "FAILED"))
    if d.unrestricted is not None:
        ui.say("  regional video restrictions: " + ("none (like the developer's camera)" if d.unrestricted
                                                    else "active (optional removal: REGION-UNLOCK.md)"))
    for r in d.reasons:
        ui.say("  PROBLEM: " + r)
    ui.say("Result: " + ("OK" if d.supported else "this camera cannot be used"))


class Flow:
    def __init__(self, t: Targets, ui, cam, runner, dry_run: bool = False, route: Optional[str] = None,
                 card: Optional[str] = None, nova_zip: Optional[str] = None, skip_backup: bool = False,
                 card_finder: Optional[Callable] = None, ram_key_fn: Optional[Callable] = None, demo: bool = False,
                 mode: Optional[str] = None):
        self.t, self.ui, self.cam, self.runner = t, ui, cam, runner
        self.dry_run = dry_run
        self.demo = demo          # simulated camera and card, real screens and questions (never writes)
        self.mode = mode          # None = ask; "install" or "uninstall" to force
        self.route_name = route
        self.card = Path(card) if card else None
        self.nova_zip = Path(nova_zip) if nova_zip else None
        self.skip_backup = skip_backup
        self.card_finder = card_finder or cardmod.find_cards_mounting
        self.ram_key_fn = ram_key_fn
        self.last_facts: Optional[CameraFacts] = None
        self.progress = Progress() if not (dry_run or demo) else None
        self.serial = "camera"
        self.step_no = 0
        self.steps_total = 0
        self.phase_names = ["Connect", "Back up", "Update 1", "Update 2", "Finish"]   # shown by the native app
        self.next_steps: list = []
        self.card_ejected = False          # the last card step flushed, re-checked and ejected the card
        self.loader_repair = False         # the camera's SD loader test has not passed yet: repair the card, test again
        self.result_line = ""
        self.pending_key_problem = None
        self._official_paths: dict[str, Path] = {}
        self._sim_target: Optional[str] = None      # dry-run + real camera: state after a simulated update

    # ------------------------------------------------------------ prompt helpers (automatic in dry-run)
    def _pause(self, msg: str) -> str:
        if self.dry_run:
            self.ui.say(f"  [dry-run] would wait: {msg}")
            return ""
        return self.ui.wait(msg) if hasattr(self.ui, "wait") else self.ui.ask_text(msg + " Then press Enter.")

    def _confirm(self, word: str, what: str, if_fails: str) -> None:
        """The one confirmation of an irreversible step: what happens, what to do if it fails, type a word."""
        self.ui.say(f"If it fails: {if_fails}")
        if self.dry_run:
            self.ui.say(f"  [dry-run] would ask you to type {word} to {what}")
            return
        self.ui.require_word(word, what)

    def _yes(self, prompt: str, default: bool = True) -> bool:
        if self.dry_run:
            self.ui.say(f"  [dry-run] would ask: {prompt} (assuming {'yes' if default else 'no'})")
            return default
        return self.ui.ask_yes(prompt, default)

    # ------------------------------------------------------------ guided screens (native app only)
    def _modern(self) -> bool:
        """True with the native app (its UI has `screen`); the text installer and every dry-run keep the text prompts."""
        return (not self.dry_run) and hasattr(self.ui, "screen")

    def _screen(self, legacy, **kw):
        if not self._modern():
            return legacy()
        return self.ui.screen(**kw)

    def _working(self, headline: str, text: str = "") -> None:
        if self._modern() and hasattr(self.ui, "working"):
            self.ui.working(headline, text)

    def _phase(self, index: int) -> None:
        if self._modern() and hasattr(self.ui, "phases"):
            self.ui.phases(self.phase_names, index)

    def _last_phase(self) -> int:
        return len(self.phase_names) - 1

    def _step(self, title: str, phase: Optional[int] = None) -> None:
        self.step_no += 1
        n = f" of {self.steps_total}" if self.steps_total else ""
        self.ui.title(f"Step {self.step_no}{n}: {title}")
        if phase is not None:
            self._phase(phase)
        self._save(title)

    def _save(self, step: str, done: bool = False) -> None:
        if self.progress is not None:
            try:
                self.progress.save(self.serial, step, done=done)
            except (OSError, TypeError, ValueError):
                pass

    # ------------------------------------------------------------ check
    @staticmethod
    def _serial_id(raw) -> Optional[str]:
        """A safe backup-folder name from the USB serial; None for empty values and error text such as '<...>'."""
        if not isinstance(raw, str):
            return None
        s = raw.strip()
        if not s or (s.startswith("<") and s.endswith(">")):
            return None
        s = "".join(c for c in s if c.isalnum())[:32]
        return s or None

    @staticmethod
    def _fallback_serial(model: Optional[str]) -> str:
        """A fresh per-run folder name when the camera gives no usable serial. Two cameras without a serial
        must never share a backup folder: an old folder could hold the calibration of another camera."""
        base = "".join(c for c in (model or "") if c.isalnum())[:20] or "camera"
        return base + secrets.token_hex(4).upper()

    def _overlay_simulated_state(self, facts: CameraFacts) -> None:
        """dry-run --real-camera: after a simulated update the real camera keeps its old state, so show the
        post-update blocks/loader status for the following checks (the initial read stays real)."""
        target = self._sim_target
        if not target or not self.dry_run:
            return
        prof = self.t.profile(facts.version_word) if facts.version_word is not None else None
        if prof is None:
            return
        b = prof["blocks"]
        facts.blocks["key"] = b["key"]["custom"] if target in ("keyed", "installed") else b["key"]["official"]
        loader = target == "installed"
        facts.blocks["hook"] = b["hook"]["loader" if loader else "official"]
        facts.blocks["ldr"] = b["ldr"]["loader" if loader else "official"]
        if loader:
            e = prof["test_payload"]["expect"]
            facts.loader_status = (e["open_rc"], e["bytes_read"], h(e["ret"]), e["min_tries"], h(e["cell"]))

    def check(self, quiet: bool = False) -> Decision:
        facts = self.cam.facts()
        self._overlay_simulated_state(facts)
        self.last_facts = facts
        strings = facts.usb_strings if isinstance(facts.usb_strings, dict) else {}
        d = decide(self.t, facts)
        serial = self._serial_id(strings.get("serial"))
        if serial:
            self.serial = serial
        elif self.serial == "camera":          # no readable serial: one fresh folder per run, kept for this run
            self.serial = self._fallback_serial(d.model)
        self.ui.log("facts: " + json.dumps({k: (v.hex() if isinstance(v, bytes) else v)
                                            for k, v in facts.__dict__.items()}, default=str))
        if not quiet:
            describe(self.ui, d, facts)
        if d.supported and self._modern() and hasattr(self.ui, "facts"):
            self.ui.facts([("Camera", d.model), ("Firmware", d.profile["label"] if d.profile else "?"),
                           ("Region", d.area_name), ("Battery", "full" if d.battery_ok else "not full")])
        return d

    @staticmethod
    def _same_camera_target(d: Decision, prof: dict) -> bool:
        """True only when the reconnected camera still has the same firmware profile and model card name."""
        return (d.profile is not None and d.profile["id"] == prof["id"]
                and d.profile["card_name"] == prof["card_name"])

    def _connect_and_check(self, first: bool = False, screen: Optional[dict] = None) -> Decision:
        if self._modern() and screen:
            self.ui.screen(**screen)
        else:
            self.ui.say(CONNECT if first else "Connect the camera with the USB cable and switch it on.")
            self._pause("When the camera is on,")
        tries = 0
        while True:
            try:
                self._working("Checking your camera…", "Reading its model, firmware and battery. Nothing is changed.")
                return self.check()
            except InstallerError as e:
                if e.code != EXIT_START or isinstance(e, CameraSetupError):
                    raise
                tries += 1
                self.ui.say(str(e).split("\n  (detail")[0])
                notfound = isinstance(e, CameraNotFound)
                if tries == 1 and notfound:
                    self.ui.say(SERVICE_START)
                if self.dry_run or tries > 5:
                    raise
                if self._modern():
                    r = self.ui.screen(
                        key="notfound", icon="alert", style="warn", headline="We can't reach the camera",
                        text=("The computer does not see the camera." if notfound else
                              str(e).split("\n  (detail")[0]),
                        actions=SERVICE_ACTIONS if notfound else
                        ["Unplug the USB cable and plug it in again.", "Switch the camera off and on."],
                        button="Try again", secondary="Stop")
                    if r != "primary":
                        raise
                elif not self.ui.ask_yes("Try again now?", True):
                    raise

    # ------------------------------------------------------------ install
    def route(self, prof: dict) -> list[str]:
        name = self.route_name or prof["default_route"]
        if name not in prof["routes"]:
            raise InstallerError(f"unknown route {name!r}; choose one of {', '.join(prof['routes'])}")
        if name != prof["default_route"]:
            self.ui.warn(f"route '{name}': {prof['routes'][name]['note']}")
        return list(prof["routes"][name]["packages"])

    @staticmethod
    def remaining(prof: dict, route: list[str], state: str) -> list[str]:
        if state == "stock":
            return route
        if state == "keyed":
            keyed_idx = [i for i, p in enumerate(route) if prof["packages"][p]["result_state"] == "keyed"]
            return route[keyed_idx[-1] + 1:] if keyed_idx else [p for p in route
                                                                 if prof["packages"][p]["result_state"] == "installed"]
        return []

    def preflight(self, prof: dict, route: list[str]) -> None:
        """Offline: the project packages for this firmware, the test file, the key and the RAM-key tool."""
        if self.nova_zip:
            cardmod.nova_release_matches(prof, self.nova_zip)      # before any card or camera step
        if self.demo:
            self.ui.say("(demo) The project firmware packages would be built from Panasonic's official file now.")
            self.ui.ask_file("(demo) In the real installation the official Panasonic firmware file is needed here. "
                             "Choose any file, or none.", prof["card_name"],
                             prof["official_package"].get("download_site", ""))
            return
        for name in route:
            out = package_path(prof, name)
            bad = not out.is_file()
            if not bad:
                try:
                    verify_package(self.t, prof, name)
                except InstallerError:
                    bad = True
            if bad:
                self.build_missing(prof, name)
            if not self.dry_run or not bad:      # dry-run does not create the rebuilt package file
                verify_package(self.t, prof, name)
        cardmod.test_payload(prof)
        problems = []
        try:
            check_project_key(self.t)
        except InstallerError as e:
            problems.append(str(e))
        if problems:
            self.pending_key_problem = "\n".join(problems)

    def build_missing(self, prof: dict, name: str) -> None:
        """A project package file is missing: build it from Panasonic's official file when possible; otherwise
        say exactly what is missing."""
        from .package import build_package, rebuild_prerequisites
        out = package_path(prof, name)
        if out.is_file():
            try:
                verify_package(self.t, prof, name)
                return                          # already there and valid: nothing to do
            except InstallerError as e:
                self.ui.say(f"The existing firmware file {out.name} failed its check ({e}); building it again.")
                if not self.dry_run:
                    try:
                        out.unlink()
                    except OSError as err:
                        raise InstallerError(f"The damaged firmware file {out.name} cannot be removed ({err}). Fix: "
                                             "delete it by hand, then run the installer again.", EXIT_WRITE) from None
        missing = rebuild_prerequisites()
        if missing:
            raise InstallerError(f"The project firmware file {out.name} for firmware {prof['label']} is missing from "
                                 "this installer folder. Fix: download the complete installer again (it contains "
                                 "this file).", EXIT_START)
        official = self._official_file(prof)
        self._working("Preparing the firmware files…",
                      "Building the update files from Panasonic's firmware. This takes about half a minute.")
        self.ui.say(f"The project firmware file {out.name} is not here yet; building it from Panasonic's official "
                    f"firmware {prof['label']} (about half a minute) ...")
        got = build_package(self.t, prof, name, out, self.runner, self.ui, official)
        if got and got != prof["packages"][name]["sha256"]:
            out.unlink()
            raise InstallerError(f"The rebuilt {out.name} does not match the expected file; it was deleted.",
                                 EXIT_VERIFY)

    def _official_file(self, prof: dict) -> Optional[str]:
        """Where Panasonic's official firmware file is. The resolved path is cached per firmware so a file chosen
        once is reused for every package; a corrupt automatically found file also lets the user choose another."""
        from .package import find_official, official_missing_text
        key = prof.get("id") or prof.get("label") or ""
        cached = self._official_paths.get(key)
        if cached is not None and cached.is_file():
            return str(cached)
        first = None
        try:
            found = find_official(prof)
        except InstallerError as e:
            if e.code not in (EXIT_START, EXIT_VERIFY) or self.dry_run or not hasattr(self.ui, "ask_file"):
                raise
            first = e
        else:
            self._official_paths[key] = Path(found)
            return str(found)
        for _ in range(4):
            given = self.ui.ask_file(official_missing_text(prof), prof["card_name"],
                                     prof["official_package"].get("download_site", ""))
            if not given:
                raise first
            try:
                found = find_official(prof, given)
            except InstallerError as e:
                self.ui.warn(str(e))
            else:
                self._official_paths[key] = Path(found)
                return str(found)
        raise first

    def run_wizard(self) -> int:
        """Ask what to do, then install NOVA or remove it (back to Panasonic firmware)."""
        if self.mode == "uninstall":
            return self.uninstall()
        if self.mode == "install":
            return self.install()
        if self._modern():
            r = self.ui.screen(
                key="mode", icon="info", headline="What would you like to do?",
                text="Install NOVA on your camera, or remove it and put Panasonic's firmware back.",
                button="Install NOVA", secondary="Remove NOVA (back to Panasonic firmware)")
            return self.uninstall() if r == "secondary" else self.install()
        if not self.dry_run and self.ui.ask_yes("Remove NOVA and go back to Panasonic firmware? "
                                                "(No = install NOVA)", False):
            return self.uninstall()
        return self.install()

    # --------------------------------------------------------------- remove NOVA / back to stock
    UNINSTALL_DISCLAIMER = [
        "This removes NOVA and puts Panasonic's own firmware back. Unofficial community project, no warranty.",
        "The camera rewrites its firmware once. If it loses power while it writes, it may never start again,",
        "and no repair method is known. Keep a fully charged battery in and do not touch anything until it",
        "has restarted by itself.",
    ]

    def uninstall(self) -> int:
        if self._modern():
            r = self.ui.screen(
                key="uninstall-risk", icon="alert", style="warn", headline="Remove NOVA",
                text=" ".join(self.UNINSTALL_DISCLAIMER), button="I understand, continue", secondary="Cancel",
                checkbox="My camera battery is fully charged, and I accept the risk.")
            if r != "primary":
                raise InstallerError("Stopped at your request. Nothing more was done.", EXIT_ABORTED)
        else:
            self.ui.box(self.UNINSTALL_DISCLAIMER)
            if not self.dry_run:
                self.ui.require_yes("Remove NOVA and go back to Panasonic firmware?")
        self.phase_names = ["Connect", "Prepare card", "Remove", "Finish"]
        self.steps_total = 5
        self._step("connect and check the camera", phase=0)
        d = self._connect_and_check(first=True, screen=dict(
            key="connect", icon="usb", headline="Connect your camera",
            actions=["Plug the USB cable into the camera and straight into this computer (not into a hub).",
                     "Turn the mode dial to P.", "Switch the camera on."],
            button="The camera is connected and on"))
        if not d.supported:
            self.result_line = "NOT DONE: this camera cannot be used (see PROBLEM above). Nothing was changed."
            return d.exit_code
        prof = d.profile
        if d.state == "stock":
            self.ui.say("This camera already has Panasonic's firmware: NOVA is not installed. Nothing to remove.")
            self.result_line = "DONE: the camera already has Panasonic's firmware (NOVA is not installed)."
            return EXIT_OK
        if d.state not in ("installed", "keyed"):
            self.ui.say(f"STOP: the camera is in a state the installer does not know ({STATE_TEXT.get(d.state, d.state)}). "
                        "Nothing was changed.")
            return self._stop(EXIT_VERIFY, "the camera is in an unknown state")
        if not d.battery_ok:
            self.ui.say("STOP: the battery is not full. Charge it completely (until the charger light goes out), "
                        "then start the installer again. Nothing was changed.")
            return self._stop(EXIT_REFUSED, "the battery was not full")
        # the restore package (official content, project-signed) is accepted because the project key is in flash
        name = prof["restore_package"]
        if not self.demo:
            out = package_path(prof, name)
            bad = not out.is_file()
            if not bad:
                try:
                    verify_package(self.t, prof, name)
                except InstallerError:
                    bad = True
            if bad:
                self.build_missing(prof, name)
            if not self.dry_run or not bad:      # dry-run does not create the rebuilt package file
                verify_package(self.t, prof, name)

        self._step("prepare the card to remove NOVA", phase=1)
        self.prepare_card(prof, "restore")

        self._step("put Panasonic's firmware back", phase=2)
        if not self._modern():
            self.ui.say("Put the card in the camera. Take the battery out, wait 10 seconds, put it back (a FULLY "
                        "CHARGED battery).")
        d = self._connect_and_check(screen=dict(
            key="uninstall-prepare", icon="battery", headline="Get the camera ready",
            text="The card is ready. Now it goes back in the camera.",
            actions=["Take the SD card out of the computer (the installer has already ejected it safely)."
                     if self.card_ejected else "Eject the SD card from the computer (right-click it, then Eject).",
                     "Put the card in the camera.",
                     "Take the battery out, wait 10 seconds, and put it back. It must be fully charged.",
                     "Switch the camera on (mode dial on P) and plug the USB cable in."],
            button="The camera is ready"))
        if not d.supported or not self._same_camera_target(d, prof) or d.state not in ("installed", "keyed"):
            if d.supported and not self._same_camera_target(d, prof):
                self.ui.say("STOP: a different camera or firmware version is connected than at the start.")
            else:
                self.ui.say(f"STOP: the camera is not in the expected state ({STATE_TEXT.get(d.state, d.state)}).")
            return self._stop(EXIT_VERIFY, "the camera changed unexpectedly")
        if not d.battery_ok:
            self.ui.say("STOP: the battery is not full. The SD card was prepared, but the camera was not changed "
                        "in this step. Charge it completely (until the charger light goes out), then start the installer "
                        "again.")
            return self._stop(EXIT_REFUSED, "the battery was not full")
        if self._modern():
            asked = self.ui.screen(
                key="uninstall-playback", icon="camera", headline="Open the update question",
                text="The camera should now offer to update its firmware. Do not answer it yet.",
                actions=["Press the PLAYBACK button on the camera.",
                         "A question about updating the firmware appears on the camera's screen."],
                button="Yes, I see the question", secondary="No, nothing happened") == "primary"
        else:
            self.ui.say("Press the PLAYBACK button on the camera. It should ask whether to update the firmware.")
            asked = self._yes("Does the camera ask whether to update the firmware?", True)
        if not asked:
            self.ui.say("Switch the camera off; the camera was not changed. The SD card was prepared; start again.")
            return self._stop(EXIT_VERIFY, "the camera did not offer the update")
        if self._modern():
            r = self.ui.screen(
                key="uninstall-confirm", icon="chip", style="danger", lock=False,
                headline="Ready to remove NOVA",
                text="The camera will now rewrite its firmware with Panasonic's. This takes a few minutes. If an "
                     "error appears or the bar stops early, the camera keeps its current firmware.",
                button="Start the update", secondary="Cancel",
                checkbox="I understand: until the camera has restarted by itself I will not switch it off, open the "
                         "battery or card door, or touch the cable.")
            if r != "primary":
                raise InstallerError("Stopped at your request. The SD card was prepared, but the camera was not "
                                     "changed. Nothing was written to the camera.", EXIT_ABORTED)
            r = self.ui.screen(
                key="uninstall-update", icon="chip", style="warn", lock=True,
                headline="Start the update on the camera",
                text="Do not switch the camera off, open the battery or card door, or touch the cable until it has "
                     "restarted by itself.",
                actions=["Unplug the USB cable (this update does not need it).",
                         "On the camera, choose Yes and press MENU/SET.",
                         "A progress bar fills up. It takes a few minutes.",
                         "Wait until the camera restarts by itself."],
                button="The camera restarted by itself", secondary="Something else happened")
            seen = "" if r == "primary" else (self.ui.ask_text("What do you see on the camera?") or "something else")
        else:
            self.ui.box(["REMOVE NOVA: PUT PANASONIC'S FIRMWARE BACK",
                         "The camera rewrites its firmware once. This takes a few minutes.",
                         "Until it has restarted by itself: do not switch it off, do not open the",
                         "battery or card door, do not touch the cable."])
            try:
                self._confirm("UPDATE", "put Panasonic's firmware back",
                              "if an error appears or the bar stops early, the camera keeps its current firmware: "
                              "switch it off and on and run the installer again. If the camera does not start any "
                              "more, do not keep trying; send the log file.")
            except InstallerError as e:
                if e.code != EXIT_ABORTED:
                    raise
                raise InstallerError("Stopped: the SD card was prepared, but the camera was not changed. Nothing "
                                     "was written to the camera.", EXIT_ABORTED) from None
            self.ui.say("Unplug the USB cable now (this update does not need it).")
            self.ui.say("Now choose Yes on the camera and press MENU/SET.")
            seen = self.ui.ask_text("Type what you see when the bar is done, or OK:") if not self.dry_run else ""
        if seen and seen.strip().lower() not in ("ok", "done", "y", "yes"):
            return self._stop(EXIT_VERIFY, "the update did not finish normally")
        if (self.dry_run or self.demo) and hasattr(self.cam, "simulate_flash"):
            self.cam.simulate_flash("stock")
        elif self.dry_run:
            self._sim_target = "stock"
        self._step("check the camera", phase=3)
        d = self._connect_and_check(screen=dict(
            key="uninstall-after", icon="usb", headline="Reconnect the camera",
            text="This checks that Panasonic's firmware is back.",
            actions=["Plug the USB cable back in.",
                     "Do not press PLAYBACK."],
            button="The camera is on and connected"))
        if not d.supported or not self._same_camera_target(d, prof) or d.state != "stock":
            if d.supported and not self._same_camera_target(d, prof):
                self.ui.say("STOP: a different camera or firmware version is connected than at the start.")
            else:
                self.ui.say(f"STOP: after the update the camera is not back to Panasonic's firmware "
                            f"({STATE_TEXT.get(d.state, d.state)}).")
            return self._stop(EXIT_VERIFY, "the camera is not stock after the update")
        self._step("clean up the card", phase=3)
        self.prepare_card(prof, "cleanup")
        self._save("nova removed", done=True)
        self.next_steps = ["NOVA is gone. To use NOVA again, run this installer and choose Install.",
                           "The restore firmware file was moved to GX80HOLD on the card.",
                           "You can take the card out; the camera now starts with Panasonic's firmware."]
        self.result_line = "DONE: NOVA was removed; the camera is back to Panasonic firmware " + prof["label"] + "."
        return EXIT_OK

    def install(self) -> int:
        if self._modern():
            r = self.ui.screen(
                key="risk", icon="alert", style="warn", headline="Before we start",
                text=" ".join(DISCLAIMER), button="I understand, continue", secondary="Cancel",
                checkbox="My camera battery is fully charged, and I accept the risk.")
            if r != "primary":
                raise InstallerError("Stopped at your request. Nothing more was done.", EXIT_ABORTED)
        else:
            self.ui.box(DISCLAIMER)
            if not self.dry_run:
                self.ui.require_yes("Do you want to continue?")
        last = self.progress.last() if self.progress else None
        if last and not last.get("done"):
            self.ui.say(f"Last time the installer stopped at: \"{last['step']}\" ({last['time']}). It will now look "
                        "at the camera and continue from where the camera really is.")

        self.steps_total = 0
        self._step("connect and check the camera", phase=0)
        d = self._connect_and_check(first=True, screen=dict(
            key="connect", icon="usb", headline="Connect your camera",
            actions=["Plug the USB cable into the camera and straight into this computer (not into a hub).",
                     "Turn the mode dial to P.", "Switch the camera on."],
            button="The camera is connected and on"))
        if not d.supported:
            self.result_line = "NOT DONE: this camera cannot be used (see PROBLEM above). Nothing was changed."
            return d.exit_code
        prof = d.profile
        if not d.battery_ok:
            self.ui.say("STOP: the battery is not full. Charge it completely (until the charger light goes out), "
                        "then start the installer again. Nothing was changed.")
            return self._stop(EXIT_REFUSED, "the battery was not full")
        if self.nova_zip:
            cardmod.nova_release_matches(prof, self.nova_zip)      # before the backup, the card or any flash
        installed_start = d.state == "installed"
        if installed_start:
            self.ui.say("The project firmware is already installed on this camera. Nothing will be written to its "
                        "firmware again; the installer finishes what is left (the card).")
            todo: list = []
            if d.loader_ok is False:
                self.loader_repair = True
        else:
            route = self.route(prof)
            todo = self.remaining(prof, route, d.state)
            self.preflight(prof, todo)              # only what is still to do (a resume skips done steps)
        # steps: check, backup, 2 per flash (card + update), final check, card clean-up, region note
        self.steps_total = 1 + 1 + 2 * len(todo) + 3
        self.phase_names = (["Connect", "Back up"] + (["Update"] if len(todo) == 1 else
                            [f"Update {k}" for k in range(1, len(todo) + 1)]) + ["Finish"])
        self._phase(0)
        if not installed_start:
            self.ui.say(f"Firmware {prof['label']} detected: the installer uses the project firmware for "
                        f"{prof['label']}. {len(todo)} firmware update(s) to do.")
        if not d.area_tested:
            self.ui.say(f"Note: region {d.area_name} has not been tested with this installer yet; the developer's "
                        "camera is region EG. The checks after each step will tell if anything is different.")

        self._step("save a copy of the camera's calibration (nothing is changed)", phase=1)
        self.backup(prof)
        state = d.state
        for i, name in enumerate(todo, 1):
            state = self.flash(prof, name, state, i, len(todo))

        self._step("final check after a cold start (nothing is changed)", phase=self._last_phase())
        card_out = False
        if self.loader_repair:
            self._repair_loader_card(prof)
            card_out = True
        if todo or self.loader_repair:
            if not self._modern():
                self.ui.say("Switch the camera off. Take the battery out, wait 10 seconds, put it back. "
                            + ("Eject the SD card safely from the computer, then put it back in the camera. "
                               if card_out and not self.card_ejected else
                               "Put the card back in the camera. " if card_out else "Leave the card in. ")
                            + "Switch the camera on.")
            d = self._connect_and_check(screen=dict(
                key="final", icon="power", headline="One last restart",
                text="This checks that everything is in place after a cold start.",
                actions=["Switch the camera off."]
                + (["Eject the SD card safely from the computer first."]
                   if card_out and not self.card_ejected else [])
                + (["Put the SD card back in the camera."] if card_out else [])
                + ["Take the battery out, wait 10 seconds, and put it back.",
                   "Leave the SD card in the camera." if not card_out else "Check that the card is all the way in.",
                   "Switch the camera on and plug the USB cable in."],
                button="The camera is on and connected"))
        else:
            self.ui.say("The camera was checked at the start: the firmware is installed and the SD loader works.")
        if not (d.supported and self._same_camera_target(d, prof) and d.state == "installed" and d.loader_ok):
            if d.supported and not self._same_camera_target(d, prof):
                self.ui.say("STOP: a different camera or firmware version is connected than at the start.")
            else:
                self.ui.say("STOP: after the cold start the camera is not as expected (see above). Keep the log; do "
                            "not try to update the camera again.")
            return self._stop(EXIT_VERIFY, "the final check failed")

        self._step("clean up the card", phase=self._last_phase())
        self.final_card(prof)
        restricted = d.unrestricted is False
        self.region_step(restricted)
        self._save("installation complete", done=True)
        self.next_steps = ([("Put the SD card back in the camera" if self.card_ejected else
                             "Eject the SD card safely, put it back in the camera")
                            + " and switch it on. NOVA starts by itself from the card."]
                           if self.nova_zip else
                           ["Put the NOVA files on the SD card (see the guide), then put it in the camera and switch on."])
        if restricted:
            self.next_steps.append("Optional: your camera still has its regional video restrictions. REGION-UNLOCK.md "
                                   "explains how to remove them.")
        self.result_line = (f"DONE: the project firmware for {prof['label']} is installed. Next: "
                            + ("remove the region/video restrictions (REGION-UNLOCK.md), then " if restricted else "")
                            + ("NOVA " + self.nova_zip.name + " is on the card. " if self.nova_zip else
                               "put the NOVA files on the card (guide, 'After installing'). "))
        return EXIT_OK

    def _repair_loader_card(self, prof: dict) -> None:
        """The firmware is installed but the camera's SD loader could not run the test file. The usual cause is the
        file on the card (see cardmod.settle_card), so write it again, flush the card for real and check it."""
        self.ui.say("The camera's SD loader test did not pass: the card is checked and the test file written again.")
        if self._modern():
            self.ui.screen(
                key="repair", icon="card", style="warn", headline="One more check on the SD card",
                text="The firmware is installed. One check did not pass yet: the camera could not read a small test "
                     "file from the SD card. This is safe to repair: the installer writes that file again, makes "
                     "sure it really is on the card, and then the camera is restarted to check.",
                button="Continue")
        self.prepare_card(prof, "loader-test")

    def region_step(self, restricted: bool) -> None:
        """Manual, optional, never automated: the owner's service-menu procedure (dist/REGION-UNLOCK.md)."""
        self._step("region / video restrictions (manual, optional)", phase=self._last_phase())
        if restricted:
            self.ui.say("Your camera still applies its regional video restrictions (the developer's camera does "
                        "not). To remove them, follow the service-menu procedure in REGION-UNLOCK.md (written by "
                        "the project owner). The camera and NOVA work without it, with the regional restrictions.")
        else:
            self.ui.say("Your camera has no regional video restrictions (like the developer's camera). Nothing to do.")

    def _backup_from_ram(self, prof: dict, out: Path) -> bool:
        """Quick copy of the calibration: read the settings area from the camera's RAM (seconds). Returns False, after
        saying why, when it cannot be trusted, so that the slow word-by-word copy is used instead."""
        cr = prof.get("calibration_ram")
        if not cr:
            return False
        addr, n = h(cr["addr"]), int(cr["len"])
        try:
            self.cam.open()
            try:
                data = self.cam.read(addr, n)
            finally:
                self.cam.close()
        except InstallerError as e:
            self.ui.say("The quick copy did not work (" + str(e).split("\n")[0] + "); using the slow method.")
            return False
        man, model = parse_identity(data[0xBD40:0xBD70])
        if len(data) != n or man != "Panasonic" or not model or len(set(data)) < 3:
            self.ui.say("The quick copy does not look like the camera's calibration; using the slow method.")
            return False
        meta = json.dumps({
            "area": "0x20", "start_index": "0x0000", "words": n // 2, "bytes": n,
            "sha256": hashlib.sha256(data).hexdigest(), "path": str(out),
            "source": f"RAM copy of the settings area at 0x{0x80000000 + addr:08x}"}, indent=2) + "\n"
        try:
            atomic_write_bytes(out, data)
            atomic_write_bytes(out.with_suffix(".bin.json"), meta.encode("utf-8"))
        except OSError as e:
            raise InstallerError(f"The safety copy of the camera's calibration could not be saved to {out} ({e}). "
                                 "Nothing was changed on the camera. Fix: check that the folder is writable and has "
                                 "free space, then run the installer again.", EXIT_WRITE) from None
        self.ui.say(f"Saved: {out}")
        return True

    @staticmethod
    def _existing_backup_state(out: Path, expected_identity: Optional[bytes] = None) -> str:
        """Classify a saved copy: 'ok' (complete, matches its sidecar and this camera's identity block),
        'other' (complete but belongs to another camera model) or 'bad' (missing/incomplete/damaged)."""
        meta = out.with_suffix(".bin.json")
        if not (out.is_file() and meta.is_file()):
            return "bad"
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
            data = out.read_bytes()
        except (OSError, ValueError):
            return "bad"
        want = info.get("sha256") if isinstance(info, dict) else None
        if not isinstance(want, str) or len(want) != 64 or not _calibration_backup_ok(data):
            return "bad"
        if hashlib.sha256(data).hexdigest() != want:
            return "bad"
        if expected_identity and data[0xBD40:0xBD70] != expected_identity:
            return "other"
        return "ok"

    @staticmethod
    def _existing_backup_ok(out: Path, expected_identity: Optional[bytes] = None) -> bool:
        """True only when the saved copy is complete, looks like the camera's calibration, matches its
        sidecar SHA-256, and (when known) matches the connected camera's identity block."""
        return Flow._existing_backup_state(out, expected_identity) == "ok"

    @staticmethod
    def _discard_unusable_backup(out: Path) -> None:
        """Remove a sidecar, an odd-sized file, or a damaged full-size file before --resume runs. A valid partial
        copy with a matching partial sidecar is kept so the slow word-by-word copy can continue where it stopped."""
        meta = out.with_suffix(".bin.json")
        if out.is_file() and meta.is_file():
            try:
                size = out.stat().st_size
                if 0 < size < CALIBRATION_BYTES and size % 2 == 0:
                    data = out.read_bytes()
                    info = json.loads(meta.read_text(encoding="utf-8"))
                    if (len(set(data)) >= 2
                            and isinstance(info, dict)
                            and info.get("partial") is True
                            and info.get("area") == "0x20"
                            and info.get("start_index") == "0x0000"
                            and info.get("total_bytes") == CALIBRATION_BYTES
                            and info.get("bytes") == size
                            and info.get("sha256") == hashlib.sha256(data).hexdigest()):
                        return
            except (OSError, ValueError):
                pass
        try:
            meta.unlink(missing_ok=True)
        except OSError:
            pass
        if not out.is_file():
            return
        drop = False
        try:
            size = out.stat().st_size
            if size > CALIBRATION_BYTES or size % 2 or size == CALIBRATION_BYTES:
                drop = True
            elif size:
                data = out.read_bytes()
                if len(set(data)) < 2:
                    drop = True
        except OSError:
            drop = True
        if drop:
            try:
                out.unlink()
            except OSError:
                pass

    def backup(self, prof: Optional[dict] = None) -> None:
        bdir = paths.backup_dir() / self.serial
        out = bdir / "eep_area20.bin"
        if self.skip_backup:
            self.ui.warn("calibration backup skipped (--skip-backup)")
            return
        if self.demo:
            self.ui.say("(demo) The camera's calibration would be copied to this computer now.")
            self._working("Saving a safety copy…", "(demo) Nothing is read from the camera.")
            time.sleep(1.2)
            return
        if out.with_suffix(".bin.json").is_file() or out.is_file():
            expected_identity = self.last_facts.identity if self.last_facts is not None else None
            state = self._existing_backup_state(out, expected_identity)
            if state == "ok":
                self.ui.say("A copy of this camera's calibration already exists.")
                return
            if state == "other":
                # A valid backup of another camera in this folder must not be reused, overwritten or deleted.
                self.serial = self._fallback_serial(self.serial)
                bdir = paths.backup_dir() / self.serial
                out = bdir / "eep_area20.bin"
                self.ui.say("The saved copy in this folder belongs to another camera; this copy goes in a new folder.")
            else:
                self.ui.say("The saved copy of this camera's calibration is incomplete or damaged; it is copied again.")
                if not self.dry_run:
                    self._discard_unusable_backup(out)
        self.ui.say("This reads (does not change) the camera's factory calibration and saves it on this computer. "
                    "It takes a few minutes. Keep the file private.")
        if not self.dry_run:
            try:
                bdir.mkdir(parents=True, exist_ok=True, mode=0o700)
                try:
                    os.chmod(bdir, 0o700)
                except OSError:
                    pass
            except OSError as e:
                raise InstallerError(f"The safety copy folder {bdir} cannot be created ({e}). Nothing was changed on "
                                     "the camera. Fix: check that the folder is writable, then run the installer "
                                     "again.", EXIT_WRITE) from None
        self._working("Saving a safety copy…",
                      "Copying your camera's calibration to this computer. Nothing is changed on the camera. "
                      "Keep the camera connected and switched on.")
        if prof and not self.dry_run and self._backup_from_ram(prof, out):
            return
        self._working("Saving a safety copy…",
                      "Copying your camera's calibration to this computer. Nothing is changed on the camera. "
                      "This takes a few minutes: keep the camera connected and switched on.")
        if not self.dry_run and hasattr(self.ui, "progress_file"):
            self.ui.progress_file(out, 49152)
        rc = self.runner.run("backup", ["0x20", "0", "24576", str(out), "--resume"])
        if rc != 0:
            raise InstallerError("The copy of the calibration could not be finished. Nothing was changed on the "
                                 "camera. Run the installer again: it continues where it stopped.", EXIT_VERIFY)
        if not self.dry_run:
            try:
                data = out.read_bytes()
                info = json.loads(out.with_suffix(".bin.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                raise InstallerError(f"The safety copy or its record file could not be read back ({e}). Nothing "
                                     "was changed on the camera.", EXIT_VERIFY) from None
            man, model = parse_identity(data[0xBD40:0xBD70])
            if not _calibration_backup_ok(data):
                raise InstallerError(f"The calibration copy looks wrong ({len(data)} bytes, {man} {model}). It is "
                                     "not accepted. Run the installer again to make a new copy.", EXIT_VERIFY)
            meta_ok = (isinstance(info, dict) and info.get("sha256") == hashlib.sha256(data).hexdigest()
                       and info.get("bytes") == len(data))
            if not meta_ok:
                raise InstallerError("The calibration copy does not match its record file. It is not accepted. "
                                     "Run the installer again to make a new copy.", EXIT_VERIFY)
            self.ui.say(f"Saved: {out}")

    def _find_card(self) -> Path:
        # Keep a fixed --card folder while it exists, unless the last card step ejected it. When it is gone or was
        # ejected, the normal "put the card in the computer" step is needed again. An empty folder that was not
        # ejected stays fixed, so prepare() shows its clear "card has not been prepared" message.
        if self.card is not None and (self.dry_run or cardmod.has_dcim(self.card)
                                      or (not self.card_ejected and self.card.is_dir())):
            return self.card
        if self.dry_run:
            return None
        modern = self._modern()
        card_in = dict(key="card-in", icon="card", headline="Put the SD card in this computer",
                       text="The installer prepares the card for the update.",
                       actions=["Switch the camera off.", "Take the SD card out of the camera.",
                                "Put it in the card reader of this computer."],
                       button="The card is in the computer")
        card_missing = dict(key="card-missing", icon="alert", style="warn", headline="We can't find the card",
                            text="Make sure the card is pushed all the way into the reader.",
                            actions=["If the card is new, format it in the camera first (MENU › Setup › Format) and "
                                     "take one photo.", "Then put it in this computer again."],
                            button="Try again")
        if self.demo:
            if modern:
                self.ui.screen(**card_in)
                if hasattr(self.ui, "select"):
                    self.ui.select(key="card-pick", icon="card", headline="Which one is your camera's SD card?",
                                   text=self.CARD_PICK_TEXT, button="Use this card", secondary="Refresh the list",
                                   options=["LUMIX: 58 GB card, 58 GB free, 1 photo, exfat (/run/media/you/LUMIX)",
                                            "BACKUP: 931 GB card, 120 GB free, 412 photos, exfat (/run/media/you/BACKUP)"])
            else:
                self.ui.say("Switch the camera off. Take the SD card out of the camera and put it in this "
                            "computer's card reader.")
                self._pause("When the card is in the computer,")
            return Path("DEMO-CARD")
        if not modern:
            self.ui.say("Switch the camera off. Take the SD card out of the camera and put it in this computer's card "
                        "reader.")
        missing = False
        for _ in range(10):
            if modern:
                self.ui.screen(**(card_missing if missing else card_in))
            else:
                self._pause("When the card is in the computer,")
            self._working("Looking for the card…")
            raw_cards = self.card_finder()
            cards = [Path(info["path"]) for info in cardmod.candidate_cards(
                lambda: raw_cards, removable_check=cardmod.volume_removable)]
            if raw_cards and not cards:
                self.ui.warn("The volume(s) found have a DCIM folder, but they are on an ordinary or fixed disk, "
                             "not a removable camera card; they are not offered.")
            if modern and raw_cards and hasattr(self.ui, "select"):
                picked = self._pick_card(raw_cards)
                if picked is not None:
                    self.ui.say(f"Card chosen: {picked}")
                    return picked
                missing = True
                continue
            if len(cards) == 1:
                self.ui.say(f"Card found: {cards[0]}")
                return cards[0]
            if len(cards) > 1:
                if modern and hasattr(self.ui, "choose"):
                    k = self.ui.choose("Which one is the camera's card?", [str(c) for c in cards])
                    if 0 <= k < len(cards):
                        return cards[k]
                    continue
                for i, c in enumerate(cards, 1):
                    self.ui.say(f"  {i}. {c}")
                ans = self.ui.ask_text("Several cards found. Type the number of the camera's card:")
                if ans.isascii() and ans.isdigit() and 1 <= int(ans) <= len(cards):
                    return cards[int(ans) - 1]
                continue
            missing = True
            if not modern:
                self.ui.say("No camera card found. Make sure the card is fully in the reader. If the card is new, "
                            "format it in the camera first (MENU > Setup > Format) and take one photo.")
        return self._stop(EXIT_START, "no camera card was found")

    CARD_PICK_TEXT = ("Pick the card from the list and check its name and size. The installer only writes to the card "
                      "you choose here.")

    def _pick_card(self, cards) -> Optional[Path]:
        """The user always chooses the card from a list (even when there is only one), with what is needed to
        recognise it, so that a disk other than the camera's card can never be picked by mistake. None = nothing
        suitable to offer."""
        while True:
            infos = cardmod.candidate_cards(lambda: cards, removable_check=cardmod.volume_removable)
            if not infos:
                return None
            r = self.ui.select(key="card-pick", icon="card", headline="Which one is your camera's SD card?",
                               text=self.CARD_PICK_TEXT, button="Use this card", secondary="Refresh the list",
                               options=[cardmod.card_label(i) for i in infos])
            if isinstance(r, int) and 0 <= r < len(infos):
                return Path(infos[r]["path"])
            cards = self.card_finder()                      # "Refresh the list"

    def prepare_card(self, prof: dict, purpose: str) -> None:
        card = self._find_card()
        if self.demo:
            self.ui.say(f"(demo) The card would be prepared now ({purpose}); nothing is written.")
            self._working("Preparing the SD card…", "(demo) Nothing is written.")
            time.sleep(1.2)
            if not self._modern():
                self.ui.say("Eject the card safely (computer: 'Eject' / 'Safely remove'), then put it back in the "
                            "camera.")
            return
        if card is None:
            writes, _ = cardmod.plan_files(self.t, prof, purpose)
            if purpose == "final":
                self.ui.say(f"  [dry-run] final card: {prof['card_name']} and the test GX80LDR.BIN moved to GX80HOLD/"
                            + (f", then NOVA release {self.nova_zip.name} installed" if self.nova_zip else ""))
            elif purpose == "cleanup":
                self.ui.say("  [dry-run] card cleanup: restore firmware files and unfinished-write leftovers "
                            "moved to GX80HOLD/")
            else:
                self.ui.say(f"  [dry-run] card layout for {purpose}: " + ", ".join(w[0] for w in writes)
                            + " in the card root; every other file in the card root moved to GX80HOLD/")
            return
        self._working("Putting NOVA on the card…" if purpose == "final" else "Preparing the SD card…",
                      "Copying and checking the files. Do not remove the card.")
        cardmod.prepare(self.t, prof, card, purpose, self.ui, dry_run=self.dry_run,
                        nova_zip=self.nova_zip if purpose == "final" else None, confirm=False)
        self.card_ejected = (not self.dry_run) and cardmod.LAST_SETTLE == "ejected"
        if not self.dry_run and not self._modern():
            self.ui.say("The card has been ejected: take it out and put it back in the camera." if self.card_ejected
                        else "Eject the card safely (computer: 'Eject' / 'Safely remove'), then put it back in the "
                             "camera.")

    def _ram_key(self, prof: dict) -> int:
        self._working("Preparing the camera…",
                      "Unlocking the camera for the project's update. This is temporary: it disappears if the battery "
                      "is taken out.")
        if self.demo:
            self.ui.say("(demo) The project key would be written into the camera's RAM now.")
            if hasattr(self.cam, "simulate_ram_key"):
                self.cam.simulate_ram_key()
            return 0
        if self.ram_key_fn is not None:
            return self.ram_key_fn(prof)
        tool = prof["ram_key"]["tool"]
        root = paths.repo_root()
        script_ok = (root / "decrypted_v12" / "program.plaintext.bin").is_file() and (root / "dumps").is_dir()
        if tool == "script" and script_ok:
            return self.runner.run("pubkey", ["--apply", "--key", str(root / self.t.key_path)])
        if self.dry_run:
            self.ui.say("  [dry-run] would write the project key into the camera's RAM (built-in, same method as "
                        "gx80_pubkey_patch.py)")
            return 0
        from .camera import ram_key_apply_builtin
        return ram_key_apply_builtin(self.cam, self.t, prof, self.ui)

    def flash(self, prof: dict, name: str, state: str, i: int, n: int) -> str:
        pkg = prof["packages"][name]
        need_key = state == "stock"
        target = pkg["result_state"]
        if need_key and self.pending_key_problem:
            raise InstallerError(self.pending_key_problem, EXIT_START)

        self._step(f"prepare the card for firmware update {i} of {n}", phase=1 + i)
        self.prepare_card(prof, f"flash:{name}")

        self._step(f"firmware update {i} of {n}", phase=1 + i)
        if not self._modern():
            self.ui.say("Put the card in the camera. Take the battery out, wait 10 seconds, put it back (a FULLY "
                        "CHARGED battery).")
        d = self._connect_and_check(screen=dict(
            key=f"prepare-{i}", icon="battery", headline="Get the camera ready",
            text="The card is ready. Now it goes back in the camera.",
            actions=["Take the SD card out of the computer (the installer has already ejected it safely)."
                     if self.card_ejected else "Eject the SD card from the computer (right-click it, then Eject).",
                     "Put the card in the camera.",
                     "Take the battery out, wait 10 seconds, and put it back. It must be fully charged.",
                     "Switch the camera on (mode dial on P) and plug the USB cable in."],
            button="The camera is ready"))
        if not d.supported or not self._same_camera_target(d, prof) or d.state != state:
            if d.supported and not self._same_camera_target(d, prof):
                self.ui.say("STOP: a different camera or firmware version is connected than at the start.")
            else:
                self.ui.say(f"STOP: the camera is not in the expected state ({STATE_TEXT.get(d.state, d.state)}).")
            return self._stop(EXIT_VERIFY, "the camera changed unexpectedly")
        if not d.battery_ok:
            self.ui.say("STOP: the battery is not full. The SD card was prepared, but the camera was not changed "
                        "in this update. Charge it completely (until the charger light goes out), then start the "
                        "installer again.")
            return self._stop(EXIT_REFUSED, "the battery was not full")

        if self._modern():
            asked = self.ui.screen(
                key=f"playback-{i}", icon="camera", headline="Open the update question",
                text="The camera should now offer to update its firmware. Do not answer it yet.",
                actions=["Press the PLAYBACK button on the camera.",
                         "A question about updating the firmware appears on the camera's screen."],
                button="Yes, I see the question", secondary="No, nothing happened") == "primary"
        else:
            self.ui.say("Press the PLAYBACK button on the camera. The camera should ask whether to update the "
                        "firmware. Do NOT answer on the camera yet.")
            asked = self._yes("Does the camera ask whether to update the firmware?", True)
        if not asked:
            self.ui.say("Switch the camera off; the camera was not changed. The SD card was prepared; start the "
                        "installer again.")
            return self._stop(EXIT_VERIFY, "the camera did not offer the update")

        if self._modern():
            r = self.ui.screen(
                key=f"confirm-{i}", icon="chip", style="danger",
                headline=("Ready for update %d of %d" % (i, n)) if n > 1 else "Ready to update",
                text=("The camera will now rewrite its firmware. This takes a few minutes. "
                      + ("First the installer unlocks the camera over USB (temporary: taking the battery out undoes "
                         "it). " if need_key else "")
                      + "If an error appears or the bar stops early, the camera keeps its old firmware."),
                button="Start the update", secondary="Cancel",
                checkbox="I understand: until the camera has restarted by itself I will not switch it off, open the "
                         "battery or card door, or touch the cable.")
            if r != "primary":
                raise InstallerError("Stopped at your request. The SD card was prepared, but the camera was not "
                                     "changed. Nothing was written to the camera.", EXIT_ABORTED)
        else:
            self.ui.box([f"FIRMWARE UPDATE {i} OF {n}"]
                        + (["First the installer writes the project's key into the camera's memory over USB",
                            "(memory only; taking the battery out undoes it)."] if need_key else [])
                        + ["Then the camera rewrites its firmware. This takes a few minutes.",
                           "Until it has restarted by itself: do not switch it off, do not open the",
                           "battery or card door, do not touch the cable."])
            try:
                self._confirm("UPDATE", "start the update",
                              "if an error appears or the bar stops early, the camera keeps its old firmware: switch it "
                              "off and on and run the installer again. If the camera does not start any more, do not "
                              "keep trying; send the log file.")
            except InstallerError as e:
                if e.code != EXIT_ABORTED:
                    raise
                raise InstallerError("Stopped: the SD card was prepared, but the camera was not changed. Nothing "
                                     "was written to the camera.", EXIT_ABORTED) from None
        if need_key:
            rc = self._ram_key(prof)
            if rc != 0:
                self.ui.say("STOP: the preparation step failed. On the camera choose No, switch it off and take the "
                            "battery out. Nothing was written to the firmware.")
                return self._stop(EXIT_WRITE if rc == 1 else EXIT_VERIFY, "the camera could not be prepared")
            if self.dry_run and hasattr(self.cam, "simulate_ram_key"):
                self.cam.simulate_ram_key()
        elif not self._modern():
            self.ui.say("Unplug the USB cable now (this update does not need it).")
        if not self._modern():
            self.ui.say("Now choose Yes on the camera and press MENU/SET.")
        wait_msg = ("Wait until the progress bar is full and the camera has restarted by itself. If anything "
                    "else happens, type what you see.")
        if self._modern():
            r = self.ui.screen(
                key=f"update-{i}", icon="chip", style="warn", lock=True, headline="Start the update on the camera",
                text="Do not switch the camera off, open the battery or card door, or touch the cable until it has "
                     "restarted by itself.",
                actions=([] if need_key else ["Unplug the USB cable (this update does not need it)."])
                + ["On the camera, choose Yes and press MENU/SET.",
                   "A progress bar fills up. It takes a few minutes.",
                   "Wait until the camera restarts by itself."],
                button="The camera restarted by itself", secondary="Something else happened")
            seen = "" if r == "primary" else (self.ui.ask_text("What do you see on the camera?") or "something else")
        elif self.dry_run:
            seen = self._pause(wait_msg)
        elif hasattr(self.ui, "wait_update"):
            seen = self.ui.wait_update(wait_msg)
        else:
            seen = self.ui.ask_text(wait_msg + " Then press Enter.")
        if seen and seen.strip().lower() not in ("ok", "done", "y", "yes"):
            self.ui.say("You reported something unexpected. If the bar is still moving, leave the camera alone until "
                        "it stops.")
            return self._stop(EXIT_VERIFY, "the update did not finish normally")
        if (self.dry_run or self.demo) and hasattr(self.cam, "simulate_flash"):
            self.cam.simulate_flash(target)
        elif self.dry_run:
            self._sim_target = target
        self._save(f"firmware update {i} of {n} done (camera reported by user)")

        if not self._modern():
            self.ui.say("Do not press PLAYBACK now (the camera would offer the update again; if it does, choose No). "
                        "If the computer shows a USB error, unplug the cable and plug it in again.")
        d = self._connect_and_check(screen=dict(
            key=f"after-{i}", icon="usb", headline="Reconnect the camera",
            text="Almost there. This checks that the update worked.",
            actions=["Leave the USB cable plugged in." if need_key else "Plug the USB cable back in.",
                     "Do not press PLAYBACK: the camera would offer the update again (if it does, choose No)."],
            button="The camera is on and connected"))
        if not d.supported or not self._same_camera_target(d, prof) or d.state != target:
            if d.supported and not self._same_camera_target(d, prof):
                self.ui.say("STOP: a different camera or firmware version is connected than at the start.")
            return self._stop(EXIT_VERIFY, "the camera is not as expected after the update")
        if target == "installed" and not d.loader_ok:
            self.ui.say("Note: the camera's SD loader test has not passed yet. The firmware is installed; the card "
                        "is checked and the test repeated at the end.")
            self.loader_repair = True
        self.ui.say(f"Update {i} checked: OK.")
        return target

    def _stop(self, code: int, what: str):
        self._save(f"stopped: {what}")
        raise InstallerError(f"Installation stopped: {what}.", code)

    def final_card(self, prof: dict) -> None:
        self.prepare_card(prof, "final")

    # ------------------------------------------------------------ verify
    def verify(self, already: Optional[Decision] = None) -> int:
        d = already or self.check()
        if not d.supported:
            self.result_line = "NOT DONE: the camera could not be checked (see PROBLEM above)."
            return d.exit_code
        if d.state != "installed":
            self.result_line = f"NOT INSTALLED: the camera has {STATE_TEXT.get(d.state, d.state)}."
            return EXIT_VERIFY
        st = self.last_facts.loader_status if self.last_facts else None
        region = {True: " The camera has no regional video restrictions.",
                  False: " The camera still has its regional video restrictions (see REGION-UNLOCK.md).",
                  None: ""}[d.unrestricted]
        if not d.loader_ok:
            loader = f" (loader: opened={st[0] == 0}, tries={st[3]})" if st else ""
            self.result_line = ("NOT DONE: the project firmware is installed, but the SD loader test did not pass"
                                + loader + "." + region)
            return EXIT_VERIFY
        self.result_line = "DONE: the project firmware is installed." + region
        return EXIT_OK
