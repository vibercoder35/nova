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

def find_audio(d, moov, msz):
    tr = moov + 8
    while tr + 8 <= moov + msz:
        tsz, t = box(d, tr, 'trak')
        if tsz < 8 or tr + tsz > moov + msz:
            fail('invalid trak box size %d at %#x' % (tsz, tr))
        if t == b'trak':
            lv = []; p = tr + 8; e = tr + tsz
            for nm in (b'mdia', b'minf', b'stbl'):
                while p + 8 <= e:
                    bs, t2 = box(d, p, nm.decode())
                    if bs < 8 or p + bs > e:
                        fail('invalid %s box size %d at %#x' % (nm.decode(), bs, p))
                    if t2 == nm: lv.append((p, bs)); e = p + bs; p += 8; break
                    p += bs
            if len(lv) == 3 and d.find(b'twos', lv[2][0], lv[2][0] + lv[2][1]) > 0:
                return tr, tsz, lv
        tr += tsz
    fail('no LPCM (twos) audio track')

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
    hit = d.find(b'free', stbl, min(stbl + ssz, len(d)))
    if hit < 0:
        fail('no free box in the audio stbl')
    fr = hit - 4; fsz, _ = box(d, fr, 'free')
    if fsz < 8:
        fail('invalid free box size %d at %#x' % (fsz, fr))
    hit = d.find(b'stts', fr + 8, min(fr + 200, len(d)))
    if hit < 0:
        fail('no stts box after the free box')
    nxt = hit - 4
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
    p = d.find(b'PANA')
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
