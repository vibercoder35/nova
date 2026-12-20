#!/usr/bin/env python3
"""Adversarial display-ownership test (night 4, map/display-ownership.md §5).

Runs the REAL firmware swap/visibility paths of v1.2 (program + postboot1 against the live RAM dumps) together with
either the night-4 implementation (src/disp.c + src/hud.c, image new.bin) or the previous one (base hud.c, old.bin)
and a model of everything the firmware does around them, interleaved at random with NOVA's own steps:
  firmware (GUI task): frame-begin path 0x966cf0 -> 0x9720e4 (swap that bypasses 0x966d08, client-1 hide at screen
      changes), GPU partial / full renders into whatever buffer EGL considers the back buffer (app-dependent content:
      shooting screen, camera menu with a scrolling help banner, native screen), the present 0x966d08 -> 0x9724be
      (dirty path, resync path, display re-point path), visibility changes through 0x2b59ca, app switches;
  NOVA (task): open / menu frames band by band / peek frames / close / S9 hand-over to a firmware screen / HUD ticks,
      following the old fw.c sequence (backdrop MENU press, hold, gate, menu-frame copy) or the new one (disp_own /
      disp_release / disp_poll).
Modelled hardware: eglSwapBuffers flips the surface and the scan-out follows (the model that matches the hardware fact
'shadow == predicted front 12/12'); AVIO SetGfxDisplaySource / address-only writers set the plane-D address; the
visibility applier 0x1b83a2 sets the A / UI-plane enables. Plane A is above the UI plane (capture compositor 0x972b38).
After EVERY change of the modelled scan-out address or layer enables (inside the hooks) and after every step, the visible
composition is checked against the intended owner:
  NOVA owns:   UI plane on, plane A off, every visible pixel is NOVA's or still the last firmware frame shown when NOVA
               took over (the frame NOVA paints over). Anything else = FOREIGN (firmware pixels newer than that frame).
  closing:     each visible frame is either 'NOVA as above' or 'no NOVA pixel at all'; never a mix; never back.
  firmware:    no NOVA pixel; no camera-menu pixel unless the user opened the camera menu (old 'menu flash').
usage: emu_disp.py new|old [trials] [steps] [seed]"""
import struct, os, sys, random, re
import numpy as np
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

IMPL = sys.argv[1] if len(sys.argv) > 1 else 'new'
TRIALS = int(sys.argv[2]) if len(sys.argv) > 2 else 300
STEPS = int(sys.argv[3]) if len(sys.argv) > 3 else 160
SEED = int(sys.argv[4]) if len(sys.argv) > 4 else 20261120
H = os.path.dirname(os.path.abspath(__file__)); MOD = os.path.dirname(os.path.dirname(H))
G = _find_root(H)
FREE = _free_ram_start(MOD)
DV = G + '/decrypted_v12/'; DU = G + '/dumps/'
SYM = {l.split()[2]: int(l.split()[0], 16) for l in open('%s/%s.sym' % (H, IMPL)) if len(l.split()) == 3}
mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB); mu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
mu.mem_map(0, 0x8000000); mu.mem_map(0x30000000, 0x200000); mu.mem_map(0x10000000, 0x1000)
mu.reg_write(UC_ARM_REG_C1_C0_2, mu.reg_read(UC_ARM_REG_C1_C0_2) | (0xf << 20)); mu.reg_write(UC_ARM_REG_FPEXC, 0x40000000)   # VFP/NEON on (memset 0x34ce8)
mu.mem_write(0x20000, open(DV + 'program.plaintext.bin', 'rb').read())
mu.mem_write(0x920000, open(DV + 'postboot1.plaintext.bin', 'rb').read()[:0x3d0324])
for base, f in [(0x1d00000, 'live_data_1d00000.bin'), (0x2100000, 'live_heap_2100000.bin'), (0x3a00000, 'live_3a00000.bin')]:
    mu.mem_write(base, open(DU + f, 'rb').read())
