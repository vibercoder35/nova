#!/usr/bin/env python3
"""fwreloc.py -- relocate GX80 firmware v1.2 addresses to v1.3 (static, evidence-based, refuses when unverified).

Usage:  fwreloc.py ADDR [ADDR ...]          one line per address: v1.3 address, class, evidence
        fwreloc.py --json ADDR ...           same as JSON
        python: from fwreloc import Reloc; R = Reloc(); R.reloc(0x2b583c) -> dict(new, conf, region, evidence)

Classes:  high    -- relocated and verified (see evidence); safe to use
          medium  -- relocated, verified by region-level evidence only (no literal names this exact address); usable,
                     but list it for the camera test
          REFUSE  -- not verifiable statically (insertion/deletion gap, changed bytes at/near the address, no evidence);
                     new = None.  Never guess.

Model (built once from decrypted_v12/ and decrypted_v13/, cached in port13/cache/fwreloc.pkl):
  * program (0x20000..0x920000): piecewise-constant shift map from 12-byte anchors unique in both images; every byte that
    differs after shifting is explained (Thumb BL/B.W/BLX, ARM BL/BLX, ARM+Thumb movw/movt, absolute pointers, RAM
    literals) or counted as a genuine change.  Functions (BL targets starting with push) are matched by a normalised
    SHA-1 (branches/literals masked).
  * postboot1/2/5 (0x920000/0xd20000/0x1360000): not moved; bytes compared around the address.
  * RAM (settings 0x40000..0x56000 and 0x1c00000..0x8000000): delta from literal pairs (the same literal slot in v1.2 and
    v1.3 code), exact, or bracketed by evidence of equal delta on both sides.
"""
import os, sys, struct, pickle, hashlib, bisect, collections, json
import numpy as np

