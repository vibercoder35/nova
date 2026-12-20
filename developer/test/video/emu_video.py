#!/usr/bin/env python3
"""Video-fix scenarios (pass night4/video, map/video-fix.md): the real NOVA binary on the real firmware image + live RAM
dumps, through emu.py's machinery (imported, its own scenario list is not run).

What emu.py could not show: there the quality setter 0x36c134 runs on the next key scan, so "4K 24p" never deselected
itself. On the camera the setter is QUEUED to the UI task, which does not come round while NOVA's menu is open; the
old c24_poll() looked 150 ms later, saw the old qid and undid everything. Here the UI task is held back on purpose.

usage (from the mod directory): .venv/bin/python test/video/emu_video.py [outdir]"""
import sys, os, struct
HERE = os.path.dirname(os.path.abspath(__file__)); MOD = os.path.abspath(HERE + '/../..')
ROOT = os.path.abspath(os.environ.get('GX80_ROOT', os.path.join(MOD, '..')))
out = sys.argv[1] if len(sys.argv) > 1 else MOD + '/out/emu_video'
sys.argv = [MOD + '/emu.py', out]; sys.path.insert(0, MOD)
import emu
from emu import *

ok = True; npass = [0, 0]
def check(what, cond):
    global ok; print(('PASS ' if cond else 'FAIL ') + what); ok &= bool(cond); npass[0 if cond else 1] += 1
def status(): return cstr(call(SYM['feat_status']))
HOLD = [False]
def _ui_gate(uc, addr, size, _):    # while held, NOVA's UI-task receiver returns at once: queued jobs stay pending
    if HOLD[0]: ret(0)
mu.hook_add(UC_HOOK_CODE, _ui_gate, begin=SYM['nv_ui_recv'] & ~1, end=SYM['nv_ui_recv'] & ~1)
def ui_hold(on): HOLD[0] = on        # on: the UI task does not come round (NOVA menu open on the camera)
QID = S_ + 0x1db; ASPECT = S2 + 0x34e
ID35 = 0x6b5fe0

D22 = open(ROOT + '/dumps/gx80_mem_22m.bin', 'rb').read(); mu.mem_write(0xd20000, D22[0xd20000:0x1600000])   # postboot2 as loaded (engine key table)
r = call(BASE, 0); check('entry creates the task', r == 217); schedule(100); wait_ready(); scan(0, 30); scan(0, 360)   # slim phase 2: init in the task
open_menu(); scan(0, 20); check('NOVA menu open', nova_open() == 1)
go('Video'); w8(S_ + 0x15c, 5)

# ---------- 1. 4K 24.00p (crop) = the user's own qid 0x28 + mode-8 retime + encoder entry 24 relabelled to entry 19 ----------
E24 = 0x01d69b38 + 0x68 * 24; E19 = 0x01d69b38 + 0x68 * 19
w8(QID, 0x24); emu.qid_calls.clear()
sel('4K 24p'); press('RIGHT'); scan(0, 5)
check('4K 24.00p with Rec Quality 4K 30p refused: "%s", nothing written, no quality change queued' % status(),
      cfgv('c24') == 0 and 'Rec Quality to 4K 24p' in status() and rd(0x6ba420, 2).hex() == 'f70d' and u32(0x1037af4) == 44 and not emu.qid_calls)
w8(QID, 0x28); ui_hold(True)
setcfg('c24', 1); call(SYM['feat_apply_video']); scan(0, 200)
check('4K 24p chosen in the camera: 24.00p crop applied and kept 2 s with the UI task held (c24 %d, setter calls %s, "%s")' % (cfgv('c24'), emu.qid_calls, status()),
      cfgv('c24') == 1 and u8(QID) == 0x28 and not emu.qid_calls and rd(0x6ba420, 2).hex() == 'f30d' and rd(0x6ba41e, 2).hex() == '4c04')
ui_hold(False)
check('key 0x79 -> engine mode 39 (4K 24.00p, entry %#x == entry 19) through the firmware lookups 0xd4be3c / 0x341302' % call(0x341302, call(0xd4be3c, 0x79, 0)),
      call(0xd4be3c, 0x79, 0) == 39 and call(0xd4be3c, 0x79, 1) == 39 and call(0x341302, 39) == E19 and rd(E24, 0x68) == prog(0x7ba224 + 0x68 * 24, 0x68))
