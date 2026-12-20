#!/usr/bin/env python3
"""port13: firmware-identity tests in the emulator (independent small harness, no RAM dumps needed).

A. NOVA built for v1.2 / v1.3 (NOVA.BIN and the SD payload) started on a v1.2 / v1.3 firmware image: all 8 combinations.
   Matching build: nova_entry creates NOVA's task, the task waits for the camera (stage WAIT), firmware id recorded.
   Wrong build:    stage NB_WRONGFW (10), the inert task runs; in both cases NOT ONE firmware instruction is executed
                   except the kernel calls acre_tsk / sys_ticks / dly_tsk (byte-identical in both versions), and nothing
                   is written to the firmware code (program, postboot1/2/5).
   Unknown firmware (one id word changed): inert as well.
B. Card dispatcher (out/card/GX80LDR.BIN): on v1.2 it loads a:\\NOVA12.BIN, on v1.3 a:\\NOVA13.BIN with that firmware's
   own fs_open/fs_read/fs_close, checks the GXLD magic, calls the payload entry; the started NOVA identifies its firmware
   and waits (stage WAIT). Missing file -> returns -201, nothing called. Unknown firmware -> -199, no file opened.
   File that is not a payload -> -203, entry not called. Card re-inserted while NOVA runs: dispatcher copied over the
   first bytes of the running payload; b20 sees the live journal, loads nothing, returns 1 (task alive), and the
   payload beyond the dispatcher stays intact.
usage (from mod/): ../.venv/bin/python test/fw/emu_fwcheck.py"""
import os, sys, struct, re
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

HERE = os.path.dirname(os.path.abspath(__file__)); MOD = os.path.abspath(HERE + '/../..')
G = _find_root(MOD); FREE = _free_ram_start(MOD)
ok = True; cnt = [0, 0]
def check(what, cond):
    global ok; print(('PASS ' if cond else 'FAIL ') + what, flush=True); ok &= bool(cond); cnt[0 if cond else 1] += 1
IMG = {v: {'program': open(f'{G}/decrypted_v{v}/program.plaintext.bin', 'rb').read(),
           'pb': [(b, open(f'{G}/decrypted_v{v}/{n}.plaintext.bin', 'rb').read()) for n, b in (('postboot1', 0x920000), ('postboot2', 0xd20000), ('postboot5', 0x1360000))]}
       for v in ('12', '13')}
KERNEL = {0x2cc70: 'acre_tsk', 0x325e8: 'sys_ticks', 0x2e53c: 'dly_tsk'}
FS = {'12': (0x31777c, 0x317888, 0x31787a), '13': (0x317850, 0x31795c, 0x31794e)}
def syms(path):
    s = {}
    for l in open(path):
        p = l.split()
        if len(p) == 3: s.setdefault(p[2], int(p[0], 16))
    return s

