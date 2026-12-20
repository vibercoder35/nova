#!/usr/bin/env python3
"""phase 4: collect NOVA's user-visible English strings -> lang/en.txt (the template translators copy).

Every C string literal of the UI sources that looks like text is collected (item labels, help lines, choice lists, page and
section titles, toasts, status messages, S9 menu texts). The id of a string is the 32-bit FNV-1a hash of its exact UTF-8
bytes: NOVA hashes the English text it is about to draw and looks the id up in the current language (src/i18n.c), so code
needs no string-id constants and a changed English text simply falls back to English until it is translated again.
usage: python3 gen/mkstrings.py            (writes lang/en.txt and prints counts; fails on an id collision)"""
import os, re, sys, collections
MOD = os.path.abspath(os.path.dirname(os.path.abspath(__file__)) + '/..')
SRC = ['pages.c', 'g9menu.c', 'g9menu.h', 'menu.c', 'ui.c', 's9menu.c', 'feat.c', 'fw.c', 'natmenu.c', 'lutgroups.h', 'grain.c']   # can.c: film brand art (trademarks), disp.c: asm
SKIP_LINE = re.compile(r'#include|__attribute__|\.section|\.global|\.type|\.size|"\s*(bl|b|ldr|str|push|pop|mov|movs|cmp|beq|bne|adds|subs|bx|it|ite|dmb)\b|a:\\\\|0x[0-9a-f]{5,}.*"[A-Z]{4}"')
LIT = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
def cunescape(s):
    out = bytearray(); i = 0; b = s.encode('utf-8')
    while i < len(b):
        c = b[i]
        if c == 0x5c and i + 1 < len(b):
            n = chr(b[i + 1])
            if n == 'n': out.append(10); i += 2; continue
            if n == 't': out.append(9); i += 2; continue
            if n == 'x':
                m = re.match(rb'[0-9a-fA-F]{1,2}', b[i + 2:i + 4])
                if m: out.append(int(m.group(0), 16)); i += 2 + len(m.group(0)); continue
            if n in '01234567':
                j = i + 1; val = 0; k = 0
                while j < len(b) and k < 3 and 0x30 <= b[j] <= 0x37:
                    val = val * 8 + (b[j] - 0x30); j += 1; k += 1
                out.append(val & 0xff); i = j; continue
            if n in '"\\\'': out.append(ord(n)); i += 2; continue
            out.append(b[i + 1]); i += 2; continue
        out.append(c); i += 1
    return out.decode('utf-8', 'replace')
def strip_comments(t):
    """Blank C comments (same length, newlines kept) without touching string/char literals."""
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
def looks_like_text(s):
    if len(re.findall(r'[A-Za-z]', s)) < 2: return False
    if re.fullmatch(r'[A-Z0-9_./:\\-]+', s) and len(s) <= 4: return False          # tokens: "MP4", "OFF"... kept below
    if re.fullmatch(r'[a-z0-9_]+', s): return False                                # identifiers, cfg keys
    if ' ' not in s and re.search(r'\.(BIN|CFG|CUB|GX3|GXL|JPG|MP4|BMP|RUN|NEW)\b', s): return False   # file names
    if s.startswith(('s9.', 'lutbase', '%', '  ')): return False
    if s.startswith(('#', '@', '=')): return False                                # language-file syntax: comment, @meta, = translation
    if re.search(r'\.word|\b(ldr|movs|bx|dsb)\b|b\.w|^\w+:\n|^\d+: ', s): return False   # inline assembly
    if s in ('starting\n', 'ready\n', 'skipped\n', 'end\n', '0123456789ABCDEF'): return False      # NOVA.RUN / NOVA.CFG markers, hex digits
    return True
KEEP_TOKENS = {'OFF', 'ON', 'Off', 'On', 'starting', 'shadows', 'highlights', 'LED'}
def fnv(b):
    h = 0x811c9dc5
    for c in b: h = ((h ^ c) * 0x01000193) & 0xffffffff
    return h
def collect():
    seen = collections.OrderedDict()
    for f in SRC:
        p = os.path.join(MOD, 'src', f)
        if not os.path.exists(p): continue
        txt = strip_comments(open(p, encoding='utf-8').read())
        for ln, line in enumerate(txt.split('\n'), 1):
            if SKIP_LINE.search(line): continue
            for m in LIT.finditer(line):
                s = cunescape(m.group(1))
                if (looks_like_text(s) or s in KEEP_TOKENS) and s not in seen: seen[s] = '%s:%d' % (f, ln)
    for s in ('Auto (camera)',):                                          # i18n.c: the first choice of the Language row
        if s not in seen: seen[s] = 'i18n.c'
    # Italian S9 names (src/s9names.inc, Panasonic DC-S9 manual): their English keys are menu texts too
    for en, it in re.findall(r'\{"((?:[^"\\]|\\.)*)", "((?:[^"\\]|\\.)*)"\}', open(os.path.join(MOD, 'src', 's9names.inc'), encoding='utf-8').read()):
        en = cunescape(en)
        if en not in seen: seen[en] = 's9names.inc'
    return seen
def esc(s): return s.replace('\\', '\\\\').replace('\n', '\\n')
if __name__ == '__main__':
    S = collect(); ids = {}
    for s in S:
        h = fnv(s.encode('utf-8'))
        if h in ids: sys.exit('id collision %08x: %r / %r' % (h, ids[h], s))
        ids[h] = s
    os.makedirs(os.path.join(MOD, 'lang'), exist_ok=True)
    with open(os.path.join(MOD, 'lang', 'en.txt'), 'w', encoding='utf-8') as o:
        o.write('# NOVA user interface strings (English source), generated by gen/mkstrings.py -- do not edit by hand.\n'
                '# To translate: copy lang/it.txt (or this file) to lang/<code>.txt and give every English line a "= translation" line.\n'
                '# %d strings. "# where" comments show the first place a string is used.\n\n' % len(S))
        for s, w in S.items(): o.write('# %s\n%s\n\n' % (w, esc(s)))
    print('%d strings, %d bytes of English text -> lang/en.txt' % (len(S), sum(len(s.encode()) + 1 for s in S)))
