#!/usr/bin/env python3
"""Unicorn scenario test of NOVA against the real firmware image (v1.2 program with the SD loader, postboot1) and the live
RAM dumps of this camera. Firmware services are modelled by hooks (kernel, files, directory listing, GPU/EGL, message
receive); the key task is simulated by calling the patched scan site, the touch task by calling the patched touch site,
the GUI task's present by running the real present path 0x966d08 -> 0x9724be. Screens are saved as PNG.

Navigation is by label, not by row counts: menu_test_select() (menu.c) picks the row / film, the test then presses the
real keys (SET, arrows, Fn2) through the key hook, or taps through the touch hook.

usage: emu.py [outdir] [--build2] [--s9] [--grain] [--g9p]   (--s9: start + the build-3 S9 menu block only)"""
import sys, struct, os, zlib, subprocess, tempfile, ctypes
from unicorn import *
from unicorn.arm_const import *
HERE = os.path.dirname(os.path.abspath(__file__)); G = os.environ.get('GX80_ROOT', HERE + '/..')
while not os.path.isdir(G + '/decrypted_v12') and len(os.path.abspath(G)) > 1: G += '/..'   # night 4: also from a working copy under tmp/
ARGS = [a for a in sys.argv[1:] if not a.startswith('--')]
G9P_ONLY = '--g9p' in sys.argv          # G9P: start + the G9-ports block only (development)
GRAIN_ONLY = '--grain' in sys.argv     # G9G: start + the Lumix grain block only
S9ONLY = '--s9' in sys.argv              # build 3: start + the S9 menu block only (development)
QUICK = '--build2' in sys.argv            # start + menu sequence + the build-2 block only (development; the routine run is the full one)
OUT = ARGS[0] if ARGS else HERE + '/out/emu'; os.makedirs(OUT, exist_ok=True)
PROG = open(G + '/decrypted_v12loader/program.plaintext.bin', 'rb').read()
PB1 = open(G + '/decrypted_v12/postboot1.plaintext.bin', 'rb').read()[:0x3d0324]
NOVA_OUT = os.environ.get('NOVA_OUT', HERE + '/out/test')   # slim: the TEST flavour (-DNOVA_TEST: test entry points kept); build.sh writes it   # natm: test/natm/test_natcommit.py runs an older build from another directory
PAYLOAD = '--payload' in sys.argv or os.environ.get('NOVA_PAYLOAD') == '1'   # slim phase 2: the SD-boot payload (GX80LDR_nova.BIN at 0x800000, as loader v6 loads it)
BIN = open(NOVA_OUT + ('/GX80LDR_nova.BIN' if PAYLOAD else '/NOVA.BIN'), 'rb').read()
SYM = {}
for l in open(NOVA_OUT + ('/nova_payload.sym' if PAYLOAD else '/nova.sym')):
    p = l.split()
    if len(p) == 3 and p[2] not in SYM: SYM[p[2]] = int(p[0], 16)
BASE = SYM['nova_entry']; END = SYM['_end']; FAR0, FAR1 = SYM['__far_start'], SYM['__far_end']
LOADADDR = 0x800000 if PAYLOAD else BASE                     # where the file goes (payload: GXLD header first, entry at +8)
def data_lma(sym): return SYM[sym] - SYM['__data_start'] + SYM['__data_load']   # slim phase 2: .data runs outside the image; its initialiser is at the LMA
mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB); mu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
mu.reg_write(UC_ARM_REG_C1_C0_2, mu.reg_read(UC_ARM_REG_C1_C0_2) | (0xf << 20)); mu.reg_write(UC_ARM_REG_FPEXC, 0x40000000)   # build 3: VFP/NEON on (the firmware's settings handlers use NEON memset)
# low DRAM and the R1 arena with their uncached aliases (+0x10000000, loader3 MMU table): usbcam writes through the alias
LOW = ctypes.create_string_buffer(0x8000000); ARENA = ctypes.create_string_buffer(0x800000)
mu.mem_map_ptr(0, 0x8000000, UC_PROT_ALL, LOW); mu.mem_map_ptr(0x10000000, 0x8000000, UC_PROT_ALL, LOW); mu.mem_write(0x20000, PROG)
for base, f in [(0x1d00000, 'live_data_1d00000.bin'), (0x2100000, 'live_heap_2100000.bin'), (0x3a00000, 'live_3a00000.bin')]:
    mu.mem_write(base, open(G + '/dumps/' + f, 'rb').read())
mu.mem_write(0x920000, PB1)
mu.mem_write(0x7dd2dc, b'\xff' * (0x920000 - 0x7dd2dc)); mu.mem_write(LOADADDR, BIN)                 # free RAM: garbage (NOVA zeroes its bss)
mu.mem_write(data_lma('disp_release_wait_ms'), b'\0' * 4)   # night 4: the GUI 'task' here is a plain call: no sleep inside the hand-back (.data initialiser: nova_entry copies it)
mu.mem_map_ptr(0x0c000000, 0x800000, UC_PROT_ALL, ARENA); mu.mem_map_ptr(0x1c000000, 0x800000, UC_PROT_ALL, ARENA); mu.mem_map(0x30000000, 0x400000)  # arena (+ alias), test stacks
RET = 0xfff00000; mu.mem_map(RET, 0x1000)
R = lambda r: mu.reg_read(r)
def u8(a): return mu.mem_read(a, 1)[0]
def u16(a): return struct.unpack('<H', mu.mem_read(a, 2))[0]
def u32(a): return struct.unpack('<I', mu.mem_read(a, 4))[0]
def w8(a, v): mu.mem_write(a, bytes([v & 0xff]))
def w16(a, v): mu.mem_write(a, struct.pack('<H', v & 0xffff))
def w32(a, v): mu.mem_write(a, struct.pack('<I', v & 0xffffffff))
def rd(a, n): return bytes(mu.mem_read(a, n))
def prog(a, n): return PROG[a - 0x20000:a - 0x20000 + n]
def s32(v): return v - (1 << 32) if v >= 1 << 31 else v
def s16(a): return struct.unpack('<h', bytes(mu.mem_read(a, 2)))[0]
# camera state: region, shooting screen, live-view memory mode, no buttons, not recording, MP4
S_ = 0x01f600c8; S2 = 0x01f5d0c8; APP = 0x01d6dbd4
w16(0x40426, 0); w16(0x40428, 0x102); w32(APP, 1); w16(0x01d6dba0, 0x1001); w32(0x03c5b1f4, 0x18)
mu.mem_write(0x01fc88bc, bytes(8)); w8(S2 + 0x3d1, 0); w8(S2 + 0x8f7, 0)
def cstr(a):
    b = b''
    while True:
        c = rd(a, 1)
        if c == b'\0': return b.decode('latin1')
        b += c; a += 1
# ---- the card ----
CUBE_TXT = 'TITLE "warm"\n# test LUT\nLUT_3D_SIZE 3\n' + ''.join('%.4f %.4f %.4f\n' % (min(1, r / 2 * 1.08 + 0.02), g / 2, b / 2 * 0.9) for b in range(3) for g in range(3) for r in range(3))
CUBE2_TXT = 'LUT_3D_SIZE 2\n' + ''.join('%d %d %d\n' % (1 - r, 1 - g, 1 - b) for b in range(2) for g in range(2) for r in range(2))   # negative
files = {'a:\\NOVALUTS.BIN': open(HERE + '/out/NOVALUTS.BIN', 'rb').read(), 'a:\\LUTS\\WARM.CUB': CUBE_TXT.encode(), 'a:\\LUTS\\NEG.CUB': CUBE2_TXT.encode()}
for f in ('THEME2UI.BIN', 'THEMEDCW.BIN'): files['a:\\' + f] = open(HERE + '/out/' + f, 'rb').read()
GX3_TAB = bytes(min(63, max(0, v + (6 if i % 3 == 2 else 0))) for i, v in enumerate(open(G + '/tmp/dayVLOG/out/VLOGL_LIFT.GX3', 'rb').read()[16:]))   # a card table
files['a:\\LUT01.GX3'] = b'GX3L\x01\x00CARDTEST\0\0' + GX3_TAB
DIR = [('WARM.CUB', 0x20), ('OLD', 0x10), ('NEG.CUB', 0x20)]      # \LUTS: two .CUB files and a sub-directory
fsmode = ['two']; fobj = {}; log = []
FINDRET = 0x300b0000; FINDBUF = 0x300b1000; FIND = {}
def _find_entries(pat):
    p = pat.replace('/', '\\')
    if '\\LUTS\\' not in p.upper(): return []
    base = p.rsplit('\\', 1)[-1].upper(); out = []
    for name, attr in DIR:
        if base in ('*', '*.*'): hit = True
        elif base.startswith('*.'): hit = name.upper().endswith(base[1:])
        else: hit = name.upper() == base
        if hit: out.append((name, attr))
    return out
def _find_start_cb():
    name, attr = FIND['entries'][FIND['idx']]
    e = bytearray(0x80); nb = name.encode(); e[:len(nb)] = nb; e[0x58] = attr
    mu.mem_write(FINDBUF, bytes(e))
    mu.reg_write(UC_ARM_REG_R0, FINDBUF); mu.reg_write(UC_ARM_REG_R1, FIND['user'])
    mu.reg_write(UC_ARM_REG_LR, FINDRET | 1); mu.reg_write(UC_ARM_REG_PC, (FIND['cb'] & ~1) | 1)   # keep the Thumb bit: Unicorn 2.1 clears T on an even PC write
def _find_ret():
    FIND['ret'] = R(UC_ARM_REG_R0); FIND['idx'] += 1
    if FIND['ret'] != 0 and FIND['idx'] < len(FIND['entries']): return _find_start_cb()
    mu.reg_write(UC_ARM_REG_LR, FIND['lr']); ret(0)
def ret(v=0): mu.reg_write(UC_ARM_REG_R0, v & 0xffffffff); mu.reg_write(UC_ARM_REG_PC, R(UC_ARM_REG_LR))
def h_open():
    p = cstr(R(UC_ARM_REG_R1)); mode = R(UC_ARM_REG_R2)
    if mode == 1: files[p] = b''; fobj[R(UC_ARM_REG_R0)] = [p, 0]; log.append('open-w ' + p); return ret(0)
    if p not in files: return ret(0x8000000f)
    fobj[R(UC_ARM_REG_R0)] = [p, 0]; ret(0)
def h_read():
    f = fobj[R(UC_ARM_REG_R0)]; d = files[f[0]]; n = min(R(UC_ARM_REG_R2), len(d) - f[1]); mu.mem_write(R(UC_ARM_REG_R1), d[f[1]:f[1] + n]); f[1] += n; ret(n)
def h_write():
    f = fobj[R(UC_ARM_REG_R0)]; n = R(UC_ARM_REG_R2); d = files[f[0]]; files[f[0]] = d[:f[1]] + rd(R(UC_ARM_REG_R1), n) + d[f[1] + n:]; f[1] += n; ret(n)   # G9P: positional (in-place edits after a seek); sequential writes unchanged
def h_remove():                                    # slim phase 2: fs_remove 0x2da8a6 (NOVA.CFG reset / NOVA.NEW clean-up)
    p = cstr(R(UC_ARM_REG_R0)); log.append('remove ' + p); ret(0 if files.pop(p, None) is not None else 0x80000010)
LED = []                                           # phase 3: indicator_set(id, state) calls (start-up LED)
fs_calls = []
def h_getvol(): w32(R(UC_ARM_REG_R1), 0x30090000); fs_calls.append('vol'); ret(0)
def h_find():                                     # fs_find(vol, spec, &h, array, &found, limit, &h2): fs-directory.md §2
    spec, ph, arr, sp = R(UC_ARM_REG_R1), R(UC_ARM_REG_R2), R(UC_ARM_REG_R3), R(UC_ARM_REG_SP)
    pat = cstr(u32(spec)); pfound, ph2 = u32(sp), u32(sp + 8); fs_calls.append('find ' + pat)
    w32(ph, 7); w32(ph2, 9)
    mode = fsmode[0]
    if mode in ('none', 'cam_array_nomatch'): w32(pfound, 0); return ret(0xa508)
    cb, user, mx = u32(spec + 12), spec + 16, u16(spec + 6)
    entries = _find_entries(pat)
    if mode == 'cam_callback_nomatch' and cb: w32(pfound, 0); return ret(0xa508)
    if cb and arr == 0:                            # callback mode: call cb(entry, &spec->user) for each match
        if not entries: w32(pfound, 0); return ret(0xa508)
        w32(pfound, len(entries))
        FIND.clear(); FIND.update(cb=cb, user=user, entries=entries, idx=0, lr=R(UC_ARM_REG_LR), ret=0)
        return _find_start_cb()
    n = min(mx, len(entries))                      # array mode: write min(max, matches) entries
    for i in range(n):
        name, attr = entries[i]
        e = bytearray(0x80); nm = name.encode(); e[:len(nm)] = nm; e[0x58] = attr; mu.mem_write(arr + i * 0x80, bytes(e))
    w32(pfound, n); ret(0 if n else 0xa508)
def h_findclose(): fs_calls.append('close %d %d' % (R(UC_ARM_REG_R0), R(UC_ARM_REG_R1))); ret(0)
seeks = []
def h_seek():                                      # s64 fs_seek(f, unused, s64 off (r2:r3), whence on the stack)
    f = fobj[R(UC_ARM_REG_R0)]; raw = R(UC_ARM_REG_R2) | (R(UC_ARM_REG_R3) << 32)
    off = raw - (1 << 64) if raw >= 1 << 63 else raw; wh = u32(R(UC_ARM_REG_SP)); seeks.append((f[0], off, wh))
    size = len(files[f[0]])
    if wh == 0: pos = off
    elif wh == 1: pos = f[1] + off
    elif wh == 2: pos = size + off
    else: pos = None
    if pos is not None and 0 <= pos <= size:
        f[1] = pos; mu.reg_write(UC_ARM_REG_R1, (pos >> 32) & 0xffffffff); return ret(pos & 0xffffffff)
    mu.reg_write(UC_ARM_REG_R1, 0xffffffff); ret(0x8000000d)
# firmware variable pool 3 (build 2 lease of the canister label slots): ref_mpl / pget_mpl / rel_mpl
POOL3 = {'free': 0x47d50, 'base': 0x02e2c000, 'out': {}, 'log': []}
def h_ref_mpl():
    pid, r = R(UC_ARM_REG_R0), R(UC_ARM_REG_R1); POOL3['log'].append(('ref', pid))
    mu.mem_write(r, struct.pack('<3I', 0, POOL3['free'], POOL3['free'])); ret(0)
def h_pget_mpl():
    pid, n, pp = R(UC_ARM_REG_R0), R(UC_ARM_REG_R1), R(UC_ARM_REG_R2); POOL3['log'].append(('get', pid, n))
    if pid != 3 or n > POOL3['free'] or POOL3['out']: return ret(0xffffffce)       # E_TMOUT
    a = POOL3['base']; POOL3['out'][a] = n; POOL3['free'] -= n; w32(pp, a); ret(0)
def h_rel_mpl():
    pid, a = R(UC_ARM_REG_R0), R(UC_ARM_REG_R1); POOL3['log'].append(('rel', pid))
    if pid == 3 and a in POOL3['out']: POOL3['free'] += POOL3['out'].pop(a); return ret(0)
    ret(0xffffffef)
# ---- kernel: tasks, ticks ----
ticks = [1000]; tasks = []; cur = [None]; switch = [False]
REGS = [UC_ARM_REG_R0 + i for i in range(13)] + [UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR]
def save(): return [mu.reg_read(r) for r in REGS]
def load(c):
    mu.reg_write(UC_ARM_REG_CPSR, (c[16] & ~0x1f) | 0x13)
    for r, v in zip(REGS[:16], c[:16]): mu.reg_write(r, v)
