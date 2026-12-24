"""Supported-target data (data/targets.json) and the read-only decision: is this camera a supported target,
and in which installation state is it?  No camera access here: the decision works on CameraFacts."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import EXIT_OK, EXIT_REFUSED, EXIT_VERIFY, InstallerError

HEX64 = set("0123456789abcdef")
HEX = set("0123456789abcdefABCDEF")


def h(v) -> int:
    return int(v, 0) if isinstance(v, str) else int(v)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _is_sha(s) -> bool:
    return isinstance(s, str) and len(s) == 64 and set(s) <= HEX64


def _is_hex(s, length: int) -> bool:
    return isinstance(s, str) and len(s) == length and set(s) <= HEX


class Targets:
    def __init__(self, data: dict, source: str = "?"):
        self.data = data
        self.source = source
        self.validate()

    @classmethod
    def load(cls, path: Path) -> "Targets":
        try:
            return cls(json.loads(Path(path).read_text(encoding="utf-8")), str(path))
        except InstallerError:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise InstallerError(f"cannot read target data {path}: {e}") from None

    # ---------------------------------------------------------------- validation
    def validate(self) -> None:
        d = self.data
        if not isinstance(d, dict):
            raise InstallerError("target data is invalid:\n  top level must be a JSON object")
        err: list = []

        def as_int(v):
            """The value of a number field as an int, or None when it is not a number or does not parse."""
            if isinstance(v, bool) or not isinstance(v, (int, str)):
                return None
            try:
                return h(v)
            except ValueError:
                return None

        def is_int(v) -> bool:
            return isinstance(v, int) and not isinstance(v, bool)

        if d.get("format") != 1:
            err.append("format must be 1")
        pk = d.get("project_key")
        if not isinstance(pk, dict) or not _is_hex(pk.get("public_key_le"), 128):
            err.append("project_key.public_key_le must be 128 hex chars")
        if not isinstance(pk, dict) or not isinstance(pk.get("path"), str) or not pk.get("path"):
            err.append("project_key.path must be a non-empty string")
        usb = d.get("usb")
        if not isinstance(usb, dict) or as_int(usb.get("vid")) is None or as_int(usb.get("pid")) is None:
            err.append("usb.vid and usb.pid must be numbers")
        if as_int(d.get("version_word_addr")) is None:
            err.append("version_word_addr must be a number")
        fws = d.get("firmware")
        if not isinstance(fws, list) or not fws:
            err.append("firmware must be a non-empty list")
            fws = []
        seen = set()
        for fw in fws:
            if not isinstance(fw, dict):
                err.append("firmware entry must be an object")
                continue
            vid = fw.get("id") if isinstance(fw.get("id"), str) and fw.get("id") else "?"
            if vid == "?":
                err.append("firmware entry has no id")
            if not isinstance(fw.get("label"), str) or not fw.get("label"):
                err.append(f"{vid}: label must be a non-empty string")
            vw = as_int(fw.get("version_word"))
            if vw is None:
                err.append(f"{vid}: version_word must be a number")
            else:
                if vw in seen:
                    err.append(f"{vid}: duplicate version word")
                seen.add(vw)
            packages = fw.get("packages")
            if not isinstance(packages, dict) or not packages:
                err.append(f"{vid}: packages must be a non-empty object")
                packages = {}
            for name, p in packages.items():
                if not isinstance(p, dict):
                    err.append(f"{vid}/{name}: package must be an object")
                    continue
                if not isinstance(p.get("file"), str) or not p.get("file"):
                    err.append(f"{vid}/{name}: missing file")
                if not _is_sha(p.get("sha256")):
                    err.append(f"{vid}/{name}: bad sha256")
                if not is_int(p.get("size")) or p.get("size") <= 0:
                    err.append(f"{vid}/{name}: bad size")
                if p.get("result_state") not in ("stock", "keyed", "installed"):
                    err.append(f"{vid}/{name}: bad result_state")
                recipe = p.get("recipe")
                if not isinstance(recipe, list):
                    err.append(f"{vid}/{name}: recipe must be a list")
                    continue
                for step in recipe:
                    if not isinstance(step, dict) or not isinstance(step.get("kind"), str) \
                            or not isinstance(step.get("component"), str) or not step.get("component"):
                        err.append(f"{vid}/{name}: bad recipe step")
                    elif step["kind"] == "pubkey":
                        if as_int(step.get("offset")) is None:
                            err.append(f"{vid}/{name}: bad recipe offset")
                    elif step["kind"] == "loader_json":
                        if not isinstance(step.get("path"), str) or not step.get("path") \
                                or as_int(step.get("link_base")) is None:
                            err.append(f"{vid}/{name}: bad loader_json recipe step")
                    else:
                        err.append(f"{vid}/{name}: unknown recipe step {step['kind']!r}")
            routes = fw.get("routes")
            if not isinstance(routes, dict) or not routes:
                err.append(f"{vid}: routes must be a non-empty object")
                routes = {}
            for rname, r in routes.items():
                if not isinstance(r, dict) or not isinstance(r.get("packages"), list):
                    err.append(f"{vid}: route {rname} must be an object with a packages list")
                    continue
                for p in r["packages"]:
                    if not isinstance(p, str):
                        err.append(f"{vid}: route {rname} has a non-string package name")
                    elif p not in packages:
                        err.append(f"{vid}: route {rname} names unknown package {p}")
            default_route = fw.get("default_route")
            if not isinstance(default_route, str) or default_route not in routes:
                err.append(f"{vid}: default_route missing or not a route name")
            restore_package = fw.get("restore_package")
            if not isinstance(restore_package, str) or restore_package not in packages:
                err.append(f"{vid}: restore_package missing or unknown")
            blocks = fw.get("blocks")
            if not isinstance(blocks, dict):
                err.append(f"{vid}: blocks must be an object")
                blocks = {}
            for bname, b in blocks.items():
                if bname.startswith("_"):
                    continue
                if not isinstance(b, dict) or as_int(b.get("addr")) is None \
                        or not (is_int(b.get("len")) and b["len"] > 0):
                    err.append(f"{vid}: block {bname} needs numeric addr and a positive integer len")
                    continue
                for k, v in b.items():
                    if k not in ("addr", "len") and not _is_sha(v):
                        err.append(f"{vid}: block {bname}.{k} is not a sha256")
            samples = fw.get("samples")
            if not isinstance(samples, dict):
                err.append(f"{vid}: samples must be an object")
                samples = {}
            for a, v in samples.items():
                if a.startswith("_"):
                    continue
                if as_int(a) is None:
                    err.append(f"{vid}: sample address {a!r} is not a number")
                if not _is_sha(v):
                    err.append(f"{vid}: sample {a} is not a sha256")
            hb = fw.get("header_bump")
            if not isinstance(hb, list) or not hb:
                err.append(f"{vid}: header_bump must be a non-empty list")
            else:
                for b in hb:
                    if not isinstance(b, dict) or not all(as_int(b.get(k)) is not None
                                                         for k in ("offset", "old", "new")):
                        err.append(f"{vid}: header_bump entries need numeric offset, old and new")
            if not isinstance(fw.get("card_name"), str) or not fw.get("card_name"):
                err.append(f"{vid}: card_name must be a non-empty string")
            ident = fw.get("identity")
            if not isinstance(ident, dict) or as_int(ident.get("area")) is None \
                    or as_int(ident.get("word_index")) is None or not (is_int(ident.get("words")) and ident["words"] > 0) \
                    or not isinstance(ident.get("manufacturer"), str) or not isinstance(ident.get("models"), list) \
                    or not ident.get("models") or not all(isinstance(m, str) for m in ident["models"]):
                err.append(f"{vid}: bad identity block")
            st = fw.get("settings")
            if not isinstance(st, dict) or not all(as_int(st.get(k)) is not None for k in (
                    "init_state_addr", "area_code_addr", "region_gate_addr", "pal_latch_addr", "hw_latch_addr")):
                err.append(f"{vid}: bad settings block")
            bat = fw.get("battery")
            if not isinstance(bat, dict) or as_int(bat.get("bar_code_addr")) is None \
                    or not isinstance(bat.get("ok_codes"), list) or not isinstance(bat.get("meaning"), dict):
                err.append(f"{vid}: bad battery block")
            ar = fw.get("areas")
            if not isinstance(ar, dict) or not isinstance(ar.get("tested"), list) \
                    or not isinstance(ar.get("known"), dict):
                err.append(f"{vid}: bad areas block")
            else:
                for t in ar["tested"]:
                    if as_int(t) is None:
                        err.append(f"{vid}: areas.tested entry {t!r} is not a number")
                for k, v in ar["known"].items():
                    if k.startswith("_"):
                        continue
                    if as_int(k) is None or not isinstance(v, dict) or not isinstance(v.get("name"), str) \
                            or not isinstance(v.get("model"), str):
                        err.append(f"{vid}: bad area {k}")
            ls = fw.get("loader_status")
            if not isinstance(ls, dict) or as_int(ls.get("addr")) is None \
                    or as_int(ls.get("payload_addr")) is None:
                err.append(f"{vid}: bad loader_status block")
            tp = fw.get("test_payload")
            exp = tp.get("expect") if isinstance(tp, dict) else None
            if not isinstance(tp, dict) or not isinstance(tp.get("path"), str) or not tp.get("path") \
                    or not _is_sha(tp.get("sha256")) or not isinstance(exp, dict) or not all(
                        k in exp for k in ("open_rc", "bytes_read", "ret", "min_tries", "cell")):
                err.append(f"{vid}: bad test_payload block")
            elif not all(is_int(exp.get(k)) for k in ("open_rc", "bytes_read", "min_tries")) \
                    or as_int(exp.get("ret")) is None or as_int(exp.get("cell")) is None:
                err.append(f"{vid}: test_payload.expect needs numeric open_rc, bytes_read, ret, min_tries, cell")
            rk = fw.get("ram_key")
            if not isinstance(rk, dict) or as_int(rk.get("key_addr")) is None \
                    or not isinstance(rk.get("block"), str) or not rk.get("block") \
                    or not isinstance(rk.get("tool"), str) or not rk.get("tool"):
                err.append(f"{vid}: bad ram_key block")
            else:
                blk = blocks.get(rk["block"])
                if not isinstance(blk, dict) or as_int(blk.get("addr")) is None \
                        or not (is_int(blk.get("len")) and blk["len"] > 0):
                    err.append(f"{vid}: ram_key.block {rk['block']!r} is not a valid block")
                else:
                    key = as_int(rk["key_addr"])
                    base = as_int(blk["addr"])
                    if key < base or key + 64 > base + blk["len"]:
                        err.append(f"{vid}: ram_key.key_addr must be inside block {rk['block']!r}")
            un = fw.get("unrestricted")
            if not isinstance(un, dict) or not is_int(un.get("init_state")) or not is_int(un.get("pal_latch")):
                err.append(f"{vid}: bad unrestricted block")
            op = fw.get("official_package")
            if not isinstance(op, dict) or not _is_sha(op.get("sha256")) \
                    or not (is_int(op.get("size")) and op["size"] > 0) \
                    or not isinstance(op.get("search"), list) or not isinstance(op.get("download"), str) \
                    or not isinstance(op.get("download_site"), str) or not isinstance(op.get("name"), str) \
                    or not op.get("name"):
                err.append(f"{vid}: bad official_package block")
            else:
                if not all(isinstance(s, str) and s for s in op["search"]):
                    err.append(f"{vid}: official_package.search entries must be non-empty strings")
                if "zip_sha256" in op and not _is_sha(op["zip_sha256"]):
                    err.append(f"{vid}: official_package.zip_sha256 is not a sha256")
            cr = fw.get("calibration_ram")
            if cr is not None and (not isinstance(cr, dict) or as_int(cr.get("addr")) is None
                                   or not (is_int(cr.get("len")) and cr["len"] > 0)):
                err.append(f"{vid}: bad calibration_ram block")
        unsupported = d.get("known_unsupported", [])
        if not isinstance(unsupported, list):
            err.append("known_unsupported must be a list")
            unsupported = []
        for u in unsupported:
            if not isinstance(u, dict) or as_int(u.get("version_word")) is None:
                err.append("known_unsupported entries need a numeric version_word")
                continue
            if not isinstance(u.get("message"), str) or not u["message"].strip():
                err.append("known_unsupported entries need a non-empty message")
            if h(u["version_word"]) in seen:
                err.append(f"version {u['version_word']} is both supported and unsupported")
        if err:
            raise InstallerError("target data is invalid:\n  " + "\n  ".join(err))

    # ---------------------------------------------------------------- lookups
    @property
    def usb(self) -> tuple[int, int]:
        return h(self.data["usb"]["vid"]), h(self.data["usb"]["pid"])

    @property
    def version_word_addr(self) -> int:
        return h(self.data["version_word_addr"])

    @property
    def public_key_le(self) -> str:
        return self.data["project_key"]["public_key_le"]

    @property
    def key_path(self) -> str:
        return self.data["project_key"]["path"]

    def profile(self, version_word: int) -> Optional[dict]:
        for fw in self.data["firmware"]:
            if h(fw["version_word"]) == version_word:
                return fw
        return None

    def profile_by_id(self, fid: str) -> dict:
        for fw in self.data["firmware"]:
            if fw["id"] == fid:
                return fw
        raise InstallerError(f"no firmware profile {fid!r} in {self.source}")

    def unsupported(self, version_word: int) -> Optional[dict]:
        for u in self.data.get("known_unsupported", []):
            if h(u["version_word"]) == version_word:
                return u
        return None


# -------------------------------------------------------------------- facts and decision

@dataclass
class CameraFacts:
    """Everything the read-only check collects. Values are raw; None = not read."""
    usb_strings: dict = field(default_factory=dict)
    version_word: Optional[int] = None
    identity: Optional[bytes] = None              # words read from the settings area, little-endian bytes
    init_state: Optional[int] = None
    area_code: Optional[int] = None
    region_gate: Optional[int] = None
    pal_latch: Optional[int] = None
    hw_latch: Optional[int] = None
    battery_code: Optional[int] = None
    blocks: dict = field(default_factory=dict)    # name -> sha256 of the RAM block
    samples: dict = field(default_factory=dict)   # hex addr -> sha256
    loader_status: Optional[tuple] = None         # open_rc, bytes_read, ret, tries, cell
    payload_head: Optional[bytes] = None


@dataclass
class Decision:
    supported: bool
    state: str                 # stock | keyed | installed | unknown | n/a
    exit_code: int
    reasons: list = field(default_factory=list)   # why refused / problems (plain language)
    notes: list = field(default_factory=list)     # informational lines
    profile: Optional[dict] = None
    battery_ok: bool = False
    loader_ok: Optional[bool] = None
    region_released: Optional[bool] = None        # initial-settings state 0, as on the owner's camera
    unrestricted: Optional[bool] = None           # state 0 and PAL latch 0 (owner's effective video state)
    area_tested: Optional[bool] = None
    area_name: str = "?"
    model: str = "?"

    def summary(self) -> str:
        return ("SUPPORTED" if self.supported else "NOT SUPPORTED") + f", state: {self.state}"


def parse_identity(raw: bytes) -> tuple[str, str]:
    """Identity block: 'Panasonic' padded to 32 bytes, then the model name (GX80_MOD_STATUS.md step 2, word 0x5EA0)."""
    man = raw[:32].split(b"\0")[0].decode("ascii", "replace")
    model = raw[32:].split(b"\0")[0].decode("ascii", "replace")
    return man, model


def area_info(profile: dict, code: int) -> Optional[dict]:
    for k, v in profile["areas"]["known"].items():
        if h(k) == code:
            return dict(v, tested=k in profile["areas"]["tested"] or any(h(x) == code for x in profile["areas"]["tested"]))
    return None


def classify_state(profile: dict, facts: CameraFacts) -> str:
    b = profile["blocks"]
    key, hook, ldr = facts.blocks.get("key"), facts.blocks.get("hook"), facts.blocks.get("ldr")
    if key == b["key"]["official"] and hook == b["hook"]["official"] and ldr == b["ldr"]["official"]:
        return "stock"
    if key == b["key"]["custom"] and hook == b["hook"]["official"] and ldr == b["ldr"]["official"]:
        return "keyed"
    if key == b["key"]["custom"] and hook == b["hook"]["loader"] and ldr == b["ldr"]["loader"]:
        return "installed"
    return "unknown"


def check_loader_status(profile: dict, facts: CameraFacts) -> Optional[bool]:
    """True if the loader ran the project's test payload exactly as after the owner's third flash, or if it has
    already booted a real NOVA GXLD payload (standalone or dispatcher) and returned its task ID."""
    if facts.loader_status is None:
        return None
    e = profile["test_payload"]["expect"]
    open_rc, nread, ret, tries, cell = facts.loader_status
    if open_rc != e["open_rc"] or tries < e["min_tries"]:
        return False
    if nread == e["bytes_read"] and ret == h(e["ret"]) and cell == h(e["cell"]):
        return True
    if (nread > e["bytes_read"] and 0 < ret <= 219
            and isinstance(facts.payload_head, (bytes, bytearray)) and facts.payload_head[:4] == b"GXLD"):
        return True
    return False


UNKNOWN_VERSION = ("This camera has firmware version word 0x{v:04x}, which the installer does not know. "
                   "Fix: update the camera to Panasonic's official firmware 1.3 the normal way (Panasonic support "
                   "site, MENU > Setup > Version Disp. shows the version), then start the installer again.")


# Panasonic uses one file name per body, and each camera looks only for its own: DMC-GX80 -> GX80_V13.bin,
# DMC-GX85 -> GX85_V13.bin, DMC-GX7MK2 -> GX7M2V13.bin. Firmware 1.2 uses _V12; the image is the same.
CARD_PREFIX = {"DMC-GX80": "GX80_", "DMC-GX85": "GX85_", "DMC-GX7MK2": "GX7M2"}


def _body_suffix(name: str) -> str:
    """The part after the body prefix ('V13.bin' for 'GX80_V13.bin')."""
    for pre in CARD_PREFIX.values():
        if len(name) > len(pre) and name.upper().startswith(pre):
            return name[len(pre):]
    return name


def body_file_names(name: str) -> set:
    """Every body's name for a firmware file (GX80_V13.bin -> GX80_V13.bin, GX85_V13.bin, GX7M2V13.bin)."""
    suffix = _body_suffix(name)
    if suffix == name:
        return {name}
    return {pre + suffix for pre in CARD_PREFIX.values()}