mu.mem_write(FREE, b'\0' * (0x920000 - FREE)); mu.mem_write(0x880000, open('%s/%s.bin' % (H, IMPL), 'rb').read())
RET = 0x7ff0000
def R(r): return mu.reg_read(r)
def u32(a): return struct.unpack('<I', mu.mem_read(a, 4))[0]
def u16(a): return struct.unpack('<H', mu.mem_read(a, 2))[0]
def u8(a): return mu.mem_read(a, 1)[0]
def w32(a, v): mu.mem_write(a, struct.pack('<I', v & 0xffffffff))
def w8(a, v): mu.mem_write(a, bytes([v & 0xff]))
def ret(v=0): mu.reg_write(UC_ARM_REG_R0, v & 0xffffffff); mu.reg_write(UC_ARM_REG_PC, R(UC_ARM_REG_LR))
OSD = [0x0564cd00, 0x059d0d00]; SURF = 0x3dc2fa8; SHADOW = 0x1d93640
def buf_of(h): return h & ~0x10000000
def front_h(idx): return u32(SURF + 0x10) if idx == 1 else u32(SURF + 0x14)
def back_h(idx): return u32(SURF + 0x14) if idx == 1 else u32(SURF + 0x10)

# ---------------- modelled hardware ----------------
HW = {'A': 1, 'D': 1}                  # layer enables (dump: mask 0x99 = master, PIC1, D, A)
CNT = {'swap': 0, 'wait': 0, 'vis': 0, 'src': 0}
check_cb = [None]
def ev():                              # a register change: the next vsync may scan this state out
    if check_cb[0]: check_cb[0]('reg')
SITES = {0x9721dc: 'frame-begin 0x966cf0->0x9720e4', 0x972532: 'present dirty 0x9724be', 0x97264e: 'present resync 0x9724be'}
cur_site = [None]; BYSITE = {}
def h_swap():
    s = R(UC_ARM_REG_R1); CNT['swap'] += 1
    sp = R(UC_ARM_REG_SP); lr = u32(sp + 28) & ~1 if IMPL == 'old' else 0      # old: 0x964408 frame (16 B) + 0x972e5a frame -> caller
    cur_site[0] = SITES.get(lr, '%#x' % lr) if IMPL == 'old' else 'funnel'
    if s == u32(SURF + 4):
        new = 1 - u16(SURF + 0xe)
        w32(SHADOW, front_h(new)); w32(SHADOW + 4, front_h(new)); ev()
    cur_site[0] = None
    ret(1)
def h_bufidx(): ret(1 - u16(SURF + 0xe))
def h_wait(): CNT['wait'] += 1; ret(1)
def h_setsrc():
    s = R(UC_ARM_REG_R0); CNT['src'] += 1
    if u32(s) == 0 and u32(s + 4) == 6: w32(SHADOW, u32(s + 8)); ev()
    ret(0)
def h_d0516():
    if R(UC_ARM_REG_R0) == 0 and R(UC_ARM_REG_R1) == 6: w32(SHADOW, R(UC_ARM_REG_R2)); ev()
    ret(0)
def h_vis():
    v = R(UC_ARM_REG_R0); w = struct.unpack('<11I', mu.mem_read(v, 44)); CNT['vis'] += 1
    if w[0] == 0: HW['A'] = 1 if (w[1] and w[4]) else 0; HW['D'] = 1 if (w[1] and (w[7] or w[8])) else 0; ev()
    ret(0xa8c)
def h_ret0(): ret(0)
HOOKS = {0x98cc56: h_swap, 0x963f1c: h_bufidx, 0x98b31e: h_wait, 0x96402c: h_ret0, 0xd027a: h_setsrc, 0xd0516: h_d0516,
         0xd01d0: h_ret0, 0x1b83a2: h_vis, 0x29744: h_ret0, 0x31ccc: h_ret0, 0x31d60: h_ret0, 0x43413c: h_ret0,
         0x434028: h_ret0, 0x2e53c: h_ret0, 0x2b5afa: h_ret0, 0xd09aa: h_ret0, 0xd4fda: h_ret0, 0xd08f6: h_ret0, 0x965712: h_ret0}
def code(uc, addr, size, _):
    f = HOOKS.get(addr)
    if f: f()
