#!/usr/bin/env python3
"""static_checks.py MOD_DIR OUT_DIR -- emulator-independent cross-checks of NOVA's firmware dependencies, v1.2 vs v1.3.

(a) every patch site / hook: containing function disassembled in both versions and compared instruction by instruction
    modulo relocation (branch targets and pc-relative literals must map through fwreloc, everything else identical);
    the displaced instruction(s) classified (pc-relative or not); 64-byte cache-line containment of the patched bytes in
    v1.2 and v1.3; branch distance from the v1.3 site to NOVA (Thumb-2 BL/B.W reach +-16 MiB).
(b) every called function: same comparison over the whole function (prologue, argument registers, callee set).
(c) every RAM global: literal references in v1.2 and v1.3 code naming it (or the nearest base it is reached from), the
    relocation evidence, and for the shifted .data window each global with its evidence.
(d) every table (program data): bytes identical after relocation over the table's neighbourhood.
(e) instruction encodings NOVA writes at run time: the instruction NOVA replaces at the v1.3 site has the same form.
(h) memory map: v1.3 code / data references into NOVA's regions.
(i) the functions v1.3 changed and their distance to NOVA's dependencies.
Writes OUT_DIR/static_checks.md (+ .tsv per check)."""
import os, sys, struct, collections, bisect, re
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import numpy as np, capstone
from capstone.arm_const import ARM_OP_IMM, ARM_OP_REG, ARM_REG_PC
import extract_addrs as X
from fwreloc import Reloc, BASE, CODE_END, thumb_bl
R = Reloc()
mod, out = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2]); os.makedirs(out, exist_ok=True)
rows, texts, files = X.collect(mod)
enc = X.find_encodings([r for r in rows if not r['file'].endswith('.py')], texts, R)
SRC = [r for r in rows if not r['file'].endswith('.py') and not r['file'].startswith(('test/', 'host/', 'tools/'))]
A = collections.defaultdict(lambda: dict(kinds=set(), users=set()))
for r in SRC:
    if r['kind'].startswith('addr:'):
        k = r['value'] & ~1 if r['region'].startswith(('program', 'postboot')) else r['value']
        A[k]['kinds'].add(r['kind'][5:]); A[k]['users'].add(r['file'].split('/')[-1])
mdT = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB); mdT.detail = True
mdA = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_ARM); mdA.detail = True
F12 = R.F12; fmap = R.fmap; F12SET = set(F12)
PB = {0x920000: 'postboot1', 0xd20000: 'postboot2', 0x1360000: 'postboot5'}
def img(v, a):
    a &= ~1
    if BASE <= a < 0x920000: return (R.img12 if v == 12 else R.img13), BASE
    for b, (p12, p13) in R.imgpb.items():
        if b <= a < b + len(p12): return (p12 if v == 12 else p13), b
    return None, None
def rd32(v, a):
    b, base = img(v, a)
    return struct.unpack_from('<I', b, a - base)[0] if b is not None and 0 <= a - base <= len(b) - 4 else None
def is_arm_fn(v, a):
    w = rd32(v, a); return w is not None and (w & 0xffff0000) == 0xe92d0000
def func_bounds(a):
    """v1.2 function containing a (program: BL-target list; postboot: scan back to a push, forward 0x200)"""
    if BASE <= a < CODE_END:
        i = bisect.bisect_right(F12, a - BASE) - 1
        if i >= 0:
            s = F12[i] + BASE; e = (F12[i + 1] + BASE) if i + 1 < len(F12) else s + 0x200
            if a < e: return s, min(e, s + 0x1000)
        return a - 0x40, a + 0x40
    b, base = img(12, a)
    o = a - base
    for k in range(o & ~1, max(0, o - 0x800), -2):
        hw = b[k] | b[k + 1] << 8
        if (hw & 0xfe00) == 0xb400 or hw == 0xe92d: return k + base, min(a + 0x200, k + base + 0x1000)
    return a - 0x40, a + 0x40
def mapped(x):
    r = R.reloc(x); return r['new'] if r['conf'] == 'high' else None
BR = re.compile(r'^(bl|blx|b|b\.w|cbz|cbnz|b(eq|ne|cs|cc|hs|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)(\.w)?)$')
def tgt(ins):
    if not BR.match(ins.mnemonic): return None
    m = re.search(r'#(0x[0-9a-f]+)$', ins.op_str); return int(m.group(1), 16) if m else None
