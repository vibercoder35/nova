#!/usr/bin/env python3
"""Focused regression tests for port13 tools, harnesses and generators.

Run from developer/:  python3 test/host/test_port13_fixes.py
Tests that need numpy/capstone are skipped when those modules are absent.
"""
import ast, contextlib, importlib.util, io, os, re, shutil, struct, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); DEV = os.path.abspath(HERE + '/../..')
sys.path.insert(0, os.path.join(DEV, 'tools', 'port13'))
sys.path.insert(0, os.path.join(DEV, 'tools'))
sys.path.insert(0, os.path.join(DEV, 'gen'))
ok = True; passed = 0; failed = 0

def check(name, cond):
    global ok, passed, failed
    print(('PASS ' if cond else 'FAIL ') + name, flush=True)
    ok &= bool(cond); passed += bool(cond); failed += (not cond)

def have(mod):
    return importlib.util.find_spec(mod) is not None

def load_func(path, name, extra=None):
    tree = ast.parse(open(path, encoding='utf-8').read())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = {'os': os, 're': re}; ns.update(extra or {})
    exec(compile(ast.Module(body=[node], type_ignores=[]), path, 'exec'), ns)
    return ns[name]

# ---------------------------------------------------------------- harness helpers
with tempfile.TemporaryDirectory() as td:
    for rel in ('test/hud/emu_hud.py', 'test/disp/emu_disp.py', 'test/fw/emu_fwcheck.py'):
        path = os.path.join(DEV, rel)
        free_fn = load_func(path, '_free_ram_start'); root_fn = load_func(path, '_find_root')
        mod12 = os.path.join(td, 'v12'); mod13 = os.path.join(td, 'v13')
        for mod, lit in ((mod12, '0x7dd2dc'), (mod13, '0x7dd3e0')):
            os.makedirs(os.path.join(mod, 'src'), exist_ok=True)
            open(os.path.join(mod, 'emu.py'), 'w').write("mu.mem_write(%s, b'\\xff' * (0x920000 - %s))" % (lit, lit))
        check(rel + ': free RAM boundary follows the tree firmware version',
              free_fn(mod12) == 0x7dd2dc and free_fn(mod13) == 0x7dd3e0)
        ws = os.path.join(td, 'workspace'); os.makedirs(os.path.join(ws, 'decrypted_v12'), exist_ok=True)
        os.environ['GX80_ROOT'] = ws
        try: root = root_fn(mod12)
        finally: os.environ.pop('GX80_ROOT', None)
        check(rel + ': GX80_ROOT is used before walking up', root == os.path.abspath(ws))
        text = open(path, encoding='utf-8').read()
        check(rel + ': no hard-coded v1.2 free-RAM wipe', 'mem_write(0x7dd2dc' not in text)

# ---------------------------------------------------------------- extract_addrs skip
import extract_addrs as X
rows, texts, files = X.collect(DEV)
check('extract_addrs skips the port13 regression test file',
      all(rel != 'test/host/test_port13_fixes.py' for _, rel in files))
check('extract_addrs accepts reviewed NONADDR literals (no UNDECIDED in the tree)',
      all(r['kind'] != 'UNDECIDED' for r in rows))

