#!/usr/bin/env python3
"""
Read-only probe for the Panasonic Lumix service USB interface (04da:2370).

The interface is the same one documented by the Lumix firmware research archive
for GM1/GM5/GX9: vendor interface ff/a0/b0, bulk OUT 0x01, bulk IN 0x82,
interrupt IN 0x83.  It is normally hidden in the camera's temporary service
mode (GX80: hold PLAYBACK + AF/AE LOCK + RIGHT while powering on).

This script only enumerates by default.  --read sends one absolute 1 KiB read
(opcode 0x5c) to an address you explicitly supply.  An unmapped address can
freeze the camera; start with a known-valid page from the target's own service
documentation, never with a guessed range.

Usage:
    python3 gx80_usb_probe.py                 # enumerate only, no commands
    python3 gx80_usb_probe.py --read 0x40000400
"""

from __future__ import annotations

import argparse
import ctypes as C
import ctypes.util
import sys
import time

VID = 0x04DA
SERVICE_PID = 0x2370

U8, U16 = C.c_uint8, C.c_uint16


class Device(C.Structure):
    _fields_ = [
        ("length", U8), ("type", U8), ("usb", U16), ("cls", U8), ("sub", U8),
        ("protocol", U8), ("packet0", U8), ("vid", U16), ("pid", U16),
        ("release", U16), ("manufacturer", U8), ("product", U8),
        ("serial", U8), ("configurations", U8),
    ]


class Endpoint(C.Structure):
    _fields_ = [
        ("length", U8), ("type", U8), ("address", U8), ("attributes", U8),
        ("packet", U16), ("interval", U8), ("refresh", U8), ("synch", U8),
        ("extra", C.c_void_p), ("extra_length", C.c_int),
    ]


class Alternate(C.Structure):
    _fields_ = [
        ("length", U8), ("type", U8), ("number", U8), ("alternate", U8),
        ("count", U8), ("cls", U8), ("sub", U8), ("protocol", U8),
        ("string", U8), ("endpoint", C.POINTER(Endpoint)),
        ("extra", C.c_void_p), ("extra_length", C.c_int),
    ]


class Interface(C.Structure):
    _fields_ = [("alternate", C.POINTER(Alternate)), ("count", C.c_int)]


class Configuration(C.Structure):
    _fields_ = [
        ("length", U8), ("type", U8), ("total", U16), ("count", U8),
        ("value", U8), ("string", U8), ("attributes", U8), ("power", U8),
        ("interface", C.POINTER(Interface)), ("extra", C.c_void_p),
        ("extra_length", C.c_int),
    ]


def checksum(data: bytes) -> int:
    return sum(data[1:-2]) & 0xFF


def read_packet(address: int) -> bytes:
    if address & 1023 or not 0 <= address < 0xFFFFFC00:
        raise ValueError("address must be 1 KiB aligned and below 0xFFFFFC00")
    p = bytearray(1030)
    p[:4] = b"\x01\0\xff\x5c"
    C.c_uint32.from_buffer(p, 4).value = address
    C.c_uint32.from_buffer(p, 8).value = address + 1024
    p[-2] = checksum(p)
    return bytes(p)


def check_reply(data: bytes) -> bytes:
    if len(data) != 1030:
        raise ValueError(f"short reply: {len(data)}")
    if data[:4] != b"\x01\0\xff\x05":
        raise ValueError(f"unexpected reply header: {data[:4].hex()}")
    if data[-1] != 0 or data[-2] != checksum(data):
        raise ValueError("reply checksum/terminator mismatch")
    return data[4:-2]


def word_request(index: int, area: int = 0x20) -> bytes:
    """Read one 16-bit word from a selected stored-bank area."""
    if not 0 <= index <= 0xFFFF:
        raise ValueError("word index must fit in 16 bits")
    if not 0 <= area <= 0xFF:
        raise ValueError("area must fit in one byte")
    p = bytearray(16)
    p[0] = 8
    p[2] = 0xFF
    p[3] = 0x38
    p[4] = index & 0xFF
    p[5] = index >> 8
    p[6] = area
    p[14] = checksum(p)
    return bytes(p)


def word_reply(data: bytes) -> int:
    if len(data) != 16:
        raise ValueError(f"short word reply: {len(data)}")
    if data[:4] != b"\x08\0\xff\x36":
        raise ValueError(f"unexpected word reply header: {data[:4].hex()}")
    if any(data[6:14]) or data[15] != 0 or data[14] != checksum(data):
        raise ValueError("malformed word reply")
    return int.from_bytes(data[4:6], "little")


