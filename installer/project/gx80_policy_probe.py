#!/usr/bin/env python3
"""Read/write one GX80 service-RAM halfword, for the fixed-settings policy.

Only the GX80 fixed-bank window 0x80049000..0x80055000 is accepted for writes.
The packet formats are the same vendor-service halfword read/write (0x9b/0x9c)
used by the published GX9 policy probe.
"""
from __future__ import annotations
import argparse, sys, time
from gx80_usb_probe import LibUSB, check_reply, read_packet

ACK = bytes.fromhex("0800ff01000000000000000000000000")
FIXED_LO, FIXED_HI = 0x80049000, 0x80055000

def packet(addr: int, value: int | None) -> bytes:
    p = bytearray(16)
    p[0] = 8; p[2] = 0xff
    p[3] = 0x9b if value is None else 0x9c
    p[4:8] = addr.to_bytes(4, "little")
    if value is not None:
        p[8:10] = (value & 0xffff).to_bytes(2, "little")
    p[14] = sum(p[1:14]) & 0xff
    return bytes(p)

def exchange(usb: LibUSB, addr: int, value: int | None) -> bytes:
    usb.prepare(0)
    usb.bulk(0x01, packet(addr, value), 16)
    time.sleep(0.1)
    usb.prepare(1)
    if usb.bulk(0x82, None, 1) != b"\x08":
        raise RuntimeError("unexpected response type")
    usb.prepare(1)
    return usb.bulk(0x82, None, 16)

def read_word(usb: LibUSB, addr: int) -> int:
    r = exchange(usb, addr, None)
    if r[:4] != b"\x08\x00\xff\x36":
        raise RuntimeError(f"unexpected word reply: {r.hex()}")
    return int.from_bytes(r[4:6], "little")

def write_word(usb: LibUSB, addr: int, value: int):
    r = exchange(usb, addr, value)
    if r != ACK:
        raise RuntimeError(f"write not acknowledged: {r.hex()}")

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("address", type=lambda s: int(s, 0))
    ap.add_argument("value", nargs="?", type=lambda s: int(s, 0), help="omit for read")
    ap.add_argument("--allow-any", action="store_true")
    args = ap.parse_args()
    if args.value is not None and not args.allow_any and not (FIXED_LO <= args.address < FIXED_HI):
        print(f"refusing write outside fixed bank {FIXED_LO:#x}..{FIXED_HI:#x}", file=sys.stderr)
        return 2
    usb = None
    try:
        usb = LibUSB()
        usb.open(0x04DA, 0x2370)
        before = read_word(usb, args.address)
        print(f"read  {args.address:#010x} = {before:#06x}")
        if args.value is None:
            return 0
        write_word(usb, args.address, args.value)
        after = read_word(usb, args.address)
        print(f"write {args.address:#010x} = {args.value:#06x}; readback {after:#06x}")
        return 0 if after == (args.value & 0xffff) else 1
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if usb is not None:
            usb.close()

if __name__ == "__main__":
    raise SystemExit(main())