# ---------------------------------------------------------------- mkv13 guards
import mkv13
with tempfile.TemporaryDirectory() as td:
    src = os.path.join(td, 'src'); os.makedirs(os.path.join(src, 'src')); os.makedirs(os.path.join(src, 'sdk'))
    open(os.path.join(src, 'src', 'x.c'), 'w').write(''); open(os.path.join(src, 'sdk', 'gx80.h'), 'w').write('')
    got = {}
    for rel, dst in (('sub', os.path.join(src, 'sub')), ('out/v13/tree', os.path.join(src, 'out', 'v13', 'tree')),
                     ('out2/x', os.path.join(src, 'out2', 'x'))):
        try: mkv13.check_destination(src, dst); got[rel] = True
        except SystemExit: got[rel] = False
    check('mkv13 refuses destinations inside src outside out/ and allows out/v13/tree',
          got == {'sub': False, 'out/v13/tree': True, 'out2/x': False})
    mod = os.path.join(td, 'mod'); os.makedirs(os.path.join(mod, 'src')); os.makedirs(os.path.join(mod, 'sdk'))
    open(os.path.join(mod, 'src', 'x.c'), 'w').write('x'); open(os.path.join(mod, 'sdk', 'gx80.h'), 'w').write('x')
    row = {'file': 'src/x.c', 'line': 1, 'start': 0, 'end': 8, 'text': '0x123456', 'value': 0x123456,
           'kind': 'noaddr', 'ctx': 'x'}
    old = (mkv13.X.collect, mkv13.X.find_encodings, mkv13.X.shifting)
    mkv13.X.collect = lambda m: ([row], {'src/x.c': '0x123456'}, [(os.path.join(m, 'src', 'x.c'), 'src/x.c')])
    mkv13.X.find_encodings = lambda *a, **k: []
    mkv13.X.shifting = lambda v: True
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            try: mkv13.rewrite(mod, os.path.join(td, 'dst'), R=object()); exited = False
            except SystemExit as e: exited = e.code
    finally:
        mkv13.X.collect, mkv13.X.find_encodings, mkv13.X.shifting = old
    check('mkv13 refuses a shifting noaddr literal (UNDECIDED)', exited == 2 and 'UNDECIDED' in err.getvalue())
    # overlapping rewrites must refuse instead of corrupting the copied source
    txt = '0x123456 0x234567\n'
    rows = [dict(file='src/x.c', line=1, start=0, end=8, text='0x123456', value=0x123456, kind='addr:ref', region='program_data', ctx=''),
            dict(file='src/x.c', line=1, start=4, end=12, text='0x234567', value=0x234567, kind='addr:ref', region='program_data', ctx='')]
    class _R:
        def reloc(s, v): return dict(new=v + 4, conf='high', evidence='test')
        def bytes12(s, a, n): return None
    mkv13.X.collect = lambda m: (rows, {'src/x.c': txt}, [(os.path.join(m, 'src', 'x.c'), 'src/x.c')])
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            try: mkv13.rewrite(mod, os.path.join(td, 'dst_overlap'), R=_R()); exited = None
            except SystemExit as e: exited = e.code
    finally:
        mkv13.X.collect, mkv13.X.find_encodings, mkv13.X.shifting = old
    check('mkv13 refuses overlapping rewrites', exited == 2 and 'overlapping' in err.getvalue() and not os.path.exists(os.path.join(td, 'dst_overlap')))

# ---------------------------------------------------------------- find_encodings: never guess between equal prefixes
class _EncR:
    def __init__(self, data): self.data = data
    def bytes12(self, a, n): return self.data.get(a & ~1, b'')[:n]
def _enc_case(text, addrs, data):
    rows = []
    for line, value in addrs:
        s = text.index('0x%08x' % value)
        rows.append(dict(file='src/t.c', line=line, col=0, start=s, end=s + 10, text='0x%08x' % value, value=value,
                         region='program_data', kind='addr:patch', ctx=text.split('\n')[line - 1]))
    return X.find_encodings(rows, {'src/t.c': text}, _EncR(data))
t_amb = '#define A 0x00600000\n#define B 0x00600010\nstatic const u8 X[4] = {0,0,0,0};\n'
e_amb = _enc_case(t_amb, [(1, 0x600000), (2, 0x600010)], {0x600000: b'\0\0\0\0', 0x600010: b'\0\0\0\0'})
check('find_encodings does not bind an array to one of two equal firmware prefixes', e_amb == [])
t_un = '#define A 0x00600000\n#define B 0x00600010\nstatic const u8 X[4] = {1,2,3,4};\n'
e_un = _enc_case(t_un, [(1, 0x600000), (2, 0x600010)], {0x600000: bytes([1, 2, 3, 4]), 0x600010: bytes([9, 9, 9, 9])})
check('find_encodings binds an array to the only matching site', len(e_un) == 1 and e_un[0]['site'] == 0x600000 and e_un[0]['value'] == '01020304')

# ---------------------------------------------------------------- fwreloc
if not have('numpy'):
    print('SKIP fwreloc tests (numpy missing)')