w8(QID, 0x24); scan(0, 30)                                         # the user picks 4K 30p in the camera menu
check('quality changed by the user: 4K 24p undone with its reason ("%s"), bytes stock' % status(),
      cfgv('c24') == 0 and 'Rec Quality was changed' in status() and u32(0x1037af4) == 44 and u32(0x1037af8) == 44 and rd(0x6ba420, 2).hex() == 'f70d')
w8(QID, 0x28)

# ---------- 2b. 24.00p file made playable in camera: PANA rate byte 0x22 -> 0x12 (video-fix 7/8: sweep) ----------
SRC = open(ROOT + '/dumps/shots/day5/P1830553.MP4', 'rb').read(0x40000)
S555 = open(ROOT + '/dumps/shots/day5/P1830555.MP4', 'rb').read(0x40000)          # 23.976 file (byte 0x12)
S544 = open(ROOT + '/dumps/shots/night4/P1830544.MP4', 'rb').read(0x40000)        # 30p open gate (byte 0x41)
P = lambda f, n: 'A:\\DCIM\\%03d_PANA\\P%03d%04d.MP4' % (f, f, n)
w16(0x03e213e0, 553); w16(0x03e213e2, 183)
emu.files[P(183, 552)] = S544; emu.files[P(183, 551)] = S555
w8(QID, 0x28); setcfg('c24', 1); call(SYM['feat_apply_video']); scan(0, 10)
w8(S2 + 0x3d1, 1); scan(0, 50); w8(S2 + 0x3d1, 0)
emu.files[P(183, 553)] = SRC                                   # the clip appears when the recording ends
scan(0, 120)
check('fixed within 1.2 s of the end of the recording (byte %#x)' % emu.files[P(183, 553)][0x1eed], emu.files[P(183, 553)][0x1eed] == 0x12)
scan(0, 300)
diff = [i for i in range(len(SRC)) if emu.files[P(183, 553)][i] != SRC[i]]
check('after the sweep: exactly one byte changed, PANA rate byte at %s %s -> %s; status "%s"' % ([hex(i) for i in diff], SRC[diff[0]] if diff else '-', emu.files[P(183, 553)][diff[0]] if diff else '-', status()),
      len(diff) == 1 and diff[0] == 0x1eed and SRC[0x1eed] == 0x22 and emu.files[P(183, 553)][0x1eed] == 0x12 and 'marked playable' in status() and 'P1830553' in status())
check('23.976 file (0x12) and 30p open-gate file (0x41) next to it untouched', emu.files[P(183, 551)] == S555 and emu.files[P(183, 552)] == S544)
# folder rollover: counter still in 183 at 9993, the new clip is 184_PANA\P1840001
w16(0x03e213e0, 9993); emu.files[P(184, 1)] = SRC
w8(S2 + 0x3d1, 1); scan(0, 20); w8(S2 + 0x3d1, 0); scan(0, 150)
check('folder rollover: 184_PANA\\P1840001.MP4 fixed (byte %#x)' % emu.files[P(184, 1)][0x1eed], emu.files[P(184, 1)][0x1eed] == 0x12)
# 4:3 24.00p file of key 0x94: tag 'M24'-style and rate byte 0x21 -> 0x11 (size nibble kept)
S94 = bytearray(SRC); j = S94.find(b'\x03Q23\x1e\x00\x00\x002'); S94[j + 1:j + 4] = b'M24'; S94[j + 9] = 0x21
emu.files[P(184, 2)] = bytes(S94); w16(0x03e213e0, 2); w16(0x03e213e2, 184)
w8(S2 + 0x3d1, 1); scan(0, 20); w8(S2 + 0x3d1, 0); scan(0, 150)
check('consumer (H) 4:3 file with an M tag: rate byte 0x21 -> %#x, nothing else changed' % emu.files[P(184, 2)][j + 9],
      emu.files[P(184, 2)][j + 9] == 0x11 and sum(1 for a, b in zip(emu.files[P(184, 2)], S94) if a != b) == 1)
