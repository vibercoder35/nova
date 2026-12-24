"""The firmware package: locate the file the owner's camera runs, verify it, and rebuild it offline in-process
(gx80inst.aes5 + gx80inst.rebuild), sign it with the existing gx80_sign.py and confirm the rebuild is bit-identical."""
from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Optional

from . import EXIT_START, EXIT_VERIFY, EXIT_WRITE, InstallerError, paths
from .targets import Targets, body_file_names, h

UPD_MAGIC = b"UPD\0"
MODEL_CODE = b"MC262"     # package model field at file offset 0x0c (GX80 internal model code, research doc 01)
MAX_ZIP_MEMBERS = 32
MAX_ZIP_EXTRA_BYTES = 1 << 20


def sha_file(p: Path) -> str:
    d = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            d.update(chunk)
    return d.hexdigest()


def _sign_module():
    root = str(paths.repo_root())
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        import gx80_sign  # existing project script: P-256 sign / verify, pure Python
    except ImportError as e:
        raise InstallerError(f"cannot load gx80_sign.py from {root}: {e}") from None
    return gx80_sign


def package_path(prof: dict, name: str) -> Path:
    try:
        rel = prof["packages"][name]["file"]
    except KeyError:
        raise InstallerError(f"no package {name!r} for firmware {prof['id']}") from None
    return paths.packages_root() / rel


def verify_package(t: Targets, prof: dict, name: str, data: Optional[bytes] = None) -> dict:
    """Full offline check of one package file. Returns facts; raises InstallerError(EXIT_VERIFY) on mismatch."""
    p = prof["packages"][name]
    path = package_path(prof, name)
    if data is None:
        if not path.is_file():
            raise InstallerError(f"package file not found: {path}", EXIT_START)
        try:
            data = path.read_bytes()
        except OSError as e:
            raise InstallerError(f"package file {path} cannot be read ({e}). Fix: download the complete "
                                 "installer again.", EXIT_START) from None
    problems = []
    if len(data) != p["size"]:
        problems.append(f"size {len(data)} != {p['size']}")
    digest = hashlib.sha256(data).hexdigest()
    if digest != p["sha256"]:
        problems.append(f"SHA-256 {digest} != expected {p['sha256']}")
    if data[:4] != UPD_MAGIC or data[0x0c:0x0c + len(MODEL_CODE)] != MODEL_CODE:
        problems.append("not a GX80 (MC262) update package")
    if len(data) >= 0x44:
        crc = zlib.crc32(data[0x200:]) & 0xFFFFFFFF
        if struct.unpack_from("<I", data, 0x40)[0] != crc:
            problems.append("outer CRC32 does not match")
    else:
        problems.append("file is too short to be a GX80 update package")
    sig_ok = False
    if not problems:
        gs = _sign_module()
        sig_ok = gs.verify(bytes.fromhex(t.public_key_le), gs.extent(data), bytes(data[0x220:0x260]))
        if not sig_ok:
            problems.append("signature does not verify with the project public key")
    if problems:
        raise InstallerError(f"package {path.name} failed verification: " + "; ".join(problems), EXIT_VERIFY)
    header = struct.unpack_from("<H", data, 0x1c)[0] if len(data) >= 0x1e else 0
    return {"path": str(path), "sha256": digest, "size": len(data), "signature": "valid (project key)",
            "header_version": f"0x{header:04x}"}


# ---------------------------------------------------------------------------- key guard

def project_key_path(t: Targets) -> Path:
    return paths.repo_root() / t.key_path