class Machine:
    def __init__(self, fw, files=None, patch_id=False):
        self.fw = fw; self.files = files or {}; self.calls = []; self.viol = []; self.code_writes = []; self.tasks = []
        self.ticks = 1000; self.dly = 0; self.dly_stop = 0; self.fsh = {}; self.opened = []
        mu = self.mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB); mu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        mu.mem_map(0, 0x8000000)                                     # DRAM (zero = camera not ready, no key held)
        mu.mem_map(0x30000000, 0x200000)                             # harness stacks
        mu.mem_map(0xfff00000, 0x1000)                               # return trap
        P = IMG[fw]['program']; mu.mem_write(0x20000, P)
        for b, d in IMG[fw]['pb']: mu.mem_write(b, d)
        if patch_id: mu.mem_write(0xa0080, b'\0\0\0\0')               # neither v1.2 nor v1.3
        self.fsset = {a: i for i, a in enumerate(FS[fw])}
        for lo, hi in ((0x20000, FREE), (0x920000, 0x1600000)):     # firmware code (NOVA/free RAM starts at FREE)
            mu.hook_add(UC_HOOK_CODE, self.code, begin=lo, end=hi - 1)
            mu.hook_add(UC_HOOK_MEM_WRITE, self.wr, begin=lo, end=hi - 1)
        mu.hook_add(UC_HOOK_CODE, self.trap, begin=0xfff00000, end=0xfff00fff)
    def R(self, r): return self.mu.reg_read(r)
    def ret(self, v=0):
        self.mu.reg_write(UC_ARM_REG_R0, v & 0xffffffff); self.mu.reg_write(UC_ARM_REG_PC, self.R(UC_ARM_REG_LR))
    def code(self, uc, a, size, _):
        if 0x3c000 <= a < 0x40000: return                             # NOVA-own low RAM (not used here)
        if a in KERNEL:
            n = KERNEL[a]; self.calls.append(n)
            if n == 'sys_ticks': self.ticks += 10; return self.ret(self.ticks)
            if n == 'dly_tsk':
                self.dly += 1; self.ticks += self.R(UC_ARM_REG_R0)
                if self.dly_stop and self.dly >= self.dly_stop: uc.emu_stop()
                return self.ret(0)
            if n == 'acre_tsk':
                pk = self.R(UC_ARM_REG_R0); t = struct.unpack('<6I', uc.mem_read(pk, 24)); tid = 30 + len(self.tasks)
                self.tasks.append((tid, t[2], t[1], t[5], t[4]))
                tcb = 0x01d004b4 + (tid - 1) * 0x144; uc.mem_write(tcb, struct.pack('<I', 0x54485244)); uc.mem_write(tcb + 0xd8, struct.pack('<I', t[2]))
                return self.ret(tid)
        if a in self.fsset:
            i = self.fsset[a]; self.calls.append(('fs_open', 'fs_read', 'fs_close')[i])
            f = self.R(UC_ARM_REG_R0)
            if i == 0:
                p = bytes(uc.mem_read(self.R(UC_ARM_REG_R1), 64)).split(b'\0')[0].decode(); self.opened.append(p)
                if p not in self.files: return self.ret(0x80000002)
                self.fsh[f] = [self.files[p], 0]; return self.ret(0)
            if i == 1:
                d, pos = self.fsh[f]; n = min(self.R(UC_ARM_REG_R2), len(d) - pos)
                dst = self.R(UC_ARM_REG_R1); uc.mem_write(dst, d[pos:pos + n]); self.fsh[f][1] += n
                if n: uc.ctl_remove_cache(dst, dst + n)                      # code loaded by a hook: drop stale translations
                return self.ret(n)
            self.fsh.pop(f, None); return self.ret(0)
        self.viol.append(a); uc.emu_stop()                             # any other firmware instruction
    def wr(self, uc, acc, a, size, v, _):
        if not (0x3c000 <= a < 0x40000): self.code_writes.append(a)       # low RAM 0x3c000..0x40000 = loader / PC mailbox block (NOVA-own)
    def trap(self, uc, a, size, _): uc.emu_stop()
    def call(self, fn, *args, stack=0x30100000, max_ins=50_000_000):
        mu = self.mu
        for i, v in enumerate(args): mu.reg_write((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)[i], v)
        mu.reg_write(UC_ARM_REG_SP, stack); mu.reg_write(UC_ARM_REG_LR, 0xfff00001)
        try: mu.emu_start(fn | 1, 0xfff00000, count=max_ins)
        except UcError as e: self.viol.append(('UcError', str(e), hex(self.R(UC_ARM_REG_PC))))
        return self.R(UC_ARM_REG_R0)
    def run_task(self, n_dly=20):
        tid, fn, exinf, stk, sz = self.tasks[-1]; self.dly = 0; self.dly_stop = n_dly
        self.call(fn, exinf, stack=(stk + sz) & ~7)

def boot_rec(m, s): return struct.unpack('<13I', bytes(m.mu.mem_read(s['nova_boot'], 52)))

def start_nova(m, d, payload):
    f = d + ('/GX80LDR_nova.BIN' if payload else '/NOVA.BIN'); s = syms(d + ('/nova_payload.sym' if payload else '/nova.sym'))
    b = open(f, 'rb').read(); base = 0x800000 if payload else s['nova_entry']
    m.mu.mem_write(base, b)
    r = m.call(s['nova_entry'] & ~1)
    return r, s

OUT = {'12': MOD + '/out', '13': MOD + '/out/v13'}
for flavour in ('', '/test'):
    for payload in (False, True):
        for built in ('12', '13'):
            for fw in ('12', '13'):
                d = OUT[built] + flavour; tag = f"{'payload' if payload else 'NOVA.BIN'}{flavour or ' release'} built v1.{built[1]} on v1.{fw[1]}"
                if not os.path.exists(d + '/NOVA.BIN'): check(tag + ': build present', False); continue
                m = Machine(fw); r, s = start_nova(m, d, payload)
                b = boot_rec(m, s)
                match = built == fw
                check(f'{tag}: entry returns a task id ({r}), firmware identified as v1.{fw[1]} (flags {b[12]:#x})', 30 <= r < 40 and (b[12] >> 8) & 0xff == int(fw))
                m.run_task(20)
                b = boot_rec(m, s)
                extra = set(c for c in m.calls if c not in ('acre_tsk', 'sys_ticks', 'dly_tsk'))
                if match: check(f'{tag}: matching firmware -> task waits for the camera (stage {b[1]})', b[1] == 2 and m.dly >= 20)
                else: check(f'{tag}: wrong firmware -> stage NB_WRONGFW (stage {b[1]}, why {b[9]:#x}), inert task running', b[1] == 10 and b[9] == 0x46570000 | int(fw) and m.dly >= 20)
                check(f'{tag}: no firmware code executed except acre_tsk/sys_ticks/dly_tsk, nothing written to firmware code '
                      f'({len(m.viol)} violations {m.viol[:2]}, {len(m.code_writes)} code writes, other calls {extra})', not m.viol and not m.code_writes and not extra)
# unknown firmware
for built in ('12', '13'):
    m = Machine(built, patch_id=True); r, s = start_nova(m, OUT[built], True); m.run_task(10); b = boot_rec(m, s)
    check(f'payload built v1.{built[1]} on a firmware that is neither v1.2 nor v1.3: inert (stage {b[1]}, why {b[9]:#x}), no firmware code run',
          b[1] == 10 and b[9] == 0x46570000 and not m.viol and not m.code_writes)

