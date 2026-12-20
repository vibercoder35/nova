#!/usr/bin/env python3
"""phase 4: lang/<code>.txt -> out/NOVALANG.BIN (one file, all languages; NOVA reads the directory and only the block of
the current language, src/i18n.c).

Source format (UTF-8, one file per language, see lang/README.txt):
    @code de            language code (i18n.c LANGS[]: it de fr es pt nl sv da nb fi pl cs hu ro tr ru uk el)
    @name Deutsch       native name            @status reviewed | needs-review | partial
    # comment
    English text exactly as in lang/en.txt ("\\n" = new line)
    = Übersetzung       (or "=? text": shipped, but listed as uncertain)
File layout (little endian): 'NLNG' u16 version 1, u16 count, count x {code[4], u32 offset, u32 size, name[32]} (44 bytes);
block: 'LBLK', u32 nstr, u32 npacks (8), u32 text bytes, nstr x {u32 id, u32 offset} sorted by id (id = FNV-1a of the
English UTF-8), texts (0-terminated, padded to 4), then per font of fontlib.TEXT_FONTS + F_S9L: u32 n, u32 blob bytes,
u16 cp[n] (sorted, padded to 4), glyph[n] (gfx glyph struct, 12 bytes), blob (4-bit RLE, padded to 4).
usage: python3 gen/mklang.py [out/NOVALANG.BIN]"""
import os, sys, struct, json
HERE = os.path.dirname(os.path.abspath(__file__)); MOD = os.path.abspath(HERE + '/..'); sys.path.insert(0, HERE)
import fontlib
LANGS = ['it', 'de', 'fr', 'es', 'pt', 'nl', 'sv', 'da', 'nb', 'fi', 'pl', 'cs', 'hu', 'ro', 'tr', 'ru', 'uk', 'el']
def fnv(b):
    h = 0x811c9dc5
    for c in b: h = ((h ^ c) * 0x01000193) & 0xffffffff
    return h
def unesc(s):
    """One-pass unescape: \\n -> newline, \\\\ -> backslash, other pairs stay literal (no double-unescape)."""
    out = []; i = 0
    while i < len(s):
        c = s[i]
        if c == '\\' and i + 1 < len(s):
            d = s[i + 1]
            if d == 'n': out.append('\n'); i += 2; continue
            if d == '\\': out.append('\\'); i += 2; continue
            out.append(c); out.append(d); i += 2; continue
        out.append(c); i += 1
    return ''.join(out)
def parse(path):
    meta, tr, unsure, key = {}, {}, [], None
    for raw in open(path, encoding='utf-8'):
        line = raw.rstrip('\n')
        if not line.strip(): key = None; continue
        if line.startswith('#'): continue
        if line.startswith('@'): k, _, v = line[1:].partition(' '); meta[k] = v.strip(); continue
        if line.startswith('= ') or line.startswith('=? '):
            if key is None: sys.exit('%s: translation without English line: %r' % (path, line))
            t = unesc(line.split(' ', 1)[1])
            if t: tr[key] = t
            if line.startswith('=?'): unsure.append(key)
            key = None; continue
        key = unesc(line)
    return meta, tr, unsure
def english():
    out = []; key = None
    for line in open(os.path.join(MOD, 'lang', 'en.txt'), encoding='utf-8'):
        line = line.rstrip('\n')
        if line and not line.startswith('#'): out.append(unesc(line))
    return out
