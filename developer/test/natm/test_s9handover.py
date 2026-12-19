#!/usr/bin/env python3
"""natm2 (20 Nov 2026) S9 hand-over re-open + stale value (bugs A/B, map/natmenu-fix.md §8). Machine setup copied from test_natcommit.py.
Original header:
natm (20 Nov 2026): native settings through natmenu on the REAL camera state sequence (map/natmenu-fix.md).

Reproduces the hardware failure of build b3 ("This function is not available" for every camera setting) and checks the fix.
Runs NOVA.BIN (natmenu.c) against the v1.2 image + live RAM dumps under Unicorn through emu.py's machine model; the firmware's
own code runs for: the menu open 0x2308ec (-> MenuRefreshStates 0x2152cc), the level-2 commit handlers, the level-1 row
handlers (hand-over), the menu-exit path 0x3cf4e4. natmenu's jobs run in the "UI task" exactly as on the camera: queued by
p_ui_call from NOVA's side, executed by nv_ui_recv (the hook at 0xa355c) when the UI loop comes round.

State sequence (what the camera did tonight, not what the dump holds):
  A. the camera's own menu is opened first (by the user, or by NOVA's "camera menu as backdrop" when NOVA's menu opens):
     0x2308ec(1) runs MenuRefreshStates -> live row states (Playback 2D/3D -> hidden). Only THEN does the S9 menu make its
     first natmenu call (s9_open -> nm_refresh). 26 commits across all five native tabs + refusals + hand-overs.
  B. firmware menu closed again (0x3cf4e4 -> plain shooting screen, app 1), language switched to Italian: commits again.

usage: test_natcommit.py [nova_out_dir]      (default: ../../out; b3 binary for the failing run: scratch/old)"""
import os, sys, json, struct
HERE = os.path.dirname(os.path.abspath(__file__)); MOD = os.path.abspath(HERE + '/../..'); G = os.path.abspath(MOD + '/..')
G = os.environ.get('GX80_ROOT', os.path.abspath(MOD + '/..'))
if len(sys.argv) > 1: os.environ['NOVA_OUT'] = os.path.abspath(sys.argv[1])
sys.argv = [sys.argv[0]]
sys.path.insert(0, MOD)
os.environ.setdefault('TMPDIR', G + '/tmp/night4/natm/scratch'); os.environ.setdefault('GX80_ROOT', G)
import emu as E
from unicorn import UcError

ok = True; npass = [0, 0]
def check(what, cond):
    global ok; print(('PASS ' if cond else 'FAIL ') + what, flush=True); ok &= bool(cond); npass[0 if cond else 1] += 1
SYM = E.SYM; call = E.call; s32 = E.s32; u8 = E.u8; u16 = E.u16; u32 = E.u32; w8 = E.w8; w32 = E.w32; rd = E.rd
APP = 0x01d6dbd4; GB = 0x01f5fd80
IX = json.load(open(G + '/tmp/eveMENU/natmenu_index.json'))
MODEL = json.load(open(G + '/tmp/eveMENU/menu_model.json'))['items']
NEW = 'nm_poll' in SYM
print('NOVA build:', os.environ.get('NOVA_OUT', MOD + '/out'), '(natm fix present)' if NEW else '(b3: no natm fix)')

# ---------------- machine: start NOVA, then the S9 environment of emu.py's s9_block (settings, pb2/pb5, strings, stubs)
r = call(E.BASE, 0); E.schedule(60); E.wait_ready()   # slim phase 2: NOVA initialises in its task once the camera is ready
check('NOVA entry creates its task (%d)' % r, r == 217)
D22 = open(G + '/dumps/gx80_mem_22m.bin', 'rb').read()
E.mu.mem_write(0x40000, D22[0x40000:0x55000]); E.w16(0x40426, 0); E.w16(0x40428, 0x102)
E.mu.mem_write(0xd20000, D22[0xd20000:0x1600000])
E._OVR.append(open(G + '/decrypted_v12/osdover.plaintext.bin', 'rb').read()); E.S9['on'] = True
w32(0x51dca68, 0xffffffff); call(0xa3c17c, 1); w8(0x3c64e70, 1)
for a in (0x2329d2, 0x3cf4e4):                     # emu.py stubs these two for its S9 block: run the real firmware here
    E.HOOKS.pop(a, None)
