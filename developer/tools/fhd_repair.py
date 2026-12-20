#!/usr/bin/env python3
"""fhd_repair.py IN.MP4 OUT.MP4 -- PC repair of a hidden-FHD (LPCM "pro") clip from the GX80, the layout the camera
expects (NOVA b33 does the same in camera).

The camera's muxer writes, in the audio track's sample table, N stray bytes after a 'free' box declared 11 bytes; the
box sizes AND the absolute offsets in the PANA box both describe the file without those bytes. Repair: move the audio
tables + udta back by N and grow the top-level 'free' box after moov by N (mdat and chunk offsets unchanged).
Also accepts a clip already 'repaired' by NOVA b32 (sizes +N, PANA offsets left wrong): the six sizes are put back
first. Prints what it did; refuses anything else.
"""
import struct, sys

def fail(msg):
    sys.exit(msg)

def box(d, o, what='box'):
    if o < 0 or o + 8 > len(d):
        fail('truncated MP4 %s header at %#x' % (what, o))
    return struct.unpack_from('>I4s', d, o)

def stsd_has_twos(d, p, sz):
    """The stsd box at p has sample entry format 'twos' (LPCM)."""
    if sz < 16: return False
    count = struct.unpack_from('>I', d, p + 12)[0]
    q = p + 16; end = p + sz
    for _ in range(min(count, 100000)):
        if q + 8 > end: return False
        esz, fmt = box(d, q, 'stsd entry')
        if esz < 8 or q + esz > end: return False
        if fmt == b'twos': return True
        q += esz
    return False

def find_child(d, start, end, typ, what):
    p = start
    while p + 8 <= end:
        sz, t = box(d, p, what)
        if sz < 8 or p + sz > end:
            fail('invalid %s box size %d at %#x' % (what, sz, p))
        if t == typ: return p, sz
        p += sz
    return None

def find_audio(d, moov, msz):
    tr = moov + 8
    while tr + 8 <= moov + msz:
        tsz, t = box(d, tr, 'trak')
        if tsz < 8 or tr + tsz > moov + msz:
            fail('invalid trak box size %d at %#x' % (tsz, tr))
        if t == b'trak':
            mdia = find_child(d, tr + 8, tr + tsz, b'mdia', 'mdia')
            minf = find_child(d, mdia[0] + 8, mdia[0] + mdia[1], b'minf', 'minf') if mdia else None
            stbl = find_child(d, minf[0] + 8, minf[0] + minf[1], b'stbl', 'stbl') if minf else None
            if stbl:
                lv = [(mdia[0], mdia[1]), (minf[0], minf[1]), stbl]
                p = stbl[0] + 8; end = stbl[0] + stbl[1]
                while p + 8 <= end:
                    bs, t2 = box(d, p, 'stbl child')
                    if bs < 8 or p + bs > end: break
                    if t2 == b'stsd':
                        if stsd_has_twos(d, p, bs): return tr, tsz, lv
                        break
                    p += bs
        tr += tsz
    fail('no LPCM (twos) audio track')

def find_stbl_free(d, stbl, ssz):
    p = stbl + 8; end = stbl + ssz
    while p + 8 <= end:
        sz, t = box(d, p, 'stbl child')
        if sz < 8 or p + sz > end: break
        if t == b'free': return p, sz
        p += sz
    fail('no free box in the audio stbl')

def valid_stts(d, p):
    if p + 16 > len(d): return False
    sz, t = box(d, p, 'stts')
    if t != b'stts' or sz < 16 or (sz - 16) % 8 or p + sz > len(d): return False
    return struct.unpack_from('>I', d, p + 12)[0] == (sz - 16) // 8

def chain_ends_at(d, p, end):
    """Boxes from p must walk exactly to end (validates a candidate stts after the gap)."""
    if end > len(d): return False
    q = p
    while q < end:
        if q + 8 > end: return False
        sz, t = box(d, q, 'stbl child')
        if sz < 8 or q + sz > end: return False
        q += sz
    return q == end