# ---- B. card dispatcher
CARD = MOD + '/out/card'
if not os.path.exists(CARD + '/GX80LDR.BIN'):
    check('card dispatcher built (CARD=1 ./build.sh)', False)
else:
    D = open(CARD + '/GX80LDR.BIN', 'rb').read()
    F = {'a:\\NOVA12.BIN': open(CARD + '/NOVA12.BIN', 'rb').read(), 'a:\\NOVA13.BIN': open(CARD + '/NOVA13.BIN', 'rb').read()}
    check(f'dispatcher: {len(D)} bytes, GXLD header, fits in the 2 KiB the payloads reserve', D[:4] == b'GXLD' and len(D) <= 0x800)
    for name in F:
        s0 = syms(MOD + ('/out' if '12' in name else '/out/v13') + '/nova_payload.sym')
        check(f'{name}: payload code starts at {min(v for k, v in s0.items() if v >= 0x800000 and k not in ("nova_entry",) and not k.startswith("__")):#x} (>= 0x800800: first 2 KiB = header + nova_entry)',
              all(v >= 0x800800 for k, v in s0.items() if 0x800000 <= v < 0x900000 and k not in ('nova_entry', 'nova_is_payload') and v != s0['nova_entry']))
    for fw in ('12', '13'):
        want = f'a:\\NOVA{fw}.BIN'; s = syms(MOD + ('/out' if fw == '12' else '/out/v13') + '/nova_payload.sym')
        m = Machine(fw, files=F); m.mu.mem_write(0x800000, D); r = m.call(0x800008)
        lm = s['nova_loadmark'] - 0x800000
        def same_img(img): return img[:lm] == F[want][:lm] and img[lm + 4:] == F[want][lm + 4:]   # the load mark is cleared by nova_entry
        img = bytes(m.mu.mem_read(0x800000, len(F[want])))
        check(f'dispatcher on v1.{fw[1]}: opens {m.opened} with v1.{fw[1]} fs_* only, loads {want} ({len(F[want])} B) to 0x800000 intact, entry returns task id {r}',
              m.opened == [want] and same_img(img) and 30 <= r < 40 and not m.viol)
        b = boot_rec(m, s)
        check(f'dispatcher on v1.{fw[1]}: the started NOVA identified v1.{fw[1]} (flags {b[12]:#x}), stage ENTRY', (b[12] >> 8) & 0xff == int(fw) and b[1] == 1)
        m.run_task(10); b = boot_rec(m, s)
        check(f'dispatcher on v1.{fw[1]}: NOVA task waits for the camera (stage {b[1]}), no firmware code run but kernel + fs ({len(m.viol)} violations, {len(m.code_writes)} code writes)',
              b[1] == 2 and not m.viol and not m.code_writes)
        # card re-inserted while NOVA runs: loader copies the dispatcher over the running image; b20 sees the live
        # journal (uh_run) and loads nothing (emu_warm.py W5 checks the hooks/journal keep running NOVA intact)
        m.mu.mem_write(0x800000, D); m.mu.ctl_remove_cache(0x800000, 0x800000 + len(D)); m.opened = []; n_tasks = len(m.tasks); r2 = m.call(0x800008)
        img = bytes(m.mu.mem_read(0x800000, len(F[want]))); nD = len(D)
        check(f'dispatcher on v1.{fw[1]}, card re-inserted while NOVA runs: loads nothing ({m.opened}), entry returns 1 (task alive: {r2}), no second task, payload beyond dispatcher intact',
              r2 == 1 and len(m.tasks) == n_tasks and m.opened == [] and img[:nD] == D and img[nD:lm] == F[want][nD:lm] and img[lm + 4:] == F[want][lm + 4:] and not m.viol)
        # missing file
        m = Machine(fw, files={}); m.mu.mem_write(0x800000, D); r = m.call(0x800008)
        check(f'dispatcher on v1.{fw[1]} without {want}: returns {r - (1 << 32) if r >= 1 << 31 else r} (-201), no entry called, no task', r == (-201) & 0xffffffff and not m.tasks and not m.viol)
        # not a payload
        m = Machine(fw, files={want: b'\0' * 0x1000}); m.mu.mem_write(0x800000, D); r = m.call(0x800008)
        check(f'dispatcher on v1.{fw[1]}, {want} not a payload: returns -203, entry not called', r == (-203) & 0xffffffff and not m.tasks and not m.viol)
    for fw in ('12', '13'):
        m = Machine(fw, files=F, patch_id=True); m.mu.mem_write(0x800000, D); r = m.call(0x800008)
        check(f'dispatcher on an unknown firmware (based on v1.{fw[1]}): returns -199, no file opened, no firmware code run', r == (-199) & 0xffffffff and not m.opened and not m.viol and not m.calls)
print(f'emu_fwcheck: {cnt[0]} PASS, {cnt[1]} FAIL', flush=True)
sys.exit(0 if ok else 1)
