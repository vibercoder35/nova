#!/usr/bin/env python3
"""mkv13.py -- produce a firmware-v1.3 variant of a NOVA tree by rewriting firmware-address literals (source to source).

Usage: mkv13.py SRC_MOD DST_DIR [--force]
  * SRC_MOD is never modified. DST_DIR receives a copy of SRC_MOD (without out/) with:
      - every literal of kind addr:* replaced by its v1.3 address from fwreloc (classes high, or MANUAL); thumb bit kept,
        same digit width / case / suffix;
      - every 'enc' value (original-byte arrays, signature words, stock instruction words) replaced by the v1.3 bytes at
        the relocated site when they differ;
      - the SDK header rewritten to DST_DIR/sdk13/gx80.h (build with SDK=sdk13);
      - DST_DIR/V13_REWRITE.tsv: every change (file, line, old, new, kind, confidence, evidence).
  * Hard failure (exit 2, nothing usable written) when any literal is UNDECIDED, or any address is not 'high' (REFUSE or
    medium) and not in manual_v13.tsv -- unless --force (then they are left unchanged and listed as UNRESOLVED).
"""
import os, sys, shutil, re
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import extract_addrs as X

def fmt(old, new):
    m = re.fullmatch(r'(0[xX])([0-9a-fA-F]+)([uUlL]*)', old)
    pre, dig, suf = m.groups(); w = len(dig)
    s = f'{new:0{w}x}'
    if dig.isupper() or (any(c.isalpha() for c in dig) and dig == dig.upper()): s = s.upper()
    return pre + s + suf

def check_destination(src, dst):
    """Refuse a destination whose deletion would destroy the source tree or the filesystem root."""
    src_r = os.path.realpath(src); dst_r = os.path.realpath(dst)
    root = os.path.realpath(os.sep)
    try:
        contains_src = os.path.commonpath([src_r, dst_r]) == dst_r
    except ValueError:                                  # different drives on Windows: neither contains the other
        contains_src = False
    if dst_r == root or dst_r == src_r or contains_src:
        sys.exit(f"mkv13: refusing destination {dst!r}: it is the source tree, an ancestor of it, or the filesystem root")
    try:
        rel = os.path.relpath(dst_r, src_r)
    except ValueError:                                  # different drives on Windows: disjoint
        rel = None
    if rel is not None and rel != os.curdir and rel != os.pardir and not rel.startswith(os.pardir + os.sep):
        if rel.split(os.sep)[0] != 'out':
            sys.exit(f"mkv13: refusing destination {dst!r}: it is inside the source tree (only out/... is generated)")

