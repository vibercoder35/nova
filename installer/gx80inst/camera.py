"""Camera access. Read-only access goes through the project's existing transport (gx80_usb_probe.LibUSB,
gx80_ram_patch.read, LibUSB.exchange_word); the only camera write the installer ever causes is running the
existing gx80_pubkey_patch.py --apply (RAM only), through ScriptRunner. Flashing is done by the camera itself
when the user presses Yes at the camera's own update prompt.
"""
from __future__ import annotations

import contextlib
import io
import os
import struct
import subprocess
import sys
from pathlib import Path
from typing import Optional

from . import EXIT_START, InstallerError, paths, usbshim
from .targets import CameraFacts, Targets, h, sha


class CameraNotFound(InstallerError):
    """libusb lists no camera in service mode (cable, service-mode start, or the camera is off). Retrying or
    following the service-mode instructions can help."""


class CameraSetupError(InstallerError):
    """The USB stack or the project's USB scripts cannot be loaded on this computer. Retrying cannot help."""


def usb_error_kind(msg: str) -> str:
    """Classify a libusb or project-script error message once, so callers do not parse free text."""
    if "found 0" in msg:
        return "notfound"
    if "found 2" in msg or "found 3" in msg:
        return "multiple"
    if "libusb -3" in msg:
        return "denied"
    if "libusb -12" in msg or "libusb -5" in msg:
        return "nodriver"
    if "libusb -6" in msg:
        return "busy"
    if "libusb -4" in msg or "libusb -7" in msg or "-71" in msg:
        return "stopped"
    return "other"


def usb_hint(msg: str) -> str:
    kind = usb_error_kind(msg)
    if kind == "notfound":
        return ("The camera's service USB interface (04da:2370) was not found. Check: camera switched on, cable "
                "plugged into the camera's USB port and directly into the computer, then see the guide, step "
                "'Connect the camera' (service-mode key combination).")
    if kind == "multiple":
        return "More than one camera in service mode is connected. Connect only one."
    if kind == "denied":
        return ("Access to the USB device was denied. Linux: allow USB access (the installer offers it: choose Allow) and "
                "replug the camera. Windows: the WinUSB driver is not bound to the camera (see the guide, Zadig).")
    if kind == "nodriver":
        return ("The operating system has no usable driver for the camera's service interface. Windows: bind "
                "WinUSB to 04DA:2370 with Zadig (see the guide).")
    if kind == "busy":
        return "Another program is using the camera (close Lumix Tether, Image App bridges, gphoto, etc.)."
    if kind == "stopped":
        return "The camera stopped answering. Unplug and replug the USB cable and try again."
    return "USB error."


