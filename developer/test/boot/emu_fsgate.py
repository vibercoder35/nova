#!/usr/bin/env python3
"""b20: NOVA file access is safe around recordings (hardware freeze: NOVA's task blocked inside fs_read called by the 24.00p
playback fixer while the camera recovered a recording it had stopped itself and switched to playback).
  F1 no NOVA file access while recording, nor for 2 s after it ended (p_file_read / p_fopen refused)
  F2 the 24.00p fixer: nothing while the camera is not on its plain shooting screen (playback / warning screen after the stop)
  F3 ... runs only after 2 s on the shooting screen, a bounded burst; repeated open failures end it; after 3 bad bursts it is
     off for good (no periodic sweep)
usage (from mod/): ../.venv/bin/python test/boot/emu_fsgate.py"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); MOD = os.path.abspath(HERE + '/../..')
os.environ['NOVA_PAYLOAD'] = '1'
sys.argv = [MOD + '/emu.py', MOD + '/../tmp/warmfix/emu_fsgate']; sys.path.insert(0, MOD)
import emu as E
from emu import call, scan, u32, w8, w32, rd, SYM, files, log, APP, S2
ok = True; npass = [0, 0]
def check(what, cond):
    global ok; print(('PASS ' if cond else 'FAIL ') + what, flush=True); ok &= bool(cond); npass[0 if cond else 1] += 1
REC = S2 + 0x3d1
def secs(s): scan(0, int(s * 100))
w32(APP, 1); w32(0x03c5b1f4, 0x18); call(E.BASE, 0); E.wait_ready(); secs(11)
STR = 0x30210000; E.mu.mem_write(STR, b'a:\\NOVA.RUN\0')
def rd_file(): return E.s32(call(SYM['p_file_read'], STR, 0x30220000, 16, stack=0x30060000))
r0 = rd_file(); w8(REC, 1); secs(0.5); r1 = rd_file(); w8(REC, 0); secs(0.5); r2 = rd_file(); secs(2.2); r3 = rd_file()
check('F1: file read %d before, %d while recording, %d 0.5 s after the end, %d 2.7 s after' % (r0, r1, r2, r3), r0 > 0 and r1 == -1 and r2 == -1 and r3 > 0)
PATH = 0x30218000; E.mu.mem_write(PATH, b'a:\\NOVA.RUN\0')
fo = E.s32(call(SYM['p_fopen'], PATH, stack=0x30060000)); fsz = E.s32(call(SYM['p_fsize'], stack=0x30060000)); call(SYM['p_fclose'], stack=0x30060000)
check('F1: p_fsize uses fs_seek whence=2 and returns the file length (%d, %d)' % (fo, fsz), fo == 0 and fsz == len(files['a:\\NOVA.RUN']))
# F2/F3: the fixer, with 4K 24.00p "on" and no matching file on the card (every open fails, as on the camera)
w32(SYM['c24_state'], 3); dbg = SYM['c24_fix_dbg']
MP4 = []
OPEN_FN = 0x31777c  # the firmware's file open (emu.py hook); a name, not E.HOOKS[0x...]: port13 reads a subscript literal as a slice bound
_ho = E.HOOKS[OPEN_FN]
def h_open_count():
    p = E.cstr(E.R(E.UC_ARM_REG_R1))
    if p.upper().endswith('.MP4'): MP4.append(p)
    return _ho()
E.HOOKS[OPEN_FN] = h_open_count
def opens(): return len(MP4)
MP4.clear(); w8(REC, 1); secs(1); w8(REC, 0); w32(APP, 5); secs(6)                    # the camera shows a screen (app 5) after the stop
n_off = opens(); sw0 = u32(dbg + 28)
check('F2: recording ended but the camera is on another screen (app 5) for 6 s: no file access (%d opens, sweeps %d)' % (n_off, sw0), n_off == 0)
w32(APP, 1); secs(1.5); n_settle = opens(); secs(10); n_burst = opens()
check('F3: back on the shooting screen: nothing during the 2 s settle (%d), then a bounded burst stopped by open failures (%d opens)' % (n_settle, n_burst),
      n_settle == 0 and 1 <= n_burst <= 3 * 7)
for _ in range(2): w8(REC, 1); secs(1); w8(REC, 0); secs(12)
off = u32(SYM['c24_fix_off']); MP4.clear(); w8(REC, 1); secs(1); w8(REC, 0); secs(15)
check('F3: after 3 bursts without success the fixer is off for good (off %d, %d opens after the next recording, no sweep)' % (off, opens()), off == 1 and opens() == 0)
w32(SYM['c24_state'], 0)
# F4 (A.4): card out -> in with NOVA running: no file access without a card, none for 4 s after it is back, then normal
CARD = 0x01d78682; c0 = E.u8(CARD); secs(3)
E.w8(CARD, 0); secs(0.5); q1 = rd_file(); E.w8(CARD, c0); secs(1); q2 = rd_file(); secs(3.5); q3 = rd_file()
check('F4: card removed -> read %d; back in 1 s -> %d (settling); 4.5 s -> %d; card events %d' % (q1, q2, q3, u32(SYM['nova_card_events'])), q1 == -1 and q2 == -1 and q3 > 0 and u32(SYM['nova_card_events']) >= 2)
# C1 (D.24): the .cube listing after the card came back (rescan), with its diagnostics
secs(1); dbg = [E.s32(u32(SYM['cube_dbg'] + 4 * i)) for i in range(8)]

lab1 = E.cstr(u32(SYM['lut_index'] + 0x34)) if 'lut_index' in SYM else '?'
check('C1 (b21): the Live LUT list starts with the "Custom" section of card LUTs (first group "%s")' % lab1, lab1 == 'Custom')
dbg = [E.s32(u32(SYM['cube_dbg'] + 4 * i)) for i in range(16)]
check('C1: card LUTs rescanned after the card came back: n_cubes %d, cube_dbg %s (b23: callback mode attempt 1 used)' % (u32(SYM['n_cubes']), dbg),
      u32(SYM['n_cubes']) >= 2 and dbg[14] >= 2 and dbg[1] == 0 and dbg[5] == 2 and dbg[12] >= 2 and dbg[13] == 1 and dbg[9] == 1)
E.fsmode[0] = 'cam_array_nomatch'; call(SYM['cube_list'], 0x30230000, 32, 0x30240000, 32 * 0x80, stack=0x30060000)
dbg = [E.s32(u32(SYM['cube_dbg'] + 4 * i)) for i in range(16)]
check('C1 (b23): as on the camera (every form answers 0xa508): all four attempts recorded %s, root probe rc %#x, no names, no crash' % ([hex(x & 0xffff) for x in dbg[1:5]], dbg[10] & 0xffff),
      all((x & 0xffff) == 0xa508 for x in dbg[1:5]) and dbg[12] == 0 and dbg[13] == 0)
E.fsmode[0] = 'cam_callback_nomatch'; rcc = E.s32(call(SYM['cube_list'], 0x30230000, 32, 0x30240000, 32 * 0x80, stack=0x30060000))
dbg = [E.s32(u32(SYM['cube_dbg'] + 4 * i)) for i in range(16)]
check('C1 (b23): callback failure falls back to array mode attempt 3 (%d names, attempts %s, rc3 %d)' % (rcc, [hex(x & 0xffff) for x in dbg[1:5]], dbg[3]),
      rcc == 2 and (dbg[1] & 0xffff) == 0xa508 and (dbg[2] & 0xffff) == 0xa508 and dbg[3] == 0 and dbg[7] == 2 and dbg[13] == 3)
E.fsmode[0] = 'two'
# C3 (b24): card LUTs: default base camera style (Rec.709 LUTs), 9x9x9 tables built once in the background, preview from
# the cache without opening the file, cache identical to a direct conversion
secs(2); fc = u32(SYM['first_cube']); ok3 = [E.s8(SYM['cube_cache_ok'] + i) if hasattr(E, 's8') else E.u8(SYM['cube_cache_ok'] + i) for i in range(2)]
bases = [call(SYM['feat_lut_base'], fc + i, stack=0x30060000) for i in range(2)]
opens0 = len(MP4); CUBO = []
_ho2 = E.HOOKS[OPEN_FN]
def _hcub():
    p_ = E.cstr(E.R(E.UC_ARM_REG_R1))
    if p_.upper().endswith('.CUB'): CUBO.append(p_)
    return _ho2()
E.HOOKS[OPEN_FN] = _hcub
pv = E.s32(call(SYM['feat_lut_preview'], fc, 0x30250000, stack=0x30060000)); n_open_pv = len(CUBO)
c_tab = rd(0x30250000, 2187)
call(SYM['feat_lut_table'], fc, 0x30260000, stack=0x30060000)   # from the cache too
check('C3 (b24): card LUTs WARM/NEG: base %s (0 = camera style), cache state %s, preview -> %d with %d file opens' % (bases, ok3, pv, n_open_pv),
      bases == [0, 0] and ok3 == [1, 1] and pv == 0 and n_open_pv == 0)
E.w8(SYM['cube_cache_ok'], 0)                                   # force the direct path once and compare
call(SYM['feat_lut_table'], fc, 0x30270000, stack=0x30060000); direct = rd(0x30270000, 2187); E.w8(SYM['cube_cache_ok'], 1)
check('C3 (b24): the cached (6-bit packed) table equals a direct conversion, cube_rc %s' % [E.s32(u32(SYM['cube_rc'] + 4 * i)) for i in range(2)], rd(0x30260000, 2187) == direct and E.s32(u32(SYM['cube_rc'])) == 0)
# C2 (D.26): Cinelike after a restart that left stale NOVA pointers in the Photo Style references
DESC0 = 0x61b888 - 0x48 + 0x48   # first mode-descriptor reference (program rodata, see native.c DESC_REF)
r1 = E.s32(call(SYM['p_cinelike'], 1, stack=0x30060000)); call(SYM['p_cinelike'], 0, stack=0x30060000); secs(1)
import struct as _st
refs = [a for a in range(0x61b000, 0x620000, 4) if u32(a) == 0x61fb3a][:3]
for a in refs: w32(a, 0x8a1234)
r2 = E.s32(call(SYM['p_cinelike'], 1, stack=0x30060000))
check('C2: Cinelike on: %d normally, %d with 3 stale NOVA pointers left in the style references (%s)' % (r1, r2, [hex(a) for a in refs]), r1 >= 0 and r2 >= 0 and len(refs) == 3)
call(SYM['p_cinelike'], 0, stack=0x30060000)
# G1 (F.43): camera settings auto-saved when they change (after the 20 s start window, 10 s stable, safe moment)
files.pop('a:\\NOVACS01.BIN', None); dbg = SYM['cs_auto_dbg']; s0 = u32(dbg + 4)
b = E.u8(0x40100); w8(0x40100, b ^ 1); secs(25)
f1 = files.get('a:\\NOVACS01.BIN'); s1 = u32(dbg + 4)
check('G1: a changed camera setting is saved to NOVACS01.BIN automatically (%d saves, file %s B, last result %d)' % (s1 - s0, len(f1) if f1 else 0, E.s32(u32(dbg + 8))), s1 == s0 + 1 and f1 and len(f1) > 0x200)
w8(REC, 1); w8(0x40100, b); secs(25); s2 = u32(dbg + 4); w8(REC, 0); secs(3)
check('G1: never while recording (%d saves during 25 s of recording)' % (s2 - s1), s2 == s1)
# reload at start: the camera's settings differ from the file -> the firmware apply chain is queued (UI task)
CJ = []; _cj = SYM['g9cs_commit_job'] & ~1                          # the firmware apply chain itself is not modelled here: the UI-task
def _commit(): CJ.append(E.R(E.UC_ARM_REG_R1)); E.ret(0)               # job is recorded (file image, length) instead of run
E.HOOKS[_cj] = _commit; E.mu.hook_add(E.UC_HOOK_CODE, E.code, begin=_cj, end=_cj)
r0 = u32(dbg); call(SYM['feat_cs_boot'], stack=0x30060000); secs(2)
check('G1: at NOVA start, settings that differ from the file are reloaded: restore queued %d, result %d, firmware commit job ran in the UI task with the %d-byte file image' % (u32(dbg) - r0, E.s32(u32(dbg + 8)), CJ[0] if CJ else 0), u32(dbg) == r0 + 1 and E.s32(u32(dbg + 8)) == 0 and CJ and CJ[0] == 762)
print('%d passed, %d failed' % tuple(npass)); print('ALL PASS' if ok else 'SOME FAILED')
sys.exit(0 if ok else 1)
