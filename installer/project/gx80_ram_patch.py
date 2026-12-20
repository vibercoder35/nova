#!/usr/bin/env python3
"""Guarded RAM patcher for the GX80 v1.2 service interface (RAM only, lost at power-off).

A patch set is a JSON list of {"addr": linked address, "old": hex, "new": hex}.
  --check    read-only: report whether each range currently holds old / new / other
  --apply    require every range == old, write new (halfwords), verify by block read
  --revert   require every range == new, write old, verify
  --read A N read N bytes at linked address A (read-only)
Ranges must be even-aligned with even length.  Stops at the first error; never retries a write.
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path
from gx80_usb_probe import LibUSB, check_reply, read_packet
from gx80_policy_probe import write_word
SERVICE = 0x80000000
def read(usb, addr, n):
    out = b""; a = (SERVICE + addr) & ~0x3FF
    while a < SERVICE + addr + n:
        out += check_reply(usb.exchange(read_packet(a), 1, 1030, 0.05)); a += 1024
    off = (SERVICE + addr) & 0x3FF
    return out[off:off + n]
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("patch", nargs="?")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true"); g.add_argument("--apply", action="store_true")
    g.add_argument("--revert", action="store_true"); g.add_argument("--read", nargs=2)
    a = ap.parse_args()
    usb = None
    try:
        usb = LibUSB(); usb.open(0x04DA, 0x2370)
        if a.read:
            addr, n = int(a.read[0], 0), int(a.read[1], 0)
            print(f"{addr:#010x}: {read(usb, addr, n).hex()}"); return 0
        items = [(int(p["addr"], 0) if isinstance(p["addr"], str) else p["addr"],
                  bytes.fromhex(p["old"]), bytes.fromhex(p["new"])) for p in json.loads(Path(a.patch).read_text())]
        for addr, old, new in items:
            assert addr % 2 == 0 and len(old) == len(new) and len(old) % 2 == 0, hex(addr)
        state = []
        for addr, old, new in items:
            cur = read(usb, addr, len(old))
            s = "old" if cur == old else "new" if cur == new else "OTHER"
            state.append(s); print(f"{addr:#010x} len {len(old):3d}: {s}" + (f"  cur={cur.hex()}" if s == "OTHER" else ""))
        if a.check: return 0
        src, dst, need = (0, 1, "old") if a.apply else (1, 0, "new")
        if any(s != need for s in state):
            print(f"STOP: not every range is in state '{need}'; nothing written"); return 3
        for addr, old, new in items:
            data = (old, new)[dst]
            for i in range(0, len(data), 2):
                write_word(usb, SERVICE + addr + i, int.from_bytes(data[i:i + 2], "little"))
            ok = read(usb, addr, len(data)) == data
            print(f"{addr:#010x}: written, readback {'OK' if ok else 'MISMATCH'}")
            if not ok: return 1
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if usb is not None:
            usb.close()
if __name__ == "__main__":
    raise SystemExit(main())
