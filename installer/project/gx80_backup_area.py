#!/usr/bin/env python3
"""Read-only word backup of a Lumix stored-bank area (opcode 0x38)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

from gx80_usb_probe import LibUSB


def sidecar_path(output: Path) -> Path:
    return output.with_suffix(output.suffix + ".json")


def valid_complete(data: bytes, area: int, start: int, count: int) -> bool:
    """True for a full copy with real content; for the settings area also check the camera identity."""
    if len(data) != count * 2 or len(set(data)) < 3:
        return False
    if area == 0x20 and start == 0 and count >= 24576:
        man = data[0xBD40:0xBD60].split(b"\0")[0]
        model = data[0xBD60:0xBD70].split(b"\0")[0]
        if man != b"Panasonic" or not model:
            return False
    return True


def sidecar_matches(side: Path, data: bytes) -> bool:
    try:
        info = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(info, dict) and info.get("sha256") == hashlib.sha256(data).hexdigest()
            and info.get("bytes") == len(data))


def write_sidecar(output: Path, data: bytes, area: int, start: int) -> Path:
    side = sidecar_path(output)
    report = {
        "area": f"0x{area:02x}",
        "start_index": f"0x{start:04x}",
        "words": len(data) // 2,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "path": str(output),
    }
    tmp = side.with_name(side.name + ".tmp")
    try:
        tmp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, side)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return side


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("area", type=lambda s: int(s, 0))
    ap.add_argument("start", type=lambda s: int(s, 0))
    ap.add_argument("count", type=lambda s: int(s, 0))
    ap.add_argument("output", type=Path)
    ap.add_argument("--delay", type=float, default=0.01)
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    if args.count <= 0:
        print("error: count must be greater than zero", file=sys.stderr)
        return 2
    side = sidecar_path(args.output)
    have_words = 0
    if args.resume and args.output.exists():
        size = args.output.stat().st_size
        if size % 2:
            print("error: partial backup has an odd byte count", file=sys.stderr)
            return 2
        have_words = size // 2
    if have_words > args.count:
        print("error: partial backup exceeds requested count", file=sys.stderr)
        return 2
    if have_words == args.count:
        try:
            existing = args.output.read_bytes()
        except OSError:
            existing = b""
        # A full-size file is accepted only when it has real content and its sidecar matches it. A damaged
        # full-size copy (for example zeros or a cut-short file padded to size) is read again from the camera.
        if not (valid_complete(existing, args.area, args.start, args.count) and sidecar_matches(side, existing)):
            print("existing backup is damaged or unverified; reading all words again", file=sys.stderr)
            have_words = 0
            try:
                args.output.unlink()
            except OSError:
                pass
            try:
                side.unlink()
            except OSError:
                pass
    elif have_words:
        try:
            existing = args.output.read_bytes()
        except OSError:
            existing = b""
        if len(set(existing)) < 2:
            print("existing partial backup is empty; reading all words again", file=sys.stderr)
            have_words = 0
            try:
                args.output.unlink()
            except OSError:
                pass
        try:
            side.unlink()
        except OSError:
            pass

    start = args.start + have_words
    remaining = args.count - have_words
    mode = "ab" if have_words else "wb"
    usb = None
    try:
        if remaining:
            usb = LibUSB()
            usb.open(0x04DA, 0x2370)
            with args.output.open(mode, buffering=0) as out:
                for i in range(remaining):
                    index = start + i
                    value = usb.exchange_word(index, args.area, args.delay)
                    out.write(value.to_bytes(2, "little"))
                    if i % 512 == 0 or i + 1 == remaining:
                        print(f"area=0x{args.area:02x} index=0x{index:04x} "
                              f"{have_words + i + 1}/{args.count}", file=sys.stderr)
        data = args.output.read_bytes()
        if not valid_complete(data, args.area, args.start, args.count):
            try:
                side.unlink()
            except OSError:
                pass
            try:
                args.output.unlink()
            except OSError:
                pass
            print("error: the backup is short, empty or does not look like valid stored-bank data",
                  file=sys.stderr)
            return 2
        write_sidecar(args.output, data, args.area, args.start)
        print(json.dumps(json.loads(side.read_text(encoding="utf-8")), indent=2))
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if usb is not None:
            usb.close()


if __name__ == "__main__":
    raise SystemExit(main())