def imm_op(ins, idx):
    try:
        op = ins.operands[idx]
        return int(op.imm) if op.type == ARM_OP_IMM else None
    except (IndexError, AttributeError):
        return None


def pc_base(ins, arm):
    return (ins.address + (8 if arm else 4)) & ~3


def is_pc_add(ins):
    try:
        return (ins.mnemonic.startswith('add') and len(ins.operands) >= 2 and
                ins.operands[1].type == ARM_OP_REG and ins.operands[1].reg == ARM_REG_PC)
    except AttributeError:
        return False


def reloc_value_ok(v12, v13):
    if v12 == v13: return True
    if R.region(v12) in (None, 'mmio', 'nova_own'): return False
    m = mapped(v12)
    return m is not None and m == v13


def norm_compare(s12, s13, n, arm=False):
    """compare n bytes of code at v1.2 s12 and v1.3 s13: returns (insns, mismatches list)"""
    b12, o12 = img(12, s12); b13, o13 = img(13, s13)
    md = mdA if arm else mdT
    I12 = list(md.disasm(b12[s12 - o12:s12 - o12 + n], s12)); I13 = list(md.disasm(b13[s13 - o13:s13 - o13 + n + 8], s13))
    mism = []; k = 0; pending_movw = {}
    for i, j in zip(I12, I13):
        k += 1
        if i.size != j.size or i.mnemonic != j.mnemonic: mism.append(f'{i.address:#x}: {i.mnemonic} {i.op_str} / {j.mnemonic} {j.op_str}'); continue
        if i.mnemonic in ('movw', 'movt'):
            r12 = i.op_str.split(',')[0].strip(); r13 = j.op_str.split(',')[0].strip()
            im12, im13 = imm_op(i, 1), imm_op(j, 1)
            if r12 != r13 or im12 is None or im13 is None:
                mism.append(f'{i.address:#x}: {i.mnemonic} {i.op_str} / {j.mnemonic} {j.op_str}'); continue
            if i.mnemonic == 'movw':
                pending_movw[r12] = (im12, im13, i.address); continue
            lo = pending_movw.pop(r12, None)
            if lo is None:
                if im12 != im13: mism.append(f'{i.address:#x}: {i.mnemonic} target value {im12:#06x} -> {im13:#06x} (expected unknown: no movw in range)')
                continue
            v12 = (im12 << 16) | lo[0]; v13 = (im13 << 16) | lo[1]
            if reloc_value_ok(v12, v13): continue
            m = mapped(v12) if R.region(v12) not in (None, 'mmio', 'nova_own') else None
            mism.append(f'{i.address:#x}: movw/movt target value {v12:#x} -> {v13:#x} (expected {m and hex(m)})'); continue
        if i.bytes == j.bytes:
            if tgt(i) is not None and i.mnemonic in ('bl', 'blx') and ((tgt(i) - BASE) in F12SET):
                # same encoding, same relative offset, call to a known v1.2 function start: callee must have moved like the caller
                t12 = tgt(i); t13 = tgt(j)
                m = mapped(t12)
                if m is not None and (m & ~1) != (t13 & ~1) and not (s12 <= t12 < s12 + n): mism.append(f'{i.address:#x}: {i.mnemonic} target {t12:#x} -> {t13:#x}, expected {m:#x}')
            continue
        if '[pc' in i.op_str and i.mnemonic.startswith('ldr'):
            def lit(ins, v):
                try: imm = int(ins.op_str.split('#')[-1].rstrip(']'), 0)
                except ValueError: return None
                if '-' in ins.op_str.split('#')[-1]: imm = -abs(imm)
                pa = ((ins.address + (8 if arm else 4)) & ~3) + imm; return rd32(v, pa)
            l12, l13 = lit(i, 12), lit(j, 13)
            if l12 is None or l13 is None: mism.append(f'{i.address:#x}: literal unreadable'); continue
            if l12 == l13: continue
            m = mapped(l12) if R.region(l12) not in (None, 'mmio', 'nova_own') else None
            if m is not None and m == l13: continue
            mism.append(f'{i.address:#x}: {i.mnemonic} literal {l12:#x} -> {l13:#x}'); continue
        if tgt(i) is not None and tgt(j) is not None:
            t12 = tgt(i); t13 = tgt(j)
            if s12 <= t12 < s12 + n and t13 - s13 == t12 - s12: continue          # internal branch
            m = mapped(t12)
            if m is not None and (m & ~1) == (t13 & ~1): continue
            mism.append(f'{i.address:#x}: {i.mnemonic} {t12:#x} -> {t13:#x} (expected {m and hex(m)})'); continue
        if i.mnemonic == 'adr':
            im12, im13 = imm_op(i, 1), imm_op(j, 1)
            if im12 is not None and im13 is not None:
                t12 = pc_base(i, arm) + im12; t13 = pc_base(j, arm) + im13
                if reloc_value_ok(t12, t13): continue
                m = mapped(t12) if R.region(t12) not in (None, 'mmio', 'nova_own') else None
                mism.append(f'{i.address:#x}: adr target {t12:#x} -> {t13:#x} (expected {m and hex(m)})'); continue
            mism.append(f'{i.address:#x}: adr {i.op_str} / {j.op_str} (expected readable operands)'); continue
        if is_pc_add(i) and is_pc_add(j):
            im12, im13 = imm_op(i, 2), imm_op(j, 2)
            if im12 is not None and im13 is not None:
                t12 = pc_base(i, arm) + im12; t13 = pc_base(j, arm) + im13
                if reloc_value_ok(t12, t13): continue
                m = mapped(t12) if R.region(t12) not in (None, 'mmio', 'nova_own') else None
                mism.append(f'{i.address:#x}: {i.mnemonic} pc target {t12:#x} -> {t13:#x} (expected {m and hex(m)})'); continue
            if i.op_str == j.op_str: continue
            mism.append(f'{i.address:#x}: {i.mnemonic} {i.op_str} / {j.mnemonic} {j.op_str} (expected same operands)'); continue
        mism.append(f'{i.address:#x}: {i.mnemonic} {i.op_str} / {j.mnemonic} {j.op_str}')
    for rd, (a, b, addr) in pending_movw.items():
        if a != b: mism.append(f'{addr:#x}: movw target value {a:#x} -> {b:#x} (expected unknown: no movt in range)')
    # byte-level accounting (fwreloc): every differing byte explained as a relocation -> instruction-level noise from
    # literal pools / jump tables decoded as code is not a difference, but a failed value check always counts
    if BASE <= s12 < CODE_END and s12 - BASE + n <= R.END:
        o0, o1 = s12 - BASE, s12 - BASE + n
        realb = [hex(BASE + x) for x in np.nonzero(R.real[o0:o1])[0]]; gapb = int((~R.mapped[o0:o1]).sum())
        hard = [m for m in mism if 'target' in m and 'expected' in m]
        if not realb and not gapb: return len(I12), hard
        return len(I12), hard + [f'changed bytes {realb[:4]} gap {gapb} B'] + mism[:2]
    if len(I12) < n // 4: mism = [m for m in mism] + [f'(disassembly stopped at data after {len(I12)} insns)']
    b12, o12 = img(12, s12); b13, o13 = img(13, s13)
    if b12[s12 - o12:s12 - o12 + n] == b13[s13 - o13:s13 - o13 + n]: return len(I12), []   # postboot: byte-identical
    return len(I12), mism

