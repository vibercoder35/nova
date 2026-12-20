#!/usr/bin/env python3
"""mksites.py -- b18 warm-restart unhook table, generated from the NOVA sources at build time (never edit the output).

usage: mksites.py MOD_DIR > MOD_DIR/src/unhook_tab.inc

Why: switching the GX80 off with the power switch does NOT clear RAM. Every code/data patch NOVA made in the firmware
image (program 0x20000.., postboot1/2/5 0x920000..) survives, and firmware tasks keep branching into NOVA's old code,
which the next load overwrites. The card dispatcher (fwdisp.c) and the payload entry (fw.c) put the original bytes back
before anything is loaded (src/unhook.h). Builds from b18 on also keep a run-time journal (exact, data-driven patches
such as the theme files included); THIS table is the static part that also covers older builds (b17, the PC-loaded
NOVA.BIN, ...), which have no journal.

Sites = every firmware address that the sources pass as the site argument of a patch/encode helper (p_code_patch, jcode,
og_put, enc_b, enc_branch, enc_bw, bl_enc, patch_bl, bw, ...), the address arrays those helpers index (FH_ADDR[i],
MENU_REF_CODE[i]), and the rows of the patch tables ({addr, ...} rows of expo.c / theme2 layout .inc), restricted to the
image ranges that survive a power-switch restart. Each becomes a 4-byte window {addr, original word}; the original
bytes come from the firmware images (v1.2: the flashed image with the SD loader; v1.3: decrypted_v13 + fwreloc.py's
verified relocation; a site that does not relocate with 'high' confidence or whose bytes differ between the loader and
the plain v1.2 image STOPS the generation)."""
import os, re, sys
MOD = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else '.')
G = os.environ.get('GX80_ROOT') or os.path.abspath(MOD + '/..')
sys.path.insert(0, os.path.join(MOD, 'tools', 'port13'))
SRC = MOD + '/src'
HELPERS = r'p_code_patch|jcode|og_put|enc_b|enc_branch|enc_bw|bl_enc|patch_bl|unpatch_bl|bw|bl_ok|site_is|save|same4|is4'
CALL = re.compile(r'\b(?:%s)\s*\(\s*(?:\(u32\))?\s*([A-Za-z_][A-Za-z_0-9]*(?:\[[^\]]*\])?|0x[0-9a-fA-F]+)' % HELPERS)
DEF = re.compile(r'#define\s+([A-Za-z_][A-Za-z_0-9]*)\s+\(?\s*(0x[0-9a-fA-F]+)u?\s*\)?')
ROW = re.compile(r'\{\s*(0x[0-9a-fA-F]{6,8})u?\s*,')
def persistent(a): return 0x20000 <= a < 0x7d0000 or 0x920000 <= a < 0x1d00000
def strip(t):
    """Blank C comments (same length, newlines kept) without touching string/char literals such as "http://..."."""
    out = list(t); i = 0; n = len(t)
    def blank(a, b):
        for k in range(a, b):
            if out[k] != '\n': out[k] = ' '
    while i < n:
        c = t[i]
        if t.startswith('/*', i):
            j = t.find('*/', i + 2); j = n if j < 0 else j + 2; blank(i, j); i = j; continue
        if t.startswith('//', i):
            j = t.find('\n', i); j = n if j < 0 else j; blank(i, j); i = j; continue
        if c in ('"', "'"):
            j = i + 1
            while j < n and t[j] != c and t[j] != '\n': j += 2 if t[j] == '\\' else 1
            i = j + 1; continue
        i += 1
    return ''.join(out)
texts = {fn: strip(open(os.path.join(SRC, fn), errors='replace').read()) for fn in sorted(os.listdir(SRC))
         if fn.endswith(('.c', '.h', '.inc')) and fn not in ('fwid.h', 'fwdisp.c', 'unhook.h', 'unhook_tab.inc')}
defs = {}
for fn, t in texts.items():
    for m in DEF.finditer(t): defs.setdefault(fn, {})[m.group(1)] = int(m.group(2), 16)
gdefs = {}
for d in defs.values(): gdefs.update(d)
sites = {}
def add(a, why):
    a &= ~1
    if persistent(a): sites.setdefault(a, set()).add(why)
for fn, t in texts.items():
    for m in CALL.finditer(t):
        arg = m.group(1)
        if arg.startswith('0x'): add(int(arg.rstrip('uU'), 16), fn); continue
        if '[' in arg:                                           # NAME[i]: an address array
            name = arg.split('[')[0]
            am = re.search(r'\b%s\s*\[[^\]]*\]\s*=\s*\{([^}]*)\}' % re.escape(name), t)
            if am:
                for v in re.findall(r'0x[0-9a-fA-F]+', am.group(1)): add(int(v, 16), fn + ':' + name)
            continue
        v = defs.get(fn, {}).get(arg, gdefs.get(arg))
        if v is not None: add(v, fn + ':' + arg)
    # patch tables: rows {addr, ...} of patch_t (expo.c) and wpatch (theme2 layout)
    if fn in ('expo.c',) or fn.endswith('_layout.inc'):
        for m in ROW.finditer(t): add(int(m.group(1), 16), fn + ':row')