else:
    import fwreloc
    check('fwreloc Thumb MOVW/MOVT decoder: movw', fwreloc.t32_mov16(bytes.fromhex('40f20123'), 0) == (False, 3, 0x201))
    check('fwreloc Thumb MOVW/MOVT decoder: movt', fwreloc.t32_mov16(bytes.fromhex('c0f20123'), 0) == (True, 3, 0x201))
    check('fwreloc Thumb MOVW/MOVT decoder rejects B.W', fwreloc.t32_mov16(bytes.fromhex('42f67abd'), 0) is None)
    check('fwreloc Thumb MOVW/MOVT decoder reads a real movw encoding',
          fwreloc.t32_mov16(bytes.fromhex('4cf69a03'), 0) == (False, 3, 0xc89a))
    r0 = fwreloc.Reloc.__new__(fwreloc.Reloc)
    r0.img12 = b'ABCDEFGH'; r0.img13 = b'abcdefgh'; r0.imgpb = {}
    check('fwreloc _bytes refuses settings RAM', r0._bytes(0x40000, 4, 0) is None and r0._bytes(0x20000, 4, 0) == b'ABCD')
    with tempfile.TemporaryDirectory() as td:
        d12 = os.path.join(td, 'd12'); d13 = os.path.join(td, 'd13'); os.makedirs(d12); os.makedirs(d13)
        for n in ('program', 'postboot1', 'postboot2', 'postboot5'):
            open(os.path.join(d12, n + '.plaintext.bin'), 'wb').write(b'12' + n.encode())
            open(os.path.join(d13, n + '.plaintext.bin'), 'wb').write(b'13' + n.encode())
        old = (fwreloc.D12, fwreloc.D13, fwreloc.CACHE)
        fwreloc.D12 = d12 + '/'; fwreloc.D13 = d13 + '/'; fwreloc.CACHE = os.path.join(td, 'cache.pkl')
        class Probe(fwreloc.Reloc):
            builds = 0
            def _build(self):
                Probe.builds += 1; self.marker = self.img12[:2]
        try:
            Probe(); Probe(); one = Probe.builds
            open(fwreloc.D12 + 'program.plaintext.bin', 'wb').write(b'XXprogram')
            Probe(); Probe(); two = Probe.builds
        finally:
            fwreloc.D12, fwreloc.D13, fwreloc.CACHE = old
        check('fwreloc cache is reused and rebuilt when an image changes', one == 1 and two == 2)

# ---------------------------------------------------------------- string/comment parsers
import mkstrings
check('mkstrings handles C octal escapes', mkstrings.cunescape(r'Caf\303\251') == 'Caf\u00e9')
S_mk = mkstrings.collect()
check('mkstrings skips language-file syntax and NOVA.CFG markers',
      not [s for s in S_mk if s[:1] in '#@=' or not s.strip()] and 'end\n' not in S_mk and not mkstrings.looks_like_text('# header') and not mkstrings.looks_like_text('end\n'))
sc = mkstrings.strip_comments('const char *u = "http://x//y"; // real comment\n/* block */ next')
check('mkstrings strips comments but keeps URL strings', '"http://x//y"' in sc and 'real comment' not in sc and 'block' not in sc and 'next' in sc)
mksites_strip = load_func(os.path.join(DEV, 'tools', 'mksites.py'), 'strip')
out = mksites_strip('char *u = "http://x//y"; // c\n')
check('mksites strips comments but keeps URL strings', '"http://x//y"' in out and '// c' not in out)
unesc = load_func(os.path.join(DEV, 'gen', 'mklang.py'), 'unesc')
check('mklang unescapes \\n and \\\\ in one pass', unesc(r'a\nb') == 'a\nb' and unesc(r'a\\nb') == 'a\\nb')

# ---------------------------------------------------------------- mklook
import mklook
with tempfile.TemporaryDirectory() as td:
    c2 = os.path.join(td, '2.cube')
    open(c2, 'w').write('LUT_3D_SIZE 2\n' + ''.join('%d %d %d\n' % (r, g, b) for b in range(2) for g in range(2) for r in range(2)))
    try: tone, sat = mklook.load_cube(c2); ok2 = callable(tone) and isinstance(sat, int)
    except Exception: ok2 = False
    check('mklook accepts a 2x2x2 cube', ok2)
    cd = os.path.join(td, 'domain.cube')
    open(cd, 'w').write('LUT_1D_SIZE 2\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 0.5 0.5 0.5\n0 0 0\n1 1 1\n')
    tone, _ = mklook.load_cube(cd)
    check('mklook uses DOMAIN_MIN/DOMAIN_MAX', abs(tone(0.25) - 0.5) < 1e-6 and abs(tone(0.75) - 1.0) < 1e-6)
    bad = os.path.join(td, 'bad.cube'); open(bad, 'w').write('LUT_1D_SIZE 1\n0 0 0\n')
    try: mklook.load_cube(bad); rej = False
    except ValueError: rej = True
    check('mklook rejects a 1-node cube cleanly', rej)
    out = os.path.join(td, 'look.gxl')
    r = subprocess.run([sys.executable, os.path.join(DEV, 'tools', 'mklook.py'), 'demo', out,
                        '--points', '0:0,0.5:0.5,1:1', '--input', 'scene'], capture_output=True, text=True)
    check('mklook CLI writes a 64-byte GXL without the firmware workspace', r.returncode == 0 and os.path.getsize(out) == 64)
    out2 = os.path.join(td, 'look2.gxl')
    r = subprocess.run([sys.executable, os.path.join(DEV, 'tools', 'mklook.py'), 'demo', out2,
                        '--cube', c2, '--input', 'scene'], capture_output=True, text=True)
    check('mklook CLI converts a 2x2x2 cube', r.returncode == 0 and os.path.getsize(out2) == 64)

