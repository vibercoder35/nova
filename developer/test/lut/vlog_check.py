#!/usr/bin/env python3
"""V-Log base composition check (Real Time LUT model): mod/src/cube.c with CUBE_VLOG_LIFT against a float reference
T(node) = cube(lift(node)), lift = Y' = 32 + 0.875 Y, C' = 128 + 0.875 (C - 128) (8-bit units), for three cubes, and
without the flag against tools/cube2gx3.py. usage: vlog_check.py   (needs cc)"""
import os, sys, subprocess, tempfile, numpy as np
H = os.path.dirname(os.path.abspath(__file__)); M = H + '/../..'
sys.path.insert(0, M + '/tools'); import cube2gx3 as C
D = tempfile.mkdtemp(dir=os.environ.get('TMPDIR')); EXE = D + '/hc'
subprocess.run(['cc', '-O2', '-w', '-DCUBE_HOST', '-I' + M + '/src', '-o', EXE, H + '/host_cube.c', M + '/src/cube.c'], check=True)
def ref(path, lift):
    cube, dmin, dmax = C.read_cube(path)
    Y, CB, CR = C.lattice_inputs()
    if lift: Y, CB, CR = 32 + 0.875 * Y, 128 + 0.875 * (CB - 128), 128 + 0.875 * (CR - 128)
    rgb = C.ycc_to_rgb(Y, CB, CR); rgbc = np.clip(rgb, 0, 255)
    out = rgb + (C.apply_cube(cube, dmin, dmax, rgbc / 255.0) * 255.0 - rgbc)
    return np.clip(np.floor(C.rgb_to_ycc(out) / 4.0 + 0.5), 0, 63).astype(np.uint8).reshape(-1).tobytes()
rng = np.random.default_rng(7)
def cube_text(n, fn):
    return 'LUT_3D_SIZE %d\n' % n + ''.join('%.6f %.6f %.6f\n' % tuple(fn(r / (n - 1), g / (n - 1), b / (n - 1))) for b in range(n) for g in range(n) for r in range(n))
CUBES = {'warm3': cube_text(3, lambda r, g, b: (min(1, r * 1.08 + 0.02), g, b * 0.9)),
         'neg2': cube_text(2, lambda r, g, b: (1 - r, 1 - g, 1 - b)),
         'log2709_17': cube_text(17, lambda r, g, b: [min(1, max(0, (v - 0.125) / 0.6) ** 1.1 * 1.05 + 0.03 * np.sin(7 * v + i)) for i, v in enumerate((r, g, b))]),
         'grade33': cube_text(33, lambda r, g, b: (min(1, 0.9 * r + 0.1 * g), min(1, g ** 0.9), max(0, b * 0.95 - 0.02 * r)))}
ok = True
for name, txt in CUBES.items():
    p = D + '/' + name + '.cube'; open(p, 'w').write(txt)
    for lift in (0, 1):
        got = subprocess.run([EXE, p, str(2 if lift else 0)], capture_output=True).stdout; exp = ref(p, lift)
        d = np.abs(np.frombuffer(got, np.uint8).astype(int) - np.frombuffer(exp, np.uint8).astype(int))
        good = d.max() <= 1 and (d > 0).mean() < 0.02
        print('%s %-11s lift=%d: %4d of 2187 bytes differ, max %d LSB' % ('PASS' if good else 'FAIL', name, lift, (d > 0).sum(), d.max())); ok &= good
print('ALL PASS' if ok else 'SOME FAILED')
sys.exit(0 if ok else 1)
