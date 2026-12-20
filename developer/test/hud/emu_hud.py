#!/usr/bin/env python3
"""Unicorn test of hud.c against the real firmware image (program + postboot1, v1.2) and the live RAM dumps.
The firmware present path 0x966d08 -> 0x9724be -> 0x972e5a -> 0x964408 runs for real; only the GPU/EGL driver
(eglSwapBuffers, eglWaitClient, buffer-index query, make-current) and the AVIO plane setter are modelled.
usage: emu_hud.py   (build first: ./build.sh)
mod/test/hud: the same test against the integrated mod/src/hud.c, plus the integration additions (suspend, recheck).
night 4: the HUD composes from the swap funnel 0x964408 (src/disp.c) instead of a hook at 0x966d08; the hold / menu-frame
checks are replaced by the menu-ownership checks of disp.c (own = frozen funnel, release = one swap + copy)."""
import struct, os, sys, re
from unicorn import *
from unicorn.arm_const import *

def _find_root(start):
    env = os.environ.get('GX80_ROOT')
    if env and os.path.isdir(os.path.join(env, 'decrypted_v12')): return os.path.abspath(env)
    g = os.path.abspath(start)
    while not os.path.isdir(os.path.join(g, 'decrypted_v12')) and len(os.path.abspath(g)) > 1:
        g = os.path.dirname(g)
    return g

def _free_ram_start(mod):
    """Start of NOVA/free RAM for the firmware version being tested (v1.2: 0x7dd2dc, v1.3: 0x7dd3e0)."""
    for p in (os.path.join(mod, 'emu.py'), os.path.join(os.path.dirname(mod), 'emu.py'), os.path.join(os.path.dirname(mod), 'mod', 'emu.py')):
        if os.path.exists(p):
            m = re.search(r"mem_write\((0x[0-9a-fA-F]+),\s*b'\\xff'", open(p, errors='replace').read())
            if m: return int(m.group(1), 16)
    return 0x7dd2dc

H = os.path.dirname(os.path.abspath(__file__)); MOD = os.path.dirname(os.path.dirname(H))
G = _find_root(H + '/../../..')   # night 4: also from a working copy under tmp/
FREE = _free_ram_start(MOD)
DV = G + '/decrypted_v12/'; DU = G + '/dumps/'
SYM = {l.split()[2]: int(l.split()[0], 16) for l in open(H + '/hudtest.sym') if len(l.split()) == 3}
mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB); mu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
mu.reg_write(UC_ARM_REG_C1_C0_2, mu.reg_read(UC_ARM_REG_C1_C0_2) | (0xf << 20)); mu.reg_write(UC_ARM_REG_FPEXC, 0x40000000)   # VFP on (memset 0x34ce8 in 0x2b57ba)
mu.mem_map(0, 0x8000000); mu.mem_map(0x30000000, 0x200000); mu.mem_map(0x10000000, 0x1000)   # hardware semaphore word read by the kernel lock 0x2b6e2e
mu.mem_write(0x20000, open(DV + 'program.plaintext.bin', 'rb').read())
mu.mem_write(0x920000, open(DV + 'postboot1.plaintext.bin', 'rb').read()[:0x3d0324])
for base, f in [(0x1d00000, 'live_data_1d00000.bin'), (0x2100000, 'live_heap_2100000.bin'), (0x3a00000, 'live_3a00000.bin')]:
    mu.mem_write(base, open(DU + f, 'rb').read())