ROOT = os.path.abspath(os.environ.get('GX80_ROOT', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')))   # firmware workspace (bring your own, see developer/DEVELOPERS.md)
D12 = ROOT + '/decrypted_v12/'; D13 = ROOT + '/decrypted_v13/'
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cache', 'fwreloc.pkl')
CACHE_VERSION = 2      # bump when the model format or relocation rules change
BASE = 0x20000; CODE_END = 0x437000; K = 12
PB = {'postboot1': 0x920000, 'postboot2': 0xd20000, 'postboot5': 0x1360000}
NOVA_OWN = [(0x7dd2dc, 0x920000), (0x3cac8, 0x40000)]   # v1.2 program image ends at 0x7dd2c7 (v1.3: 0x7dd3d7!)
WIN = 16          # +-bytes that must be unchanged (after relocation) around a code/data address

def u16(b, o): return b[o] | (b[o + 1] << 8)
def u32(b, o): return struct.unpack_from('<I', b, o)[0]

def thumb_bl(b, o, base):
    if o < 0 or o + 4 > len(b): return None
    h1 = u16(b, o); h2 = u16(b, o + 2)
    if (h1 & 0xf800) != 0xf000: return None
    k = h2 & 0xd000
    if k not in (0xd000, 0xc000, 0x9000): return None
    S = (h1 >> 10) & 1; J1 = (h2 >> 13) & 1; J2 = (h2 >> 11) & 1
    off = (S << 24) | ((1 - (J1 ^ S)) << 23) | ((1 - (J2 ^ S)) << 22) | ((h1 & 0x3ff) << 12) | ((h2 & 0x7ff) << 1)
    if S: off -= 1 << 25
    if k == 0xc000: return ((base + o + 4) & ~3) + off
    return base + o + 4 + off

def arm_bl(b, o, base):
    if o < 0 or o + 4 > len(b): return None
    w = u32(b, o)
    if ((w >> 24) & 0xf) not in (0xa, 0xb): return None
    if (w >> 28) not in (0xe, 0xf): return None
    imm = w & 0xffffff
    if imm & 0x800000: imm -= 1 << 24
    t = base + o + 8 + (imm << 2)
    if (w >> 28) == 0xf: t += ((w >> 24) & 1) << 1
    return t

def arm_movwt(b, o):
    if o < 0 or o + 4 > len(b): return None
    w = u32(b, o)
    if (w & 0x0ff00000) != 0x03000000: return None
    rd = (w >> 12) & 0xf; lo = ((w >> 4) & 0xf000) | (w & 0xfff)
    for k in range(1, 6):
        if o + 4 * k + 4 > len(b): break
        v = u32(b, o + 4 * k)
        if (v & 0x0ff00000) == 0x03400000 and ((v >> 12) & 0xf) == rd:
            return ((((v >> 4) & 0xf000) | (v & 0xfff)) << 16 | lo, o + 4 * k)
    return None

def t32_mov16(b, o):          # Thumb-2 movw/movt: returns (is_movt, rd, imm16)
    if o < 0 or o + 4 > len(b): return None
    h1 = u16(b, o); h2 = u16(b, o + 2)
    op = h1 & 0xfbf0           # 11110 i 10x100 imm4; the bit at 0x80 selects movt
    if op in (0xf240, 0xf2c0) and (h2 & 0x8000) == 0:   # h2 = 0 imm3 Rd imm8 (b.w/bl have bit 15 set)
        imm = ((h1 & 0xf) << 12) | (((h1 >> 10) & 1) << 11) | (((h2 >> 12) & 7) << 8) | (h2 & 0xff)
        return (op == 0xf2c0, (h2 >> 8) & 0xf, imm)
    return None

def thumb_movwt(b, o):
    m = t32_mov16(b, o)
    if not m or m[0]: return None
    for k in range(2, 14, 2):
        n = t32_mov16(b, o + 2 + k)
        if n and n[0] and n[1] == m[1]: return (n[2] << 16 | m[2], o + 2 + k)
    return None

class Reloc:
    def __init__(self, rebuild=False):
        self._load_images()
        sig = self._cache_signature()
        self.cache_version = CACHE_VERSION; self.cache_sig = sig
        if not rebuild and os.path.exists(CACHE):
            try:
                with open(CACHE, 'rb') as f: cached = pickle.load(f)
            except Exception:
                cached = None
            if isinstance(cached, dict) and cached.get('cache_version') == CACHE_VERSION and cached.get('cache_sig') == sig:
                self.__dict__.update(cached); return
        self._build()
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        keep = {k: v for k, v in self.__dict__.items() if not k.startswith('img')}
        tmp = CACHE + '.%d.tmp' % os.getpid()
        try:
            with open(tmp, 'wb') as f: pickle.dump(keep, f)
            os.replace(tmp, CACHE)
        finally:
            if os.path.exists(tmp):
                try: os.remove(tmp)
                except OSError: pass

    def _load_images(self):
        self.img12 = open(D12 + 'program.plaintext.bin', 'rb').read(); self.img13 = open(D13 + 'program.plaintext.bin', 'rb').read()
        self.imgpb = {base: (open(D12 + n + '.plaintext.bin', 'rb').read(), open(D13 + n + '.plaintext.bin', 'rb').read()) for n, base in PB.items()}

    def _cache_signature(self):
        """Hash every input image so a changed firmware or tool version rebuilds a stale cache."""
        h = hashlib.sha256()
        for path in (D12 + 'program.plaintext.bin', D13 + 'program.plaintext.bin',
                     D12 + 'postboot1.plaintext.bin', D13 + 'postboot1.plaintext.bin',
                     D12 + 'postboot2.plaintext.bin', D13 + 'postboot2.plaintext.bin',
                     D12 + 'postboot5.plaintext.bin', D13 + 'postboot5.plaintext.bin'):
            with open(path, 'rb') as f:
                for chunk in iter(lambda: f.read(1 << 20), b''): h.update(chunk)
        return h.hexdigest()

    # ------------------------------------------------------------------------------------------------ model build
    def _anchors(self, b12, b13):
        def keys(b):
            a = np.frombuffer(b, np.uint8); idx = np.arange(0, len(a) - K, 2); h = np.zeros(len(idx), np.uint64)
            for j in range(K): h = h * np.uint64(1099511628211) + a[idx + j].astype(np.uint64)
            return idx, h
        i12, h12 = keys(b12); i13, h13 = keys(b13)
        u12, c12 = np.unique(h12, return_counts=True); u13, c13 = np.unique(h13, return_counts=True)
        sel = np.arange(0, len(i12), 8); hh = h12[sel]
        m = np.isin(hh, u12[c12 == 1]) & np.isin(hh, u13[c13 == 1])
        # reject blank windows
        sel = sel[m]; hh = h12[sel]
        s13 = np.argsort(h13); pos = np.searchsorted(h13[s13], hh)
        o12 = i12[sel]; o13 = i13[s13[pos]]
        return o12, (o13.astype(np.int64) - o12.astype(np.int64))

    def _build(self):
        b12, b13 = self.img12, self.img13
        a12 = np.frombuffer(b12, np.uint8); a13 = np.frombuffer(b13, np.uint8)
        o12, d = self._anchors(b12, b13)
        # drop isolated anchors whose delta differs from both neighbours (spurious matches)
        good = np.ones(len(d), bool); good[1:-1] = ~((d[1:-1] != d[:-2]) & (d[1:-1] != d[2:]))
        good &= np.abs(d) <= 0x400                       # real shifts are -0x8..+0x110; larger = spurious (image tail/padding)
        o12 = o12[good]; d = d[good]
        END = 0x7bd2c7 + 0x40; self.END = END
        x = np.arange(END); i = np.searchsorted(o12, x, 'right') - 1
        ip = np.clip(i, 0, len(o12) - 1); inx = np.clip(i + 1, 0, len(o12) - 1)
        mapped = (i >= 0) & (d[ip] == d[inx]); dl = np.where(mapped, d[ip], 0).astype(np.int32)
        x13 = np.clip(x + dl, 0, len(a13) - 1)
        diff = mapped & (a12[:END] != a13[x13])
        self.mapped = mapped; self.dl = dl
        mp = lambda a: (a + int(dl[(a & ~1) - BASE])) if 0 <= (a & ~1) - BASE < END and mapped[(a & ~1) - BASE] else None
        near = lambda a: int(dl[max(0, min(END - 1, (a & ~1) - BASE))])
        expl = np.zeros(END, bool); ram_pairs = collections.Counter(); counts = collections.Counter()
        def ramok(v12, v13): return (0x01c00000 <= v12 < 0x08000000 and 0x01c00000 <= v13 < 0x08000000 and abs(v13 - v12) <= 0x1000) or \
                                   (0x40000 <= v12 < 0x56000 and 0x40000 <= v13 < 0x56000 and abs(v13 - v12) <= 0x100)
        dpos = np.nonzero(diff)[0]
        for w in np.unique(dpos & ~3).tolist():                      # absolute words
            dd = int(dl[w]); w13 = w + dd
            if w13 % 4 or w13 + 4 > len(b13): continue
            v12 = u32(b12, w); v13 = u32(b13, w13)
            if 0x20000 <= (v12 & ~1) < 0x920000 and mp(v12) == v13: expl[w:w + 4] = True; counts['ptr'] += 1; continue
            if ramok(v12, v13): ram_pairs[(v12, v13)] += 1; expl[w:w + 4] = True; counts['ramlit'] += 1
        rem = np.nonzero(diff & ~expl)[0]
        for h in np.unique(np.concatenate([rem & ~1, (rem & ~1) - 2])).tolist():   # Thumb BL / B.W / BLX
            if h < 0 or expl[h]: continue
            t12 = thumb_bl(b12, h, BASE)
            if t12 is None: continue
            t13 = thumb_bl(b13, h + int(dl[h]), BASE)
            if t13 is None: continue
            m = mp(t12)
            if (m is not None and m == t13) or (m is None and BASE <= t12 < 0x920000 and abs(t13 - (t12 + near(t12))) <= 0x200) or (not (BASE <= t12 < 0x920000) and t13 == t12):
                expl[h:h + 4] = True; counts['tbl'] += 1
        rem = np.nonzero(diff & ~expl)[0]; cand = set()
        for p in rem.tolist():
            for k in range(0, 14, 2): cand.add((p & ~1) - k)
        for w in sorted(cand):                                        # ARM BL, ARM/Thumb movw/movt
            if w < 0 or w >= END or expl[w]: continue
            dd = int(dl[w])
            if w % 4 == 0 and (w + dd) % 4 == 0:
                t12 = arm_bl(b12, w, BASE)
                if t12 is not None:
                    t13 = arm_bl(b13, w + dd, BASE); m = mp(t12)
                    if t13 is not None and ((m is not None and m == t13) or (m is None and BASE <= t12 < 0x920000 and abs(t13 - (t12 + near(t12))) <= 0x200) or (not (BASE <= t12 < 0x920000) and t13 == t12)):
                        expl[w:w + 4] = True; counts['abl'] += 1; continue
                r12 = arm_movwt(b12, w)
                if r12:
                    r13 = arm_movwt(b13, w + dd)
                    if r13 and ((0x20000 <= r12[0] < 0x920000 and mp(r12[0]) == r13[0]) or ramok(r12[0], r13[0])):
                        if ramok(r12[0], r13[0]): ram_pairs[(r12[0], r13[0])] += 1
                        expl[w:w + 4] = True; expl[r12[1]:r12[1] + 4] = True; counts['amov'] += 1; continue
            r12 = thumb_movwt(b12, w)
            if r12:
                r13 = thumb_movwt(b13, w + dd)
                if r13 and ((0x20000 <= r12[0] < 0x920000 and mp(r12[0]) == r13[0]) or ramok(r12[0], r13[0])):
                    if ramok(r12[0], r13[0]): ram_pairs[(r12[0], r13[0])] += 1
                    expl[w:w + 4] = True; expl[r12[1]:r12[1] + 4] = True; counts['tmov'] += 1
        self.real = diff & ~expl; self.counts = dict(counts); self.ndiff = int(diff.sum())
        # RAM evidence: identical literal words in mapped code + pairs; also pb modules (unmoved): identical RAM words
        ev = collections.defaultdict(collections.Counter)
        for (p, q), n in ram_pairs.items(): ev[p][q - p] += n
        w12 = np.frombuffer(b12[:END & ~3], '<u4'); idw = np.arange(len(w12)) * 4
        ok = mapped[idw] & ((idw + dl[idw]) % 4 == 0) & (idw + dl[idw] + 4 <= len(b13))
        w13a = np.frombuffer(b13[:len(b13) & ~3], '<u4'); w13v = np.zeros_like(w12)
        w13v[ok] = w13a[(idw[ok] + dl[idw[ok]]) // 4]
        inr = ok & (((w12 >= 0x01c00000) & (w12 < 0x08000000)) | ((w12 >= 0x40000) & (w12 < 0x56000) & (idw < CODE_END - BASE))) & (w12 == w13v)
        for v in w12[inr].tolist(): ev[v][0] += 1
        for base, (p12, p13) in self.imgpb.items():
            q12 = np.frombuffer(p12[:len(p12) & ~3], '<u4'); q13 = np.frombuffer(p13[:len(p13) & ~3], '<u4')
            sel = (q12 == q13) & (q12 >= 0x03c00000) & (q12 < 0x08000000)
            for v in q12[sel].tolist(): ev[v][0] += 1
            dsel = (q12 != q13) & (q12 >= 0x01c00000) & (q12 < 0x08000000) & (np.abs(q13.astype(np.int64) - q12.astype(np.int64)) <= 0x1000)
            for p, q in zip(q12[dsel].tolist(), q13[dsel].tolist()): ev[p][q - p] += 1
        self.ev = {k: dict(v) for k, v in ev.items()}; self.evk = sorted(self.ev)
        # functions
        def funcs(b):
            a = np.frombuffer(b[:CODE_END - BASE], '<u2').astype(np.int64); h1 = a[:-1]; h2 = a[1:]
            idx = np.nonzero(((h1 & 0xf800) == 0xf000) & ((h2 & 0xd000) == 0xd000))[0]
            S = (h1[idx] >> 10) & 1; J1 = (h2[idx] >> 13) & 1; J2 = (h2[idx] >> 11) & 1
            off = (S << 24) | ((1 - (J1 ^ S)) << 23) | ((1 - (J2 ^ S)) << 22) | ((h1[idx] & 0x3ff) << 12) | ((h2[idx] & 0x7ff) << 1)
            t = idx * 2 + 4 + off - (S << 25); t = t[(t >= 0) & (t < CODE_END - BASE - 4)]
            st = set(x for x in np.unique(t).tolist() if (u16(b, x) & 0xfe00) == 0xb400 or u16(b, x) == 0xe92d)
            w = np.frombuffer(b[:CODE_END - BASE], '<u4').astype(np.int64); ia = np.nonzero((w >> 24) == 0xeb)[0]
            imm = w[ia] & 0xffffff; imm = np.where(imm & 0x800000, imm - (1 << 24), imm); ta = ia * 4 + 8 + imm * 4
            st |= set(x for x in np.unique(ta[(ta >= 0) & (ta < CODE_END - BASE - 4)]).tolist() if (u32(b, x) & 0xffff4000) == 0xe92d4000)
            return sorted(st)
        def nh(b, s, e):
            body = bytearray(b[s:e]); n = len(body)
            for o in range(0, n - 3, 2):
                if (body[o + 1] & 0xf8) == 0xf0 and (body[o + 3] & 0xc0) in (0xc0, 0x80): body[o:o + 4] = bytes(4)
                elif (body[o + 1] & 0xfb) == 0xf2 and (body[o] & 0x70) in (0x40, 0xc0) and (body[o+1] & 0xfb) == 0xf2: body[o:o + 4] = bytes(4)
            for o in range((-s) % 4, n - 3, 4):
                v = struct.unpack_from('<I', body, o)[0]
                if 0x20000 <= v < 0x8000000 or (v >> 24) == 0xeb or ((v & 0x0ff00000) in (0x03000000, 0x03400000) and (v >> 28) == 0xe):
                    body[o:o + 4] = bytes(4)
            return hashlib.sha1(bytes(body)).digest()
        F12 = funcs(b12); F13 = funcs(b13)
        def hs(F, b): return {s: nh(b, s, min(F[i + 1] if i + 1 < len(F) else s + 64, s + 4096)) for i, s in enumerate(F)}
        H12 = hs(F12, b12); H13 = hs(F13, b13)
        c12 = collections.Counter(H12.values()); c13 = collections.Counter(H13.values()); inv = {h: s for s, h in H13.items()}
        self.F12 = F12; self.fmap = {s: inv[h] for s, h in H12.items() if c12[h] == 1 and c13[h] == 1}
        self.fstat = dict(n12=len(F12), n13=len(F13), unique=len(self.fmap))

    # ------------------------------------------------------------------------------------------------ queries
    def region(self, a):
        a0 = a & ~1
        for lo, hi in NOVA_OWN:
            if lo <= a0 < hi: return 'nova_own'
        if 0x40000 <= a0 < 0x56000: return 'settings_ram'
        if BASE <= a0 < 0x920000: return 'program_code' if a0 < CODE_END else 'program_data'
        for n, b in PB.items():
            if b <= a0 < b + len(self.imgpb[b][0]): return n
        if 0x01c00000 <= a0 < 0x08000000: return 'ram'
        if 0x10000000 <= a0 < 0x18000000: return 'ram_uncached'
        if a0 >= 0x40000000: return 'mmio'
        return None

    def _ram(self, a):
        ev, evk = self.ev, self.evk
        if a in ev:
            c = ev[a]
            if len(c) == 1: d = next(iter(c)); return d, 'high', f'literal pair(s) name this exact address (n={c[d]}, delta {d:+#x})'
            return None, 'REFUSE', f'conflicting literal evidence {c}'
        i = bisect.bisect_left(evk, a)
        lo = evk[i - 1] if i > 0 else None; hi = evk[i] if i < len(evk) else None
        def dom(k):
            c = ev[k]; return next(iter(c)) if len(c) == 1 else None
        dlo = dom(lo) if lo is not None else None; dhi = dom(hi) if hi is not None else None
        if lo is not None and hi is not None and dlo is not None and dlo == dhi:
            gap = hi - lo
            conf = 'high' if gap <= 0x400 or dlo == 0 and self._zero_zone(lo, hi) else 'medium'
            return a + dlo - a, conf, f'bracketed by literal evidence {lo:#x}..{hi:#x} (both delta {dlo:+#x}, span {gap:#x})'
        return None, 'REFUSE', f'no consistent literal evidence (below {lo and hex(lo)}:{dlo}, above {hi and hex(hi)}:{dhi})'

    DATA_LO, DATA_IMG_END, DATA_HI, DATA_OFF = 0x01d20000, 0x01d8cbdb, 0x01dad000, 0x15af914
    def _data_model(self, a):
        """program .data/.bss window: RAM = program image address + 0x15af914 (v1.2) / + 0x15af814 (v1.3), so the RAM delta
        is the program shift of the initialiser minus 0x100; .bss after the initialiser moves with the end of the image (+0x10)."""
        if self.DATA_LO <= a < self.DATA_IMG_END:
            p = a - self.DATA_OFF; off = p - BASE
            if 0 <= off < self.END and self.mapped[off]:
                lo, hi = max(0, off - WIN), min(self.END, off + WIN)
                clean = (not self.real[lo:hi].any()) and self.mapped[lo:hi].all()
                if abs(int(self.dl[off]) - 0x100) > 0x40: return None, f'.data initialiser at program {p:#x}: implausible segment {int(self.dl[off]):+#x}'
                return int(self.dl[off]) - 0x100, f'.data initialiser at program {p:#x} (segment {int(self.dl[off]):+#x}' + (', initialiser bytes identical)' if clean else ', initialiser bytes CHANGED nearby)')
            return None, f'.data initialiser at program {p:#x} lies in a shift-map gap'
        if self.DATA_IMG_END <= a < self.DATA_HI: return 0x10, '.bss after the initialiser (moves with the image end, +0x10)'
        return 0, 'outside the program .data/.bss window (unmoved)'

    def _zero_zone(self, lo, hi):   # delta-0 zone: everything outside the program .data window is unmoved
        return lo >= 0x01dad000 or hi < 0x01d78544

    MANUAL = None
    def manual(self):
        if Reloc.MANUAL is None:
            Reloc.MANUAL = {}
            p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'manual_v13.tsv')
            if os.path.exists(p):
                for l in open(p):
                    if l.startswith('#') or not l.strip(): continue
                    f = l.rstrip('\n').split('\t'); Reloc.MANUAL[int(f[0], 16)] = (int(f[1], 16), f[2])
        return Reloc.MANUAL

    def reloc(self, a):
        m = self.manual().get(a & ~1)
        if m is not None:
            return dict(addr=a, region=self.region(a), new=m[0] | (a & 1), conf='high', evidence='MANUAL (port13/manual_v13.tsv): ' + m[1])
        reg = self.region(a); thumb = a & 1; a0 = a & ~1
        r = dict(addr=a, region=reg, new=None, conf='REFUSE', evidence='')
        if reg in (None, 'nova_own', 'mmio'):
            r.update(new=a, conf='high', evidence=f'{reg or "outside firmware"}: version-independent'); return r
        if reg in ('program_code', 'program_data'):
            off = a0 - BASE
            if off >= self.END or not self.mapped[off]:
                r['evidence'] = 'inside an insertion/deletion gap of the shift map'; return r
            d = int(self.dl[off]); new = a + d
            lo, hi = max(0, off - WIN), min(self.END, off + WIN)
            win_ok = (not self.real[lo:hi].any()) and self.mapped[lo:hi].all()
            ev = [f'shift-map segment delta {d:+#x}']
            if reg == 'program_code':
                i = bisect.bisect_right(self.F12, off) - 1
                if i >= 0:
                    s = self.F12[i]; e = self.F12[i + 1] if i + 1 < len(self.F12) else s + 64
                    if off < e:
                        t = self.fmap.get(s)
                        if t is not None: ev.append(f'fn {s+BASE:#x}+{off-s:#x} hash-matched to {t+BASE:#x}' + ('' if t - s == d else f' (MISMATCH: fn delta {t-s:+#x})'))
                        else:
                            nch = int(self.real[s:e].sum()); ng = int((~self.mapped[s:e]).sum())
                            ev.append(f'fn {s+BASE:#x}+{off-s:#x} not hash-unique ({nch} changed B, {ng} gap B in fn)')
                        if t is not None and t - s != d: r['evidence'] = '; '.join(ev); return r
            else:
                ev.append('data')
            if not win_ok:
                ev.append(f'genuine change within +-{WIN} B'); r['evidence'] = '; '.join(ev); return r
            ev.append(f'+-{WIN} B identical after relocation')
            r.update(new=new, conf='high', evidence='; '.join(ev)); return r
        if reg in PB:
            base = PB[reg]; p12, p13 = self.imgpb[base]; off = a0 - base
            lo, hi = max(0, off - WIN), off + WIN
            diffs = [o for o in range(lo, min(hi, len(p12))) if p12[o] != p13[o]]
            ok = True
            for o in diffs:                       # each differing byte must belong to a BL into program or a program literal
                good = False
                for h in range((o & ~1) - 2, (o & ~1) + 1, 2):
                    t12 = thumb_bl(p12, h, base); t13 = thumb_bl(p13, h, base)
                    if t12 is not None and t13 is not None and BASE <= t12 < 0x920000:
                        m = self.reloc(t12 | 1)['new']
                        if m is not None and (m & ~1) == t13 or abs(t13 - t12) <= 0x200: good = True
                w = o & ~3; v12 = u32(p12, w); v13 = u32(p13, w)
                if BASE <= (v12 & ~1) < 0x920000 and abs(v13 - v12) <= 0x200: good = True
                if not good: ok = False
            if ok:
                r.update(new=a, conf='high', evidence=f'{reg} not moved; +-{WIN} B identical' + (f' except {len(diffs)} B of relocated BL/literal' if diffs else ''))
            else: r['evidence'] = f'{reg}: unexplained byte change within +-{WIN} B'
            return r
        if reg in ('settings_ram', 'ram', 'ram_uncached'):
            q = a0 & ~0x10000000 if reg == 'ram_uncached' else a0
            d, conf, why = self._ram(q)
            if reg != 'settings_ram':
                md, mwhy = self._data_model(q)
                if d is not None and md is not None and d == md:
                    if conf == 'medium': conf = 'high'
                    why += '; agrees with ' + mwhy
                elif d is not None and md is not None and d != md:
                    r['evidence'] = f'literal evidence {d:+#x} disagrees with layout model {md:+#x} ({mwhy})'; return r
                elif d is None and md is not None and self.DATA_LO <= q < self.DATA_HI:
                    d, conf, why = md, 'medium', why + '; layout model only: ' + mwhy
            if d is None and reg == 'ram' and q >= 0x05000000:
                d, conf, why = 0, 'medium', 'above all program-referenced RAM (frame buffers/arenas): run-time allocated, no literal; .bss/heap unmoved -> delta 0 assumed'
            if d is None and reg == 'settings_ram':
                r['evidence'] = why; return r
            if d is None: r['evidence'] = why; return r
            r.update(new=a + d, conf=conf, evidence=why); return r
        r['evidence'] = 'unhandled region'; return r

    def bytes12(self, a, n): return self._bytes(a, n, 0)
    def bytes13(self, a, n): return self._bytes(a, n, 1)
    def _bytes(self, a, n, v):
        a0 = a & ~1
        if BASE <= a0 < 0x920000 and not (0x40000 <= a0 < 0x56000): b = (self.img12, self.img13)[v]; return b[a0 - BASE:a0 - BASE + n]
        for base, imgs in self.imgpb.items():
            if base <= a0 < base + len(imgs[0]): return imgs[v][a0 - base:a0 - base + n]
        return None

def main():
    args = sys.argv[1:]; js = '--json' in args; args = [x for x in args if not x.startswith('--')]
    if not args: print(__doc__); return
    R = Reloc('--rebuild' in sys.argv)
    out = []
    for s in args:
        r = R.reloc(int(s, 0)); out.append(r)
        if not js: print(f"{r['addr']:#010x} -> {(hex(r['new']) if r['new'] is not None else '-'):>10s}  {r['conf']:6s} {r['region']}: {r['evidence']}")
    if js: print(json.dumps(out, indent=1))

if __name__ == '__main__':
    main()
