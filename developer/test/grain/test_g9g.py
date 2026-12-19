#!/usr/bin/env python3
"""G9G (build 3): checks of the streaming Lumix grain (src/g9grain.c) on the PC.
 1. kernel weights = the G9 kernel builder 0x0641241a run in Unicorn (tmp/build3/grain/tmp/g9kern.py) for classes 0..5
 2. streaming band (strips + 3-row ring + inline amplitude) == full-frame reference built from G9 pieces:
    noise plane -> 2-D convolution with the emulated 25-tap kernel -> g9g_build_table + g9g_apply (tmp/g9/port/g9grain.c,
    bit-exact against the G9 firmware 0x06411c48 in test_g9grain.py)  [must be identical]
 3. inline amplitude arithmetic == the 64 KiB table for all 65536 (noise, luma) pairs
 4. IP rounding unknown: diff between (s+32)>>6 and s>>6; diff against the old separable 5x5 (52,7,-1) filter of g9grain.c
 5. noise statistics (sigma per level, neighbour correlation, mid-tone emphasis)
 6. ARM: instruction count of g9g_band in Unicorn (camera build flags) for 4592 x 32 rows -> 16 MP estimate
 7. photos (--photos): 3 developed shots, streaming vs reference stats, side-by-side crops -> out/grain_compare.png
usage: test_g9g.py [--photos] [--no-arm]"""
import ctypes, os, subprocess, sys, struct, glob
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); MOD = os.path.abspath(HERE + '/../..'); G = os.environ.get('GX80_ROOT', os.path.abspath(MOD + '/..'))
TMP = os.environ.get('TMPDIR', MOD + '/../tmp'); os.makedirs(TMP, exist_ok=True)
sys.path.insert(0, HERE)
res = []
def check(name, ok, info=''):
    res.append(bool(ok)); print('%-70s %s %s' % (name, 'PASS' if ok else 'FAIL', info)); sys.stdout.flush()

LS = TMP + '/libg9s.so'; L9P = TMP + '/libg9ref.so'
subprocess.check_call(['gcc', '-O2', '-shared', '-fPIC', '-DG9G_HOST', '-Wall', '-o', LS, MOD + '/src/g9grain.c'])
subprocess.check_call(['gcc', '-O2', '-shared', '-fPIC', '-DG9G_NO_PLAT', '-Wall', '-o', L9P, G + '/tmp/g9/port/g9grain.c'])
S = ctypes.CDLL(LS); R = ctypes.CDLL(L9P)
S.g9g_noise_index.restype = ctypes.c_uint32
P = lambda a: a.ctypes.data_as(ctypes.c_void_p)

class Prm(ctypes.Structure):
    _fields_ = [('knots', ctypes.c_uint8 * 5), ('sigma', ctypes.c_uint8), ('tap', ctypes.c_int16 * 3)]
def ref_table():
    p = Prm(); R.g9g_params_for(2, 3, ctypes.byref(p)); t = np.zeros(65536, np.uint8); R.g9g_build_table(ctypes.byref(p), P(t)); return t
TABLE = ref_table()

def kern_fw(cls):
    from g9kern import kern
    taps = [(52, 7, -1)] * 4 + [(44, 9, 1), (40, 11, 1)]
    return np.array(kern(*taps[cls]), np.int64).reshape(5, 5)

def gauss(sig): t = np.zeros(1024, np.uint8); S.g9g_gauss_table(sig, P(t)); return t
def fmix(v):
    v = v.astype(np.uint32); v ^= v >> 16; v *= np.uint32(0x85ebca6b); v ^= v >> 13; v *= np.uint32(0xc2b2ae35); v ^= v >> 16; return v