class RealCamera:
    """Thin adapter over the existing scripts' transport. Opened per check, closed before any subprocess."""

    def __init__(self, targets: Targets, ui):
        self.t = targets
        self.ui = ui
        self.usb = None
        self._probe = None
        self._ramread = None

    def _import(self):
        root = str(paths.repo_root())
        if root not in sys.path:
            sys.path.insert(0, root)
        usbshim.install()
        try:
            import gx80_usb_probe  # noqa: WPS433 (existing project script)
            import gx80_ram_patch  # noqa: WPS433
        except ImportError as e:
            raise CameraSetupError(f"cannot load the project's USB scripts from {root}: {e}") from None
        self._probe, self._ramread = gx80_usb_probe, gx80_ram_patch

    def open(self) -> None:
        if not usbshim.libusb_available():
            raise CameraSetupError("The USB library (libusb) was not found. The installer carries its own copy: "
                                   "download the installer again and keep its folder together.")
        if os.name == "nt" and struct.calcsize("P") != 8:
            raise CameraSetupError("64-bit Python is required on Windows to load libusb safely "
                                   "(32-bit Python was detected).")
        self._import()
        vid, pid = self.t.usb
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                self.usb = self._probe.LibUSB()
                self.usb.open(vid, pid)
        except (RuntimeError, OSError) as e:
            self.ui.log(buf.getvalue())
            self.close()
            cls = CameraNotFound if usb_error_kind(str(e)) == "notfound" else InstallerError
            raise cls(f"{usb_hint(str(e))}\n  (detail: {e})", EXIT_START) from None
        self.ui.log(buf.getvalue())

    def close(self) -> None:
        if self.usb is not None:
            try:
                self.usb.close()
            finally:
                self.usb = None

    def usb_strings(self) -> dict:
        out = {}
        for i, k in ((1, "manufacturer"), (2, "product"), (3, "serial")):
            try:
                out[k] = self.usb.string(i)
            except Exception as e:  # informational only
                out[k] = f"<{e}>"
        return out

    def read(self, addr: int, n: int) -> bytes:
        try:
            return self._ramread.read(self.usb, addr, n)
        except (RuntimeError, ValueError, OSError) as e:
            raise InstallerError(f"{usb_hint(str(e))}\n  (read 0x{addr:x}: {e})", EXIT_START) from None

    def words(self, area: int, index: int, count: int) -> bytes:
        try:
            return b"".join(self.usb.exchange_word(i, area, 0.02).to_bytes(2, "little")
                            for i in range(index, index + count))
        except (RuntimeError, ValueError, OSError) as e:
            raise InstallerError(f"{usb_hint(str(e))}\n  (settings word read: {e})", EXIT_START) from None

    def facts(self) -> CameraFacts:
        self.open()
        try:
            return collect_facts(self, self.t)
        finally:
            self.close()


def collect_facts(cam, t: Targets) -> CameraFacts:
    """Read-only. Reads the version first and stops there if the version is not a supported profile, so no
    version-specific address is ever read on an unknown firmware."""
    f = CameraFacts()
    if hasattr(cam, "usb_strings"):
        f.usb_strings = cam.usb_strings()
    f.version_word = struct.unpack("<H", cam.read(t.version_word_addr, 2))[0]
    prof = t.profile(f.version_word)
    if prof is None:
        return f
    ident = prof["identity"]
    f.identity = cam.words(h(ident["area"]), h(ident["word_index"]), ident["words"])
    st = prof["settings"]
    f.init_state = struct.unpack("<H", cam.read(h(st["init_state_addr"]), 2))[0]
    f.area_code = struct.unpack("<H", cam.read(h(st["area_code_addr"]), 2))[0]
    f.region_gate = cam.read(h(st["region_gate_addr"]), 1)[0]
    f.pal_latch = struct.unpack("<I", cam.read(h(st["pal_latch_addr"]), 4))[0]
    f.hw_latch = struct.unpack("<H", cam.read(h(st["hw_latch_addr"]), 2))[0]
    f.battery_code = cam.read(h(prof["battery"]["bar_code_addr"]), 1)[0]
    for name, b in prof["blocks"].items():
        if not name.startswith("_"):
            f.blocks[name] = sha(cam.read(h(b["addr"]), b["len"]))
    for a in prof["samples"]:
        if not a.startswith("_"):
            f.samples[a] = sha(cam.read(h(a), 1024))
    f.loader_status = struct.unpack("<5I", cam.read(h(prof["loader_status"]["addr"]), 20))
    f.payload_head = cam.read(h(prof["loader_status"]["payload_addr"]), 24)
    return f