def check_project_key(t: Targets) -> Path:
    """gx80_sign.keyfile() silently CREATES a new random key when the file is missing. Never let that happen:
    the key file must exist and its public key must be the one in the owner's camera."""
    kp = project_key_path(t)
    if not kp.is_file():
        raise InstallerError(f"project key not found at {kp}. It is required for the RAM key step and for the "
                             "rebuild self-test. (The installer never creates a key.)", EXIT_START)
    gs = _sign_module()
    try:
        obj = json.loads(kp.read_text(encoding="utf-8"))
        if not isinstance(obj, dict) or not isinstance(obj.get("d"), str):
            raise TypeError("missing or non-string private key 'd'")
        d = int(obj["d"], 16)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise InstallerError(f"project key file {kp} is unreadable: {e}", EXIT_START) from None
    curve_n = getattr(gs, "n", None)
    if d <= 0 or (isinstance(curve_n, int) and d >= curve_n):
        raise InstallerError(f"project key file {kp} is unreadable: private key 'd' is outside 1..n-1", EXIT_START)
    pub = gs.pub_le(d).hex()
    if pub != t.public_key_le:
        raise InstallerError(f"the key in {kp} is not the project key installed on the owner's camera "
                             f"(public key {pub[:16]}... != {t.public_key_le[:16]}...)", EXIT_VERIFY)
    return kp


# ---------------------------------------------------------------------------- rebuild self-test

def official_names(prof: dict) -> list[str]:
    """Every name Panasonic uses for this firmware (same image for DMC-GX80, DMC-GX85 and DMC-GX7 Mark II)."""
    o = prof["official_package"]
    return [o["name"]] + sorted(n for n in body_file_names(o["name"]) if n != o["name"])


def official_name_for(prof: dict) -> str:
    """The official .bin name for the detected camera body (GX85_V13.bin for a DMC-GX85). Before a model is
    detected (for example the CLI package command), this is the canonical GX80 name."""
    names = official_names(prof)
    card = Path(prof.get("card_name") or prof["official_package"]["name"]).name
    return next((n for n in names if n.upper() == card.upper()), prof["official_package"]["name"])


def _ordered_official_names(prof: dict) -> list[str]:
    """All body names for this firmware version, with the detected model's own name first."""
    preferred = official_name_for(prof)
    return [preferred] + [n for n in official_names(prof) if n != preferred]


def official_candidates(prof: dict, explicit: Optional[str] = None) -> list[Path]:
    o = prof["official_package"]
    names = _ordered_official_names(prof)
    cands = [str(explicit)] if explicit else []
    env = os.environ.get("GX80_OFFICIAL_" + prof["id"].replace("v", "V").replace(".", ""))
    if env:
        cands.append(env)
    search = []
    for s in o["search"]:
        s = os.path.expanduser(s)
        search.append(Path(s if os.path.isabs(s) else str(paths.repo_root() / s)))
    # Try the detected model's own Panasonic name in every search folder before any other body's name.
    for name in names:
        stem = Path(name).stem
        cands.extend(str(p.with_name(stem + p.suffix)) for p in search)
    for p in search:
        if str(p) not in cands:         # a custom search entry whose name is not an official body name
            cands.append(str(p))
    return [Path(c) for c in cands if c]