def noise_plane(seed, nx0, ny0, w, h, sig):
    """noise at noise coords nx0..nx0+w-1, ny0..ny0+h-1 (uint32 wrap) -> uint8 [h, w] (numpy re-implementation)"""
    ny = (np.arange(h, dtype=np.int64) + ny0).astype(np.uint32)
    with np.errstate(over='ignore'):
        k = fmix(np.uint32(seed) ^ (ny * np.uint32(0x9e3779b9)))
        nx = (np.arange(w, dtype=np.int64) + nx0).astype(np.uint32)
        v = (nx[None, :] + k[:, None]) * np.uint32(0x85ebca6b); v ^= v >> 13; v *= np.uint32(0xc2b2ae35)
    return gauss(sig)[v >> 22]

def reference(Y, level, cls, seed, rnd=32, sep=False):
    """full frame, G9 structure: noise plane with margin 2, 2-D kernel (emulated fw) or g9grain's separable taps, apply"""
    h, w = Y.shape; sig = S.g9g_sigma(level, cls)
    N = noise_plane(seed, -1 & 0xffffffff, -1 & 0xffffffff, w + 4, h + 4, sig).astype(np.int64)  # image (x,y) <-> noise (x+1,y+1)
    N = np.zeros((h + 4, w + 4), np.int64) + N
    if not sep:
        K = kern_fw(cls); acc = np.zeros((h, w), np.int64)
        for dy in range(5):
            for dx in range(5):
                if K[dy, dx]: acc += K[dy, dx] * N[dy:dy + h, dx:dx + w]
        F = np.clip((acc + rnd) >> 6, 0, 255).astype(np.uint8)
    else:
        a, b, c = 52, 7, -1; t = [c, b, a, b, c]
        Hh = sum(t[k] * N[:, k:k + w] for k in range(5)); Hh = (Hh + 32) >> 6
        V = sum(t[k] * Hh[k:k + h, :] for k in range(5)); F = np.clip((V + 32) >> 6, 0, 255).astype(np.uint8)
    out = np.zeros_like(Y); Yc = np.ascontiguousarray(Y); Fc = np.ascontiguousarray(F)
    R.g9g_apply(P(TABLE), P(Yc), P(out), w, P(Fc), w, w, h)
    return out

def stream(Y, level, cls, seed, stride=None):
    h, w = Y.shape; st = stride or w
    buf = np.zeros((h, st), np.uint8); buf[:, :w] = Y; out = np.full((h, st), 0xa5, np.uint8)
    r = S.g9g_band(P(buf), P(out), w, h, st, level, cls, ctypes.c_uint32(seed))
    assert r == 0, r
    assert (out[:, w:] == 0xa5).all(), 'wrote outside the band'
    return out[:, :w]