# the owner's real key-0x94 file (P1840061: tag 02 'FB', rate byte 0x21 at 0x4c81); counter holds the NEXT number (62)
R61 = open(ROOT + '/dumps/shots/day5/P1840061.MP4', 'rb').read(0x60000)
emu.files[P(184, 61)] = R61; w16(0x03e213e0, 62); w16(0x03e213e2, 184)
w8(S2 + 0x3d1, 1); scan(0, 20); w8(S2 + 0x3d1, 0); scan(0, 150)
d61 = [i for i in range(len(R61)) if emu.files[P(184, 61)][i] != R61[i]]
pa = R61.find(b'PANA') - 4; tg = 0x4c81 - 9
check('real key-0x94 file P1840061: owner recipe (c) only — box+8 %#x->%#x, tag %s->%s, rate %#x->%#x; changed offsets %s' % (
      R61[pa + 8], emu.files[P(184, 61)][pa + 8], R61[tg:tg + 4].hex(), emu.files[P(184, 61)][tg:tg + 4].hex(), R61[0x4c81], emu.files[P(184, 61)][0x4c81], [hex(x) for x in d61]),
      emu.files[P(184, 61)][pa + 8] == 0x48 and emu.files[P(184, 61)][tg:tg + 4] == b'\x03QSD' and emu.files[P(184, 61)][0x4c81] == 0x11
      and set(d61) <= {pa + 8, tg, tg + 1, tg + 2, tg + 3, 0x4c81} and R61[pa + 8] == 0x4a and R61[pa + 0x4570] == emu.files[P(184, 61)][pa + 0x4570])
setcfg('c24', 0); call(SYM['feat_apply_video']); scan(0, 10)
w8(QID, 0x24)

# ---------- 3. refusal paths each name their reason ----------
w8(QID, 0x28); w32(0x1037af4, 45); setcfg('c24', 1); call(SYM['feat_apply_video']); scan(0, 5)
check('engine key row of 0x79 not stock -> "%s", nothing written' % status(), cfgv('c24') == 0 and '0x1037af4' in status() and rd(0x6ba420, 2).hex() == 'f70d')
w32(0x1037af4, 44)
def c24_pick(v): setcfg('c24', v); call(SYM['feat_apply_video']); scan(0, 5)
w16(ASPECT, 0x123); c24_pick(2)                                   # 23.98p full width, still aspect 4:3
check('full width with Aspect Ratio 4:3 refused: "%s", id code untouched' % status(), cfgv('c24') == 0 and '16:9' in status() and rd(0x280a00, 2) == prog(0x280a00, 2))

# ---------- 4. full width with the sensor drive id for LVM 35 ----------
w16(ASPECT, 0x323); w8(QID, 0x28); emu.qid_calls.clear()
c24_pick(2); scan(0, 30)
obj = 0x30090000; w32(obj + 0x24, 35)
id35 = call(0x2812b8, obj); md = call(0x281262, obj); fps = call(0x280ea2, obj)
check('23.98p full width: LVM 35 -> sensor drive id %#x (= stock mode-9 LVM 33 id), mode %d, fps*100 %d; id code 0x280a00 %s; c24 %d' % (id35, md, fps, rd(0x280a00, 2).hex(), cfgv('c24')),
      id35 == 0x40000024 and md == 9 and fps == 2398 and rd(0x280a00, 2).hex() == '0d20' and cfgv('c24') == 2)
w32(obj + 0x24, 33); check('LVM 33 (stock 4K Photo) id unchanged: %#x' % call(0x2812b8, obj), call(0x2812b8, obj) == 0x40000024)
c24_pick(0); scan(0, 10)
check('off: LVM 35 id back to 0xffff, all full-width bytes stock', cfgv('c24') == 0 and u32(ID35) == 0xffff and rd(0x280a00, 2) == prog(0x280a00, 2) and rd(0x6ba8d0, 12) == prog(0x6ba8d0, 12))

# ---------- 5. open gate (build 22): 4:3 24p from the full-height sensor readout, 4128x3096 window ----------
E26 = 0x01d69b38 + 0x68 * 26; E21 = 0x01d69b38 + 0x68 * 21
def og_pick(v): setcfg('open_gate', v); call(SYM['feat_apply_video']); scan(0, 5)
def movw(rd_, imm):
    h1 = 0xf240 | (((imm >> 11) & 1) << 10) | ((imm >> 12) & 0xf); h2 = (((imm >> 8) & 7) << 12) | (rd_ << 8) | (imm & 0xff)
    return bytes([h1 & 0xff, h1 >> 8, h2 & 0xff, h2 >> 8]).hex()
