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


def sidecar_matches(side: Path, data: bytes, area: int | None = None, start: int | None = None) -> bool:
    try:
        info = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not (isinstance(info, dict) and info.get("sha256") == hashlib.sha256(data).hexdigest()
            and info.get("bytes") == len(data)):
        return False
    if area is not None and info.get("area") != f"0x{area:02x}":
        return False
    if start is not None and info.get("start_index") != f"0x{start:04x}":
        return False
    return True


def partial_matches(side: Path, data: bytes, area: int, start: int, count: int) -> bool:
    try:
        info = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(info, dict) and info.get("partial") is True
            and info.get("area") == f"0x{area:02x}"
            and info.get("start_index") == f"0x{start:04x}"
            and info.get("total_bytes") == count * 2
            and info.get("bytes") == len(data)
            and info.get("sha256") == hashlib.sha256(data).hexdigest())


def write_sidecar(output: Path, data: bytes, area: int, start: int, partial: bool = False,
                  total_bytes: int | None = None) -> Path:
    side = sidecar_path(output)
    report = {
        "area": f"0x{area:02x}",
        "start_index": f"0x{start:04x}",
        "words": len(data) // 2,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "path": str(output),
        "partial": bool(partial),
    }
    if total_bytes is not None:
        report["total_bytes"] = total_bytes
    tmp = side.with_name(side.name + ".tmp")
    try:
        tmp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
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
        if size > args.count * 2:
            print("error: partial backup exceeds requested count", file=sys.stderr)
            return 2
        try:
            existing = args.output.read_bytes()
        except OSError:
            existing = b""
        if size == args.count * 2:
            # A full-size file is accepted only when it has real content, its sidecar matches it, and the sidecar
            # carries the same area and start index as this run.
            if valid_complete(existing, args.area, args.start, args.count) and sidecar_matches(
                    side, existing, args.area, args.start):
                have_words = args.count
            else:
                print("existing backup is damaged or unverified; reading all words again", file=sys.stderr)
                for p in (args.output, side):
                    try:
                        p.unlink()
                    except OSError:
                        pass
        elif size:
            if partial_matches(side, existing, args.area, args.start, args.count):
                have_words = size // 2
            else:
                print("existing partial backup does not match this area/start; reading all words again",
                      file=sys.stderr)
                for p in (args.output, side):
                    try:
                        p.unlink()
                    except OSError:
                        pass
        else:
            try:
                side.unlink()
            except OSError:
                pass

    start = args.start + have_words
    remaining = args.count - have_words
    mode = "ab" if have_words else "wb"
    usb = None
    try:
        if args.output.exists():
            try:
                os.chmod(args.output, 0o600)
            except OSError:
                pass
        if remaining:
            if not args.output.exists():
                fd = os.open(args.output, os.O_WRONLY | os.O_CREAT, 0o600)
                os.close(fd)
            prefix = args.output.read_bytes() if have_words else b""
            # Bind the partial file to this area, start index and prefix before adding any new words.
            write_sidecar(args.output, prefix, args.area, args.start, partial=True, total_bytes=args.count * 2)
            usb = LibUSB()
            usb.open(0x04DA, 0x2370)
            with args.output.open(mode, buffering=0) as out:
                for i in range(remaining):
                    index = start + i
                    value = usb.exchange_word(index, args.area, args.delay)
                    out.write(value.to_bytes(2, "little"))
                    if (i + 1) % 2048 == 0 or i + 1 == remaining:
                        try:
                            write_sidecar(args.output, args.output.read_bytes(), args.area, args.start,
                                          partial=True, total_bytes=args.count * 2)
                        except OSError:
                            pass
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
        try:
            if args.output.exists():
                size = args.output.stat().st_size
                if 0 < size < args.count * 2 and size % 2 == 0:
                    write_sidecar(args.output, args.output.read_bytes(), args.area, args.start,
                                  partial=True, total_bytes=args.count * 2)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