mu.mem_write(FREE, b'\0' * (0x920000 - FREE)); mu.mem_write(0x880000, open(H + '/hudtest.bin', 'rb').read())   # free RAM tail: zero (our .bss)
RET = 0x7ff0000
def R(r): return mu.reg_read(r)
def u32(a): return struct.unpack('<I', mu.mem_read(a, 4))[0]
def u16(a): return struct.unpack('<H', mu.mem_read(a, 2))[0]
def w32(a, v): mu.mem_write(a, struct.pack('<I', v & 0xffffffff))
def w16(a, v): mu.mem_write(a, struct.pack('<H', v & 0xffff))
def w8(a, v): mu.mem_write(a, bytes([v & 0xff]))
def ret(v=0): mu.reg_write(UC_ARM_REG_R0, v & 0xffffffff); mu.reg_write(UC_ARM_REG_PC, R(UC_ARM_REG_LR))
OSD = [0x0564cd00, 0x059d0d00]; SURF = 0x3dc2fa8
def px(b, x, y): return u32(OSD[b] + y * 5120 + x * 4)
ev = []; minsp = [1 << 32]
def front_idx(): return 0 if u16(SURF + 0xe) != 1 else 1      # idx==1 -> [+0x10] (=0x159d0d00 = OSD1) else [+0x14] (OSD0)
def h_swap():                                                  # eglSwapBuffers(dpy, surf): record what the back buffer holds
    back = 1 - front_idx(); ev.append(('swap', back, px(back, 96, 120), px(back, 304, 200)))
    w32(0x1d93640, u32(SURF + 0x10) if back == 1 else u32(SURF + 0x14)); ret(1)   # night 4: the scan-out follows the swap (shadow == front, hardware fact 3)
def h_bufidx(): ret(1 if u16(SURF + 0xe) == 0 else 0)          # buffer index after the swap (toggles)
def h_wait(): ev.append(('wait',)); ret(1)
def h_plane(): ev.append(('plane', R(UC_ARM_REG_R0), R(UC_ARM_REG_R1), hex(R(UC_ARM_REG_R2)))); ret(0)
def h_stub(name): return lambda: (ev.append((name,)), ret(0))
vis = []
def h_vis(): v = R(UC_ARM_REG_R0); vis.append(struct.unpack('<11I', mu.mem_read(v, 44))); ret(0xa8c)
HOOKS = {0x98cc56: h_swap, 0x963f1c: h_bufidx, 0x98b31e: h_wait, 0x96402c: h_stub('make_current'),
         0xd01d0: h_plane, 0xd0516: h_plane, 0xd027a: h_plane, 0x29744: h_stub('29744'), 0x1b83a2: h_vis,
         0x2b5afa: lambda: ret(0), 0xd09aa: lambda: ret(0), 0x2e53c: lambda: ret(0),
         0x31ccc: lambda: ret(0), 0x31d60: lambda: ret(0), 0x43413c: lambda: ret(0), 0x434028: lambda: ret(0)}
def code(uc, addr, size, _):
    f = HOOKS.get(addr)
    if f: f()
for a in HOOKS: mu.hook_add(UC_HOOK_CODE, code, begin=a, end=a)
trace_hook = [False]
def sp_watch(uc, addr, size, _):
    if trace_hook[0]:
        s = R(UC_ARM_REG_SP)
        if s < minsp[0]: minsp[0] = s
mu.hook_add(UC_HOOK_CODE, sp_watch, begin=0x880000, end=0x8a0000)   # any of our code (funnel, HUD)
def call(fn, *args, stack=0x30008000, n=20_000_000):
    for i, v in enumerate(args): mu.reg_write(UC_ARM_REG_R0 + i, v & 0xffffffff)
    mu.reg_write(UC_ARM_REG_SP, stack); mu.reg_write(UC_ARM_REG_LR, RET | 1)
    mu.reg_write(UC_ARM_REG_CPSR, 0x13 | 0x20)
    try: mu.emu_start(fn | 1, RET, count=n)
    except UcError as e:
        print('EMU ERROR', e, 'pc', hex(R(UC_ARM_REG_PC)), 'lr', hex(R(UC_ARM_REG_LR))); raise
    return R(UC_ARM_REG_R0)
ok = True
def check(what, cond):
    global ok; print(('PASS ' if cond else 'FAIL ') + what); ok &= bool(cond)
