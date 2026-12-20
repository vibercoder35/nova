#!/usr/bin/env python3
"""Temporarily replace the GX80 v1.2 update-verification public key in service RAM.

Evidence (re/emu_parser.py): the native UPD parser (0x17ee72) verifies the
directory signature with the P-256 point referenced by the descriptor at
0x0065b914 (+0x58 -> 0x0065b8d2).  The program is linked at 0x00020000 and
visible through the service interface at 0x80000000+address.  Writing another
point there makes the *unchanged* production path accept a directory signed
with the matching private key.  Nothing is written to flash by this tool; a
power cycle restores the original key.

  --inspect   read-only: verify descriptor + key block
  --apply     guards, then 32 halfword writes, then full-block verification
  --restore   write the official key back and verify
"""
from __future__ import annotations
import argparse, hashlib, json, sys, time
from pathlib import Path
from gx80_usb_probe import LibUSB, check_reply, read_packet
from gx80_policy_probe import read_word, write_word
from gx80_sign import keyfile, pub_le

HERE = Path(__file__).resolve().parent
PROGRAM_V12 = HERE / "decrypted_v12/program.plaintext.bin"
PROGRAM_SHA256 = None  # filled from file; block compare is the real guard
BASE, SERVICE = 0x20000, 0x80000000
PUB = 0x0065B8D2
BLOCK = (SERVICE + PUB) & ~0x3FF           # 0x8065b800
OFF = (SERVICE + PUB) - BLOCK              # 0xd2
DESC_OFF = 0x0065B914 + SERVICE - BLOCK    # descriptor starts in same block

def read_block(usb: LibUSB, address: int) -> bytes:
    data = check_reply(usb.exchange(read_packet(address), 1, 1030, 0.05))
    if len(data) != 1024:
        raise RuntimeError(f"short block {len(data)}")
    return data

def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--inspect", action="store_true")
    g.add_argument("--apply", action="store_true")
    g.add_argument("--restore", action="store_true")
    ap.add_argument("--alias-check", action="store_true",
                    help="with --inspect: also read the runtime .data blocks (read-only)")
    ap.add_argument("--key", default=str(HERE / "keys/gx80_custom_p256.json"))
    args = ap.parse_args()

    try:
        image = PROGRAM_V12.read_bytes()
    except OSError as e:
        print(f"error: cannot read the v1.2 program image {PROGRAM_V12}: {e}", file=sys.stderr)
        return 2
    ref = image[BLOCK - SERVICE - BASE: BLOCK - SERVICE - BASE + 1024]
    official = ref[OFF:OFF + 64]
    key_path = Path(args.key)
    custom = None
    if args.apply and not key_path.is_file():
        print(f"error: key file {key_path} not found; --apply needs an existing key and never creates one",
              file=sys.stderr)
        return 2
    if args.apply or key_path.exists():          # read-only modes must never create a new private key
        try:
            custom = pub_le(keyfile(key_path))
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"error: cannot read key {key_path}: {e}", file=sys.stderr)
            return 2
    want_custom = ref[:OFF] + custom + ref[OFF + 64:] if custom is not None else None
    log = {"time": time.strftime("%F %T"), "block": hex(BLOCK),
           "official_pub_sha256": hashlib.sha256(official).hexdigest(),
           "custom_pub_sha256": hashlib.sha256(custom).hexdigest() if custom is not None else None}
    usb = None
    try:
        usb = LibUSB()
        usb.open(0x04DA, 0x2370)
        before = read_block(usb, BLOCK)
        state = ("official" if before == ref else
                 "custom" if want_custom is not None and before == want_custom else "UNKNOWN")
        if args.restore and state == "UNKNOWN" and before[:OFF] == ref[:OFF] and before[OFF + 64:] == ref[OFF + 64:]:
            state = "custom"                     # only the key slot differs: restore needs no private key
        log["state_before"] = state
        print(f"block {BLOCK:#x}: {state}")
        if state == "UNKNOWN":
            diff = [i for i in range(1024) if before[i] != ref[i]]
            print(f"unexpected block; {len(diff)} bytes differ from v1.2 image, first at +{diff[0]:#x}")
            print("STOP: installed program is not the expected v1.2 build.")
            return 3
        if args.inspect:
            if args.alias_check:
                # .data exists only at its runtime address: AES key copy 0x01d823b0, production flag 0x01d79fc0
                kb = read_block(usb, 0x81D82000); fb = read_block(usb, 0x81D79C00)
                key_ok = kb[0x3B0:0x3C0] == image[0x7B2A9C:0x7B2AAC]
                log["alias_key_copy"] = key_ok; log["flag_01d79fc0"] = fb[0x3C0]
                print(f"runtime .data alias (AES key copy at 0x81d823b0): {'OK' if key_ok else 'NO MATCH'}")
                print(f"production flag byte 0x81d79fc0 = {fb[0x3C0]:#04x} (expected 0x01)")
            return 0
        target, want = (custom, want_custom) if args.apply else (official, ref)
        if before == want:
            print("already in requested state; no writes sent")
            return 0
        for i in range(0, 64, 2):
            addr = SERVICE + PUB + i
            write_word(usb, addr, int.from_bytes(target[i:i + 2], "little"))
        after = read_block(usb, BLOCK)
        ok = after == want
        log["state_after"] = "requested" if ok else "MISMATCH"
        log["first_word_readback"] = hex(read_word(usb, SERVICE + PUB))
        print("full-block verification:", "OK (only the 64 key bytes differ)" if ok else "MISMATCH")
        if not ok:
            diff = [i for i in range(1024) if after[i] != want[i]]
            print("differing offsets:", [hex(d) for d in diff[:32]])
            return 1
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if usb is not None:
            try:
                usb.close()
            except OSError:
                pass
        try:
            dumps = HERE / "dumps"
            dumps.mkdir(parents=True, exist_ok=True)
            out = dumps / f"pubkey_patch_{time.strftime('%Y%m%d_%H%M%S')}.json"
            out.write_text(json.dumps(log, indent=1) + "\n")
        except OSError:
            pass

if __name__ == "__main__":
    raise SystemExit(main())