def card_file_name(prof: dict, model: Optional[str]) -> str:
    """The card file name the detected model looks for (GX80_V13.bin -> GX85_V13.bin for a DMC-GX85)."""
    name = prof["card_name"]
    suffix = _body_suffix(name)
    pre = CARD_PREFIX.get((model or "").strip().upper())
    return pre + suffix if pre and suffix != name else name


def card_file_names(prof: dict) -> set:
    """Every body's card file name for this version (to park a leftover file for another body too)."""
    return body_file_names(prof["card_name"])


def decide(t: Targets, facts: CameraFacts) -> Decision:
    if facts.version_word is None:
        return Decision(False, "n/a", EXIT_REFUSED, ["The camera's firmware version could not be read."])
    prof = t.profile(facts.version_word)
    if prof is None:
        u = t.unsupported(facts.version_word)
        return Decision(False, "n/a", EXIT_REFUSED, [u["message"] if u else UNKNOWN_VERSION.format(v=facts.version_word)])
    d = Decision(True, "unknown", EXIT_OK, profile=prof)
    d.notes.append(f"firmware {prof['label']} (version word 0x{facts.version_word:04x})")
    model_problem = False

    ident = prof["identity"]
    if facts.identity is None:
        d.reasons.append("The camera model could not be read.")
        model_problem = True
    else:
        man, model = parse_identity(facts.identity)
        d.model = model
        d.profile = dict(prof, card_name=card_file_name(prof, model))
        d.notes.append(f"model: {man} {model}")
        if man != ident["manufacturer"] or model not in ident["models"]:
            d.reasons.append(f"This camera reports itself as '{man} {model}'. Only the Panasonic DMC-GX80 / "
                             "DMC-GX85 / DMC-GX7MK2 is supported.")
            model_problem = True

    if facts.area_code is None:
        d.reasons.append("The camera's region code could not be read.")
        model_problem = True
    else:
        a = area_info(prof, facts.area_code)
        if a is None:
            d.reasons.append(f"The camera's region code 0x{facts.area_code:03x} is not one the firmware names. "
                             "The installer cannot identify this camera and will not touch it.")
            model_problem = True
        else:
            d.area_name, d.area_tested = a["name"], a["tested"]
            d.notes.append(f"region: {a['name']} (code 0x{facts.area_code:03x}, sold as {a['model']})"
                           + ("" if a["tested"] else " - not tested yet with this installer"))

    if facts.init_state is not None:
        d.region_released = facts.init_state == prof["unrestricted"]["init_state"]
        d.notes.append(f"initial-settings state {facts.init_state} "
                       "(0 = regional rules off, like the developer's camera; 1 = retail; 2 = service mode)")
    if facts.pal_latch is not None and facts.init_state is not None:
        d.unrestricted = d.region_released and facts.pal_latch == prof["unrestricted"]["pal_latch"]
    if facts.hw_latch is not None:
        d.notes.append(f"hardware recording-limit latch: {facts.hw_latch} "
                       "(0 = firmware applies the 29:59 limit, as on the developer's camera; NOVA lifts it)")

    bad = [a for a, want in prof["samples"].items() if not a.startswith("_") and facts.samples.get(a) != want]
    if bad:
        d.reasons.append(f"{len(bad)} parts of the camera's firmware differ from Panasonic's official "
                         f"{prof['label']}. Fix: take the card out, take the battery out for 10 seconds, put it back, "
                         "and try again. If it still happens, this camera has modified firmware that the installer "
                         "does not know.")
    if facts.blocks.get("version") != prof["blocks"]["version"]["official"]:
        d.reasons.append("The firmware version area differs from Panasonic's official firmware.")

    d.state = classify_state(prof, facts)
    if d.state == "unknown":
        d.reasons.append("The camera's firmware has been changed in a way the installer does not know. "
                         "It will not touch it.")
    d.loader_ok = check_loader_status(prof, facts) if d.state == "installed" else None

    bat = prof["battery"]
    if facts.battery_code is not None:
        d.battery_ok = facts.battery_code in bat["ok_codes"]
        d.notes.append(f"battery: {bat['meaning'].get(str(facts.battery_code), 'unknown')}")

    if d.reasons:
        d.supported = False
        d.exit_code = EXIT_REFUSED if model_problem else EXIT_VERIFY
    return d