lines = ['# Static cross-checks NOVA v1.2 -> v1.3 (port13/static_checks.py)', '']
def table(title, head, rowsT, note=''):
    lines.append(f'## {title}'); lines.append('')
    if note: lines.append(note); lines.append('')
    lines.append('| ' + ' | '.join(head) + ' |'); lines.append('|' + '---|' * len(head))
    for r in rowsT: lines.append('| ' + ' | '.join(str(x) for x in r) + ' |')
    lines.append('')
    with open(out + '/' + re.sub(r'\W+', '_', title.lower()).strip('_')[:40] + '.tsv', 'w') as f:
        f.write('\t'.join(head) + '\n'); [f.write('\t'.join(str(x) for x in r) + '\n') for r in rowsT]

# patch lengths from the encodings / tables (default 4)
plen = collections.defaultdict(lambda: 4)
for e in enc:
    if e['width'] == 'bytes': plen[e['site'] & ~1] = max(plen[e['site'] & ~1], len(e['value']) // 2) if len(e['value']) // 2 <= 8 else plen[e['site'] & ~1]
NOVA_LO, NOVA_HI = 0x800000, 0x910000
# ---------------- (a) patch sites
ra = []; bad_a = 0
for a in sorted(k for k, d in A.items() if 'patch' in d['kinds'] and R.region(k) in ('program_code', 'program_data', 'postboot1', 'postboot2', 'postboot5')):
    new = mapped(a)
    if new is None: ra.append((hex(a), '-', 'NOT RELOCATED', '', '', '', '', '')); bad_a += 1; continue
    n = plen[a]
    if R.region(a) == 'program_data':
        same = R.bytes12(a, 32) == R.bytes13(new, 32)
        ra.append((hex(a), hex(new), 'data', 'n/a', 'bytes identical' if same else 'bytes differ (relocated pointer)', f'{(a & 63) + n <= 64}/{(new & 63) + n <= 64}', '', ','.join(sorted(A[a]['users'])))); continue
    s, e = func_bounds(a); arm = is_arm_fn(12, s)
    sn = mapped(s) if BASE <= s < 0x920000 else s
    if sn is None: sn = s + (new - a)
    ni, mm = norm_compare(s, sn, e - s, arm)
    b12, o12 = img(12, a); i0 = next((md for md in (mdA if arm else mdT).disasm(b12[a - o12:a - o12 + 8], a)), None)
    disp = f'{i0.mnemonic} {i0.op_str}' if i0 else '?'
    pcrel = 'pc-relative' if i0 and (i0.mnemonic in ('bl', 'blx', 'b', 'b.w', 'adr', 'cbz', 'cbnz') or '[pc' in i0.op_str) else 'position-independent'
    cl = f'{(a & 63) + n <= 64}/{(new & 63) + n <= 64}'
    reach = max(abs(new - NOVA_LO), abs(NOVA_HI - new)) < (1 << 24)
    if mm: bad_a += 1
    ra.append((hex(a), hex(new), f'fn {s:#x}..{e:#x}: {ni} insns, {len(mm)} differences' + (f' ({mm[0]})' if mm else ''), disp + f' [{pcrel}]',
               'BL/B.W reach ok' if reach else 'OUT OF RANGE', cl, n, ','.join(sorted(A[a]['users']))))
table('(a) Patch sites and hooks', ['v1.2', 'v1.3', 'containing function v1.2 vs v1.3 (modulo relocation)', 'displaced instruction (v1.2)', 'branch to NOVA', 'patched bytes in one 64-B line v1.2/v1.3', 'bytes', 'users'], ra,
      f'{len(ra)} sites; {bad_a} with differences or not relocated.')
# ---------------- (b) called functions
rb = []; bad_b = 0; cats = collections.Counter()
for a in sorted(k for k, d in A.items() if ('call' in d['kinds'] or 'fninfo' in d['kinds']) and R.region(k) in ('program_code', 'postboot1', 'postboot2', 'postboot5')):
    new = mapped(a)
    if new is None: rb.append((hex(a), '-', 'NOT RELOCATED', '')); bad_b += 1; continue
    if BASE <= a < CODE_END:
        i = bisect.bisect_left(F12, a - BASE)
        e = (F12[i + 1] + BASE) if i < len(F12) and F12[i] == a - BASE and i + 1 < len(F12) else a + 0x100
        e = min(e, a + 0x1000)
        hm = 'hash-matched' if fmap.get(a - BASE) == new - BASE else 'not hash-unique'
    else:
        e = a + 0x100; hm = 'postboot (unmoved)'
    arm = is_arm_fn(12, a)
    ni, mm = norm_compare(a, new, e - a, arm)
    first = R.bytes12(a, 16) == R.bytes13(new, 16)
    cats['identical modulo relocation' if not mm else 'DIFFERENT'] += 1
    if mm: bad_b += 1
    rb.append((hex(a), hex(new), f'{hm}; {ni} insns; prologue (16 B) {"identical" if first else "differs (relocated literal/branch)"}; {len(mm)} differences' + (f': {mm[0]}' if mm else ''), ','.join(sorted(A[a]['users']))))
table('(b) Called firmware functions', ['v1.2', 'v1.3', 'comparison', 'users'], rb, f'{len(rb)} functions: {dict(cats)}.')
# ---------------- (c) RAM globals
w12 = np.frombuffer(R.img12[:CODE_END - BASE], '<u4'); w13 = np.frombuffer(R.img13[:CODE_END - BASE + 0x200], '<u4')
c12 = collections.Counter(w12.tolist()); c13 = collections.Counter(w13.tolist())
pbw = collections.Counter()
for b, (p12, p13) in R.imgpb.items(): pbw.update(np.frombuffer(p13[:len(p13) & ~3], '<u4').tolist())
rc = []; win = []; weak = []
for a in sorted(k for k, d in A.items() if d['kinds'] & {'ram', 'table', 'settings'} and R.region(k) in ('ram', 'settings_ram')):
    r = R.reloc(a); new = r['new']
    n12 = c12.get(a, 0); n13 = c13.get(new, 0) + pbw.get(new, 0) if new is not None else 0
    # nearest literal base below (same object) in v1.3
    row = (hex(a), hex(new) if new is not None else '-', r['conf'], f'{n12}/{n13}', r['evidence'][:150], ','.join(sorted(A[a]['users']))[:60])
    rc.append(row)
    if n13 < 2: weak.append(row)
    if R.DATA_LO <= a < R.DATA_HI and new != a: win.append(row)
evk = collections.Counter()
for r in rc:
    ev = r[4]
    n13 = int(r[3].split('/')[1])
    if n13 >= 2: evk['named by >= 2 v1.3 literals'] += 1
    elif 'exact' in ev or 'name this exact' in ev: evk['named by 1 literal pair + layout model'] += 1
    elif 'bracketed' in ev and 'agrees' in ev: evk['base+offset: 2 bracketing literals agree + layout model agrees'] += 1
    elif 'bracketed' in ev: evk['base+offset: 2 bracketing literals agree'] += 1
    else: evk['other: ' + ev[:40]] += 1
lines.append('RAM evidence summary: ' + '; '.join(f'{k}: {v}' for k, v in evk.most_common())); lines.append('')
table('(c) RAM globals and RAM tables', ['v1.2', 'v1.3', 'class', 'code literals naming it v1.2/v1.3', 'evidence', 'users'], rc,
      f'{len(rc)} addresses; {len(weak)} are not named by two literals themselves (reached as base + offset: evidence is the bracketing literals and the layout model).')
table('(c2) Globals in the shifted .data/.bss window', ['v1.2', 'v1.3', 'class', 'literals v1.2/v1.3', 'evidence', 'users'], win, f'{len(win)} globals move.')
# ---------------- (d) tables in program data
rd_ = []; bad_d = 0
for a in sorted(k for k, d in A.items() if R.region(k) == 'program_data'):
    new = mapped(a)
    if new is None: rd_.append((hex(a), '-', 'NOT RELOCATED', '')); bad_d += 1; continue
    lo, hi = (a - 64) & ~3, (a + 256) & ~3
    if (new - a) % 4: lo, hi = lo + 2, hi + 2                       # keep word alignment in both images
    x = R.bytes12(lo, hi - lo); y = R.bytes13(lo + (new - a), hi - lo)
    diff = [i for i in range(0, len(x) - 3, 4) if x[i:i + 4] != y[i:i + 4]]
    expl = [i for i in diff if mapped(struct.unpack_from('<I', x, i)[0]) == struct.unpack_from('<I', y, i)[0] or
            (R.region(struct.unpack_from('<I', x, i)[0]) == 'ram' and R.reloc(struct.unpack_from('<I', x, i)[0])['new'] == struct.unpack_from('<I', y, i)[0])]
    un = [hex(lo + i) for i in diff if i not in expl]
    if un: bad_d += 1
    rd_.append((hex(a), hex(new), f'{len(diff)} words differ in -64..+256 B, {len(expl)} are relocated pointers' + (f', UNEXPLAINED {un[:4]}' if un else ''), ','.join(sorted(A[a]['users']))))
table('(d) Tables in the program image', ['v1.2', 'v1.3', 'neighbourhood -64..+256 B', 'users'], rd_, f'{len(rd_)} table addresses; {bad_d} with unexplained differences.')
# ---------------- (e) encodings NOVA writes at run time: the replaced instruction has the same form in v1.3
re_ = []
for a in sorted(k for k, d in A.items() if 'patch' in d['kinds'] and R.region(k) in ('program_code', 'postboot1', 'postboot2', 'postboot5')):
    new = mapped(a)
    if new is None: continue
    b12, o12 = img(12, a); b13, o13 = img(13, new)
    i = next(mdT.disasm(b12[a - o12:a - o12 + 4], a), None); j = next(mdT.disasm(b13[new - o13:new - o13 + 4], new), None)
    if not i or not j: re_.append((hex(a), hex(new), '?', '?', 'undecodable')); continue
    form = lambda ins: re.sub(r'#-?0x[0-9a-f]+|#-?\d+', '#imm', f'{ins.mnemonic} {ins.op_str}')
    same = form(i) == form(j)
    re_.append((hex(a), hex(new), f'{i.mnemonic} {i.op_str}', f'{j.mnemonic} {j.op_str}', 'same form' if same else 'DIFFERENT FORM'))
table('(e) Instruction NOVA replaces, v1.2 vs v1.3', ['v1.2', 'v1.3', 'v1.2 instruction', 'v1.3 instruction', 'form'], re_,
      f"{sum(1 for r in re_ if r[4] == 'same form')}/{len(re_)} same form (immediates / branch offsets aside).")
# ---------------- (h) memory map: v1.3 references into NOVA's regions
regs = [('NOVA payload / NOVA.BIN / FAR / dispatcher stub / i18n arena', 0x7dd3d8, 0x910000), ('PC tools scratch', 0x910000, 0x920000)]
rh = []
for name, lo, hi in regs:
    for v, wv in ((12, np.frombuffer(R.img12[:len(R.img12) & ~3], '<u4')), (13, np.frombuffer(R.img13[:len(R.img13) & ~3], '<u4'))):
        idx = np.nonzero((wv >= lo) & (wv < hi))[0]
        # BL targets into the region
        rh.append((name, f'v1.{v - 10}', f'{lo:#x}..{hi:#x}', f'{len(idx)} aligned words with a value in the range',
                   ', '.join(f'{BASE + 4 * int(i):#x}={int(wv[i]):#x}' for i in idx[:6])))
    for v, b in ((12, R.img12), (13, R.img13)):
        seg = b[lo - BASE:min(hi, BASE + len(b)) - BASE]
        nz = sum(1 for c in seg if c not in (0, 0xff))
        rh.append((name, f'v1.{v - 10} image bytes', f'{lo:#x}..{min(hi, BASE + len(b)):#x}', f'{nz} non-padding bytes in the image file there', ''))
table('(h) Firmware references into NOVA memory', ['region', 'version', 'range', 'finding', 'examples'], rh)
# ---------------- (i) v1.3 changes vs NOVA
chg = []
real = R.real; gaps = np.nonzero(~R.mapped[:R.END])[0]
pts = sorted(set((np.nonzero(real)[0] + BASE).tolist()) | set((gaps + BASE).tolist()))
cl = []
for p in pts:
    if cl and p - cl[-1][1] <= 64: cl[-1][1] = p
    else: cl.append([p, p])
deps = sorted(A)
for lo, hi in cl:
    if lo >= CODE_END: kind = 'data'
    else: kind = 'code'
    s, e = func_bounds(lo) if lo < CODE_END else (lo, hi)
    near = [hex(d) for d in deps if s - 0x100 <= d <= e + 0x100]
    users = set(u for d in deps if s - 0x100 <= d <= e + 0x100 for u in A[d]['users'])
    chg.append((f'{lo:#x}..{hi:#x}', kind, f'fn {s:#x}..{e:#x}' if kind == 'code' else '', hi - lo + 1, ', '.join(near[:5]) or 'none', ','.join(sorted(users)) or '-'))
table('(i) Byte ranges v1.3 changed (after relocation) and NOVA dependencies within 256 B', ['v1.2 range', 'kind', 'function', 'bytes', 'NOVA addresses nearby', 'NOVA files'], chg,
      f'{len(chg)} ranges; {sum(1 for c in chg if c[4] != "none")} with a NOVA dependency within 256 B (listed; each examined in map/port-v13-feasibility.md).')
open(out + '/static_checks.md', 'w').write('\n'.join(lines) + '\n')
print(f'(a) {len(ra)} patch sites, {bad_a} flagged; (b) {len(rb)} functions, {bad_b} flagged; (c) {len(rc)} RAM addresses, {len(weak)} without 2 own literals, {len(win)} in shifted window; '
      f'(d) {len(rd_)} tables, {bad_d} flagged; (e) {sum(1 for r in re_ if r[4] == "same form")}/{len(re_)} same form; (i) {len(chg)} changed ranges, {sum(1 for c in chg if c[4] != "none")} near NOVA')