def h_dly():
    t = R(UC_ARM_REG_R0); ret(0); cur[0]['wake'] = ticks[0] + t; switch[0] = True; mu.emu_stop()
def h_acre():
    pk = struct.unpack('<6I', mu.mem_read(R(UC_ARM_REG_R0), 24)); tid = 217 + len(tasks) + task_base[0]
    ctx = [pk[1]] + [0] * 12 + [pk[5] + pk[4], RET | 1, pk[2] | 1, 0x30]
    tasks.append({'id': tid, 'ctx': ctx, 'wake': 0}); log.append('acre_tsk pri %d stack %#x+%#x -> %d' % (pk[3], pk[5], pk[4], tid))
    w32(0x01d004b4 + (tid - 1) * 0x144, 0x54485244); w32(0x01d004b4 + (tid - 1) * 0x144 + 0xd8, pk[2]); ret(tid)
task_base = [0]
keys = [0]
def h_scan(): mu.mem_write(R(UC_ARM_REG_R0), struct.pack('<II', keys[0], keys[0])); ret(0)
ec_calls = []
def h_ec(): ec_calls.append(R(UC_ARM_REG_R0)); ret(0)
# ---- GPU / EGL (as tmp/dayHUD/test/emu_hud.py): the present path itself runs for real ----
OSD = [0x0564cd00, 0x059d0d00]; SURF = 0x3dc2fa8
def front_idx(): return 0 if u16(SURF + 0xe) != 1 else 1          # idx 1 -> [+0x10] = OSD1, else [+0x14] = OSD0
def px(b, x, y): return u32(OSD[b] + y * 5120 + x * 4)
GPU_PAT = 0x13579bdf                                                # the camera menu as the GPU renders it
PROBES = [(x, y) for y in range(20, 480, 46) for x in range(30, 720, 70)]
swaps = []
# build 2: strict frame check. While NOVA's menu-frame mode is on, every frame the firmware swaps to the screen must be
# exactly the frame on screen (NOVA's): one wrongly presented frame (camera menu, half-drawn NOVA frame) fails the run.
FRAMES = {'checked': 0, 'bad': [], 'strict': True, 'bands': 0, 'lost': 0}
def frame_rows(b): return [rd(OSD[b] + y * 5120, 2880) for y in range(480)]
def h_swap():
    back = 1 - front_idx(); pat = sum(1 for x, y in PROBES if px(back, x, y) == GPU_PAT)
    swaps.append((back, pat, nova_open()))
    # night 4: while NOVA owns the screen (disp_F != 0) the swap funnel is frozen: any real swap is a failure
    FRAMES['checked'] += 1
    if u32(SYM['disp_state_v']) == 2: FRAMES['bad'].append((len(swaps), ticks[0], pat))   # OWN (the hand-back swap runs in RELEASING)
    w32(0x1d93640, u32(SURF + 0x10) if back == 1 else u32(SURF + 0x14))      # night 4: the scan-out follows the swap (hardware fact 3)
    ret(1)
# build 2: pre-emption. The GUI task presents while NOVA's task is half-way through a menu frame: when PRE['on'], every
# PRE['every']-th band NOVA sends to the screen (g_present) stops NOVA's task right there, runs a firmware present, then
# lets the task continue. With build 1 this swapped a half-drawn frame / the camera's frame; build 2 gates it.
PRE = {'on': False, 'every': 3, 'calls': 0, 'pending': False, 'skip': False, 'n': 0}
def h_gpresent():
    d0, d1 = R(UC_ARM_REG_R0), R(UC_ARM_REG_R1)
    if not PRE['skip'] and u32(SYM['disp_F']) and d1 == 0:          # night 4: owned -> front-only band write into the scan-out buffer
        FRAMES['bands'] += 1
        if d0 != u32(SYM['disp_F']) or d0 != u32(0x1d93640) & ~0x10000000: FRAMES['lost'] += 1   # not the buffer on screen
    if not PRE['on']: return
    if PRE['skip']: PRE['skip'] = False; return
    PRE['calls'] += 1
    if PRE['calls'] % PRE['every'] == 0: PRE['pending'] = True; mu.emu_stop()
def h_bufidx(): ret(1 if u16(SURF + 0xe) == 0 else 0)
HOOKS = {0x31ccc: lambda: ret(0), 0x31d60: lambda: ret(0), 0x31777c: h_open, 0x317888: h_read, 0x3178c6: h_write, 0x31787a: lambda: ret(0),
         0x325e8: lambda: ret(ticks[0]), 0x2e53c: h_dly, 0x2cc70: h_acre, 0x43413c: lambda: ret(0), 0x434250: lambda: ret(0), 0x434028: lambda: ret(0),
         0x164f82: h_scan, 0x2b903e: lambda: ret(0xfffffffe), 0x369ff6: h_ec, 0x2676d8: lambda: (log.append('lens drive step'), ret(0)),
         0x315d90: lambda: (log.append('zebra'), ret(0)), 0x2baf3a: h_getvol, 0x2baaea: h_find, 0x2bac64: h_findclose, FINDRET: _find_ret,
         0x98cc56: h_swap, 0x963f1c: h_bufidx, 0x98b31e: lambda: ret(1), 0x96402c: lambda: ret(0), 0xd01d0: lambda: ret(0), 0xd0516: lambda: ret(0),
         0xd027a: lambda: ret(0), 0x29744: lambda: ret(0), 0x3700f6: lambda: ret(touch_new[0]),
         0x317902: h_seek, 0x2da8a6: h_remove, 0x243c2e: lambda: (LED.append((R(UC_ARM_REG_R0), R(UC_ARM_REG_R1), ticks[0])), ret(0)), 0x33c68: h_ref_mpl, 0x2ea1c: h_pget_mpl, 0x2f244: h_rel_mpl}
UCAM = {'lv_start': 0, 'lv_stop': 0}
qid_calls = []   # quality setter 0x36c134 (UI task) is modelled: it needs the movie-mode state the dumps do not hold
HOOKS.update({0x36c134: lambda: (qid_calls.append(R(UC_ARM_REG_R0)), w8(0x01f600c8 + 0x1db, R(UC_ARM_REG_R0)), ret(0)), 0x366338: lambda: ret(0)})
HOOKS.update({0x2df304: lambda: (UCAM.__setitem__('lv_start', UCAM['lv_start'] + 1), ret(0)), 0x2df332: lambda: (UCAM.__setitem__('lv_stop', UCAM['lv_stop'] + 1), ret(0)),
              0x2fb850: lambda: ret(0), 0x2fb866: lambda: ret(0), 0x2df15e: lambda: ret(0)})
HOOKS.update({SYM['g_present'] & ~1: h_gpresent})
def code(uc, addr, size, _):
    f = HOOKS.get(addr)
    if f: f()
for a in HOOKS: mu.hook_add(UC_HOOK_CODE, code, begin=a, end=a)
BLK = []
if os.environ.get('EMU_TRACE'):
    def _blk(uc, a, sz, _):
        BLK.append(a)
        if len(BLK) > 400000: del BLK[:200000]
    mu.hook_add(UC_HOOK_BLOCK, _blk)
import signal as _sig                                               # night 4 (debug aid): kill -USR1 <pid> prints where the emulation is
def _where(*_): print('WHERE pc %#x lr %#x last blocks %s' % (R(UC_ARM_REG_PC), R(UC_ARM_REG_LR), [hex(x) for x in BLK[-24:]]), flush=True)
_sig.signal(_sig.SIGUSR1, _where)
def run_ctx(ctx, max_ins=400_000_000):
    load(ctx)
    try: mu.emu_start(ctx[15] | 1, RET, count=max_ins)
    except UcError as e:
        print('EMU ERROR', e, 'pc', hex(R(UC_ARM_REG_PC)), 'lr', hex(R(UC_ARM_REG_LR)), 'sp', hex(R(UC_ARM_REG_SP)))
        if BLK: print('  last blocks', [hex(a) for a in [b for b in BLK if not 0x1000000 <= b < 0x1d00100][-30:]])
        raise
    c = save(); c[16] |= 0x20; return c
def call(fn, *args, stack=0x30008000):
    ctx = [0] * 17
    for i, v in enumerate(args): ctx[i] = v & 0xffffffff
    ctx[13] = stack; ctx[14] = RET | 1; ctx[15] = fn | 1; ctx[16] = 0x30; cur[0] = {'id': 0, 'wake': 0}; return run_ctx(ctx)[0]
def schedule(n):
    end = ticks[0] + n
    while ticks[0] < end:
        ready = [t for t in tasks if t['wake'] <= ticks[0]]
        if not ready: ticks[0] += 1; continue
        for t in ready:
            while True:
                cur[0] = t; switch[0] = False; t['ctx'] = run_ctx(t['ctx'])
                if PRE['pending']:                                      # stopped inside g_present: the GUI task presents now
                    PRE['pending'] = False; PRE['skip'] = True; PRE['n'] += 1; present(); continue
                break
            if not switch[0]: raise SystemExit('task did not yield')
DIRTY = 0x3c05428
def present(native=None):
    """the GUI task presents one frame: the GPU has redrawn the firmware's UI into the back buffer (full redraw model:
    the camera menu = the GPU pattern everywhere; the shooting screen = transparent, plus an optional native element
    rect (x, y, w, h)), then 0x966d08 runs (our hook, then the real 0x9724be)"""
    back = OSD[1 - front_idx()]
    row = struct.pack('<I', GPU_PAT if u32(APP) == 2 else 0) * 720
    for y in range(480): mu.mem_write(back + y * 5120, row)
    if native:
        x, y0, w, h = native
        for y in range(y0, y0 + h): mu.mem_write(back + y * 5120 + x * 4, struct.pack('<I', 0xffffffff) * w)
    w8(DIRTY, 1); call(0x966d08, stack=0x30020000)
nscan = [0]; backdrop = [0, 0]
UI_ORIG = prog(0xa355c, 4)
K = dict(HALF=1, FULL=2, UP=8, DOWN=0x10, RIGHT=0x20, LEFT=0x40, FN2=0x80, PLAY=0x100, AFAE=0x400, DISP=0x800, MENU=0x1000, DIAL=0x8000, FN1=0x80000)
def state(): return dict(zip('magic version task_id loops frames keys_seen hook_ok heartbeat open last_draw_ms'.split(), struct.unpack('<10I', mu.mem_read(SYM['nova_S'], 40))))
def nova_open(): return u32(SYM['nova_S'] + 32)
def scan(mask, n=1, presents=True):
    """n key scans, 10 ms apart, with this raw button mask; returns what the firmware saw after our hook"""
    seen = 0
    for _ in range(n):
        keys[0] = mask; call(SYM['key_tramp'], 0x01fc88bc, stack=0x30010000); out = u32(0x01fc88bc)
        app = u32(APP)
        if nova_open() and out == K['MENU']: backdrop[0] += 1; out = 0; w32(APP, 2)                      # NOVA's own press: the camera opens its menu behind
        if app == 2 and out & K['HALF'] and not mask & K['HALF']: backdrop[1] += 1; out &= ~K['HALF']; w32(APP, 1)   # and leaves it on NOVA's half-press
        seen |= out; schedule(10); nscan[0] += 1
        if rd(0xa355c, 4) != UI_ORIG: call(SYM['nv_ui_recv'], 0x9e, 0x30050000, 0, stack=0x30048000)   # the UI task's message loop comes round
        if presents and nscan[0] % 5 == 0: present()
    return seen
def boot_stage(): return u32(SYM['nova_boot'] + 4)            # slim phase 2: fw.c nova_boot_t.stage (4 running, 5 ready, 8 skipped, 9 safe start)
def wait_ready(max_scans=400):
    """NOVA's task waits for the camera (app 1, live-view memory mode, postboot1) before it does anything: run until it is up"""
    for _ in range(max_scans):
        if boot_stage() >= 4: break
        scan(0, 1)
    return boot_stage()