class LibUSB:
    def __init__(self):
        name = ctypes.util.find_library("usb-1.0") or "libusb-1.0.so.0"
        self.lib = C.CDLL(name)
        self.ctx = C.c_void_p()
        self.handle = C.c_void_p()
        self.devices = C.POINTER(C.c_void_p)()
        self.claimed = False

    def fn(self, name, restype, argtypes):
        f = getattr(self.lib, name)
        f.restype = restype
        f.argtypes = argtypes
        return f

    def check(self, label, rc):
        if rc < 0:
            hints = {
                -3: "access denied (close other camera software / check udev rules)",
                -4: "camera disconnected or asleep",
                -6: "another program is using the interface",
                -7: "USB timeout",
            }
            raise RuntimeError(f"{label}: libusb {rc} ({hints.get(rc, 'error')})")
        return rc

    def open(self, vid, pid):
        self.check("libusb_init", self.fn("libusb_init", C.c_int,
                                          [C.POINTER(C.c_void_p)])(C.byref(self.ctx)))
        n = self.check(
            "libusb_get_device_list",
            self.fn("libusb_get_device_list", C.c_ssize_t,
                    [C.c_void_p, C.POINTER(C.POINTER(C.c_void_p))])(
                self.ctx, C.byref(self.devices)))
        get = self.fn("libusb_get_device_descriptor", C.c_int,
                      [C.c_void_p, C.POINTER(Device)])
        found = []
        for i in range(n):
            d = Device()
            if get(self.devices[i], C.byref(d)) == 0 and (d.vid, d.pid) == (vid, pid):
                found.append((self.devices[i], d))
        if len(found) != 1:
            raise RuntimeError(
                f"expected exactly one {vid:04x}:{pid:04x} device, found {len(found)}")
        device, d = found[0]
        cfg = C.POINTER(Configuration)()
        self.check(
            "libusb_get_config_descriptor",
            self.fn("libusb_get_config_descriptor", C.c_int,
                    [C.c_void_p, U8, C.POINTER(C.POINTER(Configuration))])(
                device, 0, C.byref(cfg)))
        try:
            c = cfg.contents
            if (d.configurations, c.value, c.count, c.interface[0].count) != (1, 1, 1, 1):
                raise RuntimeError("unsupported USB configuration")
            a = c.interface[0].alternate[0]
            print(f"interface       : {a.number}/{a.alternate} class={a.cls:02x} "
                  f"sub={a.sub:02x} protocol={a.protocol:02x}")
            for i in range(a.count):
                e = a.endpoint[i]
                print(f"endpoint        : 0x{e.address:02x} type={e.attributes & 3} "
                      f"packet={e.packet}")
        finally:
            self.fn("libusb_free_config_descriptor", None,
                    [C.POINTER(Configuration)])(cfg)
        self.check("libusb_open",
                   self.fn("libusb_open", C.c_int,
                           [C.c_void_p, C.POINTER(C.c_void_p)])(
                       device, C.byref(self.handle)))
        self.check("libusb_claim_interface",
                   self.fn("libusb_claim_interface", C.c_int,
                           [C.c_void_p, C.c_int])(self.handle, 0))
        self.claimed = True

    def string(self, index):
        if not index:
            return ""
        buf = (U8 * 256)()
        n = self.check(
            "string descriptor",
            self.fn("libusb_get_string_descriptor_ascii", C.c_int,
                    [C.c_void_p, U8, C.c_void_p, C.c_int])(
                self.handle, index, buf, len(buf)))
        return bytes(buf[:n]).decode("utf-8", "replace")

    def prepare(self, index):
        rc = self.check(
            "control transfer",
            self.fn("libusb_control_transfer", C.c_int,
                    [C.c_void_p, U8, U8, U16, U16, C.c_void_p, U16, C.c_uint])(
                self.handle, 0x40, 0, 0, index, None, 0, 1500))
        if rc != 0:
            raise RuntimeError(f"unexpected control reply length {rc}")

    def bulk(self, endpoint, data, size):
        buf = (U8 * size)()
        if data is not None:
            buf[:] = data
        actual = C.c_int()
        self.check(
            "bulk transfer",
            self.fn("libusb_bulk_transfer", C.c_int,
                    [C.c_void_p, U8, C.c_void_p, C.c_int, C.POINTER(C.c_int), C.c_uint])(
                self.handle, endpoint, buf, size, C.byref(actual), 1500))
        if actual.value != size:
            raise RuntimeError(f"short bulk transfer: {actual.value}/{size}")
        return bytes(buf)

    def exchange(self, request, response_type, response_size, delay=0.1):
        self.prepare(0)
        self.bulk(0x01, request, len(request))
        time.sleep(delay)
        self.prepare(1)
        if self.bulk(0x82, None, 1) != bytes([response_type]):
            raise RuntimeError("unexpected service response type")
        self.prepare(1)
        return self.bulk(0x82, None, response_size)

    def exchange_word(self, index: int, area: int = 0x20, delay: float = 0.1) -> int:
        return word_reply(self.exchange(word_request(index, area), 8, 16, delay))

    def close(self):
        handle, devices, ctx, claimed = self.handle, self.devices, self.ctx, self.claimed
        # Clear first, so that a second close (for example from two error paths) does nothing.
        self.handle = C.c_void_p()
        self.devices = C.POINTER(C.c_void_p)()
        self.ctx = C.c_void_p()
        self.claimed = False
        if handle:
            if claimed:
                self.fn("libusb_release_interface", C.c_int,
                        [C.c_void_p, C.c_int])(handle, 0)
            self.fn("libusb_close", None, [C.c_void_p])(handle)
        if devices:
            self.fn("libusb_free_device_list", None,
                    [C.POINTER(C.c_void_p), C.c_int])(devices, 1)
        if ctx:
            self.fn("libusb_exit", None, [C.c_void_p])(ctx)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--vid", type=lambda s: int(s, 0), default=VID)
    ap.add_argument("--pid", type=lambda s: int(s, 0), default=SERVICE_PID)
    ap.add_argument("--read", type=lambda s: int(s, 0), default=None,
                    help="1 KiB-aligned address for one read (danger: unmapped addresses can freeze)")
    ap.add_argument("--settings", action="store_true",
                    help="read the 32 identity bytes at fixed area 0x20, indices 0x3f80..0x3f8f")
    ap.add_argument("--scan-words", nargs=2, type=lambda s: int(s, 0), metavar=("START", "COUNT"),
                    help="read COUNT words from the selected area (read-only)")
    ap.add_argument("--area", type=lambda s: int(s, 0), default=0x20,
                    help="stored-bank area for --scan-words/--word (default 0x20)")
    ap.add_argument("--word", nargs=2, type=lambda s: int(s, 0), metavar=("AREA", "INDEX"),
                    help="read one word from AREA at INDEX (read-only)")
    args = ap.parse_args()

    usb = None
    try:
        usb = LibUSB()
        usb.open(args.vid, args.pid)
        print(f"device          : {args.vid:04x}:{args.pid:04x}")
        print(f"manufacturer    : {usb.string(1)}")
        print(f"product         : {usb.string(2)}")
        print(f"serial          : {usb.string(3)}")
        print("service interface present: yes")
        if args.settings:
            raw = bytearray()
            for index in range(0x3F80, 0x3F90):
                raw += usb.exchange_word(index).to_bytes(2, "little")
            model = raw[16:32].split(b"\0")[0].decode("ascii", "replace")
            print(f"settings bytes  : {len(raw)}")
            print(f"settings hex    : {raw.hex(' ')}")
            print(f"settings ascii  : {raw.decode('ascii', 'replace').replace(chr(0), '.')}")
            print(f"settings model  : {model}")
        if args.scan_words:
            start, count = args.scan_words
            if count < 1 or count > 4096:
                raise ValueError("scan count must be between 1 and 4096")
            raw = bytearray()
            for index in range(start, start + count):
                raw += usb.exchange_word(index, args.area, 0.02).to_bytes(2, "little")
            print(f"scan words      : area=0x{args.area:02x} "
                  f"0x{start:04x}..0x{start + count - 1:04x} ({count})")
            print(f"scan hex        : {raw.hex(' ')}")
            text = raw.decode("ascii", "replace").replace(chr(0), ".")
            print(f"scan ascii      : {text}")
        if args.word:
            area, index = args.word
            value = usb.exchange_word(index, area, 0.05)
            print(f"word            : area=0x{area:02x} index=0x{index:04x} "
                  f"value=0x{value:04x} ({value})")
        if not args.settings and not args.scan_words and args.word is None and args.read is None:
            print("no command sent (enumerate-only).")
            return 0
        if args.read is None:
            return 0
        print(f"reading 0x{args.read:08x} ...")
        reply = usb.exchange(read_packet(args.read), 1, 1030)
        payload = check_reply(reply)
        print(f"reply ok, {len(payload)} bytes; first 64:")
        print(payload[:64].hex(" "))
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if usb is not None:
            usb.close()


if __name__ == "__main__":
    raise SystemExit(main())