def _extract_zip_member(z: zipfile.ZipFile, info: zipfile.ZipInfo, archive: Path, dst: Path,
                        expected_size: int, expected_sha: str, display_name: str) -> None:
    """Stream one member to a temp file, check its exact size and SHA-256, then replace dst atomically."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + dst.name + ".", suffix=".tmp", dir=str(dst.parent))
    try:
        h = hashlib.sha256()
        got = 0
        with os.fdopen(fd, "wb") as f:
            fd = -1
            with z.open(info) as src:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > expected_size:
                        raise InstallerError(f"{archive}: {display_name} is larger than expected "
                                             f"({expected_size} bytes).", EXIT_VERIFY)
                    h.update(chunk)
                    f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
        if got != expected_size or h.hexdigest() != expected_sha:
            raise InstallerError(f"{archive}: {display_name} is not Panasonic's official {display_name} "
                                 f"firmware (expected {expected_size} bytes, SHA-256 {expected_sha}).", EXIT_VERIFY)
        os.replace(tmp, dst)
        tmp = None
    except InstallerError:
        raise
    except (zipfile.BadZipFile, EOFError, RuntimeError, NotImplementedError, zlib.error) as e:
        raise InstallerError(f"{archive}: cannot unpack {display_name} ({e}). Fix: download the archive again.",
                             EXIT_VERIFY) from None
    except OSError as e:
        raise InstallerError(f"cannot unpack {archive} to {dst}: {e}", EXIT_WRITE) from None
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def find_official(prof: dict, explicit: Optional[str] = None) -> Path:
    """The official Panasonic package (only needed to build or self-test project packages). When the model is known,
    its own file name is preferred; any body's .bin or the .zip that contains it is accepted (same image). The .zip
    is unpacked into the work folder under the official .bin name of the image inside it. A damaged candidate is
    remembered, and the remaining candidates are still tried; its error is reported only if none works."""
    o = prof["official_package"]
    names = official_names(prof)
    ordered = _ordered_official_names(prof)
    cands = official_candidates(prof, explicit)
    canonical_zip = Path(o["name"]).with_suffix(".zip").name
    zip_sha = o.get("zip_sha256")
    errors: list[InstallerError] = []
    for p in cands:
        try:
            if not p.is_file():
                continue
            if p.suffix.lower() == ".zip":
                # The outer hash is known for Panasonic's canonical archive; other bodies ship the same image
                # under their own archive name, so their inner file is checked by content hash instead.
                if zip_sha and p.name.upper() == canonical_zip.upper() and sha_file(p) != zip_sha:
                    raise InstallerError(f"{p} is not Panasonic's official {prof['label']} archive (the archive "
                                         f"SHA-256 does not match). Fix: download {canonical_zip} again from "
                                         "Panasonic.", EXIT_VERIFY)
                with zipfile.ZipFile(p) as z:
                    infos = z.infolist()
                    if len(infos) > MAX_ZIP_MEMBERS:
                        raise InstallerError(f"{p} has too many archive entries ({len(infos)}; limit "
                                             f"{MAX_ZIP_MEMBERS}). Fix: download the official archive again.", EXIT_VERIFY)
                    all_names = [i.filename for i in infos]
                    if len({n.upper() for n in all_names}) != len(all_names):
                        raise InstallerError(f"{p} has duplicate archive entry names. Fix: download the official "
                                             "archive again.", EXIT_VERIFY)
                    if sum(i.file_size for i in infos) > o["size"] + MAX_ZIP_EXTRA_BYTES:
                        raise InstallerError(f"{p} expands to more than expected for the official firmware. Fix: "
                                             "download the official archive again.", EXIT_VERIFY)
                    match = None
                    for want in ordered:
                        hits = [i for i in infos if not i.is_dir()
                                and Path(i.filename).name.upper() == want.upper()]
                        if len(hits) > 1:
                            raise InstallerError(f"{p} has more than one {want} entry. Fix: download the official "
                                                 "archive again.", EXIT_VERIFY)
                        if hits:
                            match = (hits[0], want)
                            break
                    if match is None:
                        continue
                    info, unpacked_name = match
                    if info.flag_bits & 0x1:
                        raise InstallerError(f"{p}: the {unpacked_name} entry is encrypted and cannot be read.",
                                             EXIT_VERIFY)
                    dst = paths.work_dir() / "official" / unpacked_name
                    if not (dst.is_file() and dst.stat().st_size == o["size"]
                            and sha_file(dst) == o["sha256"]):
                        _extract_zip_member(z, info, p, dst, o["size"], o["sha256"], unpacked_name)
                    p = dst
            if p.stat().st_size == o["size"] and sha_file(p) == o["sha256"]:
                return p
            raise InstallerError(f"{p} is not Panasonic's official {prof['label']} firmware (Panasonic ships it as "
                                 f"{', '.join(names)}; expected {o['size']} bytes, SHA-256 {o['sha256']}).",
                                 EXIT_VERIFY)
        except zipfile.BadZipFile as e:
            errors.append(InstallerError(f"{p} is not a valid zip archive ({e}). Fix: download the official "
                                         "archive again.", EXIT_VERIFY))
        except InstallerError as e:
            errors.append(e)
        except OSError as e:
            errors.append(InstallerError(f"{p} cannot be read ({e}). Fix: check the file and try again.", EXIT_VERIFY))
    if errors:
        raise errors[0]
    raise InstallerError(official_missing_text(prof), EXIT_START)


def official_missing_text(prof: dict) -> str:
    o = prof["official_package"]
    names = official_names(prof)
    return (f"The official Panasonic firmware file for version {prof['label']} is needed for this step "
            f"but was not found.\n"
            f"  Download: {o['download']}\n"
            f"  Panasonic support site: {o['download_site']}\n"
            f"  Unpack it if needed and put it into your Downloads folder (for example ~/Downloads); in the "
            f"graphical installer you can also choose the file when asked. (The installer's own folder may be "
            f"read-only.)\n"
            f"  File names: {', '.join(names)} (the same image for DMC-GX80, DMC-GX85 and DMC-GX7 Mark II; "
            f"a .zip is read directly).\n"
            f"  The file must be exactly {o['size']} bytes with SHA-256 {o['sha256']}.")


def rebuild_prerequisites() -> list[str]:
    """Kept for callers and tests: the rebuild runs in-process with the modules shipped in the installer, so no
    extra tool is needed. Returns the missing items (always empty). The official Panasonic file and the project key
    are checked separately, with their own messages (find_official, check_project_key)."""
    return []


def recipe_patches(t: Targets, prof: dict, name: str) -> dict:
    """The patches for one package as {component: [(offset, bytes), ...]}, derived from the project's own sources
    (loader JSON, project public key). Consumed directly by gx80inst.rebuild.rebuild()."""
    out: dict[str, list] = {}
    for step in prof["packages"][name]["recipe"]:
        comp = out.setdefault(step["component"], [])
        if step["kind"] == "pubkey":
            comp.append((h(step["offset"]), bytes.fromhex(t.public_key_le)))
        elif step["kind"] == "loader_json":
            p = paths.repo_root() / step["path"]
            try:
                j = json.loads(p.read_text())
            except (OSError, ValueError) as e:
                raise InstallerError(f"the loader description {p} cannot be read ({e}). Fix: download the complete "
                                     "installer again.", EXIT_START) from None
            try:
                base = h(step["link_base"])
                comp.append((j["blob_addr"] - base, bytes.fromhex(j["blob"])))
                for hk in j["hooks"]:
                    addr = h(hk["addr"]) if isinstance(hk["addr"], str) else hk["addr"]
                    comp.append((addr - base, bytes.fromhex(hk["new"])))
            except (KeyError, TypeError, ValueError) as e:
                raise InstallerError(f"the loader description {p} is invalid ({e!r}). Fix: download the complete "
                                     "installer again.", EXIT_START) from None
        else:
            raise InstallerError(f"unknown recipe step {step['kind']!r}")
    return out


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write `data` to `path` atomically: a temp file in the same folder, fsync, then os.replace. A crash or a
    failed write never leaves a partial file under the final name, and never damages an existing one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        tmp = None
        try:                                   # make the rename itself durable where the OS supports it
            if hasattr(os, "O_DIRECTORY"):
                dfd = os.open(str(path.parent), os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
        except OSError:
            pass
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def bump_header(prof: dict, data: bytearray) -> None:
    """Header version 1.20 -> 1.21 (two bytes; found by comparing the official file with the flashed packages).
    The camera's reported version is unaffected (it comes from program, research doc 03)."""
    for b in prof["header_bump"]:
        off, old, new = h(b["offset"]), h(b["old"]), h(b["new"])
        if data[off] != old:
            raise InstallerError(f"header byte at 0x{off:x} is 0x{data[off]:02x}, expected 0x{old:02x}", EXIT_VERIFY)
        data[off] = new