def present(stack=0x30020000):
    ev.clear(); trace_hook[0] = True; minsp[0] = 1 << 32
    r = call(0x966d08, stack=stack); trace_hook[0] = False; return r
def stats():
    a = call(SYM['test_stats'])
    return dict(zip('presents swaps composed skipped_hidden skipped_nolock yields task_writes sync_ms_max hook_us_last last_back last_front style hidden_reason'.split(), struct.unpack('<13I', mu.mem_read(a, 52))))

# --- 0. preconditions from the dump
check('dump: surface record 0x3dc2fa8, idx 0, handles 0x159d0d00/0x1564cd00, TV off, app 1, screen 0x1001',
      u32(0x3dc3058 + 0x2c) == SURF and u16(SURF + 0xe) == 0 and u32(SURF + 0x10) == 0x159d0d00 and u32(SURF + 0x14) == 0x1564cd00
      and u32(0x3c0543c) == 0xffffffff and u32(0x1d6dbd4) == 1 and u16(0x1d6dba0) == 0x1001)
SITES = {0x964408: ('disp_swap_tramp', 0x9000), 0x2b583c: ('disp_vis_hook', 0xd000), 0x970f78: ('disp_src_tramp0', 0xd000), 0x97249c: ('disp_src_tramp1', 0xd000)}
orig = {a: bytes(mu.mem_read(a, 8)) for a in SITES}; orig966 = bytes(mu.mem_read(0x966d08, 8))
def btarget(a):
    h1, h2 = struct.unpack('<HH', bytes(mu.mem_read(a, 4))); s = (h1 >> 10) & 1; j1 = (h2 >> 13) & 1; j2 = (h2 >> 11) & 1
    imm = (s << 24) | ((1 - (j1 ^ s)) << 23) | ((1 - (j2 ^ s)) << 22) | ((h1 & 0x3ff) << 12) | ((h2 & 0x7ff) << 1)
    if s: imm -= 1 << 25
    return h2 & 0xd000, a + 4 + imm