def ram_key_apply_builtin(cam: "RealCamera", t: Targets, prof: dict, ui) -> int:
    """RAM-only public-key replacement for firmware versions the existing gx80_pubkey_patch.py does not cover
    (it is hard-wired to v1.2). Same method and guards as that script, same transport (gx80_policy_probe.write_word
    = USB opcode 0x9c, gx80_usb_probe 0x5c block reads): the 1 KiB block must hash to the official v1.x block
    before writing; 32 halfword writes; the whole block must then hash to the expected 'custom' block.
    Returns 0 ok, 1 mismatch after writing, 3 unexpected block before writing (nothing written)."""
    root = str(paths.repo_root())
    if root not in sys.path:
        sys.path.insert(0, root)
    usbshim.install()
    import gx80_policy_probe  # existing script: halfword write 0x9c with ACK check
    blk = prof["blocks"][prof["ram_key"]["block"]]
    base, key_addr = h(blk["addr"]), h(prof["ram_key"]["key_addr"])
    off = key_addr - base
    custom = bytes.fromhex(t.public_key_le)
    try:
        cam.open()
        before = cam.read(base, 1024)
        if sha(before) == blk["custom"]:
            ui.say("  The project key is already in the camera's RAM; nothing written.")
            return 0
        if sha(before) != blk["official"]:
            ui.say("  STOP: the key block is not the expected official block; nothing written.")
            return 3
        want = before[:off] + custom + before[off + 64:]
        if sha(want) != blk["custom"]:
            ui.say("  STOP: internal check of the expected block failed; nothing written.")
            return 3
        for i in range(0, 64, 2):
            gx80_policy_probe.write_word(cam.usb, 0x80000000 + key_addr + i, int.from_bytes(custom[i:i + 2], "little"))
        after = cam.read(base, 1024)
        ok = after == want
        ui.say("  full-block verification: " + ("OK (only the 64 key bytes differ)" if ok else "MISMATCH"))
        return 0 if ok else 1
    except (RuntimeError, OSError) as e:
        ui.say(f"  USB error during the RAM key step: {e}")
        return 1
    except InstallerError as e:
        ui.say(f"  USB error during the RAM key step: {e}")
        return 1
    finally:
        cam.close()


AREA_PAL = {0x102, 0x109, 0x111, 0x108, 0x10a, 0x105, 0x112, 0x107, 0x10b, 0x10e, 0x10f, 0x113, 0x11b, 0x124}
# PAL areas per HIDDEN_FUNCTIONS.md section 5 (EG, EB, EC, EF, EE, GC, GH, GK, GN, GJ, SG, EP, GA, RE); only used by
# the simulator to make a retail camera of that region look plausible (PAL latch 1 while region rules are on).