# ---------------------------------------------------------------- mkluts
if not have('numpy'):
    print('SKIP mkluts tests (numpy missing)')
else:
    import mkluts
    with tempfile.TemporaryDirectory() as td:
        old = os.getcwd(); os.chdir(td)
        try: n = mkluts.write([], 'out.bin'); okw = n == 8 and open('out.bin', 'rb').read(4) == b'NLUT'
        finally: os.chdir(old)
        check('mkluts write accepts a bare output filename', okw)
        env = dict(os.environ, GX80_ROOT=td)
        r = subprocess.run([sys.executable, '-c', 'import sys; sys.path.insert(0, "gen"); import mkluts; print(mkluts.FILM)'],
                           capture_output=True, text=True, env=env, cwd=DEV)
        check('mkluts uses GX80_ROOT for its workspace inputs', r.returncode == 0 and r.stdout.strip().startswith(td))

# ---------------------------------------------------------------- generator lazy imports
with tempfile.TemporaryDirectory() as td:
    env = dict(os.environ, GX80_ROOT=td)
    r = subprocess.run([sys.executable, '-c', 'import sys; sys.path.insert(0, "gen"); import mklooks; print("ok")'],
                       capture_output=True, text=True, env=env, cwd=DEV)
    check('mklooks import does not require decrypted firmware or tmp/dayVLOG', r.returncode == 0 and 'ok' in r.stdout)

# ---------------------------------------------------------------- fhd_repair box walking
import fhd_repair
with tempfile.TemporaryDirectory() as td:
    def box(t, p): return struct.pack('>I4s', 8 + len(p), t) + p
    stsd = box(b'stsd', struct.pack('>II', 0, 1) + struct.pack('>I4s', 8, b'twos'))
    free11 = box(b'free', b'\0\0\0')
    stts = box(b'stts', struct.pack('>II', 0, 1) + struct.pack('>II', 1, 1))
    stbl = box(b'stbl', stsd + free11 + stts)
    minf = box(b'minf', stbl); mdia = box(b'mdia', minf); trak = box(b'trak', mdia)
    moov = box(b'moov', trak); ftyp = box(b'ftyp', b'isom\0\0\0\0')
    topfree = box(b'free', b'\0' * 16); mdat = box(b'mdat', b'PANA' + b'stts' + b'\0' * 16)
    consistent = ftyp + moov + topfree + mdat
    fr = len(ftyp) + 8 + 8 + 8 + 8 + 8 + len(stsd)
    assert consistent[fr:fr + 8] == struct.pack('>I4s', 11, b'free')
    N = 4
    defect = bytearray(consistent[:fr + 11] + b'JUNK' + consistent[fr + 11:])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf): out = fhd_repair.repair(bytearray(defect))
    check('fhd_repair removes the gap and ignores a fake PANA box in mdat',
          len(out) == len(consistent) + N and 'gap 0x4 removed' in buf.getvalue() and 'PANA offsets' not in buf.getvalue())
    # b32-repaired file: six enclosing sizes grew by N, PANA offsets left wrong
    b32 = bytearray(defect)
    for o in (len(ftyp), len(ftyp) + 8, len(ftyp) + 16, len(ftyp) + 24, len(ftyp) + 32, fr):
        struct.pack_into('>I', b32, o, struct.unpack_from('>I', b32, o)[0] + N)
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2): out2 = fhd_repair.repair(b32)
    check('fhd_repair handles a b32-repaired file', out2 == out and 'b32-repaired' in buf2.getvalue())

# ---------------------------------------------------------------- mk13env optional tmp layout
import mk13env
with tempfile.TemporaryDirectory() as td:
    root = os.path.join(td, 'root'); os.makedirs(root)
    dst = os.path.join(td, 'dst'); os.makedirs(dst)
    mk13env.link_optional_tmp(root, dst)
    made = sorted(os.listdir(dst))
    check('mk13env creates the tmp layout when tmp/night4 and tmp/eveMENU are absent',
          made == ['eveMENU', 'night4', 'slim2'] and os.path.isdir(os.path.join(dst, 'night4', 'natm', 'scratch')))

for rel in ('test/film/verify.py', 'test/video/emu_video.py', 'gen/mkluts.py', 'gen/mklooks.py', 'gen/mkvlog.py'):
    check(rel + ' honours GX80_ROOT', 'GX80_ROOT' in open(os.path.join(DEV, rel), encoding='utf-8').read())

print('port13 fixes: %d PASS, %d FAIL' % (passed, failed), flush=True)
sys.exit(0 if ok else 1)
