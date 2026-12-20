"""Self-contained, cross-platform offline rebuild of a GX80 UPD package (no C compiler, no external repo).

It reproduces exactly what the maintainer's gx80_rebuild.py does, but with the pure-Python codec (aes5.py) instead of
the Linux `panasonic_aes5` binary, and with the UPD directory parser vendored here instead of the reference project's
tz30_control_verify.py. Correctness is not assumed: the installer rebuilds the known-good candidate packages and
checks the result is bit-identical to their published SHA-256 before trusting any of this (package.rebuild_selftest).

No camera I/O, no networking. The ECDSA signature is applied afterwards by the existing gx80_sign.py.
"""
from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path

from . import aes5

KEY = bytes.fromhex("83fb5ef0c369cfa8961284c73fc82090")   # AES-5 content key (research doc 01 / GX80_MOD_STATUS KR)
MODEL = b"MC262"


def records(data: bytes, expected_model: bytes = MODEL) -> list:
    """Parse the UPD directory. Faithful port of tz30_control_verify.records (stdlib only)."""
    if len(data) < 0x600 or data[:4] != b"UPD\0" or data[12:28].split(b"\0")[0] != expected_model:
        raise ValueError("Unexpected model or UPD marker")
    if struct.unpack_from("<II", data, 4) != (512, 512):
        raise ValueError("Unexpected header length or format revision")
    if data[:0x40] != data[0x2A0:0x2E0]:
        raise ValueError("Repeated header differs")
    if data[0x200:0x20C] != b"panasonic\0\0\0":
        raise ValueError("Inner vendor marker differs")
    if struct.unpack_from("<I", data, 0x3C)[0] != len(data) - 512:
        raise ValueError("Body length differs")
    if struct.unpack_from("<I", data, 0x40)[0] != zlib.crc32(data[512:]):
        raise ValueError("Outer body CRC differs")
    count = struct.unpack_from("<I", data, 0x2E8)[0]
    if not 0 < count <= 64 or 0x2EC + count * 0x5C > len(data):
        raise ValueError("Directory bounds differ")
    result = []
    for i in range(count):
        at = 0x2EC + i * 0x5C
        name, relative, size, dest, flags, field32, field16, reserved = struct.unpack_from(
            "<12s4I32s16s16s", data, at)
        start = relative + 512
        if start < 0x2EC + count * 0x5C or start + size > len(data) or size % 16:
            raise ValueError("Component range differs")
        result.append({"name": name.split(b"\0")[0].decode("ascii"),
                       "file_offset": start, "bytes": size, "flags": flags,
                       "field32": field32.hex(), "field16": field16.hex()})
    ordered = sorted((r for r in result if r["bytes"]), key=lambda r: r["file_offset"])
    if any(a["file_offset"] + a["bytes"] > b["file_offset"] for a, b in zip(ordered, ordered[1:])):
        raise ValueError("Overlapping nonempty components")
    if len({r["name"] for r in result}) != count:
        raise ValueError("Duplicate component names")
    return result


# Decrypted-plaintext cache ((sha256 of the component ciphertext, IV) -> plaintext). The official program is the
# same input for every package built in a session, so it is decrypted only once even when several packages are built.
_PLAIN_CACHE: dict = {}


def _decrypt_cached(raw: bytes, iv_hex: str) -> bytes:
    key = (hashlib.sha256(raw).digest(), iv_hex)
    plain = _PLAIN_CACHE.get(key)
    if plain is None:
        plain = aes5.cbc(raw, KEY, bytes.fromhex(iv_hex), encrypt=False)
        _PLAIN_CACHE[key] = plain
    return plain


def rebuild(firmware: bytes, patches: dict, progress=None) -> bytes:
    """Return the rebuilt (unsigned) package bytes. `patches` maps component name -> list of (offset, bytes).

    Mirrors gx80_rebuild.py: decrypt flags==3 components, apply patches to the plaintext, store the new plaintext
    SHA-256 in the directory (record+0x1C, 32 bytes), re-encrypt, recompute the outer body CRC32 at 0x40.
    """
    entries = records(firmware)
    known = {entry["name"] for entry in entries}
    unknown = sorted(name for name in patches if name not in known)
    if unknown:
        raise ValueError("Patch for unknown component(s): " + ", ".join(unknown))
    rebuilt = bytearray(firmware)
    for index, entry in enumerate(entries):
        name, size = entry["name"], entry["bytes"]
        if name not in patches:
            # Unchanged component: its ciphertext and its directory SHA-256 are already the correct ones (a
            # decrypt->re-encrypt round-trip is an identity, so re-processing it would reproduce the same bytes).
            # The rebuild-selftest confirms the whole package is bit-identical to the published candidate.
            continue
        if not size:
            raise ValueError(f"Patch for empty component {name}")
        raw = firmware[entry["file_offset"]:entry["file_offset"] + size]
        comp_patches = patches[name]
        if entry["flags"] == 3:
            plain = _decrypt_cached(raw, entry["field16"])
        elif entry["flags"] == 2:
            plain = raw
        else:
            raise ValueError(f"Unreviewed flags {entry['flags']} for {name}")
        if len(plain) != size:
            raise ValueError(f"Codec length differs for {name}")
        mutable = bytearray(plain)
        first = size
        for offset, blob in comp_patches:
            if offset < 0 or offset + len(blob) > len(mutable):
                raise ValueError(f"Patch outside {name}: {offset:#x}+{len(blob)}")
            mutable[offset:offset + len(blob)] = blob
            first = min(first, offset)
        new_plain = bytes(mutable)
        record_at = 0x2EC + index * 0x5C
        rebuilt[record_at + 0x1C:record_at + 0x3C] = hashlib.sha256(new_plain).digest()
        if entry["flags"] == 3:
            # CBC: a change at plaintext block b leaves ciphertext blocks 0..b-1 untouched, so re-encrypt only from
            # the first changed block, chaining from the original ciphertext block before it. Bit-identical to a
            # full re-encrypt (confirmed by the bit-identical self-test).
            b = (first // 16) * 16
            if b == 0:
                new_raw = raw[:0] + aes5.cbc(new_plain, KEY, bytes.fromhex(entry["field16"]), encrypt=True)
            else:
                new_raw = raw[:b] + aes5.cbc(new_plain[b:], KEY, raw[b - 16:b], encrypt=True)
        else:
            new_raw = new_plain
        if len(new_raw) != size:
            raise ValueError(f"Re-encryption length differs for {name}")
        rebuilt[entry["file_offset"]:entry["file_offset"] + size] = new_raw
        if progress:
            progress(name)
    struct.pack_into("<I", rebuilt, 0x40, zlib.crc32(bytes(rebuilt[512:])) & 0xFFFFFFFF)
    return bytes(rebuilt)