# --- 1. install
r = call(SYM['test_install'])
okp = all(btarget(a) == (k, SYM[n] & ~1) and bytes(mu.mem_read(a + 4, 4)) == orig[a][4:] for a, (n, k) in SITES.items())
check('install: 0x964408 = b.w disp_swap_tramp, 0x2b583c / 0x970f78 / 0x97249c = bl to our hooks, next words untouched, 0x966d08 untouched', r == 1 and okp and bytes(mu.mem_read(0x966d08, 8)) == orig966)
check('install is refused on a patched site (second call keeps state)', call(SYM['test_install']) == 1)
# --- 2. elements
check('two elements added', call(SYM['test_add']) == 2)
call(SYM['test_tick'])                     # renders sprites, writes the front buffer (OSD0)
check('task path: element 0 written into the displayed buffer OSD0 (front idx 0)', front_idx() == 0 and px(0, 96, 120) == 0x11223344 and px(0, 97, 120) == 0x11223345)
check('task path: back buffer OSD1 untouched', px(1, 96, 120) == 0)
check('task path: pixels outside the rect untouched', px(0, 95, 120) == 0 and px(0, 160, 120) == 0 and px(0, 96, 152) == 0)
# --- 3. real present path with dirty = 1
w8(0x3c05428, 1)
r = present()
order = [e[0] for e in ev]
sw = [e for e in ev if e[0] == 'swap']
check('present: eglWaitClient called before eglSwapBuffers (%s)' % order, 'wait' in order and 'swap' in order and order.index('wait') < order.index('swap'))
check('present: the back buffer (OSD1) already holds both elements when eglSwapBuffers runs', len(sw) == 1 and sw[0][1] == 1 and sw[0][2] == 0x11223344 and sw[0][3] == 0x11223344)
check('present: firmware swapped (index 0 -> 1, front now OSD1) and cleared the dirty byte', front_idx() == 1 and mu.mem_read(0x3c05428, 1)[0] == 0)
check('present: returns through 0x966d0e/0x973340 with r0 = 0x9724be result (%d)' % r, r in (0, 1) and u32(0x3c6545c + 0x44) == 0)
check('hook stack use in the GUI task (incl. the firmware frames above the funnel): %d bytes (task stack 5120)' % (0x30020000 - minsp[0]), 0 < 0x30020000 - minsp[0] < 768)
# --- 4. no dirty -> no composite, firmware path unchanged
present(); check('dirty = 0: no GPU wait, no swap, nothing composed', not any(e[0] in ('wait', 'swap') for e in ev))
# --- 5. (night 4) the old 'hold' is gone: the menu owns the screen through disp.c (section 11c)
# --- 6. content update via task path goes to the new front buffer (OSD1)
w32(SYM['test_colour'], 0x55667700); call(SYM['test_inval'], 0); call(SYM['test_tick'])
check('update: new sprite written into the displayed buffer OSD1', px(1, 96, 120) == 0x55667700)
check('update: old sprite still in the back buffer OSD0 (the next present rewrites it)', px(0, 96, 120) == 0x11223344)
w8(0x3c05428, 1); r = present()
sw = [e for e in ev if e[0] == 'swap']
check('present after update: back buffer OSD0 refreshed with the new sprite before the swap', sw and sw[0][1] == 0 and sw[0][2] == 0x55667700)
# --- 7. a native element appears in our rect in the back buffer -> yield, firmware pixels preserved
back = 1 - front_idx()
for y in range(200, 216): w32(OSD[back] + y * 5120 + 330 * 4, 0xffffffff)    # 'toast' pixels inside element 1's rect
w8(0x3c05428, 1); present()
check('guard: element 1 yields to native pixels in its rect (firmware pixel kept, ours not written)', px(back, 330, 205) == 0xffffffff and px(back, 304, 200) != 0x55667700 + 0 and call(SYM['test_yields'], 1) >= 1)
check('guard: element 0 (free rect) still composed in the same frame', px(back, 96, 120) == 0x55667700)
# --- 8. hide: hook erases our pixels in the back buffer, the task in the front buffer, native pixels stay
call(SYM['test_show'], 0, 0); call(SYM['test_tick'])
f = front_idx(); check('hide: task erased element 0 in the front buffer', px(f, 96, 120) == 0 and px(f, 159, 151) == 0)
w8(0x3c05428, 1); present(); b2 = 1 - front_idx()
check('hide: hook erased element 0 in the other buffer at the next present', px(0, 96, 120) == 0 and px(1, 96, 120) == 0)
# --- 9. firmware menu (app 2): everything ours removed, nothing else touched
call(SYM['test_show'], 0, 1); call(SYM['test_tick']); w8(0x3c05428, 1); present(); call(SYM['test_tick'])
w32(0x1d6dbd4, 2)
check('hidden reason = app (menu/playback) when app != 1', call(SYM['test_reason']) == 1)
w8(0x3c05428, 1); present(); call(SYM['test_tick']); w8(0x3c05428, 1); present()
check('menu: element 0 erased from both buffers', px(0, 96, 120) == 0 and px(1, 96, 120) == 0)
w32(0x1d6dbd4, 1)
# --- 10. move
call(SYM['test_tick']); w8(0x3c05428, 1); present(); call(SYM['test_tick'])
call(SYM['test_move'], 0, 400, 300); call(SYM['test_tick']); w8(0x3c05428, 1); present(); call(SYM['test_tick'])
check('move: new rect drawn in both buffers, old rect clean in both', px(0, 400, 300) == 0x55667700 and px(1, 400, 300) == 0x55667700 and px(0, 96, 120) == 0 and px(1, 96, 120) == 0)
# --- 11. touch regions from the live dump feed the layout
buf = 0x30100000; n = call(SYM['test_boxes'], buf); bx = struct.unpack('<%di' % (4 * n), mu.mem_read(buf, 16 * n)) if n else ()
print('native boxes (table + touch records):', [bx[i:i + 4] for i in range(0, len(bx), 4)])
bl = [bx[i:i + 4] for i in range(0, len(bx), 4)]
check('native boxes include the three right-edge touch tabs read from 0x3e035f0 (660,162,62,112)...', (660, 162, 62, 112) in bl and (660, 274, 62, 84) in bl and (660, 358, 62, 112) in bl)
# --- 11b. style + slot layout for the dump state (DISP. mode 13 = info + level gauge + histogram, photo P, 4:3)
st = call(SYM['test_style']); print('style bits %#x' % st)
check('style: live view, info on, gauge + histogram (DISP. mode 13 in the dump), not movie', st & 1 and not st & 8 and st & 16 and st & 32 and not st & 2)
n = call(SYM['test_layout_full'], buf); L = struct.unpack('<25i', mu.mem_read(buf, 100)); L = [L[i:i + 5] for i in range(0, 25, 5)]
print('slots (x, y, w, h, placed): scope %s chip %s audio %s frameT %s frameL %s' % tuple(L))
nbx = call(SYM['test_boxes'], buf + 0x200); NB = struct.unpack('<%di' % (4 * nbx), mu.mem_read(buf + 0x200, 16 * nbx)); NB = [NB[i:i + 4] for i in range(0, len(NB), 4)]
def ov(a, b): return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]
pl = [l for l in L[:3] if l[4]]
check('layout: scope, chip, audio placed, no overlap with native boxes or each other', len(pl) == 3 and not any(ov(a, b) for a in pl for b in NB) and not any(ov(a, b) for a in pl for b in pl if a is not b))
check('layout: frame strips in the margin', L[3][:2] == (0, 0) and L[3][4] and L[4][:2] == (0, 0) and L[4][4])
nseg = call(SYM['test_hline'], 106); call(SYM['test_tick'])
f = front_idx(); segs = [px(f, x, 106) == 0xffffff80 for x in range(40, 680, 64)]
print('2.39:1 guide at y 106, 64-px segments drawn:', ''.join('#' if v else '.' for v in segs))
check('guide line: %d segment elements, all drawn on transparent pixels (yield on native pixels = guard check above)' % nseg, nseg == 10 and all(segs))
# --- 11c. night 4: NOVA menu ownership (disp.c): frozen swap funnel, overlay planes masked, hand-back = one swap + copy
f = front_idx(); bk = 1 - f
for y in (0, 100, 479): mu.mem_write(OSD[bk] + y * 5120, struct.pack('<I', 0x13579bdf) * 720)     # the GPU rendered something into the back
vis.clear(); r = call(SYM['test_own'])
check('own: returns 1, front = the displayed buffer, visibility re-applied with planes A/B/C off and the UI plane on (%s)' % (vis[-1:] and vis[-1][:9],),
      r == 1 and call(SYM['test_front']) == OSD[f] and vis and vis[-1][0] == 0 and vis[-1][4] == 0 and vis[-1][5] == 0 and vis[-1][6] == 0 and (vis[-1][7] or vis[-1][8]))