def main():
    # 1. kernel
    K = [kern_fw(c) for c in range(6)]
    kk = []
    for c in range(6):
        k = (ctypes.c_int * 3)(); S.g9g_kernel(c, k); kc, ka, kd = list(k)
        m = np.zeros((5, 5), np.int64); m[1:4, 1:4] = [[kd, ka, kd], [ka, kc, ka], [kd, ka, kd]]; kk.append(np.array_equal(m, K[c]))
    check('kernel weights == G9 builder 0x0641241a (emulated) for classes 0..5', all(kk), str(K[3][1:4, 1:4].tolist()))
    # 2. streaming == reference
    rng = np.random.default_rng(5)
    for (w, h, lvl, cls) in ((37, 9, 2, 3), (2400, 5, 1, 3), (2401, 6, 3, 3), (4592, 12, 2, 3), (4800, 4, 3, 2), (1000, 7, 2, 1), (64, 3, 3, 5), (64, 3, 1, 4)):
        Y = rng.integers(0, 256, (h, w), dtype=np.uint8); seed = int(rng.integers(0, 2**32))
        a = stream(Y, lvl, cls, seed, stride=(w + 31) & ~31); b = reference(Y, lvl, cls, seed)
        check('stream == full-frame G9 reference  %4dx%-3d level %d class %d' % (w, h, lvl, cls), np.array_equal(a, b), 'max diff %d' % int(np.abs(a.astype(int) - b).max()))
    Y = rng.integers(0, 256, (8, 300), dtype=np.uint8); seed = 77
    st = stream(Y, 2, 3, seed); buf = Y.copy(); S.g9g_band(P(buf), P(buf), 300, 8, 300, 2, 3, ctypes.c_uint32(seed))
    check('in place (src == dst) == separate output', np.array_equal(st, buf))
    # 3. inline amplitude arithmetic over all pairs: one row of 65536 pixels with a constant noise is not possible
    #    directly, so compute the formula in numpy the C way and compare with the table
    n = np.repeat(np.arange(256), 256); yv = np.tile(np.arange(256), 256)
    amp = np.array([TABLE[(255 << 8) + y] - 128 for y in range(256)])  # not needed: rebuild A(y) from the knots
    kn = [64, 68, 115, 100, 64]; A = []
    for i in range(256):
        if i < 64: v = kn[0] + int((kn[1] - kn[0]) * i / 64)
        elif i < 128: v = kn[1] + int((kn[2] - kn[1]) * (i - 64) / 64)
        elif i < 192: v = kn[2] + int((kn[3] - kn[2]) * (i - 128) / 64)
        elif i < 255: v = kn[3] + int((kn[4] - kn[3]) * (i - 192) / 64)
        else: v = kn[4]
        A.append(v)
    A = np.array(A); t = A[yv] * (n - 128); q = (t + ((t >> 31) & 127)) >> 7
    mine = np.clip(yv + q, 0, 255); tab = np.clip(yv + TABLE[(n << 8) + yv].astype(int) - 128, 0, 255)
    check('inline T[n][y]-128 arithmetic == 64 KiB G9 table, all 65536 pairs', np.array_equal(mine, tab))
    # 4. rounding / separable
    Y = rng.integers(16, 240, (256, 512), dtype=np.uint8)
    a = reference(Y, 2, 3, 99).astype(int)
    b = reference(Y, 2, 3, 99, rnd=0).astype(int); d = np.abs(a - b)
    check('IP rounding unknown: (s+32)>>6 vs s>>6 -> max %d mean %.3f, %.1f %% differ' % (d.max(), d.mean(), 100 * (d > 0).mean()), d.max() <= 1)
    c = reference(Y, 2, 3, 99, sep=True).astype(int); d = np.abs(a - c)
    print('   info: old g9grain.c separable 5x5 (52,7,-1) instead of the G9 3x3: max %d mean %.3f, %.1f %% differ' % (d.max(), d.mean(), 100 * (d > 0).mean()))
    # 5. noise statistics
    for lvl in (1, 2, 3):
        sds = []
        for grey in (16, 64, 128, 192, 240):
            g = stream(np.full((128, 1024), grey, np.uint8), lvl, 3, 1234 + lvl).astype(float); sds.append(round(g.std(), 2))
        check('level %d: grain s.d. at Y=16/64/128/192/240 %s (mid-tones strongest)' % (lvl, sds), sds[2] > sds[0] and sds[2] > sds[4])
    g = stream(np.full((512, 1024), 128, np.uint8), 2, 3, 4321).astype(float); f = g - g.mean()
    acx = (f[:, 1:] * f[:, :-1]).mean() / (f * f).mean(); acy = (f[1:] * f[:-1]).mean() / (f * f).mean()
    ac2 = (f[:, 2:] * f[:, :-2]).mean() / (f * f).mean(); acd = (f[1:, 1:] * f[:-1, :-1]).mean() / (f * f).mean()
    N = noise_plane(4321, 0, 0, 1024, 512, 40).astype(float); N -= N.mean()
    rx = (N[:, 1:] * N[:, :-1]).mean() / (N * N).mean(); ry = (N[1:] * N[:-1]).mean() / (N * N).mean()
    # expected lag-1 correlation of white noise through [1 5 1;5 40 5;1 5 1]: sum k(i,j)k(i,j+1) / sum k^2
    k = K[3][1:4, 1:4].astype(float); e1 = (k[:, 1:] * k[:, :-1]).sum() / (k * k).sum()
    check('raw noise white (lag-1 corr x %.4f y %.4f); filtered lag-1 x %.3f y %.3f (theory %.3f), lag-2 %.3f, diag %.3f' % (rx, ry, acx, acy, e1, ac2, acd),
          abs(rx) < 0.01 and abs(ry) < 0.01 and abs(acx - e1) < 0.02 and abs(acy - e1) < 0.02 and abs(ac2) < 0.02)
    gt = gauss(40).astype(float)
    print('   info: Gaussian table sigma 40 -> s.d. %.2f mean %.2f (G9: floor(128+40g) of Box-Muller samples)' % (gt.std(), gt.mean() - 128))
    print('   work memory (static BSS): %d bytes' % S.g9g_work_bytes())
    if '--no-arm' not in sys.argv: arm_count()
    if '--photos' in sys.argv: photos()
    print('%d/%d PASS' % (sum(res), len(res)))