def build_package(t: Targets, prof: dict, name: str, out: Path, runner, ui, official: Optional[str] = None,
                  keep: bool = False) -> Optional[str]:
    """Build one project package from the official Panasonic file, in-process and cross-platform: recipe patches
    (gx80inst.rebuild + gx80inst.aes5), header version +1 (two bytes), ECDSA signature with the project key
    (gx80_sign). Returns its SHA-256 (None in dry-run). The result is checked bit-identical to the published
    candidate by rebuild_selftest."""
    from . import aes5, rebuild as rebuildmod
    kp = check_project_key(t)
    off = find_official(prof, official)
    ui.say(f"Building '{name}' for firmware {prof['label']} from {off.name} "
           "(a few seconds per patched component; nothing is written to the camera) ...")
    if runner.dry_run:
        ui.say("  [dry-run] would patch the program, raise the header version by one and sign with the project key")
        return None
    if not aes5.selftest():
        raise InstallerError("the built-in AES codec failed its self-test; refusing to build a package", EXIT_VERIFY)
    try:
        firmware = off.read_bytes()
    except OSError as e:
        raise InstallerError(f"the official Panasonic firmware file {off} cannot be read ({e}). Fix: download it "
                             "again from Panasonic's support site.", EXIT_START) from None
    patches = recipe_patches(t, prof, name)
    try:
        rebuilt = bytearray(rebuildmod.rebuild(firmware, patches, progress=lambda c: ui.say(f"  patched {c}")))
    except (ValueError, KeyError, TypeError) as e:
        raise InstallerError(f"the project package '{name}' could not be rebuilt from {off.name} ({e}). Fix: "
                             "download the complete installer again (or check the official file).",
                             EXIT_START) from None
    bump_header(prof, rebuilt)
    try:
        signed = _sign_in_process(t, kp, bytes(rebuilt))
    except InstallerError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise InstallerError(f"the project key {kp} could not sign the package ({e}). Fix: download the complete "
                             "installer again.", EXIT_START) from None
    try:
        atomic_write_bytes(out, signed)
        return sha_file(out)
    except OSError as e:
        raise InstallerError(f"the built package {out} could not be written ({e}). Fix: check that the folder is "
                             "writable and has free space, then try again.", EXIT_WRITE) from None


