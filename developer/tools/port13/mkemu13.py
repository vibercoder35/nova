#!/usr/bin/env python3
"""mkemu13.py MOD13_DIR WORK_DIR -- prepare emulator inputs for firmware v1.3 and point MOD13_DIR/emu.py at them.

Without v1.3 RAM dumps, synthetic v1.3 RAM is built from the v1.2 dumps of this camera:
  1. program/postboot images: decrypted_v13 (+ the version-independent loader block 0x3f000..0x3f120 copied from
     decrypted_v12loader, which lies in NOVA's own low-RAM area).
  2. program .data/.bss window 0x1d20000..0x1dad000 (live_data dump): every word at v1.2 RAM address y moves to y + d(y),
     d = fwreloc layout model (= shift of its initialiser in the program image - 0x100; +0x10 for .bss after it).
     Bytes that exist only in v1.3 (inserted variables) take their v1.3 initialiser value (program + 0x15af814) or 0.
  3. pointer fix-up in all RAM dumps: an aligned word is rewritten when it is a v1.2 program address whose relocation
     changes it AND it looks like a real pointer (odd = Thumb code pointer to a v1.2 function start; even = word-aligned
     pointer into program data or an ARM function start), or a pointer into the shifted .data window.
  4. gx80_mem_22m: settings/EEPROM mirror kept; postboot2/5 code region: v1.3 file bytes wherever the dump equals the
     v1.2 file (i.e. not modified at run time), then step 3.
Writes WORK_DIR/{img13/program.plaintext.bin, dumps13/*.bin, emu13_adjust.txt} and rewrites the paths in MOD13_DIR/emu.py.
"""
import sys, os, struct, collections
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
from fwreloc import Reloc, BASE
ROOT = os.path.abspath(os.environ.get('GX80_ROOT', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')))   # firmware workspace (bring your own, see developer/DEVELOPERS.md)
mod13 = None if sys.argv[1] == '-' else os.path.abspath(sys.argv[1]); work = os.path.abspath(sys.argv[2])
MODE = 'shift' if '--shift' in sys.argv else 'hybrid'
R = Reloc(); os.makedirs(work + '/img13', exist_ok=True); os.makedirs(work + '/dumps13', exist_ok=True)
log = open(work + '/emu13_adjust.txt', 'w')
def L(*a): s = ' '.join(str(x) for x in a); print(s); log.write(s + '\n')

# 1. program image
p13 = bytearray(open(ROOT + '/decrypted_v13/program.plaintext.bin', 'rb').read())
ldr = open(ROOT + '/decrypted_v12loader/program.plaintext.bin', 'rb').read()
p13[0x3f000 - BASE:0x3f120 - BASE] = ldr[0x3f000 - BASE:0x3f120 - BASE]
open(work + '/img13/program.plaintext.bin', 'wb').write(p13)
L('program: decrypted_v13 + loader block 0x3f000..0x3f120 from decrypted_v12loader')

F12 = set(x + BASE for x in R.F12)
PROG_V12_END = 0x7dd2dc      # v1.2 free-RAM boundary (program image ends at 0x7dd2c7; v1.3 at 0x7dd3d7)
def fix_word(v):
    """new value for a RAM word, or None"""
    a = v & ~1
    if 0x1071b0 <= a < PROG_V12_END:
        if v & 1:
            if a not in F12: return None
        else:
            if a < 0x437000 and a not in F12: return None
            if a >= 0x437000 and a % 4: return None
        r = R.reloc(v)
        return r['new'] if r['conf'] == 'high' and r['new'] != v else None
    if R.DATA_LO <= v < R.DATA_HI:
        d, _ = R._data_model(v)
        return v + d if d else None
    return None

def fix_pointers(buf, base, name, skip=()):
    w = np.frombuffer(bytes(buf[:len(buf) & ~3]), '<u4').copy()
    cand = np.nonzero(((w >= 0x1071b0) & (w < PROG_V12_END)) | ((w >= R.DATA_LO) & (w < R.DATA_HI)))[0]
    n = collections.Counter()
    for i in cand.tolist():
        if base + 4 * i in skip: continue                     # already a v1.3 value (hybrid: from the v1.3 initialiser)
        nv = fix_word(int(w[i]))
        if nv is not None:
            n['data-window ptr' if R.DATA_LO <= w[i] < R.DATA_HI else ('code ptr' if w[i] & 1 or w[i] < 0x437000 else 'rodata ptr')] += 1
            w[i] = nv
    buf[:len(w) * 4] = w.tobytes()
    L(f'{name}: pointer fix-up {dict(n)} (of {len(cand)} words in the shifting ranges)')

# 2. live_data dump with the .data window moved
src = open(ROOT + '/dumps/live_data_1d00000.bin', 'rb').read(); B0 = 0x1d00000
new = bytearray(src)
lo, hi = R.DATA_LO, R.DATA_HI + 0x10
for y in range(lo, hi, 4):                                  # default: v1.3 initialiser / zero
    p = y - (R.DATA_OFF - 0x100) - BASE
    new[y - B0:y - B0 + 4] = p13[p:p + 4] if y < R.DATA_IMG_END + 0x10 and 0 <= p < len(p13) else b'\0\0\0\0'
moved = collections.Counter(); unk = 0; prev = 0; init_taken = [0]; init_changed = [0]; skip_fix = set()
for y in range(lo, R.DATA_HI, 4):
    d, why = R._data_model(y)
    if d is None:                                           # initialiser in a shift-map gap: use literal evidence, else previous delta
        rr = R.reloc(y); unk += 1
        d = rr['new'] - y if rr['new'] is not None and rr['conf'] in ('high', 'medium') else prev
    prev = d
    w = src[y - B0:y - B0 + 4]
    if MODE == 'hybrid' and y < R.DATA_IMG_END:              # never written at run time (still its v1.2 initial value):
        p12 = y - R.DATA_OFF - BASE                            #   take the v1.3 initial value of the same variable
        if R.img12[p12:p12 + 4] == w:
            p = y + d - (R.DATA_OFF - 0x100) - BASE; w13 = bytes(p13[p:p + 4])
            init_taken[0] += 1; init_changed[0] += (w13 != w)
            w = w13; skip_fix.add(y + d)
    new[y + d - B0:y + d - B0 + 4] = w; moved[d] += 1
L(f'live_data: .data/.bss window {lo:#x}..{R.DATA_HI:#x} moved, words by delta {dict(moved)}; words in initialiser gaps (delta from literal evidence or previous word): {unk}')
if MODE == 'hybrid': L(f'live_data (hybrid): {init_taken[0]} .data words still hold their v1.2 initial value -> v1.3 initial value taken from the v1.3 image ({init_changed[0]} of them differ, i.e. relocated pointers or changed constants); the rest are run-time state, shifted')
fix_pointers(new, B0, 'live_data_1d00000', skip_fix)
open(work + '/dumps13/live_data_1d00000.bin', 'wb').write(new)
for f, b in (('live_heap_2100000.bin', 0x2100000), ('live_3a00000.bin', 0x3a00000)):
    buf = bytearray(open(ROOT + '/dumps/' + f, 'rb').read()); fix_pointers(buf, b, f)
    open(work + '/dumps13/' + f, 'wb').write(buf)

# 4. 22m dump
d22 = bytearray(open(ROOT + '/dumps/gx80_mem_22m.bin', 'rb').read())
for nm, b in (('postboot2', 0xd20000), ('postboot5', 0x1360000)):
    f12 = open(ROOT + '/decrypted_v12/' + nm + '.plaintext.bin', 'rb').read(); f13 = open(ROOT + '/decrypted_v13/' + nm + '.plaintext.bin', 'rb').read()
    n = min(len(f12), len(d22) - b); a = np.frombuffer(bytes(d22[b:b + n]), np.uint8); x = np.frombuffer(f12[:n], np.uint8); y = np.frombuffer(f13[:n], np.uint8)
    take = (a == x) & (x != y); out = np.where(take, y, a); d22[b:b + n] = out.tobytes()
    L(f'gx80_mem_22m {nm}: {int(take.sum())} bytes taken from v1.3 (dump == v1.2 file there); {int(((a != x)).sum())} run-time-modified bytes kept')
seg = bytearray(d22[0xd20000:0x1600000]); fix_pointers(seg, 0xd20000, 'gx80_mem_22m pb2/pb5 region'); d22[0xd20000:0x1600000] = seg
open(work + '/dumps13/gx80_mem_22m.bin', 'wb').write(d22)

# emu.py paths (only when a tree is given; the G13 mirror root of mk13env.py needs no path edits)
if mod13 is None: sys.exit(0)
e = open(mod13 + '/emu.py').read()
rep = [("G + '/decrypted_v12loader/program.plaintext.bin'", repr(work + '/img13/program.plaintext.bin')),
       ("G + '/decrypted_v12/postboot1.plaintext.bin'", repr(ROOT + '/decrypted_v13/postboot1.plaintext.bin')),
       ("G + '/decrypted_v12/postboot2.plaintext.bin'", repr(ROOT + '/decrypted_v13/postboot2.plaintext.bin')),
       ("G + '/decrypted_v12/osdover.plaintext.bin'", repr(ROOT + '/decrypted_v13/osdover.plaintext.bin')),
       ("G + '/dumps/' + f", repr(work + '/dumps13/') + ' + f'),
       ("G + '/dumps/gx80_mem_22m.bin'", repr(work + '/dumps13/gx80_mem_22m.bin'))]
for a, b in rep:
    c = e.count(a); e = e.replace(a, b); L(f'emu.py: {c}x {a} -> {b}')
open(mod13 + '/emu.py', 'w').write(e)