for a in HOOKS: mu.hook_add(UC_HOOK_CODE, code, begin=a, end=a)
def call(fn, *args, stack=0x30008000, n=8_000_000):
    for i, v in enumerate(args): mu.reg_write(UC_ARM_REG_R0 + i, v & 0xffffffff)
    mu.reg_write(UC_ARM_REG_SP, stack); mu.reg_write(UC_ARM_REG_LR, RET | 1); mu.reg_write(UC_ARM_REG_CPSR, 0x13 | 0x20)
    try: mu.emu_start(fn | 1, RET, count=n)
    except UcError:
        print('EMU ERROR in call %#x: pc %#x lr %#x sp %#x' % (fn, R(UC_ARM_REG_PC), R(UC_ARM_REG_LR), R(UC_ARM_REG_SP))); raise
    if R(UC_ARM_REG_PC) & ~1 != RET: raise RuntimeError('call %#x did not return (instruction budget): pc %#x' % (fn, R(UC_ARM_REG_PC)))
    return R(UC_ARM_REG_R0)
def T(name, *a): return call(SYM[name], *a)
GUI_STACK = 0x30020000

# ---------------- pixels ----------------
W, HH, ST = 720, 480, 1280
HUD_RECT = (384, 116, 64, 32)
def tag_fw(kind, n): return 0xF0000000 | (kind & 0xf) << 20 | (n & 0xfffff)
def tag_nova(n, band): return 0x4E000000 | (n & 0xffff) << 8 | band
K_SHOOT, K_MENU, K_NATIVE, K_BANNER, K_PLAY = 1, 2, 5, 4, 3
def read_buf(b):
    a = np.frombuffer(bytes(mu.mem_read(OSD[b], HH * ST * 4)), dtype='<u4').reshape(HH, ST)
    return a[:, :W]
def write_rows(b, y0, y1, val, hole=True):
    row = np.full(W, val, dtype='<u4').tobytes(); hx, hy, hw, hh = HUD_RECT
    for y in range(y0, y1):
        a = OSD[b] + y * ST * 4
        if hole and hy <= y < hy + hh:                                     # the firmware never draws in the HUD's free rect
            mu.mem_write(a, row[:hx * 4]); mu.mem_write(a + (hx + hw) * 4, row[(hx + hw) * 4:])
        else: mu.mem_write(a, row)