# postboot ranges may not be loaded yet when the dispatcher runs at a cold boot: unhook.h restores a postboot site only
# when it holds a branch/pointer into NOVA, so plain table rows there (layout words, engine-mode bytes) are left to the
# journal of builds >= b18
sites = {a: w for a, w in sites.items() if a < 0x920000 or not all(x.endswith(':row') for x in w)}
# sites introduced after the run-time journal existed (b18+) are restored by the journal and repaired by their own
# code at start (e.g. feat.c ql_install: references still pointing into NOVA go back to stock); keeping them out keeps
# the dispatcher inside its 2 KiB
JOURNAL_ONLY = ('feat.c:QL_REF_CODE', 'feat.c:QV_LIT0', 'feat.c:QV_LIT1', 'feat.c:QV_CMP')
sites = {a: w for a, w in sites.items() if not all(x in JOURNAL_ONLY for x in w)}
why = sites; sites = sorted(sites)
if '-v' in sys.argv:
    for a in sites: sys.stderr.write('%#x %s\n' % (a, ' '.join(sorted(why[a]))))
# 4-byte windows (a 6-byte table entry such as g9_ae's T_ENTRY is covered by a second window)
wins = sorted(set(sites) | {a + 4 for a in sites if any(x.startswith('g9_ae.c:T_') for x in why[a])})
IMG12 = {'prog': open(G + '/decrypted_v12loader/program.plaintext.bin', 'rb').read(),
         'plain': open(G + '/decrypted_v12/program.plaintext.bin', 'rb').read(),
         'pb': [(0x920000, open(G + '/decrypted_v12/postboot1.plaintext.bin', 'rb').read()),
                (0xd20000, open(G + '/decrypted_v12/postboot2.plaintext.bin', 'rb').read()),
                (0x1360000, open(G + '/decrypted_v12/postboot5.plaintext.bin', 'rb').read())]}
IMG13 = {'prog': open(G + '/decrypted_v13/program.plaintext.bin', 'rb').read(),
         'pb': [(0x920000, open(G + '/decrypted_v13/postboot1.plaintext.bin', 'rb').read()),
                (0xd20000, open(G + '/decrypted_v13/postboot2.plaintext.bin', 'rb').read()),
                (0x1360000, open(G + '/decrypted_v13/postboot5.plaintext.bin', 'rb').read())]}
def img(I, a, n=4):
    if a < 0x920000:
        o = a - 0x20000; return I['prog'][o:o + n] if 0 <= o and o + n <= len(I['prog']) else None
    for b, d in I['pb']:
        if b <= a and a + n <= b + len(d): return d[a - b:a - b + n]
    return None
from fwreloc import Reloc
R = Reloc()
out12, out13, bad = [], [], []
for a in wins:
    b12 = img(IMG12, a)
    if b12 is None: continue                                     # outside every image (bss/RAM): nothing to restore
    if a < 0x920000 and IMG12['plain'][a - 0x20000:a - 0x20000 + 4] != b12: bad.append('%#x: SD-loader patch site' % a); continue
    r = R.reloc(a)
    if not r or r.get('conf') != 'high' or r.get('new') is None: bad.append('%#x: no high-confidence v1.3 address (%s)' % (a, r)); continue
    a13 = r['new']; b13 = img(IMG13, a13)
    if b13 is None: bad.append('%#x -> %#x: outside the v1.3 images' % (a, a13)); continue
    out12.append((a, b12)); out13.append((a13, b13))
if bad:
    sys.stderr.write('mksites: REFUSED\n  ' + '\n  '.join(bad) + '\n'); sys.exit(2)
n = len(out12)
if any(a & 1 or a >> 25 for a, _ in out12): sys.stderr.write('mksites: site not packable (odd or >= 32 MiB)\n'); sys.exit(2)
dl = [(out13[i][0] - out12[i][0]) for i in range(n)]
if any(d % 4 or not -512 <= d < 512 for d in dl): sys.stderr.write('mksites: v1.3 delta not encodable\n'); sys.exit(2)
x13 = [(i, int.from_bytes(out13[i][1], 'little')) for i in range(n) if out13[i][1] != out12[i][1]]
L = ['/* unhook_tab.inc -- GENERATED by tools/mksites.py from src/ at build time: do not edit. %d sites.' % n,
     ' * version-independent (holds both firmware versions): extract_addrs.py / mkv13.py skip it.',
     ' * v1.2: {site i, UNHOOK_O[i]}; site i = 2 * (24-bit little-endian UNHOOK_A3[3i..3i+2]) (b24 final: packed so the card',
     ' * dispatcher keeps fitting its 2 KiB); v1.3: address site i + 4 * UNHOOK_D13[i], original UNHOOK_O[i] unless listed',
     ' * in UNHOOK_X13 {index, v1.3 original}. */',
     '#define UNHOOK_N %d' % n, '#define UNHOOK_NX %d' % len(x13),
     'static const unsigned char UNHOOK_A3[3 * UNHOOK_N] = {' + ', '.join('0x%02x' % ((a >> 1) >> (8 * k) & 0xff) for a, _ in out12 for k in range(3)) + '};',
     'static const unsigned int UNHOOK_O[UNHOOK_N] = {' + ', '.join('0x%08x' % int.from_bytes(b, 'little') for _, b in out12) + '};',
     'static const signed char UNHOOK_D13[UNHOOK_N] = {' + ', '.join(str(d // 4) for d in dl) + '};',
     'static const unsigned int UNHOOK_X13[2 * UNHOOK_NX + 1] = {' + ''.join('%d, 0x%08x, ' % t for t in x13) + '0};']
print('\n'.join(L))
sys.stderr.write('mksites: %d sites (v1.2/v1.3), %d v1.3 originals differ\n' % (n, len(x13)))