def press(name, n=6): s = scan(K[name], n); scan(0, 4); return s
def png(name, fb=None):
    fb = OSD[front_idx()] if fb is None else fb
    rows = []
    for y in range(480):
        line = rd(fb + y * 5120, 2880); row = bytearray(b'\0')
        for x in range(0, 2880, 4):
            a = line[x]; row += bytes(((line[x + 3] * a + 40 * (255 - a)) // 255, (line[x + 2] * a + 70 * (255 - a)) // 255, (line[x + 1] * a + 90 * (255 - a)) // 255))
        rows.append(bytes(row))
    def ch(t, dd): return struct.pack('>I', len(dd)) + t + dd + struct.pack('>I', zlib.crc32(t + dd) & 0xffffffff)
    open(OUT + '/' + name + '.png', 'wb').write(b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', struct.pack('>IIBBBBB', 720, 480, 8, 2, 0, 0, 0)) + ch(b'IDAT', zlib.compress(b''.join(rows), 6)) + ch(b'IEND', b''))
STR = 0x30070000
def sel(label):
    mu.mem_write(STR, label.encode() + b'\0'); r = s32(call(SYM['menu_test_select'], STR))
    if r < 0: print('  (no row "%s" on screen %#x)' % (label, s32(call(SYM['menu_test_screen']))))
    return r
def screen(): return s32(call(SYM['menu_test_screen']))
def depth(): s = screen(); return -1 if s < 0 else (s >> 8) & 15
SC_HOME, SC_PAGE, SC_SHELF, SC_DETAIL, SC_LUT, SC_APP = range(6)
def open_menu(): scan(K['MENU'], 70); scan(0, 10)
def home():
    for _ in range(8):
        if depth() <= 0: return
        press('FN2')
def go(section): home(); r = sel(section); press('MENU'); return r >= 0
def cfgv(name):                                                     # config field by name (struct order of feat.h)
    return s32(u32(SYM['cfg'] + 4 * CFG.index(name)))
def _cfg_fields():                                                  # slim: field order read from feat.h's config struct
    import re
    t = open(HERE + '/src/feat.h').read(); t = t[t.index('typedef struct {'):t.index('} config;')]
    t = re.sub(r'/\*.*?\*/', '', t, flags=re.S)
    return [n for d in re.findall(r'\bint\s+([^;]+);', t) for n in [x.strip() for x in d.split(',')] if n]
CFG = _cfg_fields()
def setcfg(name, v): w32(SYM['cfg'] + 4 * CFG.index(name), v)
# ---- firmware facts for the checks ----
DESC = 0x599e1c; FAMT = 0x59a254; REQ = 0x0206fc5c
ROW_K0 = [1, 2, 3, 1, 0x29, 4, 5, 1, 0x1d, 0x1e, 0x1f]
def row_for(s, k):
    if k == 0 or s >= 8: return ROW_K0[s]
    if s == 4: return 0x29 + k
    return 9 + 5 * (k - 1) + [0, 1, 2, 0, 0, 3, 4, 0][s]
LOOK_ROWS = sorted({row_for(s, k) for s in range(7) for k in range(4)})
def desc_word(r, k): return u32(DESC + 0x18 * r + 4 * k)
def ours(a): return BASE <= a < END or FAR0 <= a < FAR1
LSZ = u32(SYM['nova_look_size'])
HE = SYM['E']; HSZ = 128                                           # sizeof(hud_elem) in build 2 (+ solid)
def elem(i): return dict(zip('w h x y placed seq want'.split(), (u32(HE + i * HSZ + 8), u32(HE + i * HSZ + 12), u32(HE + i * HSZ + 36), u32(HE + i * HSZ + 40), u32(HE + i * HSZ + 44), u32(HE + i * HSZ + 52), u32(HE + i * HSZ + 56)))) | {'yields': u32(HE + i * HSZ + 120)}
DSN = 'magic state rel_req front installed owns releases release_timeouts dead_releases cancels release_ms_last release_ms_max'.split() + ['c%d' % i for i in range(7)] + ['s%d' % i for i in range(7)] + ['r%d' % i for i in range(7)] + 'vis_applies vis_owned vis_masked vis_reapplies src_w0 src_w1 src_p0 src_p1 shadow_checks shadow_last open_mismatch open_aborts gui_wait_ms_max violations v_shadow v_swap v_layer v_srcpin'.split()
def dstats():                                                       # night 4: disp_st (src/disp.h)
    d = dict(zip(DSN, struct.unpack('<%dI' % len(DSN), mu.mem_read(SYM['disp_st'], 4 * len(DSN))))); d['supp'] = sum(d['s%d' % i] for i in range(7)); return d
def hstats(): return dict(zip('presents swaps composed skipped_hidden skipped_nolock yields task_writes'.split(), struct.unpack('<7I', mu.mem_read(SYM['ST'], 28))))
def osd_pixel_any(x, y): return px(0, x, y) or px(1, x, y)
OG = [(0x2809fc, '0a20', '0d20', '0d20'), (0x32b4b4, '7824', '7c24', '7824'), (0x2d7404, '7c28', '7d28', '7c28'), (0x36bc7a, '4a28', '2428', '4a28'), (0x36bc7e, '4b28', '2528', '4b28')]
def og_bytes(): return [rd(a, 2).hex() for a, *_ in OG]
def og_is(k): return og_bytes() == [o[k] for o in OG]
touch_new = [0]
def touch(x, y, st):
    mu.mem_write(0x01fc3bcc, struct.pack('<5H', x * 8 // 9, y, 0, 0, st)); touch_new[0] = 1
    r = call(SYM['touch_tramp'], 0x01fc3bcc, 0, stack=0x30060000); touch_new[0] = 0; scan(0, 3); return r
def tap(x, y): a = touch(x, y, 1); b = touch(x, y, 2); scan(0, 6); return a | b
def lut_index(name):
    n = u32(SYM['n_luts'])
    for i in range(n):
        if rd(SYM['lut_name'] + 20 * i, 20).split(b'\0')[0].decode() == name: return i
    return -1
def ip_frame(slot):
    img = call(SYM['ip_tramp'], 0, slot, stack=0x30020000); return img, rd(img + 0x14e4, 0xb80)
def ip_hooked(): return rd(0xe6842, 4).hex() != '10f0effb'
def cube2gx3(text):
    d = tempfile.mkdtemp(dir=os.environ.get('TMPDIR')); a, b = d + '/in.cube', d + '/out.gx3'; open(a, 'w').write(text)
    subprocess.run([sys.executable, HERE + '/tools/cube2gx3.py', a, b], check=True, capture_output=True); return open(b, 'rb').read()[16:]
IDENT = bytes(min(63, 8 * v) for iy in range(9) for ib in range(9) for ir in range(9) for v in (iy, ib, ir))
VLIFT = open(G + '/tmp/dayVLOG/out/VLOGL_LIFT.GX3', 'rb').read()[16:]
def blend(tab, s, base=IDENT):
    return bytes(max(0, min(63, base[i] + int((tab[i] - base[i]) * s / 100))) for i in range(2187))   # C truncates toward zero
def ident_blend(tab, s): return blend(tab, s)
def lift_ref_cube(text):                         # T(node) = cube(lift(node)), float reference (test/lut/vlog_check.py)
    sys.path.insert(0, HERE + '/tools'); import cube2gx3 as C, numpy as np
    d = tempfile.mkdtemp(dir=os.environ.get('TMPDIR')); p = d + '/c.cube'; open(p, 'w').write(text)
    cube, dmin, dmax = C.read_cube(p); Y, CB, CR = C.lattice_inputs(); Y, CB, CR = 32 + 0.875 * Y, 128 + 0.875 * (CB - 128), 128 + 0.875 * (CR - 128)
    rgb = C.ycc_to_rgb(Y, CB, CR); rgbc = np.clip(rgb, 0, 255); out = rgb + (C.apply_cube(cube, dmin, dmax, rgbc / 255.0) * 255.0 - rgbc)
    return np.clip(np.floor(C.rgb_to_ycc(out) / 4.0 + 0.5), 0, 63).astype(np.uint8).reshape(-1).tobytes()
def lift_ref_table(tab):                         # dst(node) = tab(lift(node)), float trilinear on the 9-node lattice 0,32..224,255
    P = [min(255, 32 * n) for n in range(9)]
    def cell(v):
        k = min(7, max(0, int(v // 32))); return k, min(1.0, max(0.0, (v - P[k]) / (P[k + 1] - P[k])))
    out = bytearray(2187); i = 0
    for iy in range(9):
        for ib in range(9):
            for ir in range(9):
                (ky, fy), (kb, fb), (kr, fr) = cell(32 + 0.875 * P[iy]), cell(128 + 0.875 * (P[ib] - 128)), cell(128 + 0.875 * (P[ir] - 128))
                for c in range(3):
                    acc = 0.0
                    for a in (0, 1):
                        for b in (0, 1):
                            for e in (0, 1): acc += (fy if a else 1 - fy) * (fb if b else 1 - fb) * (fr if e else 1 - fr) * tab[(((ky + a) * 9 + kb + b) * 9 + kr + e) * 3 + c]
                    out[i + c] = int(acc + 0.5)
                i += 3
    return bytes(out)
def near(a, b, n=8): d = [abs(a[i] - b[i]) for i in range(2187)]; return max(d) <= 1 and sum(1 for x in d if x) <= n, sum(1 for x in d if x), max(d)

# ================= build 3: the S9-style menu (s9menu.c + natmenu.c) =================
S9 = {'on': False, 'l1': 0, 'exit': 0, 'flash': 0, 'mpf': 0}
def _s9_hook(fn):
    def h():
        if S9['on']: fn()
    return h
def _s9_ret0(): ret(0)
def _s9_flash(): S9['flash'] += 1; ret(0)
def _s9_mpf():
    S9['mpf'] = (S9['mpf'] + 1) & 0x3ff; w32(R(UC_ARM_REG_R1), 0x07e00000 + 0x400 * S9['mpf']); ret(0)
def _s9_l1(): S9['l1'] += 1; w32(APP, 0x1e); ret(0)          # the firmware's level-1 row handler opens its editor screen (app 0x1e here)
def _s9_exit(): S9['exit'] += 1; w32(APP, 1); ret(0)         # 0x3cf4e4: menu-exit path back to the recording screen
_OVR = []
def _s9_fread():
    src, dst, n = R(UC_ARM_REG_R0), R(UC_ARM_REG_R1), R(UC_ARM_REG_R2); mu.mem_write(dst, _OVR[0][src - 0x41000000:src - 0x41000000 + n]); ret(0)
_S9H = {0x2b8f1c: _s9_ret0, 0x2b8fb6: _s9_ret0, 0x2e824: _s9_ret0, 0x2eb70: _s9_ret0, 0x307ce: _s9_ret0, 0x2f144: _s9_ret0, 0x2e9dae: _s9_ret0,
        0x30068: _s9_mpf, 0x2e7dc: _s9_mpf, 0x2c0696: _s9_fread, 0x2329d2: _s9_l1, 0x3cf4e4: _s9_exit}
for a in (0x324b4e, 0x2bcc90, 0x3181e8, 0x2c0586, 0x2c076c, 0x318294, 0x3181d0): _S9H[a] = _s9_flash
for a, f in _S9H.items():
    HOOKS[a] = _s9_hook(f); mu.hook_add(UC_HOOK_CODE, code, begin=a, end=a)
S9IO = []
def _s9_unm(uc, acc, a, size, v, _):                    # peripheral registers read by the settings handlers: zero pages on demand (as tmp/eveMENU/fw.py)
    if not S9['on'] or a < 0x100000: return False
    try: uc.mem_map(a & ~0xfff, 0x1000)
    except UcError: return False
    S9IO.append((a, R(UC_ARM_REG_PC))); return True
mu.hook_add(UC_HOOK_MEM_UNMAPPED, _s9_unm)
def s9_block(check):
    """build 3, part A: the S9 menu end to end through the real key hook, natmenu's UI-task jobs and the firmware's own
    level-2 commit handlers (message / flash / pool services stubbed as in tmp/eveMENU/test, flash writes counted)"""
    import json
    IX = json.load(open(G + '/tmp/eveMENU/natmenu_index.json'))
    D22 = open(G + '/dumps/gx80_mem_22m.bin', 'rb').read(); mu.mem_write(0x40000, D22[0x40000:0x55000]); w16(0x40426, 0); w16(0x40428, 0x102)   # the camera's settings + EEPROM mirror
    mu.mem_write(0xd20000, D22[0xd20000:0x1600000])                  # postboot2 / postboot5 code as loaded (the availability rules call into them)
    _OVR.append(open(G + '/decrypted_v12/osdover.plaintext.bin', 'rb').read()); S9['on'] = True
    try: w32(0x51dca68, 0xffffffff); call(0xa3c17c, 1); w8(0x3c64e70, 1); strings = True      # firmware string RAM in English (as the camera fills it)
    except UcError: strings = False
    B = 0x30070200
    def tstr(fn): call(SYM[fn], B); return cstr(B)
    def st(): v = call(SYM['s9_state']); return dict(focus=v & 15, ov=(v >> 4) & 15, tab=(v >> 8) & 15, sub=(v >> 12) & 255, row=v >> 20)
    def misc(k): return s32(call(SYM['s9_test_misc'], k))
    def s9open(): return misc(9) == 1 and nova_open() == 1
    def nmget(i): return s32(call(SYM['nm_get'], i))
    def cfgfile(): return files.get('a:\\NOVA.CFG', b'')
    check('S9: firmware strings loaded for natmenu (%s), nm_init ok' % strings, call(SYM['nm_init']) == 0)
    # 1. Interface -> Menu style = Lumix S9 (in NOVA's own menu), the S9 menu replaces it at once
    open_menu(); home(); go('Interface'); sel('Menu style'); press('RIGHT'); scan(0, 30); png('b3_s9_01_open')
    check('S9: Menu style = Lumix S9 switches to the S9 menu (s9_enabled %d, open %d, bar colour %#x = #F4D426)' % (u32(SYM['s9_enabled']), misc(9), misc(4) & 0xffffffff), u32(SYM['s9_enabled']) == 1 and s9open() and misc(4) & 0xffffff == 0xf4d426)
    press('HALF'); scan(0, 520)                                              # slim: NOVA.CFG is written automatically (>= 4 s after a half-press, 2 s debounce)
    check('S9: closed by half-press; the option is persisted (s9.on=1 in NOVA.CFG, other lines untouched)', not s9open() and nova_open() == 0 and b's9.on=1' in cfgfile())
    # 2. short MENU opens the S9 menu; hold MENU still opens NOVA's own menu
    seen = scan(K['MENU'], 8); seen2 = scan(0, 20)
    check('S9: a short MENU press opens the S9 menu, the camera never sees it (%#x %#x)' % (seen, seen2), seen == 0 and seen2 == 0 and s9open())
    png('b3_s9_02_short_menu'); press('HALF'); scan(0, 60)
    seen = scan(K['MENU'], 70); scan(0, 10)
    check('S9: holding MENU still opens NOVA\'s own menu (screen %#x, where it was left; S9 closed)' % screen(), seen == 0 and nova_open() == 1 and screen() >= 0 and misc(9) == 0)
    press('HALF'); scan(0, 60)
    # 3. navigation with the real keys: tabs, sub-tabs, rows
    scan(K['MENU'], 8); scan(0, 20); call(SYM['s9_goto'], 0, 0, 0, 2); scan(0, 3)
    press('LEFT'); press('LEFT'); a = st(); press('DOWN'); b = st(); press('RIGHT'); press('DOWN'); c = st(); press('UP'); press('RIGHT'); press('DOWN'); press('DOWN'); d = st(); png('b3_s9_03_nav')
    check('S9: navigation: list -> sub-tabs -> main tabs, Video tab, sub-tab 2 and back to 1, row 3 (%s / %s / %s / %s)' % (a, b, c, d), a['focus'] == 0 and b['tab'] == 1 and c['focus'] == 1 and c['sub'] == 1 and d['focus'] == 2 and d['sub'] == 0 and d['row'] == 2 and d['tab'] == 1)
    # 4. six native settings through the commit path, read back from the settings working copy
    SETS = [('M:0x00c', 0x200, 0x73), ('M:0x00a', 2, 0x70), ('M:0x0e2', 3, 0xd8), ('M:0x0df', 0, 0x81), ('M:0x0e7', 2, 0x94), ('M:0x029', 5, 0x98)]
    good = 0; desc = []
    for key, v, uo in SETS:
        i = IX[key]; r = s32(call(SYM['s9_test_find_nat'], i)); scan(0, 3); b0 = nmget(i); u0 = u8(0x40000 + uo); lab = tstr('s9_test_label')
        press('MENU'); pop = misc(2) == 1
        for _ in range(40):
            if misc(8) == v: break
            press('DOWN')
        press('MENU'); scan(0, 10)
        b1 = nmget(i); u1 = u8(0x40000 + uo); m1 = u8(0x1f601b0 + uo); val = tstr('s9_test_value')
        ok_ = r >= 0 and pop and b1 == v and u1 != u0 and m1 == u1
        good += ok_; desc.append('%s %s->%s U+%#x %d->%d "%s"%s' % (lab, b0, b1, uo, u0, u1, val, '' if ok_ else ' FAIL'))
    png('b3_s9_04_after_sets')
    check('S9: 6 native settings changed through the pop-up and natmenu\'s level-2 commit in the UI task, read back (nm_get + settings U == mirror): %s' % '; '.join(desc), good == 6 and S9['flash'] == 0)
    # 5. a greyed row refuses
    i = IX['M:0x00a']; old = s32(call(SYM['s9_test_force_state'], i, 2)); call(SYM['s9_test_find_nat'], i); scan(0, 3); g0 = nmget(i); vtxt = call(SYM['s9_test_value'], B)
    press('MENU'); ovm = misc(2); png('b3_s9_05_greyed'); press('MENU'); call(SYM['s9_test_force_state'], i, old); scan(0, 3)
    check('S9: greyed row (state 2, shown grey %d): MENU/SET shows "cannot be set" and changes nothing (overlay %d, value %d -> %d)' % ((vtxt >> 4) & 1, ovm, g0, nmget(i)), (vtxt >> 4) & 1 and ovm == 4 and nmget(i) == g0)
    # 6. hand-over: Photo Style opens the firmware's own screen, the S9 menu comes back on the same row
    i = IX['M:0x032']; call(SYM['s9_test_find_nat'], i); scan(0, 3); s0 = st(); l0 = S9['l1']
    press('MENU'); scan(0, 30)
    passk = scan(K['UP'], 3); scan(0, 3)
    check('S9: hand-over: Photo Style runs the firmware row handler 0x2329d2 in the UI task (%d), NOVA steps aside (open %d, native item %d, keys reach the camera %#x)' % (S9['l1'] - l0, nova_open(), misc(0), passk), S9['l1'] > l0 and nova_open() == 0 and misc(0) == i and passk == K['UP'])
    w32(APP, 2); scan(0, 40); s1 = st(); png('b3_s9_06_back_from_native')
    check('S9: the firmware screen ends -> the S9 menu re-opens on the same tab / sub-tab / row (%s -> %s)' % (s0, s1), s9open() and misc(0) == -1 and (s1['tab'], s1['sub'], s1['row']) == (s0['tab'], s0['sub'], s0['row']))
    # 7. close after changes: the firmware's menu-exit path (re-apply chain)
    e0 = S9['exit']; press('HALF'); scan(0, 60)
    check('S9: close after changes calls the firmware menu-exit path 0x3cf4e4 (%d) and gives the screen back' % (S9['exit'] - e0), S9['exit'] > e0 and nova_open() == 0)
    # 8. My Menu: add, persist, delete, persist
    scan(K['MENU'], 8); scan(0, 20); im = IX['M:0x00a']; key = call(SYM['nm_key'], im)
    r = s32(call(SYM['s9_test_find'], STR if not mu.mem_write(STR, b'Add\0') else STR)); press('MENU'); addm = st()
    call(SYM['s9_test_find_nat'], im); press('MENU'); scan(0, 5); n1 = misc(1); k1 = misc(7); png('b3_s9_07_mymenu_add')
    press('FN2'); press('FN2'); press('HALF'); scan(0, 520); f1 = cfgfile()
    check('S9: My Menu > Add registers Metering Mode (count %d, key %#x) and NOVA.CFG gets s9.my=%d on close' % (n1, k1 & 0xffff, key), r >= 0 and n1 == 1 and k1 == key and (b's9.my=%d\n' % key) in f1)
    scan(K['MENU'], 8); scan(0, 20)
    check('S9: Display from My Menu off: opens where it was left, My Menu page 1 shows the item', s9open() and misc(1) == 1)
    mu.mem_write(STR, b'Delete\0'); call(SYM['s9_test_find'], STR); press('MENU'); press('MENU'); press('MENU'); press('UP'); press('MENU'); scan(0, 5); n2 = misc(1)
    png('b3_s9_08_mymenu_deleted'); press('FN2'); press('HALF'); scan(0, 520); f2 = cfgfile()
    check('S9: My Menu > Delete > Delete Item + Yes removes it (count %d), NOVA.CFG s9.my= empty' % n2, n2 == 0 and b's9.my=\n' in f2 and b's9.on=1' in f2)
    # 9. back to NOVA's menu style: MENU belongs to the camera again
    scan(K['MENU'], 8); scan(0, 20); mu.mem_write(STR, b'Menu style\0'); r = s32(call(SYM['s9_test_find'], STR)); press('MENU')
    for _ in range(4):
        if misc(8) == 0: break
        press('UP')
    press('MENU'); scan(0, 30)
    check('S9: Menu style = NOVA from inside the S9 menu: NOVA\'s own menu takes over (s9_enabled %d, screen %#x)' % (u32(SYM['s9_enabled']), screen()), r >= 0 and u32(SYM['s9_enabled']) == 0 and nova_open() == 1 and screen() >= 0 and misc(9) == 0)
    press('HALF'); scan(0, 520)
    seen = scan(K['MENU'], 8); seen2 = scan(0, 12)
    check('S9 off: a MENU tap is hidden while held and replayed to the camera again (%#x %#x); s9.on=0 persisted' % (seen, seen2), seen == 0 and seen2 == K['MENU'] and b's9.on=0' in cfgfile())
    if u32(APP) == 2: w32(APP, 1)
    S9['on'] = False
    check('S9: no flash / EEPROM routine reached during the S9 block (%d)' % S9['flash'], S9['flash'] == 0)

# ================= G9G (build 3): Lumix (G9) grain =================
def grain_block(check):
    """Lumix grain: menu rows, hook install / exact restore, the real grain worker 0xe36c6 with the hook on a synthetic
    frame (m2m jobs, pool, IPC stubbed as in tmp/build2/g9hook), result vs the host build of the same C, writes confined
    to the band output (RAW sentinel untouched), burst and native-effect fallback."""
    import numpy as np
    SITE = 0xe3b52; ORIG = prog(SITE, 4)
    LIBG = os.environ.get('TMPDIR', '/tmp') + '/libg9emu.so'
    subprocess.check_call(['gcc', '-O2', '-shared', '-fPIC', '-DG9G_HOST', '-o', LIBG, HERE + '/src/g9grain.c'])
    LG = ctypes.CDLL(LIBG)
    def sites(): return rd(SITE, 4) != ORIG, rd(0x126694, 4) != prog(0x126694, 4), rd(0x24a324, 4) != prog(0x24a324, 4)
    lk = [j + 1 for j in range(u32(SYM['n_looks'])) if cstr(u32(SYM['looks'] + LSZ * j)) == 'Portrait 400'][0]
    home(); go('Film Simulation'); sel('Portrait 400'); press('MENU'); scan(0, 150)
    press('PLAY'); scan(0, 30); press('DOWN'); press('MENU'); scan(0, 10)
    check('G9G: "Grain type" row present with default Lumix (G9) (cfg %d)' % cfgv('grain_type'), sel('Grain type') >= 0 and cfgv('grain_type') == 0)
    sel('Grain (photos)'); press('RIGHT'); scan(0, 5)                           # Film default -> Off
    check('G9G: Grain Off: 0xe3b52 / 0x126694 / 0x24a324 = firmware bytes', sites() == (False, False, False) and cfgv('grain') == 1)
    press('RIGHT'); press('RIGHT'); scan(0, 5)                                 # Standard, type Lumix
    check('G9G: Grain Standard + Lumix: blend call -> nova_g9_blend (%s), request hooks in, cfg %#x' % (rd(SITE, 4).hex(), u32(SYM['nova_g9_cfg'])),
          sites() == (True, True, True) and u32(SYM['nova_g9_cfg']) == 0x80000002 and u32(SYM['grain_cfg']) == 0x80000002)
    sel('Grain type'); press('RIGHT'); scan(0, 5)
    check('G9G: type Rough: 0xe3b52 restored exactly, Rough hooks stay', sites() == (False, True, True) and cfgv('grain_type') == 1 and u32(SYM['nova_g9_cfg']) == 0)
    press('LEFT'); scan(0, 5)
    check('G9G: type Lumix again: hook back', sites() == (True, True, True) and cfgv('grain_type') == 0)
    # ---- the worker with the hook, synthetic frame ----
    mu.reg_write(UC_ARM_REG_C1_C0_2, mu.reg_read(UC_ARM_REG_C1_C0_2) | (0xf << 20)); mu.reg_write(UC_ARM_REG_FPEXC, 0x40000000)   # VFP/NEON on (memset 0x34ce8)
    try: mu.mem_map(0x08000000, 0x04000000)
    except UcError: pass
    FAKE = 0x05a40000; VT = FAKE + 0x100; F_INFO = FAKE + 0x210; F_REL = FAKE + 0x200; RAWS = 0x0b800000
    mu.mem_write(F_REL, b'\x70\x47'); mu.mem_write(F_INFO, b'\x70\x47'); w32(VT + 4, F_REL | 1); w32(VT + 0xc, F_INFO | 1)
    st_ = {}
    def reset_alloc(): st_.update(bump=0x08000000, objs={}, n=0, bands=[], m2m=0, pri=[])
    def h_alloc():
        o = FAKE + 0x400 + 0x10 * st_['n']; st_['n'] += 1; a = st_['bump']; n_ = min(R(UC_ARM_REG_R1), 0x1000000)
        st_['bump'] = (a + n_ + 0xffff) & ~0xffff; w32(o, VT); st_['objs'][o] = (a, R(UC_ARM_REG_R1)); ret(o)
    def h_info():
        a, n = st_['objs'][R(UC_ARM_REG_R0)]; w32(R(UC_ARM_REG_R1), n); w32(R(UC_ARM_REG_R1) + 4, a); ret(0)
    def h_m2m(): st_['m2m'] += 1; ret(0)
    def h_entry():                                    # band arrives at the hook: synthetic original Y/C in A (m2m stubbed)
        rq = struct.unpack('<22I', rd(R(UC_ARM_REG_R0), 0x58)); st = rq[10]; h = rq[2]; hc = h if rq[0] == 0 else (h + 1) // 2
        rng = np.random.default_rng(st_['seed'] + len(st_['bands']))
        Y = rng.integers(0, 256, st * h, dtype=np.uint8); C = rng.integers(0, 256, st * hc, dtype=np.uint8)
        mu.mem_write(rq[5], Y.tobytes()); mu.mem_write(rq[6], C.tobytes())
        D0 = rd(rq[12], st * h)
        st_['bands'].append(dict(rq=rq, Y=Y, C=C, D0=D0, lr=R(UC_ARM_REG_LR)))
    def h_back():
        b = st_['bands'][-1]; rq = b['rq']; st = rq[10]; h = rq[2]; hc = h if rq[0] == 0 else (h + 1) // 2
        b['D'] = rd(rq[12], st * h); b['Dc'] = rd(rq[13], st * hc); b['r0'] = R(UC_ARM_REG_R0); b['seed'] = u32(SYM['nova_g9_stats'] + 32)
        b['stats'] = struct.unpack('<9I', rd(SYM['nova_g9_stats'], 36))
    extra = {0xe3c32: h_alloc, F_INFO: h_info, 0xe3e0e: h_m2m, 0x202a70: lambda: ret(0), 0x202afc: lambda: ret(0), 0x30fec: lambda: ret(0),
             0x2f86e: lambda: ret(0), 0x20bb2: lambda: ret(0), 0x2ce18: lambda: (st_['pri'].append(R(UC_ARM_REG_R1)), ret(0)),
             0x2e6f0: lambda: (w32(R(UC_ARM_REG_R0), 58), ret(0)), SYM['nova_g9_blend'] & ~1: h_entry, 0xe3b56: h_back}
    assert not set(extra) & set(HOOKS), set(extra) & set(HOOKS)
    HOOKS.update(extra); hs = [mu.hook_add(UC_HOOK_CODE, code, begin=a, end=a) for a in extra]
    W, Hh, ST = 4592, 64, 4608
    def worker(seed, fmt=1):
        reset_alloc(); st_['seed'] = seed
        w32(0x01d7ab0c + 8, 0); w32(0x01d7ab0c + 0xc, 0)
        Q = 0x05a50000; RQ = Q + 0x10
        req = [fmt, W, Hh, ST, ST, 0x0a000000, 0x0a000000 + ST * Hh, fmt, W, Hh, ST, ST, 0x0a800000, 0x0a800000 + ST * Hh, 1, 0, 0, 0, 0, 0, 2, 0]
        mu.mem_write(RQ, struct.pack('<22I', *req)); w32(Q, 1); w32(Q + 4, RQ)
        call(0xe36c6, Q + 4, stack=0x05a00000)
        return st_['bands']
    def expect(b):
        rq = b['rq']; st = rq[10]; h = rq[2]; w = rq[1]; cls = b['stats'][7] & 0xff
        Y = b['Y'].reshape(h, st).copy(); out = Y.copy()
        LG.g9g_band(Y.ctypes.data_as(ctypes.c_void_p), out.ctypes.data_as(ctypes.c_void_p), w, h, st, 2, cls, ctypes.c_uint32(b['seed']))
        return out
    RAWPAT = bytes(range(256)) * 4096; mu.mem_write(RAWS, RAWPAT)                # 1 MiB "RAW" sentinel in the pool region
    ticks[0] += 5000; q0 = u32(SYM['grain_req']); w32(SYM['grain_req'], ((q0 >> 1) + 1) << 1 | 1)   # one forced shot built
    bands = worker(11)
    ok_y = ok_c = True; info = []
    for b in bands:
        rq = b['rq']; st = rq[10]; h = rq[2]; w = rq[1]
        D = np.frombuffer(b['D'], np.uint8).reshape(h, st); e = expect(b)
        ok_y &= np.array_equal(D[:, :w], e[:, :w]); ok_c &= b['Dc'] == b['C'].tobytes()
        g = D[:, :w].astype(int) - b['Y'].reshape(h, st)[:, :w]; info.append('band h=%d sd %.1f' % (h, g.std()))
    check('G9G: worker 0xe36c6 -> hook: %d bands, Y == host g9g_band(A) bit-exact, C == original, returns 1 (%s)' % (len(bands), ', '.join(info)),
          len(bands) == 2 and ok_y and ok_c and all(b['r0'] == 1 for b in bands) and all(b['lr'] == 0xe3b57 for b in bands))
    check('G9G: shot bookkeeping: 1 shot, 2 bands with grain, class %d, priority raised and restored %s' % (bands[0]['stats'][7] & 0xff, st_['pri']),
          bands[-1]['stats'][6] - bands[0]['stats'][6] == 0 and st_['pri'] == [154, 44, 154, 44])
    snap_on = rd(0x08000000, 0x04000000)
    check('G9G: RAW sentinel (1 MiB in the pool region) untouched', rd(RAWS, len(RAWPAT)) == RAWPAT)
    # writes confined to D/Dc: same worker run with the hook passing through (cfg 0) -> memory identical outside D/Dc
    c0 = u32(SYM['nova_g9_cfg']); w32(SYM['nova_g9_cfg'], 0); ticks[0] += 5000
    bands0 = worker(11); w32(SYM['nova_g9_cfg'], c0); snap_off = rd(0x08000000, 0x04000000)
    a = np.frombuffer(snap_on, np.uint8).copy(); b_ = np.frombuffer(snap_off, np.uint8).copy()
    for b in bands:
        rq = b['rq']; st = rq[10]; h = rq[2]; hc = (h + 1) // 2
        for base, n in ((rq[12], st * h), (rq[13], st * hc)): a[base - 0x08000000:base - 0x08000000 + n] = 0; b_[base - 0x08000000:base - 0x08000000 + n] = 0
    check('G9G: with vs without Lumix grain the 64 MiB pool region differs only inside the band outputs D/Dc', np.array_equal(a, b_))
    # burst: two more shots requested than started, 200 ms after the last band -> Rough kept (D unchanged by NOVA)
    ticks[0] += 5000; q = u32(SYM['grain_req']); w32(SYM['grain_req'], ((q >> 1) + 1) << 1 | 1); worker(16)   # a single shot with grain first
    s0 = struct.unpack('<9I', rd(SYM['nova_g9_stats'], 36)); ticks[0] += 200
    q = u32(SYM['grain_req']); w32(SYM['grain_req'], ((q >> 1) + 3) << 1 | 1)
    bb = worker(12)
    check('G9G: burst (backlog of 2 shots, 0.2 s gap): G9 skipped, band output left as the firmware made it (skips %d -> %d)' % (s0[2], bb[-1]['stats'][2]),
          all(b['D'] == b['D0'] for b in bb) and bb[-1]['stats'][2] == s0[2] + 1 and bb[-1]['stats'][1] == s0[1])
    ticks[0] += 300; q = u32(SYM['grain_req'])
    bb = worker(13)
    check('G9G: next shot still inside the burst (no idle gap): Rough kept (sticky)', all(b['D'] == b['D0'] for b in bb))
    ticks[0] += 3000; q = u32(SYM['grain_req']); w32(SYM['grain_req'], ((q >> 1) + 1) << 1 | 1)
    bb = worker(14)
    check('G9G: after a 3 s pause a single shot gets G9 grain again', all(np.array_equal(np.frombuffer(b['D'], np.uint8).reshape(b['rq'][2], ST)[:, :W], expect(b)[:, :W]) for b in bb))
    ticks[0] += 3000; q = u32(SYM['grain_req']); w32(SYM['grain_req'], ((q >> 1) + 1) << 1)      # shot with its own native effect
    s0 = struct.unpack('<9I', rd(SYM['nova_g9_stats'], 36)); bb = worker(15)
    check('G9G: shot with a native effect (request not forced): left alone', all(b['D'] == b['D0'] for b in bb) and bb[-1]['stats'][3] == s0[3] + 1)
    for h_ in hs: mu.hook_del(h_)
    for k_ in extra: HOOKS.pop(k_, None)
    # ---- off: exact restore ----
    sel('Grain (photos)'); press('LEFT'); press('LEFT'); scan(0, 5)
    check('G9G: Grain Off: all three sites byte-identical to the firmware, cfg 0', sites() == (False, False, False) and u32(SYM['nova_g9_cfg']) == 0 and rd(SITE, 4) == ORIG)
    setcfg('grain', 0); setcfg('grain_type', 0)
    press('FN2'); press('FN2'); home(); go('Film Simulation'); sel('Portrait 400'); press('MENU'); scan(0, 30)
    check('G9G: film unloaded, every grain site back', cfgv('look') == 0 and sites() == (False, False, False))
    home()


# ================= G9P: G9 feature ports (src/g9_*.c + g9menu.c; module tests: tmp/nightG9F/test/) =================
def g9p_block(check):
    def steps(label, key, n):
        if sel(label) < 0: return False
        for _ in range(n): press(key)
        scan(0, 4); return True
    def fnrun(code): return s32(call(0x217e3a, code, stack=0x30048000))       # the firmware's Fn executor entry (UI task)
    def bl_target(a):
        h1, h2 = u16(a), u16(a + 2); s_ = (h1 >> 10) & 1; j1 = (h2 >> 13) & 1; j2 = (h2 >> 11) & 1
        imm = (s_ << 24) | ((1 - (j1 ^ s_)) << 23) | ((1 - (j2 ^ s_)) << 22) | ((h1 & 0x3ff) << 12) | ((h2 & 0x7ff) << 1)
        if s_: imm -= 1 << 25
        return a + 4 + imm
    AE_SITES = [(0x467358, 6), (0x467368, 6), (0x4673bc, 6), (0x12f9f2, 4), (0x145876, 4), (0x130904, 4)]
    def ae_orig(): return all(rd(a, n) == prog(a, n) for a, n in AE_SITES)
    try: mu.mem_map(0x7c056000, 0x1000)                                  # display output block MMIO (night mode), power-on values as in the
    except UcError: pass                                                  # firmware's init list (tmp/nightG9F/test/night/emu_night.py)
    for i in range(3):
        b0 = 0x7c05646c + 0x2c * i; w32(b0, 0); w32(b0 + 4, 0x44444444); w32(b0 + 8, 0x44444444)
        for k in range(8): w32(b0 + 0xc + 4 * k, 0x00100010)
    w32(0x7c056410, 0x40); w32(0x7c056414, 0x400000); w32(0x7c056418, 0x40); w32(0x7c056514, 0x404040)
    D22 = open(G + '/dumps/gx80_mem_22m.bin', 'rb').read(); PB2 = open(G + '/decrypted_v12/postboot2.plaintext.bin', 'rb').read()
    mu.mem_write(0x52f20, D22[0x52f20:0x52f48]); mu.mem_write(0x40840, D22[0x40840:0x40850])   # EEPROM image "_PANA"/"PANA", U folder/file words (dump)
    mu.mem_write(0xed9180, PB2[0xed9180 - 0xd20000:0xed91a0 - 0xd20000])                       # postboot2 bytes g9_folder verifies (0xed9188)
    open_menu(); home()
    check('G9P: originals of the 6 Auto-ISO / EC sites as in the v1.2 image before any change', ae_orig())
    # --- 1: min shutter speed (index 19 = 1/250)
    go('Exposure & Focus'); steps('Min. shutter speed', 'RIGHT', 19)
    check('G9P min shutter 1/250: table Tv 0x467358 = 00 08, focal offset load 0x12f9f2 -> movs r5,#0; nop (%s / %s)' % (rd(0x467358, 2).hex(), rd(0x12f9f2, 4).hex()),
          cfgv('g9_minss') == 19 and rd(0x467358, 6).hex() == '000800010005' and rd(0x12f9f2, 4).hex() == '002500bf')
    # --- 2a/2b: ISO limits
    steps('ISO Auto min. (photo)', 'RIGHT', 1); steps('ISO Auto max. (photo)', 'RIGHT', 16); steps('ISO Auto max. (video)', 'RIGHT', 10)
    check('G9P ISO Auto photo 100..6400: floor 0x46735a = 0, ceiling 0x46735c = 0x600 (%s)' % rd(0x467358, 6).hex(), rd(0x467358, 6).hex() == '000800000006')
    check('G9P ISO Auto video max 1600: movw r8,#0x400 at 0x145876 (%s)' % rd(0x145876, 4).hex(), rd(0x145876, 4).hex() == '40f20048')
    # --- 2d: exposure offset, multi +6/6 = +1 EV
    sel('Exposure offset adjust'); press('MENU'); steps('Multi metering', 'RIGHT', 6)
    hook = bl_target(0x130904)
    check('G9P exposure offset: b.w at 0x130904 to g9_ae_ec_hook (%#x)' % hook, cfgv('g9_eo_multi') == 6 and hook == SYM['g9_ae_ec_hook'] & ~1 and (u16(0x130906) & 0xd000) == 0x9000)
    O, BV, CF = 0x30300000, 0x30300400, 0x30300800
    mu.mem_write(O, bytes(0x100)); mu.mem_write(CF, bytes(0x200)); w8(O, 2); w16(BV, 0x300)
    call(0x130904, O, BV, 15, CF); bv_multi = s16(BV)
    w8(O, 0); w16(BV, 0x300); call(0x130904, O, BV, 15, CF); bv_spot = s16(BV)
    check('G9P exposure offset through the real routine: multi Bv 0x300 -> %#x (1 EV brighter), spot untouched %#x' % (bv_multi, bv_spot), bv_multi == 0x200 and bv_spot == 0x300)
    press('LEFT'); press('LEFT'); press('LEFT'); press('LEFT'); press('LEFT'); press('LEFT'); scan(0, 4); press('FN2')
    steps('Min. shutter speed', 'LEFT', 19); steps('ISO Auto min. (photo)', 'LEFT', 1); steps('ISO Auto max. (photo)', 'LEFT', 16); steps('ISO Auto max. (video)', 'LEFT', 10)
    check('G9P all Auto-ISO rows back to AUTO / 0: every byte exactly as in the image (6 sites)', ae_orig() and cfgv('g9_minss') == 0 and cfgv('g9_isohiv') == 0)
    # --- 3: night mode (LCD level 3)
    T0 = rd(0x1d75f44, 264); home(); go('Interface'); sel('Night mode'); press('MENU'); sel('Monitor in red'); press('MENU'); scan(0, 4)
    r_en, r_inc, g_en, g_inc, ev_inc = u32(0x1d75f44), u32(0x1d75f5c), u32(0x1d75f9c), u32(0x1d75fb4), u32(0x1d75f60)
    check('G9P night mode monitor: LCD column R enabled with increments 0x000a000a, G enabled with 0, EVF column untouched, commit requested (state %d)' % u32(0x1d75f3c),
          r_en == 1 and r_inc == 0x000a000a and g_en == 1 and g_inc == 0 and ev_inc == struct.unpack_from('<I', T0, 0x1c)[0] and u32(0x1d75f3c) in (0, 1))
    sat_on = u32(0x7c056418); sel('Monitor in red'); press('MENU'); scan(0, 4)
    check('G9P night mode off: chroma gain back to 0x40 (%#x)' % u32(0x7c056418), u32(0x7c056418) & 0xffff == 0x40)
    check('G9P night mode luminance-to-red: chroma gain 0x7c056418[15:0] forced to 0 while on (%#x)' % sat_on, sat_on & 0xffff == 0)
    check('G9P night mode off: the 264-byte LCD/EVF table identical to the dump again', rd(0x1d75f44, 264) == T0 and cfgv('g9_night_lcd') == 0)
    press('FN2')
    # --- 6: NOVA Fn A = Operation lock on Fn1, B = WB Daylight on Fn2 (codes 0x63 / 0x64 in the Fn table's RAM copy only)
    M, U = 0x01f6028f, 0x400df; m0, u0 = rd(M, 13), rd(U, 13)
    sel('NOVA Fn'); press('MENU')
    steps('NOVA Fn A: function', 'RIGHT', 26); steps('NOVA Fn A: button', 'RIGHT', 1)
    steps('NOVA Fn B: function', 'RIGHT', 4); steps('NOVA Fn B: button', 'RIGHT', 2)
    png('g9p_nova_fn')
    check('G9P NOVA Fn: Fn1 slot -> 0x63, Fn2 slot -> 0x64 in the RAM copy, U 0x400df.. unchanged, Fn hook at 0x217e3a (%s)' % rd(M, 2).hex(),
          rd(M, 2) == b'\x63\x64' and rd(U, 13) == u0 and rd(M + 2, 11) == m0[2:] and rd(0x217e3a, 4) != prog(0x217e3a, 4))
    av = [call(0x212f90, c, 1, stack=0x30048000) for c in (0x62, 0x63, 0x64)]
    check('G9P firmware availability check 0x212f90 passes the spare codes 0x62 / 0x63 / 0x64 (%s)' % av, av[1] == av[0] and av[2] == av[0] and av[0] != 0)
    press('HALF'); scan(0, 40)
    r = fnrun(0x63); lk = call(SYM['g9_fnx_oplock'])
    up = scan(K['UP'], 5); scan(0, 3)
    check('G9P Fn A press (executor code 0x63) -> Operation lock on (ret %d); key filter in key_after drops UP from the camera' % r, r == 1 and lk == 1 and up == 0)
    fnrun(0x63); up2 = scan(K['UP'], 5); scan(0, 3)
    check('G9P second press unlocks: UP reaches the camera again', call(SYM['g9_fnx_oplock']) == 0 and up2 == K['UP'])
    w8(0x01f5d415, 0); wb0 = u8(0x40058); r = fnrun(0x64)
    check('G9P Fn B press (code 0x64) -> one-press WB Daylight through the firmware setter: S2+0x34d = %d, S+0x140 = %d' % (u8(0x01f5d415), u8(0x01f60208)), r == 1 and u8(0x01f5d415) == 1 and u8(0x01f60208) == 1)
    w8(0x40058, wb0)
    check('G9P code 0x62 is not taken by NOVA Fn when "Fn button for NOVA" is off (executor default path)', call(SYM['nv_fn_filter'], 0x62) == 0)
    # --- slim: NOVA Fn function "Open NOVA" (replaces the separate "Fn button for NOVA")
    open_menu(); go('Interface'); sel('NOVA Fn'); press('MENU'); steps('NOVA Fn A: function', 'RIGHT', 1)   # Operation lock (26) -> Open NOVA (27)
    check('G9P Fn A function = "Open NOVA" (27, last entry)', cfgv('g9_fna_fn') == 27)
    press('HALF'); scan(0, 40)
    r = fnrun(0x63); scan(0, 10)
    check('G9P Fn A press with "Open NOVA": consumed by NOVA (ret %d) and NOVA\'s menu opens' % r, r == 1 and nova_open() == 1)
    press('HALF'); scan(0, 40)
    # --- 4: save / check / refuse a damaged file
    open_menu(); go('Tools'); sel('Save / restore camera settings'); press('MENU'); sel('Save to card'); press('MENU'); scan(0, 4)
    cs = files.get('a:\\NOVACS01.BIN', b'')
    check('G9P camera settings saved: NOVACS01.BIN %d bytes, "NCS1", copier fingerprint b2962ef1, payload = U 0x40010..0x401fd' % len(cs),
          len(cs) == 762 and cs[:4] == b'NCS1' and cs[28:32] == bytes.fromhex('f12e96b2') and cs[64:64 + 0x1ee] == rd(0x40010, 0x1ee))
    sel('Check file'); press('MENU'); scan(0, 4); st_ok = cstr(SYM['g9p_status_text'])
    files['a:\\NOVACS01.BIN'] = cs[:100] + bytes([cs[100] ^ 1]) + cs[101:]; U0 = rd(0x40000, 0x2000)
    sel('Check file'); press('MENU'); scan(0, 4); st_bad = cstr(SYM['g9p_status_text'])
    check('G9P check file: "%s"; a damaged file is rejected ("%s"), settings area unchanged; no restore row (removed)' % (st_ok, st_bad),
          st_ok.startswith('File OK') and not st_bad.startswith('File OK') and rd(0x40000, 0x2000) == U0 and sel('Restore from card') < 0)
    files['a:\\NOVACS01.BIN'] = cs
    # --- cfg keys
    press('HALF'); scan(0, 520); C = files.get('a:\\NOVA.CFG', b'')                     # slim: written automatically after the menu closed
    check('G9P NOVA.CFG holds the g9_* keys (%d of 28, g9_fna_fn=27)' % C.count(b'\ng9_'), C.count(b'\ng9_') == 28 and b'g9_fna_fn=27' in C)
    open_menu()
    # --- remove everything: Fn table copy and hook back
    home(); go('Interface'); sel('NOVA Fn'); press('MENU'); steps('NOVA Fn A: button', 'LEFT', 1); steps('NOVA Fn B: button', 'LEFT', 2)
    check('G9P both NOVA Fn buttons off: Fn table RAM copy back to the original bytes and the Fn hook removed', rd(M, 13) == m0 and rd(0x217e3a, 4) == prog(0x217e3a, 4))
    press('HALF'); scan(0, 40)

if __name__ == '__main__':
    ok = True; npass = [0, 0]
    def check(what, cond):
        global ok; print(('PASS ' if cond else 'FAIL ') + what); ok &= bool(cond); npass[0 if cond else 1] += 1
    # ================= start =================
    r = call(BASE, 0); print('nova_entry ->', r, [l for l in log if 'acre' in l]); check('entry creates the task', r == 217)
    check('slim: the entry only creates the task: no hook, no file, no patch yet (key site %s, %d file opens)' % (rd(0x1651da, 4).hex(), len([l for l in log if l.startswith('open')])),
          rd(0x1651da, 4) == prog(0x1651da, 4) and not fs_calls and boot_stage() == 1)
    st_ = wait_ready(); print('  boot', struct.unpack('<13I', rd(SYM['nova_boot'], 52)))
    check('slim: NOVA comes up once the camera is ready (stage %d)' % st_, st_ == 4 and files.get('a:\\NOVA.RUN') == b'starting\n')
    check('key hook installed (bl into NOVA at 0x1651da)', rd(0x1651da, 4) != prog(0x1651da, 4) and state()['hook_ok'] == 1)
    nl = u32(SYM['n_luts']); npk = struct.unpack_from('<H', files['a:\\NOVALUTS.BIN'], 4)[0]
    check('LUT list: %d pack + 2 built-in V-Log + LUT01.GX3 + 2 .cube from a:\\LUTS (sub-directory skipped) = %d' % (npk, nl), nl == npk + 5 and lut_index('V-Log L V-Gamut') == npk and lut_index('CARDTEST') == npk + 2 and lut_index('WARM') == npk + 3 and lut_index('NEG') == npk + 4)
    check('directory listing used the firmware API and closed its handle (%s)' % fs_calls, fs_calls[:2] == ['vol', 'find \\LUTS\\*.CUB'] and fs_calls[2] == 'close 7 9')
    fsmode[0] = 'none'; w = 0x30100000
    check('cube_list with no files returns 0', call(SYM['cube_list'], w, 8, w + 0x1000, 0x2000) == 0); fsmode[0] = 'two'
    schedule(100); check('task loops', state()['loops'] > 2)
    check('second entry while the task lives is a no-op', call(BASE, 0) == 1)
    if G9P_ONLY:                                                            # G9P: development run of the G9-ports block alone
        g9p_block(check); print('%d passed, %d failed' % tuple(npass)); print('ALL PASS' if ok else 'SOME FAILED'); sys.exit(0 if ok else 1)
    if GRAIN_ONLY:                                                     # G9G
        open_menu(); scan(0, 20); grain_block(check)
        print('%d passed, %d failed' % tuple(npass)); print('ALL PASS' if ok else 'SOME FAILED'); sys.exit(0 if ok else 1)
    scan(0, 30)
    e0 = elem(0)
    check('HUD: display funnel installed for the start-up message (b.w at 0x964408, 0x966d08 untouched)', rd(0x964408, 4) != PB1[0x44408:0x4440c] and rd(0x966d08, 4) == PB1[0x46d08:0x46d0c] and u32(SYM['ovl_counts']) == 1)
    check('HUD: chip placed in its slot (%d,%d %dx%d) and shown' % (e0['x'], e0['y'], e0['w'], e0['h']), e0['placed'] and e0['want'] and (e0['w'], e0['h']) == (176, 28))
    f = front_idx(); check('HUD: start-up message composited into the shown buffer', any(px(f, x, e0['y'] + 14) for x in range(e0['x'], e0['x'] + 170, 4)) and hstats()['composed'] > 0)
    png('00_startup_chip')
    scan(0, 360); check('start-up message gone after 3.5 s (chip hidden, pixels erased)', not elem(0)['want'] and not any(osd_pixel_any(x, e0['y'] + 14) for x in range(e0['x'], e0['x'] + 170, 4)))
    # ================= keys =================
    check('normal keys pass through', scan(K['UP'], 5) == K['UP'] and scan(0, 3) == 0)
    seen = scan(K['MENU'], 8); seen2 = scan(0, 12); check('MENU tap: hidden while held, replayed after release', seen == 0 and seen2 == K['MENU'])
    if S9ONLY:
        s9_block(check)
        check('whole run: %d frames swapped in menu-frame mode, none wrong; %d menu bands, none written off-screen' % (FRAMES['checked'], FRAMES['bands']), not FRAMES['bad'] and FRAMES['lost'] == 0)
        print('%d passed, %d failed' % tuple(npass)); print('ALL PASS' if ok else 'SOME FAILED'); sys.exit(0 if ok else 1)
    # ================= open by holding MENU (night 4: NOVA owns the screen; no camera menu behind, no hold) =================
    swaps.clear(); b0 = backdrop[0]
    seen = scan(K['MENU'], 70); check('MENU hold opens NOVA, the key stays hidden', seen == 0 and nova_open() == 1)
    scan(0, 10); png('01_home')
    check('home screen open', screen() == SC_HOME)
    scan(0, 30); DS0 = dstats()
    check('night 4: NOVA owns the screen (state OWN, scan-out = NOVA\'s buffer), no MENU press for the camera (app %d)' % u32(APP), u32(SYM['disp_state_v']) == 2 and u32(SYM['disp_F']) == u32(0x1d93640) & ~0x10000000 and backdrop[0] == b0 and u32(APP) == 1)
    shown = [s for s in swaps if s[2]]
    check('no firmware frame shown while open: %d real swaps, %d presents frozen by the funnel' % (len(shown), DS0['supp']), not shown and DS0['supp'] > 0)
    f = front_idx(); check('the shown buffer holds NOVA\'s menu (status bar pixels)', px(f, 360, 10) != 0 and px(f, 360, 10) != GPU_PAT)
    n = len(swaps); scan(0, 30); check('owned: the firmware swaps nothing', len(swaps) == n)
    check('keys swallowed while open', scan(K['PLAY'], 3) == 0); scan(0, 3)

    # ================= build 2: deterministic menu sequence under pre-emption =================
    def st2(): d = dstats(); return {'supp': d['supp'], 'viol': d['violations'], 'owns': d['owns'], 'releases': d['releases']}   # night 4
    def diag(): return dict(zip('magic opens closes first_ms_last first_ms_max quiet_waits quiet_ms_max quiet_timeouts renders render_ms_max bd_menu bd_half close_hold_ms_last holds_on holds_off ev_n'.split(), struct.unpack('<16I', mu.mem_read(SYM['nova_diag'], 64))))
    check('build 2: the menu opened with a leased label cache (pool 3 block of %s bytes)' % list(POOL3['out'].values()), len(POOL3['out']) == 1)
    press('HALF'); scan(0, 60)
    check('closing returns the leased block to pool 3 (log %s)' % POOL3['log'][-2:], not POOL3['out'] and ('rel', 3) in POOL3['log'])
    PRE['on'] = True; s0 = st2(); d0 = diag(); bad0 = len(FRAMES['bad']); n0 = PRE['n']; chk0 = FRAMES['checked']; lost0 = FRAMES['lost']; bands0 = FRAMES['bands']
    for cyc in range(3):
        open_menu(); scan(0, 30); go('Film Simulation'); press('RIGHT'); scan(0, 20); press('HALF'); scan(0, 60)
    PRE['on'] = False; s1 = st2(); d1 = diag()
    check('pre-empted presents while NOVA draws (%d) are frozen by the swap funnel (suppressed %d -> %d)' % (PRE['n'] - n0, s0['supp'], s1['supp']), PRE['n'] - n0 >= 10 and s1['supp'] - s0['supp'] >= 10)
    check('no wrongly presented frame in 3 open/close cycles under pre-emption (%d frames checked, %d bad; %d menu bands, %d written to a buffer not on screen)' % (FRAMES['checked'] - chk0, len(FRAMES['bad']) - bad0, FRAMES['bands'] - bands0, FRAMES['lost'] - lost0), FRAMES['checked'] - chk0 > 0 and len(FRAMES['bad']) == bad0 and FRAMES['bands'] - bands0 > 0 and FRAMES['lost'] == lost0)
    check('disp counters: 3 owns, 3 hand-backs, violations %d' % s1['viol'], s1['viol'] == 0 and s1['owns'] - s0['owns'] == 3 and s1['releases'] - s0['releases'] == 3)
    check('nova_diag (nova.py-readable): opens %d -> %d, closes %d -> %d, first frame %d ms, %d events' % (d0['opens'], d1['opens'], d0['closes'], d1['closes'], d1['first_ms_max'], d1['ev_n']), d1['magic'] == 0x47414944 and d1['opens'] - d0['opens'] == 3 and d1['closes'] - d0['closes'] == 3 and d1['quiet_timeouts'] == 0)
    open_menu(); scan(0, 20)
    # ================= build 2: LUT films =================
    PACK = files['a:\\NOVALUTS.BIN']
    def pack_tab(i): return PACK[8 + i * 2212 + 24:8 + i * 2212 + 24 + 2187]
    def look_lut(lk): return s16(SYM['looks'] + LSZ * (lk - 1) + 60)
    def look_by(name): return [j + 1 for j in range(u32(SYM['n_looks'])) if cstr(u32(SYM['looks'] + LSZ * j)) == name][0]
    def strength_ref(tab, k):
        out = bytearray(2187); i = 0
        for iy in range(9):
            for ib in range(9):
                for ir in range(9):
                    for c, n in enumerate((iy, ib, ir)):
                        t = min(63, 8 * n); x = t * 100 + (tab[i + c] - t) * k; q = int((x + (50 if x >= 0 else -50)) / 100); out[i + c] = max(0, min(63, q))
                    i += 3
        return bytes(out)
    import numpy as np
    NOD = np.minimum(255.0, 32.0 * np.arange(9))
    def vcode(v): v = np.asarray(v, float); return np.where(v <= 56, 4.0 * v, 224 + (v - 56) * 31 / 7)   # (build 3: was 'code', shadowing the hook callback)
    def compose_ref(a, b):
        a = np.frombuffer(a, np.uint8).astype(float).reshape(-1, 3); t = np.frombuffer(b, np.uint8).astype(float).reshape(9, 9, 9, 3)
        def cf(x): x = np.clip(x, 0, 255); k = np.minimum(7, np.searchsorted(NOD, x, side='right') - 1); return k, (x - NOD[k]) / (NOD[k + 1] - NOD[k])
        (ky, fy), (kb, fb), (kr, fr) = cf(vcode(a[:, 0])), cf(vcode(a[:, 1])), cf(vcode(a[:, 2])); acc = 0
        for p_ in (0, 1):
            for q_ in (0, 1):
                for r_ in (0, 1): acc = acc + ((fy if p_ else 1 - fy) * (fb if q_ else 1 - fb) * (fr if r_ else 1 - fr))[:, None] * t[ky + p_, kb + q_, kr + r_]
        return np.clip(np.floor(acc + 0.5), 0, 63).astype(np.uint8).reshape(-1).tobytes()
    lkp = look_by('Portrait 400'); li = look_lut(lkp); g0 = rd(0x126694, 4)
    home(); go('Film Simulation'); sel('Portrait 400'); press('MENU'); scan(0, 150); png('b2_01_film_loaded')
    check('LUT film "Portrait 400" loaded: pack record %d read with one seek (%s)' % (li, [x for x in seeks if 'NOVALUTS' in x[0]][-1:]), cfgv('look') == lkp and li >= 0 and any(o == 8 + li * 2212 + 24 for _, o, _w in seeks))
    ft = rd(SYM['film_tab'], 2187); ct = rd(SYM['comp_tab'], 2187)
    check('film table = its NOVALUTS.BIN record; at Strength 100 the hardware table is that record exactly', ft == pack_tab(li) and ct == ft and ip_hooked())
    img, sec = ip_frame(7); check('film LUT reaches the register image (mode 7, flags 0x07)', struct.unpack_from('<H', sec, 8)[0] == 7 and sec[4] == 7)
    check('LUT film base: every style row = the Standard record, families 0..4 = Standard family', all(rd(desc_word(r, 1), 42) == bytes(prog(0x59963c, 42)) for r in LOOK_ROWS) and all(rd(FAMT + 0x13e * k, 0x13e) == prog(FAMT, 0x13e) for k in range(5)) and rd(FAMT + 0x13e * 5, 4 * 0x13e) == prog(FAMT + 0x13e * 5, 4 * 0x13e))
    gd = u8(SYM['looks'] + LSZ * (lkp - 1) + 62)
    check('film loaded by hand: its default stills grain (%d) installs the grain-stage hooks (0x126694 %s)' % (gd, rd(0x126694, 4).hex()), (rd(0x126694, 4) != g0) == (gd > 0) and (u32(SYM['grain_cfg']) & 0xff) == [0, 0, 2, 4][gd] if gd else True)
    press('PLAY'); scan(0, 30); png('b2_02_detail')
    check('detail screen reads the film table for its curve and chart', rd(SYM['dt_tab'], 2187) == pack_tab(li))
    press('DOWN'); press('MENU'); sel('Strength')
    for _ in range(5): press('LEFT')
    ct = rd(SYM['comp_tab'], 2187); png('b2_03_finetune')
    check('Strength 50 %%: hardware table = identity + (film - identity) / 2 (%d)' % cfgv('look_strength'), cfgv('look_strength') == 50 and ct == strength_ref(ft, 50))
    sel('Grain (photos)'); press('RIGHT'); scan(0, 5)
    check('Grain Off: grain-stage bytes back to the firmware (0x126694 %s, 0x24a324 %s)' % (rd(0x126694, 4).hex(), rd(0x24a324, 4).hex()), rd(0x126694, 4) == prog(0x126694, 4) and rd(0x24a324, 4) == prog(0x24a324, 4) and cfgv('grain') == 1)
    press('RIGHT'); press('RIGHT'); press('RIGHT'); scan(0, 5)
    check('Grain High: hooks in, variant 4 (cfg %#x)' % u32(SYM['grain_cfg']), rd(0x126694, 4) != prog(0x126694, 4) and u32(SYM['grain_cfg']) == 0x80000004)
    press('RIGHT'); scan(0, 5)
    sel('Texture (video / live)'); press('RIGHT'); press('RIGHT'); scan(0, 5); img, sec = ip_frame(8)
    check('Texture Standard: detail gains 228 and NR index 1 written into the register image', [struct.unpack_from('<H', rd(img + 0x99a, 8), 2 * k)[0] for k in range(4)] == [228] * 4 and u16(img + 0x85c) == 1)
    press('LEFT'); press('LEFT')
    # a Live LUT with base "Camera style" goes on top of the film: one composed table
    press('FN2'); press('FN2'); home(); go('Live LUT'); sel('Tint test Cr+'); press('MENU'); scan(0, 10)
    tint = pack_tab(lut_index('Tint test Cr+')); ct = rd(SYM['comp_tab'], 2187)
    d = [abs(a - b) for a, b in zip(ct, compose_ref(strength_ref(ft, 50), tint))]
    check('film + camera-style Live LUT composed: T = LUT(film50(x)) within 1 LSB of a float reference (%d differ, max %d)' % (sum(1 for x in d if x), max(d)), max(d) <= 1 and sum(1 for x in d if x) < 60 and cfgv('look') == lkp)
    sel('Off'); press('MENU'); scan(0, 10)
    check('Live LUT off: the film alone again', rd(SYM['comp_tab'], 2187) == strength_ref(ft, 50) and ip_hooked() and cfgv('look') == lkp)
    setcfg('look_strength', 100)
    home(); go('Film Simulation'); sel('Portrait 400'); press('MENU'); scan(0, 30)
    check('film unloaded: camera style, LUT stage off, grain hooks out', cfgv('look') == 0 and not ip_hooked() and rd(0x126694, 4) == prog(0x126694, 4))
    lkm = look_by('L.Monochrome D'); sel('L.Monochrome D'); press('MENU'); scan(0, 150)
    G9A = bytes([102,119,119,119,119,119,119,136,136,136,153,153,186,204,14,16,26,19,15,15,15,19,17,16,17,17,15,17,33,28,24,18,15,12,19,15,11,7,13,18,33,31])
    check('L.Monochrome D film: G9 record on the rows, mono LUT "%s"' % rd(SYM['lut_name'] + 20 * look_lut(lkm), 20).split(b'\0')[0].decode(), rd(desc_word(1, 1), 42) == G9A and rd(SYM['film_tab'], 2187) == pack_tab(look_lut(lkm)))
    press('MENU'); scan(0, 20)
    # L.Monochrome D in the camera's own Photo Style list (replaces L.Monochrome's curve)
    press('PLAY'); press('DOWN'); press('MENU'); sel('L.Monochrome D in Photo Style'); press('MENU'); scan(0, 5)
    check('L.Monochrome D in Photo Style: rows 0x29..0x2c carry the G9 record, other rows ROM', all(rd(desc_word(r, 1), 42) == G9A for r in range(0x29, 0x2d)) and rd(DESC, 0x29 * 0x18) == prog(DESC, 0x29 * 0x18))
    press('MENU'); scan(0, 5); check('and off: every row back to the firmware image', rd(DESC, 0x2d * 0x18) == prog(DESC, 0x2d * 0x18))
    press('FN2'); press('FN2')
    # ================= build 2: video and exposure =================
    home(); go('Video'); w8(S_ + 0x15c, 5); q0 = u8(S_ + 0x1db); w8(S_ + 0x1db, 0x28)   # slim: 4K 24p now needs Rec Quality 4K 24p set first (c24_set error 8)
    # slim: the 4K 24p sequence (crop / full width / refusals / undo) is tested by test/video/emu_video.py with the UI-task
    # timing it needs; the older checks here failed already in the b16 baseline (they predate video-fix sections 23/31).
    w8(S_ + 0x1db, q0)
    w8(0x01f5d410, 0x0d); w8(0x01f56a58, 0x12); w8(0x01f56a5a, 1)   # video-fix: Creative Video with exposure M (record 0x10112)
    sel('Synchro Scan'); press('MENU'); scan(0, 5)
    check('Synchro Scan on (Creative Video): Tv->lines hook at 0x28498e', rd(0x28498e, 4) != prog(0x28498e, 4) and cfgv('sscan') == 1)
    sel('Frequency'); press('DISP'); scan(0, 40)
    for _ in range(3): w16(0x01fc88bc + 0x26, 1); scan(0, 2)
    check('peek: the dial tunes the frequency in 0.1 Hz steps (%d)' % cfgv('sscan_hz'), cfgv('sscan_hz') == 5030)
    press('DISP'); scan(0, 40); b = 0x30070100; call(SYM['feat_sscan_text'], b)
    check('chip text while Synchro Scan is on: "%s"' % cstr(b), cstr(b) == 'SS 50.30 Hz')
    sel('Synchro Scan'); press('MENU'); scan(0, 5); check('Synchro Scan off: hook bytes restored', rd(0x28498e, 4) == prog(0x28498e, 4)); w8(0x01f5d410, 0x12)
    home(); go('Exposure & Focus'); w8(0x01f56a58, 0x12); b6 = u8(0x01f56a5e) & ~0x10; w8(0x01f56a5e, b6)
    sel('Exposure comp. in M'); press('MENU'); scan(0, 30)
    check('EC in M: capability bit 4 set on the M record', u8(0x01f56a5e) & 0x10 and cfgv('ecm') == 1)
    press('MENU'); scan(0, 30); check('EC in M off: bit cleared again', not u8(0x01f56a5e) & 0x10)
    # ================= build 2: USB webcam =================
    w32(0x0200d134 + 4, 0x2def05); w32(0x0200d134 + 8, 0x2def07); w32(0x0200d134 + 0xc, 0x2defe5); w32(0x01d7c910, 0); w32(0x01d7c960 + 0x10, 0); w32(0x01d7c960 + 0xc, 1)
    home(); go('Tools'); sel('USB webcam'); press('MENU'); scan(0, 5)
    H = SYM['hdr_mem']
    check('USB webcam start: frame callback -> NOVA, firmware LV pipeline started, ring in the R1 arena (slot0 %#x)' % u32(H + 0x80 + 8), u32(0x0200d134 + 0xc) == SYM['ucam_jpeg_cb'] | 1 and UCAM['lv_start'] == 1 and u32(H + 0xc) == 1 and u32(H + 0x80 + 8) == 0x0c400000)
    jb = 0x30200000; mu.mem_write(jb + 0x400, b'\xff\xd8' + bytes(range(200)) + b'\xff\xd9'); call(SYM['ucam_jpeg_cb'], 0, 7, jb, 0x400 + 204)
    check('a JPEG frame from the encoder lands in the ring (produced %d, slot bytes ok)' % u32(H + 0x28), u32(H + 0x28) == 1 and rd(0x0c400000, 2) == b'\xff\xd8')
    scan(0, 3); ws = cstr(call(SYM['feat_webcam_text'])); check('Tools status line: "%s"' % ws, ws.startswith('Running') and '1 frames' in ws)
    press('MENU'); scan(0, 30)
    check('USB webcam stop: pipeline stopped, callback restored after the delay', UCAM['lv_stop'] == 1 and u32(0x0200d134 + 0xc) == 0x2defe5 and u32(H + 0xc) == 0)
    # ================= build 2: darkening and safe area (checked after the menu closes in the overlay part) =================
    home(); go('Overlays'); sel('Safe area'); press('RIGHT'); scan(0, 5); check('safe area 90 %', cfgv('safe') == 1)
    if QUICK:
        check('whole run: %d frames swapped in menu-frame mode, none wrong; %d menu bands, none written off-screen' % (FRAMES['checked'], FRAMES['bands']), not FRAMES['bad'] and FRAMES['lost'] == 0)
        print('stats', hstats(), st2(), diag()); print('%d passed, %d failed' % tuple(npass)); print('ALL PASS' if ok else 'SOME FAILED'); sys.exit(0 if ok else 1)
    grain_block(check)                                                 # G9G: Lumix grain (also alone with --grain)
    # ================= film shelf: select, load, unload =================
    check('home -> Film Simulation (shelf)', go('Film Simulation') and screen() & 15 == SC_SHELF)
    i = sel('Portrait 400'); scan(0, 20); png('02_shelf')
    lk = None
    nlk = u32(SYM['n_looks'])
    for j in range(nlk):
        if cstr(u32(SYM['looks'] + LSZ * j)) == 'Portrait 400': lk = j + 1
    has_fam = 1 if s16(SYM['looks'] + LSZ * (lk - 1) + 60) >= 0 else u8(SYM['looks'] + LSZ * (lk - 1) + 56)   # LUT films always write the Standard family
    w32(REQ, 0); press('MENU'); scan(0, 60); png('03_loaded'); scan(0, 80)      # the loading animation (1.15 s) ignores keys
    check('shelf SET loads the film (cfg.look = %d "Portrait 400")' % lk, cfgv('look') == lk)
    rep = [r for r in LOOK_ROWS if all(ours(desc_word(r, k)) for k in range(1, 5))]
    other = [r for r in range(0x2d) if r not in LOOK_ROWS]
    check('look apply: all %d tone rows of the 7 styles re-pointed into NOVA memory (A..D)' % len(LOOK_ROWS), rep == LOOK_ROWS)
    check('look apply: the other %d rows untouched' % len(other), all(rd(DESC + 0x18 * r, 0x18) == prog(DESC + 0x18 * r, 0x18) for r in other))
    fams = [rd(FAMT + 0x13e * k, 0x13e) != prog(FAMT + 0x13e * k, 0x13e) for k in range(9)]
    lutfilm = s16(SYM['looks'] + LSZ * (lk - 1) + 60) >= 0
    check('look apply: colour families 0..4 written (LUT film: = Standard family), 5..8 untouched (has_fam %d)' % has_fam, (all(rd(FAMT + 0x13e * k, 0x13e) == prog(FAMT, 0x13e) for k in range(5)) if lutfilm else (not has_fam or all(fams[:5]))) and not any(fams[5:]))
    check('look apply: refresh request word 0x0206fc5c set', u32(REQ) & 1)
    press('MENU'); scan(0, 20)
    check('shelf SET again unloads: rows and families byte-identical to the firmware image', cfgv('look') == 0 and rd(DESC, 0x2d * 0x18) == prog(DESC, 0x2d * 0x18) and rd(FAMT, 9 * 0x13e) == prog(FAMT, 9 * 0x13e))
    # ================= tone tuner (film detail -> Fine-tune) =================
    press('PLAY'); check('PLAY opens film detail', screen() & 15 == SC_DETAIL)
    press('DOWN'); press('MENU'); check('detail -> Fine-tune page -> Tone tuner', screen() & 15 == SC_PAGE and sel('Tone tuner') >= 0)
    press('MENU'); sel('Contrast')
    press('RIGHT'); press('RIGHT'); png('04_finetune')
    check('tone tuner without a film: rows re-pointed, families untouched', all(ours(desc_word(r, 1)) for r in LOOK_ROWS) and rd(FAMT, 9 * 0x13e) == prog(FAMT, 9 * 0x13e) and cfgv('t_contrast') == 10)
    press('LEFT'); press('LEFT'); check('tuner back to zero: rows identical to the firmware image', rd(DESC, 0x2d * 0x18) == prog(DESC, 0x2d * 0x18))
    press('FN2')
    # Cinelike D / V in the camera's Photo Style menu (Fine-tune shows the Looks tab options)
    snap_p, snap_b = rd(0x20000, 0x7dd2dc - 0x20000), rd(0x920000, len(PB1))
    sel('Cinelike D / V in Photo Style'); press('MENU'); scan(0, 10)
    lk2, lk3 = rd(0xa2ff2c, 4) != PB1[0xa2ff2c - 0x920000:][:4], rd(0xa324d8, 4) != PB1[0xa324d8 - 0x920000:][:4]
    check('Cinelike on: native lists patched (cinelike_active %d), names hooks at 0xa2ff2c / 0xa324d8 installed' % call(SYM['cinelike_active']), call(SYM['cinelike_active']) == 1 and lk2 and lk3 and cfgv('cinelike') == 1)
    r8 = call(SYM['pstyle_f2'], 8, 0xb5363a); r9 = call(SYM['pstyle_f3'], 9, 0xb4f85c, 1)
    check('names hook answers style 8 title with "Cinelike D" (id %#x), style 9 with "Cinelike V" (%#x); others fall through' % (r8, r9), r8 == 0x107bb and r9 == 0x107bc and call(SYM['pstyle_f2'], 3, 0xb5363a) == 0)
    press('MENU'); scan(0, 10)
    dp = [i for i in range(0, len(snap_p), 4) if rd(0x20000 + i, 4) != snap_p[i:i + 4]]; db = [0x920000 + i for i in range(0, len(PB1), 4) if rd(0x920000 + i, 4) != snap_b[i:i + 4]]
    check('Cinelike off: program and postboot1 images back to what they were (diff words %d %s / %d, UI-task hook site excepted)' % (len(dp), [hex(0x20000 + i) for i in dp[:4]], len(db)), all(0x20000 + i == 0xa355c for i in dp) and not db and cfgv('cinelike') == 0)
    # ================= Live LUT =================
    home(); check('home -> Live LUT', go('Live LUT') and screen() & 15 == SC_LUT)
    sel('Tint test Cr+'); press('MENU'); scan(0, 10); png('05_lut')
    check('LUT pick installs the image-engine hook', ip_hooked() and cfgv('lut') == lut_index('Tint test Cr+') + 1)
    img, sec = ip_frame(3)
    check('hook returns the firmware image slot (%#x)' % img, img == 0x03268710 + 3 * 0x210c)
    check('3D LUT section: mode 7, flags 0x07 (absolute output), nodes written', struct.unpack_from('<H', sec, 8)[0] == 7 and sec[4] == 7 and any(sec[0xc:0xb70]))
    sig1 = sec[0xb70:0xb78]; img2, sec2 = ip_frame(4); check('same table: same signature on the next frame', sec2[0xb70:0xb78] == sig1)
    # .cube from the card with the Real Time LUT base: card LUTs default to base V-Log L
    sel('Off'); press('MENU'); scan(0, 5); home(); go('Film Simulation'); sel('Portrait 400'); press('MENU'); scan(0, 150)
    film = cfgv('look'); rows_film = [rd(desc_word(r, 1), 42) for r in LOOK_ROWS]; fam_film = rd(FAMT, 9 * 0x13e)
    home(); go('Live LUT'); sel('WARM'); press('MENU'); scan(0, 10)
    tab = rd(SYM['lut_tab'], 2187); okc, nd, md = near(tab, lift_ref_cube(CUBE_TXT))
    check('card .cube defaults to base V-Log L: hardware table = cube(lift(node)) (%d bytes differ, max %d LSB)' % (nd, md), cfgv('lut') == lut_index('WARM') + 1 and okc)
    vrow = rd(desc_word(1, 1), 42)
    check('V-Log base: the film is put aside and every style row carries the V-Log L record (look %d, row 1 %s, fam rom %d)' % (cfgv('look'), vrow[14:].hex(), rd(FAMT, 9 * 0x13e) == prog(FAMT, 9 * 0x13e)), cfgv('look') == 0 and all(ours(desc_word(r, 1)) for r in LOOK_ROWS) and vrow[14:] == bytes([51,31,35,22,16,13,10,9,8,7,7,5,6,4,9,8,6,6,6,5,9,8,7,6,11,18,24,17]) and rd(FAMT, 9 * 0x13e) == prog(FAMT, 9 * 0x13e))
    img, sec = ip_frame(5); check('another LUT: new signature and nodes', sec[0xb70:0xb78] != sig1 and sec[4] == 7)
    # opacity: blend towards "base only" (V-Log: the plain lift table)
    sel('Opacity'); press('LEFT'); press('LEFT'); press('LEFT'); press('LEFT'); press('LEFT'); scan(0, 5)
    mix = rd(SYM['lut_mix'], 2187)
    check('opacity 50 %% (V-Log base): table = lift + (LUT - lift) * 50 / 100 (u %d)' % u32(SYM['ui_lut_strength']), u32(SYM['ui_lut_strength']) == 50 and mix == blend(tab, 50, VLIFT))
    img, sec50 = ip_frame(6); check('opacity change reaches the hardware (new signature)', sec50[0xb70:0xb78] != sec[0xb70:0xb78])
    for _ in range(5): press('LEFT')
    check('opacity 0 % (V-Log base): the plain V-Log lift table', rd(SYM['lut_mix'], 2187) == VLIFT)
    for _ in range(10): press('RIGHT')
    # base switch per file: camera style
    sel('Input base'); press('RIGHT'); scan(0, 5)
    tab2 = rd(SYM['lut_tab'], 2187); exp = cube2gx3(CUBE_TXT); ok2, nd, md = near(tab2, exp, 4)
    check('base switched to camera style: the film is back, table = tools/cube2gx3.py (%d differ, max %d LSB)' % (nd, md), cfgv('look') == film and ok2 and cfgv('lut') == lut_index('WARM') + 1)
    check('camera-style base: the film\'s rows and colour exactly as before the LUT', [rd(desc_word(r, 1), 42) for r in LOOK_ROWS] == rows_film and rd(FAMT, 9 * 0x13e) == fam_film)
    sel('Opacity')
    for _ in range(5): press('LEFT')
    check('opacity 50 % (camera base): identity + (LUT - identity) / 2', rd(SYM['lut_mix'], 2187) == blend(tab2, 50))
    for _ in range(5): press('RIGHT')
    sel('Input base'); press('RIGHT'); scan(0, 5); check('base back to V-Log L', cfgv('look') == 0 and near(rd(SYM['lut_tab'], 2187), lift_ref_cube(CUBE_TXT))[0])
    # a .GX3 table from the card with base V-Log: resampled at the lifted points
    sel('CARDTEST'); press('MENU'); scan(0, 10); okg, nd, md = near(rd(SYM['lut_tab'], 2187), lift_ref_table(GX3_TAB), 30)
    check('LUT01.GX3 with base V-Log: table resampled at lift(node), integer trilinear (%d differ, max %d LSB)' % (nd, md), cfgv('lut') == lut_index('CARDTEST') + 1 and okg)
    sel('Off'); press('MENU'); scan(0, 10)
    check('LUT off: the previous film comes back exactly (rows, colour; its own film LUT stays in the engine)', cfgv('look') == film and [rd(desc_word(r, 1), 42) for r in LOOK_ROWS] == rows_film and rd(FAMT, 9 * 0x13e) == fam_film and ip_hooked() == (s16(SYM['looks'] + LSZ * (film - 1) + 60) >= 0))
    # a film loaded while a V-Log-base LUT is on replaces the base: the LUT goes off
    sel('WARM'); press('MENU'); scan(0, 10); home(); go('Film Simulation'); sel('Cine 250D'); press('MENU'); scan(0, 150)
    check('loading a film with a V-Log-base LUT on: the LUT goes off, the new film is in', cfgv('lut') == 0 and cstr(u32(SYM['looks'] + LSZ * (cfgv('look') - 1))) == 'Cine 250D' and rd(SYM['film_tab'], 2187) == PACK[8 + s16(SYM['looks'] + LSZ * (cfgv('look') - 1) + 60) * 2212 + 24:][:2187])
    press('MENU'); scan(0, 20); home(); go('Live LUT')
    # V-Log L: film + companion LUT, the user's LUT comes back afterwards
    sel('Tint test Cr+'); press('MENU'); scan(0, 5); user_lut = cfgv('lut')
    home(); go('Film Simulation'); sel('V-Log L'); press('MENU'); scan(0, 150)
    vl = cfgv('look'); vrec = rd(SYM['looks'] + LSZ * (vl - 1) + 8, 42); recs = bytes([102,119,119,119,119,119,119,136,136,136,153,153,186,204,51,31,35,22,16,13,10,9,8,7,7,5,6,4,9,8,6,6,6,5,9,8,7,6,11,18,24,17])
    vgo = open(G + '/tmp/dayVLOG/out/VLOGL_VGO.GX3', 'rb').read()[16:]; lift = open(G + '/tmp/dayVLOG/out/VLOGL_LIFT.GX3', 'rb').read()[16:]
    check('V-Log L film: record stored byte-exact (vlogl_TRUE_lift)', vrec == recs)
    check('V-Log L film loads the V-Gamut companion LUT (built-in table = VLOGL_VGO.GX3)', cfgv('lut') == lut_index('V-Log L V-Gamut') + 1 and rd(SYM['lut_tab'], 2187) == vgo and ip_hooked())
    sel('V-Log L (709 colour)'); press('MENU'); scan(0, 150)
    check('V-Log L (709 colour) switches to the lift LUT (VLOGL_LIFT.GX3)', cfgv('lut') == lut_index('V-Log L lift') + 1 and rd(SYM['lut_tab'], 2187) == lift)
    sel('Portrait 400'); press('MENU'); scan(0, 150)
    check('another film: the user\'s LUT choice is back (%d)' % user_lut, cfgv('lut') == user_lut)
    press('MENU'); scan(0, 20); home(); go('Live LUT'); sel('Off'); press('MENU'); scan(0, 5); check('Live LUT Off', cfgv('lut') == 0 and not ip_hooked())
    # ================= peek =================
    home(); go('Video'); press('DISP'); scan(0, 70); png('06_peek')
    check('peek (DISP): one strip, camera menu left again (app %d, screen %#x)' % (u32(APP), screen()), screen() >> 12 & 1 and u32(APP) == 1)
    f = front_idx(); check('peek frame: the middle of the screen is transparent (live view visible)', px(f, 360, 200) == 0 and px(f, 360, 440) != 0)
    press('DISP'); scan(0, 80); check('peek off: full menu, still owned, camera stays on its shooting screen', not (screen() >> 12 & 1) and u32(APP) == 1 and u32(SYM['disp_state_v']) == 2)
    # ================= Video: 29:59, hidden quality, open gate =================
    sel('Remove 29:59 limit'); b0 = rd(0xbe23e, 6); press('MENU'); b1 = rd(0xbe23e, 6); png('07_video')
    check('29:59 patch applied inside one cache line', b0.hex() == '10b5fff7f5ff' and b1.hex() == '10b5002010bd')
    check('patched predicate returns 0 with a balanced stack', call(0xbe23e, stack=0x30040000) == 0)
    press('MENU'); check('29:59 patch reverted', rd(0xbe23e, 6).hex() == '10b5fff7f5ff')
    w8(S_ + 0x15c, 5); w8(S_ + 0x1db, 0x24)
    sel('Hidden quality'); press('RIGHT'); check('hidden quality writes the quality id', u8(S_ + 0x1db) == 0x2a); press('LEFT'); check('and restores it', u8(S_ + 0x1db) == 0x24)
    sel('Open gate'); ASP = S2 + 0x34e; asp0 = u16(ASP); w32(S_ + 0x170, u32(S_ + 0x170) & ~(1 << 25))
    w8(S_ + 0x15c, 0); w16(ASP, 0x100); press('RIGHT'); check('open gate refused without MP4 (bytes untouched, setting back to Off)', og_is(1) and cfgv('open_gate') == 0)
    w8(S_ + 0x15c, 5); w16(ASP, 0x300); press('RIGHT'); check('open gate 4:3 refused while the camera aspect is 16:9', og_is(1))
    w16(ASP, 0x100); press('RIGHT'); scan(0, 5)
    # slim: the old 4:3 30p / 16:9 full-width variants were retired in video-fix §31 (one choice "4:3 24p", needs Rec Quality 4K 24p);
    # the full open-gate sequence is tested by test/video/emu_video.py. Here: refused while Rec Quality is not 4K 24p.
    check('open gate 4:3 24p refused while Rec Quality is not 4K 24p (qid %#x): bytes untouched, setting Off' % u8(S_ + 0x1db), og_is(1) and cfgv('open_gate') == 0)
    for _ in range(3):
        if og_is(1): break
        press('RIGHT')
    check('open gate off: every byte back to the firmware image', og_is(1) and all(rd(a, 2) == prog(a, 2) for a, *_ in OG)); w16(ASP, asp0)
    # ================= Exposure & Focus (slim: intervalometer, bulb timer, bracketing, focus nudge / stacking / rack focus removed) =================
    home(); go('Exposure & Focus'); png('08_expo')
    gone = [l for l in ('Intervalometer', 'Bulb time', 'Bracketing+', 'Nudge farther', 'Steps per shot', 'Pull farther') if sel(l) >= 0]
    check('slim: removed exposure / focus rows are gone (%s), EC in M + G9 rows stay, lens-drive site untouched' % gone,
          not gone and sel('Exposure comp. in M') >= 0 and sel('Min. shutter speed') >= 0 and sel('AF point scope') >= 0 and rd(0x268668, 4) == prog(0x268668, 4))
    # ================= Overlays as HUD elements =================
    home(); go('Overlays'); sel('Frame guide'); press('RIGHT'); png('10_overlays')
    check('overlay settings: guide 2.39:1; live analysis rows gone (slim)', cfgv('guides') == 1 and sel('Histogram') < 0 and sel('Waveform') < 0)
    home(); go('Interface'); check('slim: Interface without info bar / keep-awake / Fn button rows', sel('NOVA info bar') < 0 and sel('Keep camera awake') < 0 and sel('Fn button for NOVA') < 0); sel('Red frame while recording'); press('MENU'); sel('Status chip in live view'); scan(0, 2)
    home(); press('FN2'); scan(0, 80)              # Fn2 on home closes
    check('Fn2 on home closes the menu; screen handed back at the next present (app %d, state %d)' % (u32(APP), u32(SYM['disp_state_v'])), nova_open() == 0 and u32(APP) == 1 and u32(SYM['disp_state_v']) == 0)
    scan(0, 40); png('11_hud_dispinfo')
    els = [elem(i) for i in range(48)]
    guides = [e for e in els if e['want'] and e['h'] == 2]
    x0, y0, x1, y1 = 40, 0, 680, 480
    ar = u16(S2 + 0x67c); print('  picture aspect code %#x' % ar)
    check('frame guide: 20 segments in two lines (y %s)' % sorted({e['y'] for e in guides}), len(guides) == 20 and len({e['y'] for e in guides}) == 2)
    gy = min(e['y'] for e in guides); f = front_idx()
    drawn = sum(1 for e in guides if e['y'] == gy and (px(f, e['x'] + 2, gy) or px(1 - f, e['x'] + 2, gy)))
    check('guide segments drawn where the screen is free (%d of 10 on the top line)' % drawn, drawn >= 6)
    check('slim: no info bar / scope / meter elements registered', not [e for e in els if (e['w'], e['h']) in ((320, 28), (160, 28), (256, 100), (32, 72))])
    disp0 = u8(S_ + 0x197); w8(S_ + 0x197, 0); scan(0, 40); f = front_idx(); png('12_hud_noinfo')
    def solid_elems(colour): return [i for i in range(120) if u32(HE + i * HSZ + 56) and u32(HE + i * HSZ + 124) == colour]
    dims = solid_elems(0x66); f = front_idx()
    shown = [i for i in dims if px(f, u32(HE + i * HSZ + 36) + 8, u32(HE + i * HSZ + 40) + 4) == 0x66]
    check('outside the frame (40 %%): %d darkening tiles, %d drawn with the camera info off' % (len(dims), len(shown)), len(dims) >= 10 and len(shown) >= len(dims) // 2)
    safes = [i for i in range(120) if u32(HE + i * HSZ + 56) and u32(HE + i * HSZ + 124) and u32(HE + i * HSZ + 124) != 0x66]
    check('safe area 90 %%: %d line segments' % len(safes), len(safes) >= 8)
    w8(S2 + 0x3d1, 1); scan(0, 40); f = front_idx(); png('13_hud_recording')
    check('red frame while recording (18 margin segments)', sum(1 for i in range(120) if u32(HE + i * HSZ) == 10 and elem(i)['want']) == 18 and px(f, 2, 200) == 0xeb2828ff and px(f, 300, 1) == 0xeb2828ff)
    w8(S2 + 0x3d1, 0); scan(0, 30); check('frame erased when recording stops', not osd_pixel_any(2, 200))
    # guard: a native element appears in the chip's rect -> the chip yields, native pixels stay
    mu.mem_write(STR, b'Test note\0'); call(SYM['feat_note'], STR, 4000); scan(0, 20); e0 = elem(0)
    check('a note while the menu is closed shows in the chip', e0['want'] and any(osd_pixel_any(x, e0['y'] + 14) for x in range(e0['x'], e0['x'] + 100, 4)))
    y0_ = e0['yields']
    for _ in range(3): present(native=(e0['x'], e0['y'], e0['w'], e0['h'])); ticks[0] += 300   # slim: a few native frames (the chip may sit in a 250 ms yield already)
    check('guard: chip yields to native pixels in its rect (kept), %d -> %d yields' % (y0_, elem(0)['yields']), elem(0)['yields'] > y0_ and px(front_idx(), e0['x'] + 100, e0['y'] + 10) == 0xffffffff)
    w8(S_ + 0x197, disp0); scan(0, 30)
    open_menu()
    # ================= touch =================
    home(); go('Interface'); scan(0, 5)
    check('touch hook installs', rd(0x182408, 4) != prog(0x182408, 4) and cfgv('touch') == 1)
    press('HALF'); scan(0, 40)
    check('menu closed: the camera gets the touch', touch(300, 200, 1) == 1 and touch(300, 200, 2) == 1)
    open_menu()
    home(); r = sel('Video'); y = s32(call(SYM['menu_test_row_y'], r))
    check('menu open: touches are hidden from the camera; a tap on the Video tile opens it', tap(500, y + 30) == 0 and screen() & 15 == SC_PAGE)
    r = sel('Remove 29:59 limit'); y = s32(call(SYM['menu_test_row_y'], r)); tap(100, y + 28); png('14_touch_row')
    check('tap on the 29:59 row toggles it (patch applied)', cfgv('rec_limit_off') == 1 and rd(0xbe240, 4).hex() == '0020' + '10bd')
    tap(100, y + 28); tap(30, 20); check('tap again reverts; back button returns home', cfgv('rec_limit_off') == 0 and screen() == SC_HOME)
    # ================= camera menu theme (theme2) levels 1..5 and back =================
    go('Interface'); sel('Camera menu theme')
    tp, tb, tl = rd(0x20000, 0x7dd2dc - 0x20000), rd(0x920000, len(PB1)), rd(0x3de4208, 0x1000)
    names = []
    for lv_ in range(1, 6):
        press('RIGHT'); scan(0, 30)
        names.append('%d:%#x/%d' % (lv_, call(SYM['theme2_flags']), call(SYM['theme2_patched_words'])))
        if lv_ == 4: fs4 = s32(call(SYM['theme2_font_state']))
    print('  theme levels (flags/words):', names)
    check('theme2 levels 1..5 apply on the real resources (flags 0x3, 0x7, 0x27, 0x2f, 0x3f)', [n.split(':')[1].split('/')[0] for n in names] == ['0x3', '0x7', '0x27', '0x2f', '0x3f'] and all(int(n.split('/')[1]) > 0 for n in names))
    check('theme2 typeface installed in the UI task through ui_call (state %d)' % fs4, fs4 == 2)
    for _ in range(5): press('LEFT')
    scan(0, 40)
    dp = sum(1 for i in range(0, len(tp), 4) if rd(0x20000 + i, 4) != tp[i:i + 4]); db = [0x920000 + i for i in range(0, len(tb), 4) if rd(0x920000 + i, 4) != tb[i:i + 4]]
    check('theme2 restore: 0 changed bytes in program, postboot1 and the live palette (%d / %d / %d)' % (dp, len(db), rd(0x3de4208, 0x1000) != tl), call(SYM['theme2_flags']) == 0 and dp == 0 and not db and rd(0x3de4208, 0x1000) == tl)
    # ================= tools =================
    press('HALF'); scan(0, 520); C = files.get('a:\\NOVA.CFG', b'')
    check('settings file written automatically, with the card LUT base (lutbase.WARM.CUB=1), v2 header and end line, NOVA.NEW removed',
          b'look=0' in C and b'lutbase.WARM.CUB=1' in C and C.startswith(b'# NOVA settings v2') and C.endswith(b'\nend\n') and 'a:\\NOVA.NEW' not in files)
    open_menu(); home(); go('Tools'); check('Tools: "NOVA settings" state row and "Reset NOVA settings" (asks first)', sel('NOVA settings') >= 0 and sel('Reset NOVA settings') >= 0)
    sel('Screenshot'); press('MENU'); scan(0, 10); check('screenshot BMP written', len(files.get('a:\\NOVA0001.BMP', b'')) == 54 + 720 * 480 * 3)
    home(); go('About'); png('15_about')
    check('slim: About = version, firmware, shutter count (camera details / uptime / last action gone)', sel('Shutter count') >= 0 and sel('Camera details') < 0 and sel('Uptime') < 0)
    press('HALF'); scan(0, 30)
    g9p_block(check)                                                        # G9P
    # ================= build 3: S9 menu =================
    s9_block(check)
    # ================= backdrop bookkeeping, dead task, warm restart =================
    scan(0, 100); d = dstats(); check('night 4: the camera menu was never opened behind NOVA (%d presses), %d owns / %d hand-backs, violations %d' % (backdrop[0], d['owns'], d['releases'], d['violations']), backdrop[0] == 0 and u32(APP) == 1 and d['violations'] == 0 and d['owns'] >= 3)
    tid = state()['task_id']; tasks.clear(); w32(0x01d004b4 + (tid - 1) * 0x144, 0)       # warm restart: the kernel forgets our task
    seen = scan(K['MENU'], 200)
    check('task gone: the key hook steps aside within 1.5 s (MENU reaches the camera, HUD suspended, screen not owned)', scan(K['MENU'], 5) == K['MENU'] and u32(SYM['disp_state_v']) == 0)
    scan(0, 20)
    mu.mem_write(0x1651da, prog(0x1651da, 4)); mu.mem_write(0x964408, PB1[0x44408:0x4440c]); task_base[0] = 1     # the firmware image reloaded too (night 4: the funnel site)
    r = call(BASE, 0); wait_ready(); scan(0, 20)
    check('second entry after the warm restart: new task %d, key hook and HUD hook back' % r, r == 218 and rd(0x1651da, 4) != prog(0x1651da, 4) and state()['hook_ok'] == 1)
    open_menu(); check('menu opens again after the warm restart (where it was left: screen %#x)' % screen(), nova_open() == 1 and screen() >= 0)
    press('HALF'); scan(0, 30)
    check('whole run: %d frames swapped in menu-frame mode, none wrong; %d menu bands, none written off-screen' % (FRAMES['checked'], FRAMES['bands']), not FRAMES['bad'] and FRAMES['lost'] == 0)
    print('stats', hstats(), 'disp', dstats())
    print('%d passed, %d failed' % tuple(npass))
    print('ALL PASS' if ok else 'SOME FAILED')
    sys.exit(0 if ok else 1)