class FakeCamera:
    """Simulated camera for --dry-run, selftest and tests. Works at the level of collected facts; records calls.

    Scenario: comma-separated tokens. Base state: stock | keyed | installed. Modifiers: fw=v1.2|v1.3,
    area=0xNNN, model=DMC-GX85, retail (region rules on, state 1), service (state 2), lowbatt, modified, weird,
    badmodel, version=0xNNNN (unknown firmware), unreadable-area. Old single names v11, gx85, eb, lowbatt,
    modified, weird, badmodel still work."""

    ALIASES = {"v11": "stock,version=0x0110", "v10": "stock,version=0x0100", "v13": "stock,fw=v1.3",
               "gx85": "stock,area=0x001,model=DMC-GX85", "eb": "stock,area=0x109", "unknown-area": "stock,area=0x10d"}

    def __init__(self, targets: Targets, scenario: str = "stock", fid: Optional[str] = None):
        self.t = targets
        self.calls: list[str] = []
        self.writes: list[str] = []
        self.ram_key = False
        self.unplugged = 0
        tokens = []
        for tok in (self.ALIASES.get(scenario, scenario)).split(","):
            tokens += self.ALIASES.get(tok.strip(), tok.strip()).split(",")
        opts = dict(tk.split("=", 1) for tk in tokens if "=" in tk)
        flags = {tk for tk in tokens if "=" not in tk}
        fid = fid or opts.get("fw", "v1.2")
        prof = targets.profile_by_id(fid)
        self.prof = prof
        b = prof["blocks"]
        area = int(opts.get("area", next(iter(prof["areas"]["tested"]))), 16)
        model = opts.get("model", "DMC-GX80")
        retail = "retail" in flags or "service" in flags
        self.f = CameraFacts(
            usb_strings={"manufacturer": "simulated", "product": "simulated", "serial": "SIM0001"},
            version_word=h(prof["version_word"]),
            identity=prof["identity"]["manufacturer"].encode().ljust(32, b"\0") + model.encode().ljust(16, b"\0"),
            init_state=(2 if "service" in flags else 1) if retail else 0, area_code=area,
            region_gate=0 if retail else 1, pal_latch=(1 if area in AREA_PAL else 0) if retail else 0,
            hw_latch=0, battery_code=1,
            blocks={"key": b["key"]["official"], "hook": b["hook"]["official"], "ldr": b["ldr"]["official"],
                    "version": b["version"]["official"]},
            samples={a: v for a, v in prof["samples"].items() if not a.startswith("_")},
            loader_status=(0xFFFFFFFF,) * 5, payload_head=b"\xff" * 24)
        known = {"stock", "keyed", "installed", "retail", "service", "lowbatt", "modified", "weird", "badmodel",
                 "unreadable-area", ""}
        unknown = flags - known
        if unknown or set(opts) - {"fw", "area", "model", "version"}:
            raise InstallerError(f"unknown simulation scenario {scenario!r}")
        if "keyed" in flags or "installed" in flags:
            self.f.blocks["key"] = b["key"]["custom"]
        if "installed" in flags:
            self.simulate_flash("installed")
        if "lowbatt" in flags:
            self.f.battery_code = 3
        if "modified" in flags:
            k = next(a for a in self.f.samples)
            self.f.samples[k] = "0" * 64
        if "weird" in flags:
            self.f.blocks["key"] = b["key"]["official"]
            self.f.blocks["hook"] = b["hook"]["loader"]
        if "badmodel" in flags:
            self.f.identity = b"Panasonic".ljust(32, b"\0") + b"DMC-GX9".ljust(16, b"\0")
        if "unreadable-area" in flags:
            self.f.area_code = None
        if "version" in opts:
            self.f = CameraFacts(version_word=int(opts["version"], 16))

    def open(self):
        self.calls.append("open")
        if self.unplugged:
            self.unplugged -= 1
            raise CameraNotFound("The camera was not found (simulated: cable unplugged).", EXIT_START)

    def close(self):
        self.calls.append("close")

    def facts(self) -> CameraFacts:
        self.open()
        self.calls.append("facts")
        import copy
        return copy.deepcopy(self.f)

    # --- simulation hooks, used only by the dry-run flow and tests (never by real hardware code paths)
    def simulate_ram_key(self):
        self.ram_key = True

    def simulate_flash(self, result_state: str):
        """What the camera would look like after a completed update and restart (RAM reloaded from flash)."""
        self.ram_key = False
        b = self.prof["blocks"]
        self.f.blocks["key"] = b["key"]["custom"] if result_state in ("keyed", "installed") else b["key"]["official"]
        loader = result_state == "installed"
        self.f.blocks["hook"] = b["hook"]["loader" if loader else "official"]
        self.f.blocks["ldr"] = b["ldr"]["loader" if loader else "official"]
        if loader:
            e = self.prof["test_payload"]["expect"]
            self.f.loader_status = (e["open_rc"], e["bytes_read"], h(e["ret"]), e["min_tries"], h(e["cell"]))


class ScriptRunner:
    """Runs an existing project script in a subprocess (through run_script.py, unchanged). Output goes to the
    log and the screen. In dry-run it only prints the command."""

    def __init__(self, ui, dry_run: bool = False):
        self.ui = ui
        self.dry_run = dry_run
        self.history: list[list[str]] = []

    def command(self, name: str, args: list[str]) -> list[str]:
        return [sys.executable, str(Path(__file__).with_name("run_script.py")), str(paths.script(name))] + args

    def run(self, name: str, args: list[str], env_extra: Optional[dict] = None) -> int:
        cmd = self.command(name, args)
        self.history.append(cmd)
        shown = " ".join(cmd[2:])
        if self.dry_run:
            self.ui.say(f"  [dry-run] would run: {shown}")
            return 0
        self.ui.log("run: " + " ".join(cmd))
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        env.update(env_extra or {})
        proc = subprocess.Popen(cmd, cwd=str(paths.repo_root()), env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in proc.stdout:                       # shown as it comes (the calibration copy takes minutes)
            self.ui.raw("    | " + line.rstrip("\n"))
        rc = proc.wait()
        self.ui.log(f"exit code {rc}")
        return rc