check('own: HUD elements hidden (reason MENU)', call(SYM['test_reason']) == 8)
for y in (0, 100, 479): mu.mem_write(OSD[f] + y * 5120, struct.pack('<I', 0x0a0b0c0d) * 720)       # NOVA's menu rows in F
w8(0x3c05428, 1); present()
check('owned: the firmware present runs but no buffer is exchanged (no eglSwapBuffers, index unchanged), GPU queue flushed (eglWaitClient)',
      not any(e[0] == 'swap' for e in ev) and front_idx() == f and any(e[0] == 'wait' for e in ev))
call(0x966cf0, 1, stack=0x30020000) if False else None
w8(0x3c654e8, 1); ev.clear(); call(0x966cf0, 1, stack=0x30020000)
check('owned: the frame-begin swap 0x966cf0 -> 0x9720e4 (which never passed 0x966d08) is frozen too', not any(e[0] == 'swap' for e in ev) and front_idx() == f)
w8(0x3c654e8, 0)
vis.clear(); call(0x2b59ca, 0, 3, 0xbe, 0xd55af); call(0x2b59ca, 0, 3, 0xbf, 0xd55af)
check('owned: a firmware visibility change cannot switch plane A on (%d applies, A field always 0)' % len(vis), vis and all(v[4] == 0 for v in vis if v[0] == 0))
call(SYM['test_release'], 1, 1); w8(0x3c05428, 1); present()
sw = [e for e in ev if e[0] == 'swap']
check('release: the next present exchanges exactly once (the firmware frame is shown) and F receives a copy of that frame',
      len(sw) == 1 and front_idx() == bk and px(f, 0, 0) == 0x13579bdf and px(f, 719, 100) == 0x13579bdf and call(SYM['test_dstate']) == 0)