FH = (0x1091fa, 0x109200, 0x10920a, 0x109216, 0xf97a4, 0xf98dc)
def fh(): return [rd(a, 4).hex() for a in FH]
def og_stock(): return all(rd(a, 4) == prog(a, 4) for a in FH) and rd(0x32b508, 2).hex() == '7920' and rd(0x2d734a, 2) == prog(0x2d734a, 2) and rd(0xfa7fa, 2) == prog(0xfa7fa, 2) \
                       and rd(0x36bc7a, 2) == prog(0x36bc7a, 2) and u32(0x1037c44) == 41 and rd(0x280a00, 2) == prog(0x280a00, 2) and u32(0x6b5c50) == 0xffff and rd(0x6ba8d0, 12) == prog(0x6ba8d0, 12)
w8(QID, 0x2d); w16(ASPECT, 0x123); og_pick(1)
check('open gate with another Rec Quality refused: "%s", bytes stock' % status(), cfgv('open_gate') == 0 and 'Rec Quality 4K 24p' in status() and og_stock())
w8(QID, 0x28); w16(ASPECT, 0x323); og_pick(1)
check('open gate with Aspect 16:9 refused: "%s"' % status(), cfgv('open_gate') == 0 and '4:3' in status() and og_stock())
w16(ASPECT, 0x123); og_pick(1)
obj = 0x30090000; w32(obj + 0x24, 35)
nr = u32(0x6ba8d8); sub = u32(nr + 0x1c); H, L, VD = u16(nr + 8), u16(nr + 0xa), u16(nr + 0xc)
want = [movw(0, 0x23), movw(0, 0xde3), movw(1, 0xdcd), movw(7, 0xdce), movw(7, 4128), movw(0, 3096)]
check('open gate 4:3 24p (default og24_allow 6): key %s, PRO %s, WIN %s, A1 %s; LVM 35 mode %d id %#x; row 21 (%d, %d), %d clocks; sub h %d; sensor/window movw %s; "%s"' % (
      rd(0x32b508, 2).hex(), rd(0x2d734a, 2).hex(), rd(0xfa7fa, 2).hex(), rd(0x36bc7a, 2).hex(), call(0x281262, obj), call(0x2812b8, obj), u32(0x6ba8d0), u32(0x6ba8d4), (VD - 1) * H + L, u16(sub + 0xc), fh(), status()),
      cfgv('open_gate') == 1 and rd(0x32b508, 2).hex() == '9420' and rd(0x2d734a, 2).hex() == '0928' and rd(0xfa7fa, 2).hex() == '0020' and rd(0x36bc7a, 2).hex() == '2828'
      and call(0x281262, obj) == 1 and call(0x2812b8, obj) == 0x40000024 and u32(0x6ba8d0) == 1 and u32(0x6ba8d4) == 2398 and (VD - 1) * H + L == 2750000 and u16(sub + 0xc) == 3488
      and fh() == want and call(0xd4be3c, 0x94, 0) == 41 and call(0x341302, 41) == E21 and call(0x2d7340, 0x94) == 0 and call(0xfa7e0, 0x315) == 0 and '24.00p' in status())
w32(SYM['og_uv'], 1); call(SYM['og_uv_changed'])
check('Ultraviolet: start row even (%s)' % rd(0x1091fa, 4).hex(), rd(0x1091fa, 4).hex() == movw(0, 0x22))
w32(SYM['og_uv'], 0); w32(SYM['og_win_w'], 4320); w32(SYM['og_win_h'], 3240); call(SYM['og_uv_changed'])
check('USB tuning: og_win 4320x3240 re-written (%s %s), start odd again' % (rd(0xf97a4, 4).hex(), rd(0xf98dc, 4).hex()), rd(0xf97a4, 4).hex() == movw(7, 4320) and rd(0xf98dc, 4).hex() == movw(0, 3240) and rd(0x1091fa, 4).hex() == movw(0, 0x23))
w32(SYM['og_win_w'], 4592); w32(SYM['og_win_h'], 3448); call(SYM['og_uv_changed'])
check('og_win 4592x3448 = stock request instructions', rd(0xf97a4, 4) == prog(0xf97a4, 4) and rd(0xf98dc, 4) == prog(0xf98dc, 4))
w32(SYM['og_win_w'], 4128); w32(SYM['og_win_h'], 3096); call(SYM['og_uv_changed'])
S170 = S_ + 0x170; v170 = u32(S170); w32(S170, v170 | (1 << 25)); scan(0, 30)
check('4K Photo selected while the open gate is on: auto-restored ("%s")' % status(), cfgv('open_gate') == 0 and '4K Photo' in status() and og_stock())
og_pick(1); check('refused while 4K Photo is selected ("%s")' % status(), cfgv('open_gate') == 0 and og_stock())
w32(S170, v170); og_pick(1); check('re-applied after leaving 4K Photo', cfgv('open_gate') == 1 and fh() == want)
w8(QID, 0x24); scan(0, 30)
check('Rec Quality changed: undone, every byte stock ("%s")' % status(), cfgv('open_gate') == 0 and og_stock())
w8(QID, 0x28); w32(SYM['og24_allow'], 7); og_pick(1)
nr = u32(0x6ba8d8); H, L, VD = u16(nr + 8), u16(nr + 0xa), u16(nr + 0xc)
check('23.976 flavour (og24_allow 7): key 0x94 -> mode %d -> entry 26, %d clocks, sensor window patched, "%s"' % (call(0xd4be3c, 0x94, 0), (VD - 1) * H + L, status()),
      cfgv('open_gate') == 1 and call(0xd4be3c, 0x94, 0) == 46 and call(0x341302, 46) == E26 and (VD - 1) * H + L == 2752750 and fh() == want and '23.98p' in status())
