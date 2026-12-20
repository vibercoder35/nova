#!/usr/bin/env python3
"""mk13env.py MOD_DIR G13_DIR [--shift] -- a mirror project root in which every test script of the v1.3 NOVA tree runs
unchanged against firmware v1.3.

The test scripts find the project root by walking up to the directory holding 'decrypted_v12/' and read
decrypted_v12/, decrypted_v12loader/, dumps/ and tmp/ from it. G13_DIR is such a root, with v1.3 contents:
  G13/decrypted_v12/*        -> symlinks to decrypted_v13/* (same file names)
  G13/decrypted_v12loader/program.plaintext.bin = v1.3 program + the loader block 0x3f000..0x3f120 (mkemu13.py)
  G13/decrypted_v13          -> decrypted_v13
  G13/dumps/                 the four RAM dumps the emulator loads, adjusted for v1.3 (mkemu13.py, hybrid by default:
                             .data words never written at run time take their v1.3 initial value from the v1.3 image);
                             everything else (shots/ ...) symlinked
  G13/tmp/                   symlinks to tmp/*, except: eveMENU/ (menu_model.json with every firmware address relocated
                             through fwreloc, refusing unverified ones), and fresh output directories slim2/, night4/natm/scratch
  G13/mod/                   the v1.3 tree (MOD_DIR/out/v13/tree, i.e. FW=13 ./build.sh output, with its out/ builds) plus
                             the data assets from MOD_DIR/out (NOVALUTS.BIN, NOVALANG.BIN, THEME*.BIN, *.GXL)
Run the v1.3 suite as  cd G13/mod && ../../.venv/... emu.py ...   (any path that resolves inside G13)."""
import os, sys, shutil, json, re, subprocess
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)


def link(src, dst):
    if os.path.lexists(dst): os.remove(dst) if not os.path.isdir(dst) or os.path.islink(dst) else shutil.rmtree(dst)
    os.symlink(src, dst)


def link_optional_tmp(root, dst):
    """Create the tmp layout; link optional workspace inputs (night4/, eveMENU/) only when they exist."""
    root_tmp = os.path.join(root, 'tmp')
    os.makedirs(os.path.join(dst, 'slim2'), exist_ok=True)
    os.makedirs(os.path.join(dst, 'night4', 'natm', 'scratch'), exist_ok=True)
    os.makedirs(os.path.join(dst, 'eveMENU'), exist_ok=True)
    if os.path.isdir(root_tmp):
        for f in os.listdir(root_tmp):
            if f in ('eveMENU', 'slim2', 'night4', 'port13'): continue
            link(os.path.join(root_tmp, f), os.path.join(dst, f))
    src_night = os.path.join(root_tmp, 'night4')
    if os.path.isdir(src_night):
        for f in os.listdir(src_night):
            if f != 'natm': link(os.path.join(src_night, f), os.path.join(dst, 'night4', f))
        src_natm = os.path.join(src_night, 'natm')
        if os.path.isdir(src_natm):
            for f in os.listdir(src_natm):
                if f != 'scratch': link(os.path.join(src_natm, f), os.path.join(dst, 'night4', 'natm', f))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    ROOT = os.path.abspath(os.environ.get('GX80_ROOT', os.path.join(HERE, '..', '..', '..')))   # firmware workspace (bring your own, see developer/DEVELOPERS.md)
    PY = ROOT + '/.venv/bin/python' if os.path.exists(ROOT + '/.venv/bin/python') else sys.executable
    pos = [a for a in argv if not a.startswith('--')]; shift = '--shift' in argv
    if len(pos) != 2: sys.exit('usage: mk13env.py MOD_DIR G13_DIR [--shift]')
    mod, g = os.path.abspath(pos[0]), os.path.abspath(pos[1])
    tree = mod + '/out/v13/tree'
    if not os.path.isdir(tree + '/out/test'): sys.exit('no v1.3 build: run FW=13 ./build.sh first')
    os.makedirs(g, exist_ok=True)
    # images
    d = g + '/decrypted_v12'; shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
    for f in os.listdir(ROOT + '/decrypted_v13'): link(ROOT + '/decrypted_v13/' + f, d + '/' + f)
    link(ROOT + '/decrypted_v13', g + '/decrypted_v13')
    subprocess.check_call([PY, HERE + '/mkemu13.py', '-', g + '/work'] + (['--shift'] if shift else []))
    d = g + '/decrypted_v12loader'; shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
    link(g + '/work/img13/program.plaintext.bin', d + '/program.plaintext.bin')
    # dumps
    d = g + '/dumps'; shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
    adj = set(os.listdir(g + '/work/dumps13'))
    if os.path.isdir(ROOT + '/dumps'):
        for f in os.listdir(ROOT + '/dumps'): link((g + '/work/dumps13/' if f in adj else ROOT + '/dumps/') + f, d + '/' + f)
    # tmp (night4/ and eveMENU/ are optional in a workspace)
    d = g + '/tmp'; shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
    link_optional_tmp(ROOT, d)
    from fwreloc import Reloc
    R = Reloc(); stats = {'relocated': 0, 'same': 0, 'refused': []}
    def reloc_str(m):
        s = m.group(0); v = int(s, 16)
        reg = R.region(v)
        if reg in (None, 'nova_own', 'mmio') or len(s) < 7: return s
        r = R.reloc(v)
        if r['conf'] != 'high': stats['refused'].append(s); return s
        if r['new'] == v: stats['same'] += 1; return s
        stats['relocated'] += 1; return f'0x{r["new"]:0{len(s) - 2}x}'
    eve = os.path.join(ROOT, 'tmp', 'eveMENU')
    if os.path.isdir(eve):
        for f in os.listdir(eve):
            src = os.path.join(eve, f)
            if f.endswith('.json'):
                t = open(src).read(); t = re.sub(r'(?<=\")0x[0-9a-fA-F]{5,8}(?=\")', reloc_str, t); open(d + '/eveMENU/' + f, 'w').write(t)
            else: link(src, d + '/eveMENU/' + f)
    print(f"tmp/eveMENU/*.json: {stats['relocated']} firmware addresses relocated, {stats['same']} unchanged, {len(stats['refused'])} refused {stats['refused'][:10]}")
    if stats['refused']: sys.exit('refused addresses in the menu model: resolve them first')
    # the v1.3 tree
    m = g + '/mod'; shutil.rmtree(m, ignore_errors=True)
    shutil.copytree(tree, m, symlinks=True)
    for f in os.listdir(mod + '/out'):
        if re.fullmatch(r'(NOVALUTS|NOVALANG|THEME\w*)\.BIN|\w+\.GXL', f): shutil.copy(mod + '/out/' + f, m + '/out/' + f)
    for sub in ('lang',):
        if os.path.isdir(mod + '/' + sub) and not os.path.exists(m + '/' + sub): shutil.copytree(mod + '/' + sub, m + '/' + sub)
    print('G13 ready:', g)


if __name__ == '__main__':
    main()