def arm_count():
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE, UC_HOOK_BLOCK
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP, UC_ARM_REG_LR
    F = ('--target=armv7a-none-eabi -mthumb -mcpu=cortex-a7 -mfloat-abi=soft -O3 -ffreestanding -fno-builtin -nostdlib -fno-pic '
         '-mno-unaligned-access -ffunction-sections -fdata-sections -DG9G_HOST').split()
    o = TMP + '/g9a.o'; e = TMP + '/g9a.elf'; b = TMP + '/g9a.bin'
    subprocess.check_call(['clang'] + F + ['-c', MOD + '/src/g9grain.c', '-o', o])
    open(TMP + '/g9a.ld', 'w').write('SECTIONS { . = 0x80000; .text : { *(.text*) *(.rodata*) } /DISCARD/ : { *(.ARM.exidx*) } . = 0x100000; .data : { *(.data*) } .bss : { *(.bss*) *(COMMON) } }')
    subprocess.check_call(['ld.lld', '-T', TMP + '/g9a.ld', '-e', 'g9g_band', o, '-o', e])
    subprocess.check_call(['llvm-objcopy', '-O', 'binary', '-j', '.text', e, b])
    sym = {l.split()[2]: int(l.split()[0], 16) for l in subprocess.run(['llvm-nm', e], capture_output=True, text=True).stdout.splitlines() if len(l.split()) == 3}
    W, H, ST = 4592, 32, 4608
    from unicorn.arm_const import UC_CPU_ARM_CORTEX_A15
    mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB); mu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15); mu.mem_map(0, 0x200000); mu.mem_map(0x1000000, 0x400000); mu.mem_write(0x80000, open(b, 'rb').read()); mu.mem_write(0x100000, struct.pack('<i', -1))
    rng = np.random.default_rng(3); Y = rng.integers(0, 256, (H, ST), dtype=np.uint8); mu.mem_write(0x1000000, Y.tobytes())
    n = [0, 0]
    def blk(uc, addr, size, ud): n[1] += 1
    def ins(uc, addr, size, ud): n[0] += 1
    mu.hook_add(UC_HOOK_CODE, ins)
    mu.mem_write(0x1f0000, b'\x00\xbf' * 4)
    def run(lvl, cls, seed, h):
        n[0] = 0
        mu.reg_write(UC_ARM_REG_R0, 0x1000000); mu.reg_write(UC_ARM_REG_R1, 0x1200000); mu.reg_write(UC_ARM_REG_R2, W); mu.reg_write(UC_ARM_REG_R3, h)
        mu.reg_write(UC_ARM_REG_SP, 0x1ff000); mu.mem_write(0x1ff000, struct.pack('<IIII', ST, lvl, cls, seed)); mu.reg_write(UC_ARM_REG_LR, 0x1f0001)
        mu.emu_start(sym['g9g_band'] | 1, 0x1f0000, count=400_000_000)
        return n[0]
    run(2, 3, 1, 1)                                    # warm-up: tables built (once per level/class change)
    a = run(2, 3, 11, H); b2 = run(2, 3, 11, H // 2)
    out = np.frombuffer(bytes(mu.mem_read(0x1200000, ST * (H // 2))), np.uint8).reshape(H // 2, ST)[:, :W]
    ref = stream(Y[:H // 2, :W], 2, 3, 11)
    check('ARM build (camera flags) output == host build, 4592x%d' % (H // 2), np.array_equal(out, ref))
    per_row = (a - b2) / (H - H // 2); per_px = per_row / W
    tot = per_row * 3448 + (a - per_row * H)
    first = run(3, 3, 5, 1)
    print('   ARM instructions: %.2f per pixel, %.0f per 4592-px row; 16 MP frame (4592x3448, luma) %.0f M instructions'
          % (per_px, per_row, tot / 1e6))
    print('   table rebuild on level/class change: %d instructions (once)' % (first - per_row))
    chroma = 4608 * 1724 // 4 * 3        # word copy of the 4:2:0 chroma, ~3 instructions per word (estimate)
    for ipc in (0.6, 0.8, 1.0):
        print('   at 1.0 GHz, IPC %.1f: grain %.2f s, + chroma copy ~%.2f s' % (ipc, tot / (ipc * 1e9), chroma / (ipc * 1e9)))
    open(TMP + '/arm_count.txt', 'w').write('%f %f %f\n' % (per_px, per_row, tot))

def photos():
    from PIL import Image
    files = sorted(glob.glob(G + '/dumps/shots/filmtest/dev/*'))
    pick = [f for f in files if f.lower().endswith(('.jpg', '.png', '.tif'))][:3]
    crops = []
    for i, f in enumerate(pick):
        im = Image.open(f).convert('YCbCr'); Y = np.array(im)[:, :, 0].copy(); h, w = Y.shape
        if w > G9G_MAXW: Y = Y[:, :4800].copy(); h, w = Y.shape
        cls = 3                      # these files are reduced developments: grain as for a full-size (L) shot
        seed = 0x1234567 + i
        a = stream(Y, 2, cls, seed); b = reference(Y, 2, cls, seed)
        d = np.abs(a.astype(int) - b)
        c = reference(Y, 2, cls, seed, sep=True); d2 = np.abs(a.astype(int) - c)
        g = a.astype(int) - Y
        check('photo %s %dx%d class %d: stream vs G9 reference max %d mean %.4f, %.4f %% px differ' % (os.path.basename(f), w, h, cls, d.max(), d.mean(), 100 * (d > 0).mean()), d.max() <= 1)
        print('   vs old separable filter: max %d mean %.3f %.1f %% differ; grain added: s.d. %.2f, mean %.3f' % (d2.max(), d2.mean(), 100 * (d2 > 0).mean(), g.std(), g.mean()))
        cy, cx = h // 2 - 128, w // 2 - 128
        crop = lambda z: np.repeat(np.repeat(z[cy:cy + 256, cx:cx + 256], 2, 0), 2, 1)
        diff = np.clip(128 + 32 * (a.astype(int) - b), 0, 255).astype(np.uint8)
        crops.append(np.concatenate([crop(Y), crop(b), crop(a), crop(diff)], 1))
    if crops:
        img = np.concatenate(crops, 0); os.makedirs(MOD + '/out', exist_ok=True)
        Image.fromarray(img).save(MOD + '/out/grain_compare.png'); print('   saved out/grain_compare.png (columns: original | G9 reference | streaming | diff x32 around grey)')

G9G_MAXW = 4800
if __name__ == '__main__':
    main()
    sys.exit(0 if res and all(res) else 1)