def find_pana(d, moov, msz):
    """Walk moov -> udta -> PANA boxes only (never trust a PANA byte sequence inside another payload)."""
    p = moov + 8; end = moov + msz
    udta = None
    while p + 8 <= end:
        sz, t = box(d, p, 'moov child')
        if sz < 8 or p + sz > end: return None
        if t == b'udta': udta = (p, sz); break
        p += sz
    if udta is None: return None
    p = udta[0] + 8; end = udta[0] + udta[1]
    while p + 8 <= end:
        sz, t = box(d, p, 'udta child')
        if sz < 8 or p + sz > end: return None
        if t == b'PANA': return p
        p += sz
    return None

def repair(d):
    ft, t = box(d, 0, 'ftyp')
    if t != b'ftyp' or ft < 8 or ft > len(d):
        fail('bad ftyp box at 0')
    moov = ft
    msz, t = box(d, moov, 'moov')
    if t != b'moov' or msz < 8 or moov + msz > len(d):
        fail('bad moov box at %#x' % moov)
    tr, tsz, lv = find_audio(d, moov, msz); stbl, ssz = lv[2]
    if stbl + 8 > len(d):
        fail('stbl outside the file')
    fr, fsz = find_stbl_free(d, stbl, ssz)
    def candidate_ok(p):
        if p < fr + 11 or not valid_stts(d, p): return False
        n = p - (fr + 11)
        if fsz == 11: return chain_ends_at(d, p, stbl + ssz + n)
        if fsz == 11 + n: return chain_ends_at(d, p, stbl + ssz)
        return False
    nxt = fr + fsz if fsz > 11 and candidate_ok(fr + fsz) else None
    if nxt is None:
        for p in range(fr + 11, min(fr + 11 + 512, len(d) - 16)):
            if d[p + 4:p + 8] == b'stts' and candidate_ok(p):
                nxt = p; break
        if nxt is None:
            fail('no stts box after the free box')
    N = nxt - (fr + 11)
    if N <= 0:
        fail('no gap after the free box: not this defect (or already repaired)')
    if fsz == 11 + N:                                   # b32 repair: put the six sizes back
        for o, nm in ((fr, 'free'), (stbl, 'stbl'), (lv[1][0], 'minf'), (lv[0][0], 'mdia'), (tr, 'trak'), (moov, 'moov')):
            s, _ = box(d, o, nm)
            if s < 8 + N:
                fail('cannot subtract %#x from %s box size %d' % (N, nm, s))
            d[o:o + 4] = struct.pack('>I', s - N)
        print('b32-repaired file: six sizes put back (-%#x)' % N)
        msz, _ = box(d, moov, 'moov')
    elif fsz != 11:
        fail('free box size %d unexpected' % fsz)
    M_end = moov + msz; top = M_end + N
    tfz, tt = box(d, top, 'top-level free')
    if tt != b'free':
        fail('no free box after moov at %#x' % top)
    if fr + 11 + N < 0 or M_end + N > len(d):
        fail('repair gap extends past the file')
    blk = bytes(d[fr + 11 + N:M_end + N]); d[fr + 11:fr + 11 + len(blk)] = blk
    d[M_end:M_end + 8] = struct.pack('>I4s', tfz + N, b'free')
    box_start = find_pana(d, moov, msz)
    p = box_start + 4 if box_start is not None else -1
    if p >= 0 and p + 0x44 + 4 * 9 <= len(d):
        offs = [struct.unpack_from('>I', d, p + 0x40 + 4 * i)[0] for i in range(9)]
        names = []
        for o in offs:
            if o + 8 > len(d): names.append('?')
            else: names.append(box(d, o, 'PANA offset')[1].decode('latin1'))
        print('gap %#x removed; PANA offsets now ->' % N, names)
    else:
        print('gap %#x removed' % N)
    return d

def main(argv):
    if len(argv) != 3:
        fail(__doc__)
    try:
        with open(argv[1], 'rb') as f:
            d = bytearray(f.read())
    except OSError as e:
        fail('cannot read %s: %s' % (argv[1], e))
    out = repair(d)
    try:
        with open(argv[2], 'wb') as f:
            f.write(out)
    except OSError as e:
        fail('cannot write %s: %s' % (argv[2], e))

if __name__ == '__main__':
    main(sys.argv)