def _sign_in_process(t: Targets, key_path: Path, data: bytes) -> bytes:
    """Apply the project ECDSA P-256 signature with gx80_sign (pure Python) and recompute the outer CRC32."""
    gs = _sign_module()
    d = int(json.loads(Path(key_path).read_text())["d"], 16)
    fw = bytearray(data)
    ext = gs.extent(fw)
    sig = gs.sign(d, ext)
    if not gs.verify(bytes.fromhex(t.public_key_le), ext, sig):
        raise InstallerError("the signature did not verify against the project public key", EXIT_VERIFY)
    fw[0x220:0x260] = sig
    struct.pack_into("<I", fw, 0x40, zlib.crc32(bytes(fw[0x200:])) & 0xFFFFFFFF)
    return bytes(fw)


def rebuild_selftest(t: Targets, prof: dict, names: list[str], runner, ui, official: Optional[str] = None,
                     keep: bool = False) -> bool:
    """Rebuild each package into the work folder and compare with the expected SHA-256 (bit-identical)."""
    ok = True
    for name in names:
        exp = prof["packages"][name]["sha256"]
        s = paths.work_dir() / "rebuild" / f"{prof['id']}-{name}.signed.bin"
        got = build_package(t, prof, name, s, runner, ui, official, keep)
        if got is None:
            continue
        same = got == exp
        ok &= same
        ui.say(f"  {name}: rebuilt SHA-256 {got} -> "
               + (f"BIT-IDENTICAL to {prof['packages'][name]['file']}" if same else f"DIFFERENT from {exp}"))
        if not keep:
            s.unlink(missing_ok=True)
    return ok