def rewrite(src, dst, force=False, R=None):
    src = os.path.abspath(src); dst = os.path.abspath(dst)
    check_destination(src, dst)
    if R is None:
        from fwreloc import Reloc
        R = Reloc()
    rows, texts, files = X.collect(src)
    enc = X.find_encodings([r for r in rows if not r['file'].endswith('.py')], texts, R)
    encpos = {(e['file'], e['start']) for e in enc}
    edits = {}; log = []; errors = []
    for r in rows:
        if (r['file'], r['start']) in encpos and r['kind'] != 'addr:patch': continue
        k = r['kind']
        if k == 'UNDECIDED' or (k == 'noaddr' and X.shifting(r['value']) and r.get('why') not in X.REVIEWED_NOADDR):
            errors.append(f"UNDECIDED literal {r['text']} {r['file']}:{r['line']}  {r['ctx'][:100]}"); continue
        if k == 'noaddr': continue
        if not k.startswith('addr:'): continue
        rr = R.reloc(r['value'])
        if rr['conf'] != 'high' or rr['new'] is None:
            errors.append(f"{rr['conf']} {r['text']} {r['file']}:{r['line']} ({k}): {rr['evidence']}"); continue
        if rr['new'] != r['value']:
            new = fmt(r['text'], rr['new'])
            edits.setdefault(r['file'], []).append((r['start'], r['end'], new))
            log.append((r['file'], r['line'], r['text'], new, k, rr['conf'], rr['evidence']))
    for e in enc:
        rr = R.reloc(e['site'])
        if rr['new'] is None: errors.append(f"enc at {e['file']}:{e['line']} for site {e['site']:#x}: site not relocatable"); continue
        if e['width'] == 'bytes':
            b12 = bytes.fromhex(e['value']); b13 = R.bytes13(rr['new'], len(b12))
            if b13 == b12: continue
            body = texts[e['file']][e['start']:e['end']]
            hexstyle = '0x' in body; sep = ', ' if ', ' in body else ','
            new = sep.join((f'0x{x:02x}' if hexstyle else str(x)) for x in b13)
            lead = body[:len(body) - len(body.lstrip())]; trail = body[len(body.rstrip()):]
            edits.setdefault(e['file'], []).append((e['start'], e['end'], lead + new + trail))
            log.append((e['file'], e['line'], ' '.join(body.split()), new, f"enc:bytes@{e['site']:#x}", 'v13 bytes', f"v12 {b12.hex()} -> v13 {b13.hex()} at {rr['new']:#x}"))
        else:
            w = e['width']; b13 = R.bytes13(rr['new'], w); v13 = int.from_bytes(b13, 'little')
            if v13 == e['value']: continue
            new = fmt(e['text'], v13)
            edits.setdefault(e['file'], []).append((e['start'], e['end'], new))
            log.append((e['file'], e['line'], e['text'], new, f"enc:{w}@{e['site']:#x}", 'v13 bytes', f"word at {rr['new']:#x}"))
    for fn, es in edits.items():                              # disjoint byte ranges: an overlap would corrupt the source
        es.sort(key=lambda x: x[0])
        for (s0, e0, _), (s1, e1, _) in zip(es, es[1:]):
            if s1 < e0:
                print(f'mkv13: refusing overlapping rewrites in {fn}: {s0}..{e0} and {s1}..{e1}', file=sys.stderr); sys.exit(2)
    if errors:
        print('\n'.join('ERROR ' + x for x in errors), file=sys.stderr)
        if not force: print(f'{len(errors)} unresolved literal(s): refusing (use --force to list and continue)', file=sys.stderr); sys.exit(2)
    # write the tree (check_destination above guarantees dst is not src and does not contain src)
    if os.path.exists(dst): shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns('out', 'tmp.*', '__pycache__'))
    os.makedirs(os.path.join(dst, 'sdk13'), exist_ok=True)
    for path, rel in files:
        t = texts[rel]
        for s, e, new in sorted(edits.get(rel, []), key=lambda x: -x[0]):
            # sanity: no overlapping edits
            t = t[:s] + new + t[e:]
        out = os.path.join(dst, 'sdk13', 'gx80.h') if rel == 'sdk/gx80.h' else os.path.join(dst, rel)
        if rel in edits or rel == 'sdk/gx80.h': open(out, 'w').write(t)
    # layout constants that are not firmware addresses but depend on the firmware image size (v1.3 program image ends at
    # 0x7dd3d7 instead of 0x7dd2c7: NOVA's FAR area and the emulator's 'free RAM' boundary must start after it)
    LAYOUT = [('nova.ld', '.far 0x7dd300 ', '.far 0x7dd400 ', 1), ('nova_payload.ld', '.far 0x7dd300 ', '.far 0x7dd400 ', 1),
              ('emu.py', '0x7dd2dc', '0x7dd3e0', None), ('src/plat.h', '(0x7dd300..0x800000', '(0x7dd400..0x800000', None)]
    for rel, old, newt, want in LAYOUT:
        p = os.path.join(dst, rel)
        if not os.path.exists(p): continue
        t = open(p).read(); c = t.count(old)
        if want is not None and c != want: print(f'ERROR layout pattern {old!r} found {c}x in {rel}, expected {want}', file=sys.stderr); sys.exit(2)
        open(p, 'w').write(t.replace(old, newt)); log.append((rel, '', old, newt, 'layout', 'image size', f'{c}x: v1.3 program image ends at 0x7dd3d7'))
    with open(os.path.join(dst, 'V13_REWRITE.tsv'), 'w') as f:
        f.write('file\tline\told\tnew\tkind\tconfidence\tevidence\n')
        for l in log: f.write('\t'.join(str(x) for x in l) + '\n')
        for x in errors: f.write('UNRESOLVED\t\t\t\t\t\t' + x + '\n')
    n_addr = sum(1 for l in log if l[4].startswith('addr')); n_enc = sum(1 for l in log if l[4].startswith('enc')); n_lay = sum(1 for l in log if l[4] == 'layout')
    return f'mkv13: {n_addr} address literals and {n_enc} byte/word encodings, {n_lay} layout constants rewritten in {len(edits)} files; {len(errors)} unresolved -> {dst}'

def main():
    args = sys.argv[1:]
    if '-h' in args or '--help' in args:
        print(__doc__); return
    force = False; pos = []
    for a in args:
        if a == '--force': force = True
        elif a.startswith('-'): sys.exit(f'mkv13: unknown option {a}')
        else: pos.append(a)
    if len(pos) != 2:
        print(__doc__, file=sys.stderr); sys.exit(1)
    print(rewrite(pos[0], pos[1], force=force))

if __name__ == '__main__':
    main()