UISTACK = 0x30048000
def _ui_dly(): E.ticks[0] += max(1, E.R(E.UC_ARM_REG_R0)); E.ret(0)
UIK = {'on': False, 'slp': 0}
def _ui_slp():                                      # kernel sleep-until-wakeup 0x2f8ac (94 callers): i.Dynamic AUTO waits here for
    if UIK['on']: UIK['slp'] += 1; E.ret(0)         # the camera-control task's wake-up; no other task runs in this model -> woken at once
E.HOOKS[0x2f8ac] = _ui_slp; E.mu.hook_add(E.UC_HOOK_CODE, E.code, begin=0x2f8ac, end=0x2f8ac)
def ui_task():                                      # the UI loop comes round: nv_ui_recv runs the queued jobs (tmo 0)
    if rd(0xa355c, 4) == E.UI_ORIG: return
    h = E.HOOKS[0x2e53c]; E.HOOKS[0x2e53c] = _ui_dly   # a setter that sleeps (dly_tsk) just sleeps: the UI task is not NOVA's emulated task
    UIK['on'] = True
    try: call(SYM['nv_ui_recv'], 0x9e, 0x30050000, 0, stack=UISTACK)
    finally: E.HOOKS[0x2e53c] = h; UIK['on'] = False
def fw(fn, *a):                                     # a firmware routine run in the UI task's context
    return call(fn, *a, stack=UISTACK)
def nm(name, *a): return s32(call(SYM[name], *a))
def item_info(key):
    it = MODEL[key]; g = it.get('get') if isinstance(it.get('get'), dict) else None
    return it, (int(g['u_off'], 16) if g and g.get('u_off') else None)
def row_state(key, w=0): return nm('nm_available', IX[key], w)
def diag_last():
    n = u32(SYM['nm_diag'] + 4); e = SYM['nm_diag'] + 32 + 20 * ((n - 1) % 32)
    t, op, rs, item, val, app, fr, ex = struct.unpack('<IBBHHHIi', rd(e, 20)); return dict(op=op, reason=rs, item=item, value=val, app=app, fwret=fr, extra=ex)


# ---------------- key scans through NOVA's real key hook; the firmware screen is modelled at its input: a list screen
# (app not 1/2) that sees MENU/SET in the post-hook mask confirms and returns through its own menu_return 0x230a22 (real code)
K = E.K; FWSEEN = []
def scan(mask, n=1, ui=True):
    for _ in range(n):
        E.keys[0] = mask; call(SYM['key_tramp'], 0x01fc88bc, stack=0x30010000); out = u32(0x01fc88bc)
        app = u32(APP)
        if out & K['MENU'] and app not in (1, 2): FWSEEN.append((E.ticks[0], app, mask)); fw(0x230a22)
        E.schedule(10); E.nscan[0] += 1
        if ui: ui_task()
        if E.nscan[0] % 5 == 0: E.present()
def press(name, n=6): scan(K[name], n); scan(0, 4)
def misc(k): return s32(call(SYM['s9_test_misc'], k))
B = 0x30070200
def value_text(): call(SYM['s9_test_value'], B); return E.cstr(B)
w32(SYM['s9_enabled'], 1)
print('open combo', s32(u32(SYM['cfg'] + 4 * E.CFG.index('open_combo'))), '(0 = hold MENU)')
scan(0, 20)
# ---- open the S9 menu with a short MENU, go to Language (Setup, a firmware list screen = app 29)
scan(K['MENU'], 8); scan(0, 30)
check('S9 open by a short MENU (open %d)' % misc(9), misc(9) == 1)
LANG = IX['M:0x0a3']; r = s32(call(SYM['s9_test_find_nat'], LANG)); scan(0, 3)
press('MENU'); scan(0, 10); a1 = u32(APP)
check('A1: SET on Language hands over: firmware list screen app %d, native item %d' % (a1, misc(0)), a1 == 29 and misc(0) == LANG)
# user confirms in the firmware screen with SET (short press)
n0 = len(FWSEEN); press('MENU'); scan(0, 40); a2 = u32(APP)
check('A2: SET in the firmware screen confirms (seen by the firmware %d time(s)), back in the S9 menu (app %d, S9 open %d, native %d)' % (len(FWSEEN) - n0, a2, misc(9), misc(0)),
      len(FWSEEN) - n0 >= 1 and a2 == 1 and misc(9) == 1 and misc(0) == -1)