def pad4(b): return b + b'\0' * ((-len(b)) % 4)
def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(MOD, 'out', 'NOVALANG.BIN')
    res = json.load(open(os.path.join(HERE, 'resident.json'), encoding='utf-8'))        # written by mkassets.py
    EN = english(); ens = set(EN); blocks = []
    fonts = [(n, 'barlow', f, sz) for n, f, sz in fontlib.TEXT_FONTS] + [('F_S9L', 's9', fontlib.S9L, 0)]
    for code in LANGS:
        p = os.path.join(MOD, 'lang', code + '.txt')
        if not os.path.exists(p): continue
        meta, tr, unsure = parse(p)
        if meta.get('code') != code: sys.exit('%s: @code %r' % (p, meta.get('code')))
        stale = [k for k in tr if k not in ens]
        ents = sorted((fnv(k.encode()), v.encode()) for k, v in tr.items() if k in ens)
        ids = [e[0] for e in ents]
        if len(set(ids)) != len(ids): sys.exit('id collision in ' + code)
        text = bytearray(); table = bytearray()
        for h, v in ents: table += struct.pack('<II', h, len(text)); text += v + b'\0'
        packs = bytearray(); chars = set(''.join(tr.values())) - {'\n'}; extra = {}
        for name, kind, f, sz in fonts:
            need = sorted(c for c in chars if ord(c) >= 0x100 and c not in res[name])
            if name == 'F_MDB': need = []   # rc1: semi-bold 20 px falls back to the F_MD pack (i18n.c): -7 KB for ru, which
                                            # no longer fit the release payload's free RAM (arena 57 KB below the journal)
            if name == 'F_XL': need = []    # b25: the 50 px font only draws film names, "Loaded" and value numbers (never a translated
                                            # string); its Cyrillic pack was 15 KB of the 74 KB Russian block, which no longer fit the
                                            # free RAM. NOVA falls back to the F_LG pack for a non-Latin letter in F_XL (i18n.c).
            gl = bytearray(); blob = bytearray(); cps = []
            for c in need:
                if kind == 'barlow': cov, bx, by, w, h, adv = fontlib.barlow_glyph(f, sz, c)
                else: cov, bx, by, w, h, adv = fontlib.s9_glyph(f[1], f[2], f[3], f[4], c)
                off = len(blob); blob += fontlib.rle(cov) if cov else b''
                gl += struct.pack('<IbbBBHxx', off, bx, by, w, h, adv); cps.append(ord(c))
            packs += struct.pack('<II', len(cps), len(blob)) + pad4(struct.pack('<%dH' % len(cps), *cps)) + bytes(gl) + pad4(bytes(blob))
            if cps: extra[name] = len(cps)
        blk = b'LBLK' + struct.pack('<III', len(ents), len(fonts), len(text)) + bytes(table) + pad4(bytes(text)) + bytes(packs)
        blocks.append((code, meta.get('name', code), blk))
        print('%-3s %-12s %-13s %4d / %d strings (%3d%%)  block %6d B  glyph packs %s%s%s' % (code, meta.get('name', ''), meta.get('status', '?'), len(ents), len(EN),
              100 * len(ents) // len(EN), len(blk), extra or '-', ('  uncertain %d' % len(unsure)) if unsure else '', ('  STALE %d (English changed): %s' % (len(stale), stale[:3])) if stale else ''))
    hdr = b'NLNG' + struct.pack('<HH', 1, len(blocks)); off = len(hdr) + 44 * len(blocks); d = bytearray(); data = bytearray()
    for code, name, blk in blocks:
        d += code.encode().ljust(4, b'\0') + struct.pack('<II', off + len(data), len(blk)) + name.encode()[:31].ljust(32, b'\0'); data += pad4(blk)
    open(out, 'wb').write(hdr + bytes(d) + bytes(data)); print('%s: %d languages, %d bytes' % (out, len(blocks), len(hdr) + len(d) + len(data)))
    # rc1: every block must fit the free RAM of the SD-boot payloads (i18n.c arena: 64-aligned _end .. 0x90a800, the journal)
    big = max(len(b) for _, _, b in blocks) if blocks else 0
    for sym in ('out/nova_payload.sym', 'out/v13/nova_payload.sym'):
        sp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), sym)
        if not os.path.exists(sp): continue
        end = [int(l.split()[0], 16) for l in open(sp) if l.rstrip().endswith(' _end')]
        if not end: continue
        arena = 0x90a800 - ((end[0] + 63) & ~63)
        worst = max(blocks, key=lambda b: len(b[2]))
        print('%s: arena %d B, largest block %s %d B: %s' % (sym, arena, worst[0], big, 'fits (%d B spare)' % (arena - big) if big <= arena else 'DOES NOT FIT'))
if __name__ == '__main__': main()