st = struct.unpack('<60I', mu.mem_read(call(SYM['test_dstats']), 240))
check('release: visibility restored from the firmware\'s own cached mask (plane A on again: %s)' % (vis[-1:] and vis[-1][:9],), vis and vis[-1][4] == 1)
check('disp stats: violations 0 (%d owns, %d releases)' % (st[5], st[6]), st[46] == 0 and st[5] == 1 and st[6] == 1)
for b_ in (0, 1):
    for y in (0, 100, 479): mu.mem_write(OSD[b_] + y * 5120, bytes(2880))
# --- 11d. suspend (NOVA's task gone): everything hidden, the hook erases our pixels
call(SYM['test_tick']); w8(0x3c05428, 1); present(); call(SYM['test_tick'])
call(SYM['test_suspend'], 1); w8(0x3c05428, 1); present(); w8(0x3c05428, 1); present()
check('suspend: hidden reason OFF, element 0 erased from both buffers', call(SYM['test_reason']) == 6 and px(0, 400, 300) == 0 and px(1, 400, 300) == 0)
call(SYM['test_suspend'], 0); call(SYM['test_tick']); w8(0x3c05428, 1); present(); call(SYM['test_tick'])
check('resume after suspend: element 0 back in both buffers', px(0, 400, 300) == 0x55667700 and px(1, 400, 300) == 0x55667700)
# --- 11e. synchronous hide (band buffer handover)
call(SYM['test_show_sync'], 0, 0); w8(0x3c05428, 1); present(); call(SYM['test_tick']); w8(0x3c05428, 1); present()
check('show_sync(0): element 0 gone from both buffers', px(0, 400, 300) == 0 and px(1, 400, 300) == 0)
call(SYM['test_show_sync'], 0, 1); call(SYM['test_tick']); w8(0x3c05428, 1); present(); call(SYM['test_tick'])
# --- 12. remove
call(SYM['test_remove'])
check('remove: original bytes back at all four sites and our pixels erased', all(bytes(mu.mem_read(a, 8)) == orig[a] for a in SITES) and px(0, 400, 300) == 0 and px(1, 400, 300) == 0)
w8(0x3c05428, 1); present(); check('after remove: firmware present runs untouched (no wait, one swap)', [e[0] for e in ev].count('swap') == 1 and 'wait' not in [e[0] for e in ev])
# --- 13. warm restart: site restored by the firmware -> recheck forgets the install, install patches again
call(SYM['test_install']); mu.mem_write(0x964408, orig[0x964408][:4]); call(SYM['test_recheck'])
check('recheck: original bytes back at the funnel -> not installed; install patches again (the other sites still hold our own patch: accepted)', call(SYM['test_installed']) == 0 and call(SYM['test_install']) == 1 and bytes(mu.mem_read(0x964408, 4)) != orig[0x964408][:4])
call(SYM['test_remove'])
print('stats', stats())
print('ALL PASS' if ok else 'SOME FAILED')
sys.exit(0 if ok else 1)