# SET on Language again: the screen must stay until the user acts
call(SYM['s9_test_find_nat'], LANG); scan(0, 3); n1 = len(FWSEEN)
press('MENU'); a3 = u32(APP); scan(0, 50); a4 = u32(APP)
check('A3: second hand-over: screen opens (app %d) and is still up 500 ms later without input (app %d, native %d, firmware saw MENU %d time(s): %s)' % (a3, a4, misc(0), len(FWSEEN) - n1, FWSEEN[n1:]),
      a3 == 29 and a4 == 29 and misc(0) == LANG and len(FWSEEN) == n1)
press('MENU'); scan(0, 40)
check('A4: and SET still confirms it at once (app %d, S9 open %d)' % (u32(APP), misc(9)), u32(APP) == 1 and misc(9) == 1)
# ---- B: a commit whose UI-task job runs late (after 200 ms): the row must show the new value as soon as it is chosen / done
FM = IX['M:0x030']; call(SYM['s9_test_find_nat'], FM); scan(0, 3); v0 = s32(call(SYM['nm_get'], FM)); t0 = value_text()
press('MENU')
for _ in range(10):
    if misc(8) == 3: break
    press('DOWN')
scan(K['MENU'], 6, ui=False); scan(0, 4, ui=False); tsel = value_text()
scan(0, 20, ui=False); tlate = value_text(); g_before = s32(call(SYM['nm_get'], FM))
ui_task(); scan(0, 10); tdone = value_text(); g1 = s32(call(SYM['nm_get'], FM))
scan(0, 60); tlast = value_text()
check('B: Focus Mode AFS -> MF with the UI job 200 ms late: shown "%s" -> at choice "%s", before the job "%s" (nm_get %d), 100 ms after the job "%s" (nm_get %d), later "%s"' % (t0, tsel, tlate, g_before, tdone, g1, tlast),
      g_before == v0 and g1 == 3 and tsel == tdone == tlast and tdone != t0)
# B2: a refused value in the job is corrected: force a mismatch by blocking the l2 handler, then check the optimistic
# value is shown at once and the real value comes back after nm_poll reports NM_R_NOTAKE.
call(SYM['s9_test_find_nat'], FM); scan(0, 3); t_rest = value_text(); v_cur = s32(call(SYM['nm_get'], FM))
press('MENU'); scan(0, 3); alt = -1
for _ in range(10):
    c = misc(8)
    if c >= 0 and c != v_cur: alt = c; break
    press('UP')
NOOP = 0x231660; _prev_hook = E.HOOKS.get(NOOP)
def _noop_l2(): E.ret(0)
E.HOOKS[NOOP] = _noop_l2; E.mu.hook_add(E.UC_HOOK_CODE, E.code, begin=NOOP, end=NOOP)
scan(K['MENU'], 6, ui=False); scan(0, 4, ui=False); t_opt = value_text(); g_before2 = s32(call(SYM['nm_get'], FM))
ui_task()
if _prev_hook is None: E.HOOKS.pop(NOOP, None)
else: E.HOOKS[NOOP] = _prev_hook
scan(0, 10); t_fixed = value_text(); g_after2 = s32(call(SYM['nm_get'], FM)); reason2 = s32(call(SYM['nm_last_reason']))
check('B2: refused job: optimistic "%s" (real "%s"), then corrected to "%s" with reason %d' % (t_opt, t_rest, t_fixed, reason2),
      alt >= 0 and g_before2 == v_cur and g_after2 == v_cur and t_opt != t_rest and t_fixed == t_rest and reason2 == 20)
print('%d passed, %d failed' % tuple(npass)); print('ALL PASS' if ok else 'SOME FAILED'); sys.exit(0 if ok else 1)