og_pick(0); check('off: every byte stock', cfgv('open_gate') == 0 and og_stock())
w32(SYM['og24_allow'], 4); og_pick(1)
check('internal fallback og24_allow 4: no sensor/window patch, LVM 35 mode %d' % u32(0x6b5c50), cfgv('open_gate') == 1 and all(rd(a, 4) == prog(a, 4) for a in FH) and u32(0x6b5c50) == 9 and rd(0x32b508, 2).hex() == '9420')
og_pick(0); w32(SYM['og24_allow'], 0); og_pick(1)
check('og24_allow 0: refused ("%s")' % status(), cfgv('open_gate') == 0 and 'disabled' in status() and og_stock())
w32(SYM['og24_allow'], 6)
setcfg('c24', 2); w16(ASPECT, 0x323); call(SYM['feat_apply_video']); scan(0, 5); w16(ASPECT, 0x123); og_pick(1)
check('open gate refused while 4K 24p full width is on ("%s")' % status(), cfgv('open_gate') == 0 and rd(0x32b508, 2).hex() == '7920')
setcfg('c24', 0); call(SYM['feat_apply_video']); scan(0, 5)
# 4K bitrate [video-fix 32]: the slot copy clamps w15 to w17 x 48 Mbps (0x2d17d4) and scales the per-mode rate records by
# clamped/target (0x2d1816, 0x2d1a82). Run the firmware's own slot open + entry fetch + record copy for mode 44 (entry 24).
ET = 0x01d69b38
def slot_run(mode):
    sl = call(0x2d16f4, mode); cp = call(0x2d178c, sl); call(0x2d1816, sl); call(0x2d1a82, sl); s_ = call(0x2d1c7c, sl)
    v = (u32(cp + 0x3c), u32(cp + 0x14), u32(s_ + 0x1f4), u32(s_ + 0x24c), u32(s_ + 0x750), u32(s_ + 0x754)); call(0x2d171c, sl); return v
stock44 = slot_run(44)
check('stock mode 44: slot target %d, peak %d, rc %s' % (stock44[0], stock44[1], [hex(x) for x in stock44[2:]]),
      stock44[:2] == (96000000, 100000000) and stock44[2:] == (0x16e360, 0x5cd0, 0x192d4, 0x16a8c))