def visible():
    h = buf_of(u32(SHADOW))
    if h not in OSD: return None
    return read_buf(OSD.index(h))[::4, ::4] if HW['D'] else np.zeros((HH // 4, W // 4), dtype='<u4')

# ---------------- snapshot for per-trial reset ----------------
REGIONS = [(0x1d00000, 0x400000), (0x3b40000, 0x2000), (0x3c00000, 0x214000), (0x7dd000, 0x143000)]
mu.mem_write(OSD[0], b'\0' * 0x384000); mu.mem_write(OSD[1], b'\0' * 0x384000)
assert u32(0x3dc3058 + 0x2c) == SURF and u16(SURF + 0xe) == 0 and u32(0x3c0543c) == 0xffffffff
r = T('t_install'); assert r == 1, 'install refused %d' % r
assert T('t_add_elem') == 1
SNAP = [(a, bytes(mu.mem_read(a, n))) for a, n in REGIONS]
def reset_trial():
    for a, d in SNAP: mu.mem_write(a, d)
    HW['A'] = 1; HW['D'] = 1
    w32(SHADOW, front_h(u16(SURF + 0xe))); w32(SHADOW + 4, front_h(u16(SURF + 0xe)))
    for b in (0, 1):                                                       # both buffers: a complete shooting-screen frame
        write_rows(b, 0, HH, tag_fw(K_SHOOT, 0), hole=False); hx, hy, hw, hh = HUD_RECT
        for y in range(hy, hy + hh): mu.mem_write(OSD[b] + (y * ST + hx) * 4, bytes(hw * 4))

# ---------------- the scenario ----------------
class Sim:
    def __init__(s, rnd):
        s.r = rnd; s.now = 1000; s.app = 1; s.fwn = 1; s.gui = 'idle'; s.user_menu = False
        s.phase = 'stock'; s.S0 = None; s.closing_seen_fw = False; s.viol = {}; s.events = 0; s.first_viol = None
        s.nova_open = False; s.nn = 0; s.band = 0; s.peek = False; s.pending_redraw = True; s.full_bufs = set(); s.app_sched = []
        s.old = {'hold': False, 'gate': False, 'bd_t': -10000, 'bd_ours': False, 'app_t': 0, 'closing': False, 'close_t': 0}
        s.handover = None; s.hud_seen = False; s.dead = False; s.dead_t = 0; s.dead_wd = False; s.hist = []; s.menu_grace = -1; s.nova_end_fwn = -1000
    def V(s, k, info=''):
        if k not in s.viol and os.environ.get('DBG'): print('   [%s] %s phase=%s %s hist=%s' % (k, info, s.phase, s.dbg(np.zeros(1, dtype='<u4')), s.hist[-6:]))
        s.viol[k] = s.viol.get(k, 0) + 1
        if cur_site[0]: BYSITE[(k, cur_site[0])] = BYSITE.get((k, cur_site[0]), 0) + 1
        if s.first_viol is None: s.first_viol = '%s at t=%d %s' % (k, s.now, info)
    def dbg(s, px):                                                         # no emulation from here (it runs inside hooks)
        st = u32(SYM['disp_state_v']) if 'disp_state_v' in SYM else -1; f = u32(SYM['disp_F']) if 'disp_F' in SYM else 0
        return 'px=%s shadow=%#x idx=%d A=%d D=%d app=%d disp_state=%d F=%#x' % ([hex(v) for v in np.unique(px)[:4]], u32(SHADOW), u16(SURF + 0xe), HW['A'], HW['D'], s.app, st, f)
    # ---- the checker ----
    def check(s, why):
        s.events += 1
        vis = visible()
        if vis is None: s.V('scanout-not-a-buffer'); return
        nova = (vis >> 24) == 0x4E
        fwpx = (vis >> 28) == 0xF
        menu_px = fwpx & (((vis >> 20) & 0xf) == K_MENU)
        if s.phase == 'own':
            if HW['A']: s.V('layer-A-over-NOVA', why)
            if not HW['D']: s.V('UI-plane-off(NOVA vanished)', why)
            bad = ~nova & (vis != s.S0)
            if bad.any():
                k = 'foreign:camera-menu' if (menu_px & bad).any() else 'foreign:firmware-pixels'
                s.V(k, why + ' ' + s.dbg(vis[bad]))
        elif s.phase == 'closing':
            isN = (not HW['A']) and HW['D'] and not (~nova & (vis != s.S0)).any()
            isF = not nova.any()
            if isF: s.closing_seen_fw = True; s.phase = 'stock'; s.hud_seen = False; s.nova_end_fwn = s.fwn
            elif not isN: s.V('mix-NOVA+firmware(close)', why)
            elif s.closing_seen_fw: s.V('flash-back', why)
        else:
            if nova.any(): s.V('stale-NOVA-pixels', why)
            if menu_px.any() and not s.user_menu and s.fwn > s.menu_grace and s.fwn - s.nova_end_fwn <= 30:   # (firmware-internal stale frames of the model are not NOVA's business)
                ys, xs = np.nonzero(menu_px); s.V('camera-menu-flash', why + ' at (%d,%d) n=%d px=%#x fwn=%d grace=%d' % (xs[0] * 4, ys[0] * 4, len(ys), vis[ys[0], xs[0]], s.fwn, s.menu_grace))
            if s.app == 1 and not s.user_menu and HW['D']:   # HUD element: once shown, it must be in every frame (the firmware's own transition hides are its business)
                hx, hy, hw, hh = HUD_RECT; blk = read_buf(OSD.index(buf_of(u32(SHADOW))))[hy:hy + hh, hx:hx + hw] if HW['D'] else None
                has = blk is not None and (blk == 0x48000000).all()
                if has: s.hud_seen = True
                elif s.hud_seen: s.V('hud-element-missing', why + ' ' + s.dbg(blk if blk is not None else np.zeros(1, dtype='<u4')))
    # ---- firmware model ----
    def set_app(s, a):
        if a == s.app: return
        s.hist.append('app%d->%d@%d' % (s.app, a, s.now))
        s.app = a; w32(0x1d6dbd4, a); mu.mem_write(0x1d6dba0, struct.pack('<H', 0x1001 if a == 1 else 0x2001 + a))
        s.pending_redraw = 2; s.full_bufs = set(); s.screen_change = True; s.hud_seen = False   # a screen change redraws both buffers (buffer age 2)
        # visibility: plane A (histogram, level gauge) only on the shooting screen
        call(0x2b59ca, 0, 3, 0xbf if a == 1 else 0xbe, 0xd55af, stack=GUI_STACK)
    def kind(s): return {1: K_SHOOT, 2: K_MENU, 5: K_NATIVE}.get(s.app, K_PLAY)
    def egl_back(s): return OSD.index(buf_of(back_h(u16(SURF + 0xe))))
    def gpu_render(s, full):
        b = s.egl_back(); k = s.kind(); t = tag_fw(k, s.fwn)
        if full: write_rows(b, 0, HH, t); s.full_bufs.add(b)
        else:
            for _ in range(s.r.randint(1, 3)):
                y = s.r.randrange(0, HH - 48); write_rows(b, y, y + 48, t)
        if s.app == 2: write_rows(b, 40, 72, tag_fw(K_MENU, s.fwn))      # the scrolling help banner of the camera menu
    def gui_step(s):
        r = s.r.random()
        if s.gui == 'idle':
            if s.pending_redraw or r < 0.25:                                 # a frame starts; screen changes use the begin path
                w8(0x3c654e8, 1 if (getattr(s, 'screen_change', False) or s.r.random() < 0.5) else 0)
                if getattr(s, 'screen_change', False):
                    w8(0x3c05420, 1); w8(0x3dc2fd8 + 0x38, 1)              # 0x9720e4: hide client 1 for the transition
                    s.screen_change = False
                call(0x966cf0, 1, stack=GUI_STACK); s.trace('begin(%d)' % u8(0x3c654e8))
                s.gui = 'draw'
            elif r < 0.4: s.gui = 'draw'
            elif r < 0.5: call(0x2b59ca, 0, s.r.choice([3, 11, 0]), s.r.choice([0xff, 0xbf, 0x9f, 0xfe]) if s.app == 1 else 0xbe, 0xd55af, stack=GUI_STACK)
            return
        if s.gui == 'draw':
            if r < 0.6:
                s.gpu_render(bool(s.pending_redraw)); s.rendered = True; s.trace('render full=%d' % bool(s.pending_redraw))
                if s.r.random() < 0.5: return
            # present
            w8(0x3c05428, 1)
            x = s.r.random()
            if x < 0.08: w8(0x3c0542e, 1)                                    # resync path (display-mode switch)
            elif x < 0.14: w8(0x3c05421, 1); w8(0x3dc2fd8, 1)                # re-point path 0x97239c -> SetGfxDisplaySource
            call(0x966d08, stack=GUI_STACK); s.trace('present')
            if s.pending_redraw and len(s.full_bufs) == 2:                  # both buffers redrawn for the new screen (buffer age 2)
                s.pending_redraw = 0; s.menu_grace = min(s.menu_grace, s.fwn + 1)
            s.rendered = False
            s.fwn += 1; s.gui = 'idle'
            if s.app_sched and s.app_sched[0][0] <= s.fwn:
                s.set_app(s.app_sched.pop(0)[1])
    # ---- NOVA model ----
    def own_begin(s):
        s.hist.append('own@%d' % s.now)
        s.S0 = visible(); s.phase = 'own'; s.closing_seen_fw = False; s.hud_seen = False
    def nova_band(s, buf):
        y0 = s.band * 48
        if s.peek and y0 < 384: write_rows(buf, y0, y0 + 48, tag_nova(s.nn, 0xEE), hole=False)   # peek: NOVA's transparent pixels (live view)
        else: write_rows(buf, y0, y0 + 48, tag_nova(s.nn, s.band), hole=False)
        s.band += 1
        if s.band == 10: s.band = 0; s.nn += 1; return True
        return False
    def nova_step(s):
        if s.dead:                                                          # NOVA's task is gone: only the key-task watchdog runs
            if s.now - s.dead_t > 1500 and not s.dead_wd:
                s.dead_wd = True
                if IMPL == 'new': T('t_dead')
                else: T('t_hold', 0); T('t_menu_frame', 0, 0)
            return
        if s.nova_open and s.phase == 'own' and s.r.random() < 0.01:
            s.hist.append('dead@%d' % s.now); s.dead = True; s.dead_t = s.now; s.nova_open = False; s.phase = 'closing'; return
        if s.nova_open and s.phase == 'own' and s.r.random() < 0.005 and IMPL == 'new':   # warm restart: nova_entry runs again
            s.hist.append('reset@%d' % s.now); s.nova_open = False; s.phase = 'closing'; T('t_reset'); return
        if IMPL == 'new': return s.nova_step_new()
        return s.nova_step_old()
    # new fw.c
    def nova_step_new(s):
        T('t_poll')
        if s.handover and s.handover['state'] == 'native' and s.app == 1 and s.fwn > s.handover['back_at']:
            s.handover = None; s.open_new(); return
        if not s.nova_open:
            if s.handover: return
            if s.r.random() < 0.15: s.open_new()
            else: T('t_tick')
            return
        f = T('t_front')
        if f == 0:
            if T('t_own') == 1: s.own_begin()
            return
        if s.r.random() < 0.1 and s.band == 0:                              # close or hand-over
            s.nova_open = False
            if s.r.random() < 0.3:
                s.hist.append('handover@%d' % s.now); T('t_release', 2, s.app); s.handover = {'state': 'native', 'back_at': s.fwn + s.r.randint(6, 14)}
                s.app_sched = [(s.fwn + s.r.randint(1, 3), 5), (s.handover['back_at'], 1)]
            else:
                s.hist.append('close@%d' % s.now); T('t_release', 1, s.app); s.pending_redraw = True              # + FW_REDRAW
            s.phase = 'closing'
            return
        if s.band == 0 and s.r.random() < 0.15: s.peek = not s.peek
        s.nova_band(OSD.index(f))
    def open_new(s):
        s.nova_open = True; s.band = 0; s.peek = False
        if T('t_own') == 1: s.own_begin()
    # old fw.c (base): backdrop + hold + gate + menu-frame copy
    def old_front(s): return OSD.index(buf_of(front_h(u16(SURF + 0xe))))
    def nova_step_old(s):
        o = s.old
        if s.handover and s.handover['state'] == 'native' and s.app == 1 and s.fwn > s.handover['back_at']:
            s.handover = None; s.open_old(); return
        if not s.nova_open:
            if o['closing'] and ((s.app == 1) or s.now - o['close_t'] >= 1500 or s.handover):
                o['closing'] = False; T('t_hold', 0); o['hold'] = False
            if s.handover or o['closing']: return
            if s.r.random() < 0.15: s.open_old()
            else: T('t_tick')
            return
        if s.band == 0 and s.nn > 0:
            # backdrop: MENU for the camera once NOVA's first frame is up; hold once the camera menu has been up 500 ms
            if s.app == 1 and not o['bd_ours'] and not s.peek: o['bd_ours'] = True; s.app_sched = [(s.fwn + s.r.randint(2, 5), 2)]
            if s.app == 1: o['app_t'] = s.now
            if s.app != 1 and s.now - o['app_t'] >= 500 and not o['hold']: T('t_hold', 1); o['hold'] = True
            if s.r.random() < 0.1:                                          # close / hand-over
                s.nova_open = False; T('t_hold', 1); o['hold'] = True
                for b in (0, 1): write_rows(b, 0, HH, 0, hole=False)
                T('t_menu_frame', 0, 0); o['closing'] = True; o['close_t'] = s.now; s.phase = 'closing'
                if s.r.random() < 0.3:
                    s.handover = {'state': 'native', 'back_at': s.fwn + s.r.randint(6, 14)}
                    s.app_sched = [(s.fwn + s.r.randint(1, 3), 5), (s.handover['back_at'], 1)]
                elif o['bd_ours']: s.app_sched = [(s.fwn + s.r.randint(2, 6), 1)]      # half-press leaves the camera menu
                o['bd_ours'] = False
                return
            if s.band == 0 and s.r.random() < 0.15: s.peek = not s.peek
        if s.band == 0: T('t_gate', 1)
        done = s.nova_band(s.old_front())
        if done: T('t_gate', 0)
    def open_old(s):
        s.nova_open = True; s.band = 0; s.peek = False; s.nn_open = s.nn
        T('t_menu_frame', 1, 1); s.own_begin()
    # ---- driver ----
    def trace(s, what):
        if os.environ.get('TRACE'): print('    t=%d fwn=%d %-28s idx=%d shadow=%#x b0=%#x b1=%#x app=%d phase=%s st=%d pend=%s' % (s.now, s.fwn, what, u16(SURF + 0xe), u32(SHADOW), u32(OSD[0] + 4000*4), u32(OSD[1] + 4000*4), s.app, s.phase, u32(SYM['disp_state_v']) if 'disp_state_v' in SYM else -1, s.pending_redraw))
    def step(s):
        s.now += 9; w32(SYM['test_now'], s.now)
        x = s.r.random()
        if x < 0.5: s.gui_step()
        elif x < 0.92: s.nova_step()
        elif s.phase == 'stock' and s.app == 1 and not s.nova_open and not s.handover and x < 0.93:
            s.user_menu = True; s.set_app(2)                                 # the user opens the camera menu himself
        elif s.user_menu and s.phase == 'stock' and not s.nova_open and not s.handover and not s.dead and x < 0.95: s.user_menu = False; s.menu_grace = 1 << 30; s.set_app(1)   # until its next frames the menu is still the firmware's last picture
        s.check('step')

rnd = random.Random(SEED); tot = {}; nev = 0; fails = 0; firsts = []; AGG = {}
ONLY = int(os.environ['TRIAL']) if os.environ.get('TRIAL') else None
for t in range(TRIALS):
    tseed = rnd.getrandbits(32)
    if ONLY is not None and t != ONLY: continue
    reset_trial()
    sim = Sim(random.Random(tseed))
    check_cb[0] = sim.check
    try:
        for i in range(STEPS): sim.step()
    except UcError as e:
        print('EMU ERROR trial %d: %s pc %#x lr %#x' % (t, e, R(UC_ARM_REG_PC), R(UC_ARM_REG_LR))); raise
    check_cb[0] = None
    nev += sim.events
    if IMPL == 'new':                                                       # the implementation's own counters, summed over trials
        w = struct.unpack('<51I', mu.mem_read(T('t_disp_stats'), 51 * 4))
        for k, v in (('owns', w[5]), ('releases', w[6]), ('timeouts', w[7]), ('dead', w[8]), ('suppressed', sum(w[19:26])), ('real', sum(w[26:33])), ('vis_masked', w[35]), ('src_pinned', w[39] + w[40]), ('open_mismatch', w[43]), ('violations', w[46])):
            AGG[k] = AGG.get(k, 0) + v
    for k, v in sim.viol.items(): tot[k] = tot.get(k, 0) + v
    if sim.viol: fails += 1; firsts.append((t, sim.first_viol))
print('impl=%s trials=%d steps/trial=%d seed=%d  checked scan-out states: %d  (swaps %d, visibility applies %d, source writes %d)'
      % (IMPL, TRIALS, STEPS, SEED, nev, CNT['swap'], CNT['vis'], CNT['src']))
print('trials with violations: %d / %d' % (fails, TRIALS))
for k in sorted(tot): print('  %-34s %d' % (k, tot[k]))
for t, f in firsts[:8]: print('  first in trial %d: %s' % (t, f))
if BYSITE:
    print('violations raised at the moment of a swap, by swap call site:')
    for (k, site), n in sorted(BYSITE.items()): print('  %-34s %-34s %d' % (k, site, n))
if IMPL == 'new':
    a = T('t_disp_stats'); w = struct.unpack('<%dI' % 51, mu.mem_read(a, 51 * 4))
    print('disp_stats of the last trial: owns %d releases %d timeouts %d dead %d calls %s suppressed %s real %s vis masked %d violations %d' % (w[5], w[6], w[7], w[8], w[12:19], w[19:26], w[26:33], w[35], w[46]))
if AGG: print('disp counters summed over all trials:', AGG)
ok = fails == 0 and AGG.get('violations', 0) == 0
print('RESULT', 'PASS' if ok else 'FAIL')
sys.exit(0 if ok else 1)