# what the camera did with build 21 (w5/w15 only): target clamped to 96 M and every rate value halved
w32(ET + 0x68 * 24 + 0x14, 200000000); w32(ET + 0x68 * 24 + 0x3c, 192000000); old = slot_run(44)
w32(ET + 0x68 * 24 + 0x14, 100000000); w32(ET + 0x68 * 24 + 0x3c, 96000000)
check('build-21 override reproduced: slot target %d (clamped), rc values halved %s -> explains 54 Mbps' % (old[0], [hex(x) for x in old[2:]]),
      old[0] == 96000000 and old[2] == 0x16e360 // 2 and old[4] == 0x192d4 // 2)
for v, mb in ((1, 120), (2, 144), (3, 192)):
    setcfg('br4k', v); call(SYM['feat_apply_video']); scan(0, 5)
    r_ = slot_run(44); r39 = slot_run(39); r46 = slot_run(46)
    ent = [(u32(ET + 0x68 * e + 0x14), u32(ET + 0x68 * e + 0x3c), u32(ET + 0x68 * e + 0x44)) for e in (9, 10, 24, 19, 21, 26, 13, 14)]
    check('4K bitrate %d: slot target %d / peak %d, rc %s (x%d/96); modes 39/46 target %d/%d; entries %s; br_dbg %s' % (v, r_[0], r_[1], [hex(x) for x in r_[2:]], mb, r39[0], r46[0], ent[2], [s32(u32(SYM['br_dbg'] + 4 * i)) for i in range(4)]),
          r_[0] == mb * 1000000 and r39[0] == mb * 1000000 and r46[0] == mb * 1000000 and r_[2] == 0x16e360 * mb // 96 and r_[4] == 0x192d4 * mb // 96
          and all(t == mb * 1000000 and c * 48000000 >= t for _, t, c in ent))
check('4K bitrate: buffer w0 stock by default (%#x)' % u32(ET + 0x68 * 24), u32(ET + 0x68 * 24) == 0x2900000)
w32(SYM['br_w0'], 0x3f00000); call(SYM['feat_apply_video']); scan(0, 5)
check('4K bitrate: br_w0 tunable -> w0 %#x' % u32(ET + 0x68 * 24), u32(ET + 0x68 * 24) == 0x3f00000)
w32(SYM['br_w0'], 0)
w8(S2 + 0x3d1, 1); setcfg('br4k', 1); call(SYM['feat_apply_video']); w8(S2 + 0x3d1, 0)
check('4K bitrate: not changed while recording (target stays %d)' % u32(ET + 0x68 * 24 + 0x3c), u32(ET + 0x68 * 24 + 0x3c) == 192000000)
setcfg('br4k', 0); call(SYM['feat_apply_video']); scan(0, 5)
check('4K bitrate Camera: entries, records and slot back to stock (%s)' % (slot_run(44),),
      slot_run(44) == stock44 and all(rd(ET + 0x68 * e, 0x68) == prog(0x7ba224 + 0x68 * e, 0x68) for e in (9, 10, 24, 19, 21, 26, 13, 14)))
q_ = u8(QID); setcfg('vq', 2); call(SYM['feat_apply_video']); scan(0, 5)
check('hidden FHD qualities still selectable with the bitrate code (qid %#x)' % u8(QID), u8(QID) == 0x2d)
setcfg('vq', 0); call(SYM['feat_apply_video']); scan(0, 5)
check('hidden quality off: qid back to %#x' % q_, u8(QID) == q_)

# ---------- 6. Synchro Scan: Creative Video S/M only ----------
CAP = 0x01f56a58
w8(0x01f5d410, 0x0d); w8(CAP, 0x0b); w8(CAP + 2, 1)                # Creative Video, exposure P
sel('Synchro Scan'); press('MENU'); scan(0, 5)
check('Synchro Scan in Creative Video P refused: "%s", hook not installed' % status(), cfgv('sscan') == 0 and 'S or M' in status() and rd(0x28498e, 4) == prog(0x28498e, 4))
w8(CAP, 0x12); press('MENU'); scan(0, 5)
check('Synchro Scan in Creative Video M: hook installed', cfgv('sscan') == 1 and rd(0x28498e, 4) != prog(0x28498e, 4))
tim = 0x30098000; mu.mem_write(tim, struct.pack('<HHHHHHHHhH', 770, 770, 2860, 0, 0, 0, 2, 0, -633, 1) + bytes(0x20))   # 4K 29.97 timing struct (+0 H, +2 L, +4 VD, +0xc 2, +0x10 off, +0x12 k)
anc = s16(S_ + 0x2bc)
n_m = call(SYM['sscan_entry'], anc & 0xffffffff, tim)
w8(CAP, 0x0b); n_p = call(SYM['sscan_entry'], anc & 0xffffffff, tim); w8(CAP, 0x12)
check('sscan_entry: CV-M gives 1/%d.%02d Hz lines (%d), CV-P falls back to the firmware value (%d; Tv %d)' % (cfgv('sscan_hz') // 100, cfgv('sscan_hz') % 100, n_m, n_p, anc),
      anc < 0xa00 and n_m == call(0x00284936 | 1, 100000000000 // cfgv('sscan_hz'), tim) and n_p != n_m)
sel('Synchro Scan'); press('MENU'); scan(0, 5); check('Synchro Scan off: hook restored', rd(0x28498e, 4) == prog(0x28498e, 4))

print('%d passed, %d failed' % tuple(npass)); print('ALL PASS' if ok else 'SOME FAILED'); sys.exit(0 if ok else 1)
