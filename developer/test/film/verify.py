#!/usr/bin/env python3
"""Film shelf verification (build 2; build 3: t3mujinpack sources, a-ref column, subtle check): does every shelf film visibly change the picture, and does our 9^3 table
match its source?

For every shelf film with a LUT (src/looks.c via gen/mklooks.all_looks, tables from out/NOVALUTS.BIN) and two images:
  (i)  the Film-Luts test image (tmp/nightFEAT/clones/Film-Luts/test_image.jpg)
  (ii) the owner's photo dumps/shots/vlog_day/P1830518: its JPEG is NOT used (the vlog_day JPEGs are V-Log / test
       shots), the .RW2 is developed with rawpy (camera WB, sRGB, auto brightness) to a normal display image
the script renders
  (a) the source: the Film-Luts 13^3 cube (float, trilinear in RGB) or the recipe function (float), and
  (b) the camera path: RGB -> YCbCr BT.601 full range -> trilinear on the 9^3 lattice (nodes 0,32,..,224,255),
      6-bit node value -> code 4v (v <= 56) / 224 + (v-56)*31/7 (as mod/src/lutc.c) -> RGB, strength 100,
and reports CIEDE2000 (sRGB D65 -> CIELAB): (a) vs (b) and (b) vs the unprocessed image, mean and 95th percentile,
pooled over both images. Films whose mean dE(film, unprocessed) is below 4 are flagged. It also compares the old
point-sampled conversion with the fitted one (same metric, (a) vs (b)), checks the strength blend (0/25/50/75/100
toward the identity table must give non-decreasing dE to the unprocessed image) and writes
  out/film_report.txt, out/films_sheet.png (path (b) on the owner photo, every shelf film + the unprocessed tile).
Usage: verify.py [--quick]
"""
import os, sys, collections
import numpy as np
from PIL import Image, ImageDraw, ImageFont
HERE = os.path.dirname(os.path.abspath(__file__)); MOD = os.path.join(HERE, '..', '..'); ROOT = os.path.abspath(os.environ.get('GX80_ROOT', os.path.join(MOD, '..')))
sys.path.insert(0, os.path.join(MOD, 'gen')); sys.path.insert(0, os.path.join(MOD, 'tools'))
import cube2gx3 as C, mkluts, mklooks
TMP = os.path.join(ROOT, 'tmp', 'build2', 'film', 'img'); os.makedirs(TMP, exist_ok=True)   # image cache
QUICK = '--quick' in sys.argv
THRESH = 4.0


FT = os.path.join(ROOT, 'dumps', 'shots', 'filmtest', 'dev')
SHEET_PHOTOS = ['P1830310_raw', 'P1830015_raw', 'P1830253_raw']   # skin / street + sky / indoor


def load_filmtest():
    """the owner's 27 photos (18 developed from RAW, 9 camera JPEGs), downscaled to 600 px (cached)"""
    out = {}
    for f in sorted(os.listdir(FT)):
        p = os.path.join(TMP, 'ft_' + f.split('.')[0] + '_600.png')
        if not os.path.exists(p):
            im = Image.open(os.path.join(FT, f)).convert('RGB'); im.thumbnail((600, 600), Image.LANCZOS); im.save(p)
        out[f.split('.')[0]] = np.asarray(Image.open(p).convert('RGB')).astype(np.float64)
    return out


def load_images():
    p1 = os.path.join(TMP, 'test_image_512.png')
    if not os.path.exists(p1):
        im = Image.open(os.path.join(mkluts.FILM, 'test_image.jpg')).convert('RGB'); im.thumbnail((512, 512), Image.LANCZOS); im.save(p1)
    p2 = os.path.join(TMP, 'P1830518_dev_512.png')
    if not os.path.exists(p2):
        import rawpy
        r = rawpy.imread(os.path.join(ROOT, 'dumps', 'shots', 'vlog_day', 'P1830518.RW2'))
        a = r.postprocess(use_camera_wb=True, output_color=rawpy.ColorSpace.sRGB, auto_bright_thr=0.005, output_bps=8, half_size=True)
        im = Image.fromarray(a); im.thumbnail((512, 512), Image.LANCZOS); im.save(p2)
    return [np.asarray(Image.open(p).convert('RGB')).astype(np.float64) for p in (p1, p2)]


def source_fn(src):
    if src.startswith('pack:'):
        assert src == 'pack:Mono (luma only)'
        return lambda x: np.repeat((0.299 * x[..., 0:1] + 0.587 * x[..., 1:2] + 0.114 * x[..., 2:3]), 3, -1)
    return mkluts.source_fn(src)


def de(a, b): return C.de2000(C.srgb8_to_lab(np.clip(a, 0, 255)), C.srgb8_to_lab(np.clip(b, 0, 255)))


def main():
    imgs = load_images(); H2, W2 = imgs[1].shape[:2]
    ft = load_filmtest()
    sets = [imgs[0][::2, ::2].reshape(-1, 3)] + [im[::3, ::3].reshape(-1, 3) for im in ft.values()]
    px = np.concatenate(sets); n1 = len(sets[0])
    held = np.zeros(len(px), bool); o = n1                           # odd-indexed filmtest photos: not used by the fit
    for i, st in enumerate(sets[1:]): held[o:o + len(st)] = i % 2 == 1; o += len(st)
    before = mkluts.read_pack(sys.argv[sys.argv.index('--before') + 1]) if '--before' in sys.argv else None
    own = imgs[1].reshape(-1, 3)
    sh = [ft[k] for k in SHEET_PHOTOS]; shp = np.concatenate([im.reshape(-1, 3) for im in sh])
    shelf_tiles = collections.defaultdict(list)
    pack = mkluts.read_pack(); looks = mklooks.all_looks()
    films = [l for l in looks if l['lut'] >= 0]
    rows = []; tiles = []
    for l in films:
        name, src = l['name'], l['source']
        t = pack[l['lut']][2]; assert pack[l['lut']][0] == l['lutname']
        fn = source_fn(src)
        a = np.clip(fn(px / 255.0) * 255.0, 0, 255)
        b = np.clip(C.apply_table_rgb(t, px), 0, 255)
        d_ab = de(a, b); d_br = de(b, px); d_ar = de(a, px)
        r = dict(name=name, shelf=l['shelf'], kind='Recipe' if src.startswith('recipe:') else 'T3M' if src.startswith('dtstyle:') else 'LUT', lut=l['lut'], lutname=l['lutname'],
                 ab_mean=d_ab.mean(), ab_p95=np.percentile(d_ab, 95), br_mean=d_br.mean(), br_p95=np.percentile(d_br, 95),
                 br_img1=d_br[:n1].mean(), br_img2=d_br[n1:].mean(), ar_mean=d_ar.mean(), ar_p95=np.percentile(d_ar, 95), ar_img2=d_ar[n1:].mean(), ab_held=d_ab[held].mean(), ab_held95=np.percentile(d_ab[held], 95))
        if before is not None:
            d0 = de(a, np.clip(C.apply_table_rgb(before[l['lut']][2], px), 0, 255))
            r.update(bf_mean=d0.mean(), bf_p95=np.percentile(d0, 95), bf_held=d0[held].mean(), bf_held95=np.percentile(d0[held], 95))
        if not QUICK:
            tp = C.table_point(fn) if ':' in src else C.build_table(*C.read_cube(os.path.join(mkluts.FILM, 'luts', src + '.cube')))
            bp = np.clip(C.apply_table_rgb(tp, px), 0, 255); dp = de(a, bp)
            r.update(pt_mean=dp.mean(), pt_p95=np.percentile(dp, 95))
            ss = [de(np.clip(C.apply_table_rgb(C.blend_identity(t, s), px), 0, 255), px).mean() for s in (0, 25, 50, 75, 100)]
            r.update(strength=ss, mono_ok=all(ss[i] <= ss[i + 1] + 0.05 for i in range(4)))
        rows.append(r)
        tiles.append((name, r['br_mean'], np.clip(C.apply_table_rgb(t, own), 0, 255).reshape(H2, W2, 3)))
        bs = np.clip(C.apply_table_rgb(t, shp), 0, 255); o = 0; row = []
        for im in sh: n = im.shape[0] * im.shape[1]; row.append(bs[o:o + n].reshape(im.shape)); o += n
        shelf_tiles[l['shelf']].append((name, r['br_mean'], row))
        print('%-17s %-8s ab %.2f/%.2f  film-vs-ref %.2f (img %.2f / %.2f)%s' % (name, l['shelf'], r['ab_mean'], r['ab_p95'], r['br_mean'], r['br_img1'], r['br_img2'],
              '' if QUICK else '  point %.2f  strength %s %s' % (r['pt_mean'], ' '.join('%.1f' % x for x in r['strength']), 'ok' if r['mono_ok'] else 'NOT MONOTONIC')), flush=True)
    report(rows, looks)
    sheet(tiles, imgs[1])
    for k, v in shelf_tiles.items(): shelf_sheet(k, v, sh)


def report(rows, looks):
    L = []
    L.append('NOVA build 3 film shelf report (generated by mod/test/film/verify.py)')
    L.append('Images: Film-Luts test_image.jpg (512 px, every 2nd pixel; column img1) + the owner\'s 27 photos in dumps/shots/filmtest/dev')
    L.append('(18 developed from RAW, 9 camera JPEGs; 600 px, every 3rd pixel; column img2). dE = CIEDE2000. films_sheet.png: owner photo')
    L.append('vlog_day/P1830518.RW2 developed with rawpy (the vlog_day JPEGs are V-Log/test shots); films_sheet_<shelf>.png: 3 filmtest photos.')
    L.append('(a) = source, float: Film-Luts 13^3 cube, t3mujinpack darktable style (kind T3M, gen/t3mujin.py) or NOVA recipe function;')
    L.append('(b) = 9^3 table as the camera applies it (YCbCr BT.601')
    L.append('full range, trilinear on nodes 0,32..224,255, node value v -> 4v / 224+(v-56)*31/7), strength 100. "ref" = unprocessed.')
    L.append('Films flagged "<4" have mean dE(b, ref) below %.1f. a-ref = mean dE(source, ref): the film\'s own effect without our table.' % THRESH)
    L.append('')
    hdr = '%-17s %-8s %-6s %4s %-20s %7s %7s %7s %7s %6s %6s' % ('film', 'shelf', 'kind', 'rec', 'pack name', 'a-b mn', 'a-b p95', 'b-ref', 'b-ref95', 'img1', 'img2') + ' %6s' % 'a-ref'
    if 'pt_mean' in rows[0]: hdr += ' %7s %7s  %s' % ('pt a-b', 'pt p95', 'strength 0/25/50/75/100 -> dE(b,ref)')
    L.append(hdr); L.append('-' * len(hdr))
    for r in rows:
        s = '%-17s %-8s %-6s %4d %-20s %7.2f %7.2f %7.2f %7.2f %6.2f %6.2f' % (r['name'], r['shelf'], r['kind'], r['lut'], r['lutname'], r['ab_mean'], r['ab_p95'],
                                                                         r['br_mean'], r['br_p95'], r['br_img1'], r['br_img2']) + ' %6.2f' % r['ar_mean']
        if 'pt_mean' in r: s += ' %7.2f %7.2f  %s%s' % (r['pt_mean'], r['pt_p95'], ' '.join('%4.1f' % x for x in r['strength']), '' if r['mono_ok'] else ' NOT MONOTONIC')
        s += ' held %.2f/%.2f' % (r['ab_held'], r['ab_held95'])
        if r['br_mean'] < THRESH: s += '  <4'
        L.append(s)
    L.append('')
    cnt = collections.Counter(r['kind'] for r in rows)
    L.append('Summary')
    L.append('  shelf entries: %d (%d LUT-based films incl. L.Monochrome D, %d t3mujinpack films, %d NOVA recipe LUTs, %d Lumix tone-record styles)' % (
        len(looks), cnt['LUT'], cnt['T3M'], cnt['Recipe'], sum(1 for l in looks if l['lut'] < 0)))
    import looks_lib as LL
    L.append('  dropped: %d (%s)' % (len(LL.DROPPED), ', '.join(n for n, _ in LL.DROPPED)))
    for sh in ('COLOUR', 'SLIDE', 'B&W', 'CINE', 'CREATIVE'):
        v = [r['br_mean'] for r in rows if r['shelf'] == sh]
        w = min((r for r in rows if r['shelf'] == sh), key=lambda r: r['br_mean'])
        va = [r['ar_mean'] for r in rows if r['shelf'] == sh]
        L.append('  %-8s n=%2d  dE(film, unprocessed) median %.2f  min %.2f (%s); source vs unprocessed median %.2f' % (sh, len(v), np.median(v), min(v), w['name'], np.median(va)))
    ab = [r['ab_mean'] for r in rows]
    L.append('  dE(source a, 9^3 table b): median of means %.2f, max mean %.2f (%s), median p95 %.2f, max p95 %.2f' % (
        np.median(ab), max(ab), max(rows, key=lambda r: r['ab_mean'])['name'], np.median([r['ab_p95'] for r in rows]), max(r['ab_p95'] for r in rows)))
    if 'pt_mean' in rows[0]:
        lr = [r for r in rows if r['kind'] == 'LUT']
        L.append('  conversion: point-sampled (old build_table / table_point) vs fitted (cube2gx3.fit_table), dE(a,b) over all films:')
        L.append('    mean of means %.2f -> %.2f, median %.2f -> %.2f, mean p95 %.2f -> %.2f; Film-Luts only: %.2f -> %.2f' % (
            np.mean([r['pt_mean'] for r in rows]), np.mean(ab), np.median([r['pt_mean'] for r in rows]), np.median(ab),
            np.mean([r['pt_p95'] for r in rows]), np.mean([r['ab_p95'] for r in rows]), np.mean([r['pt_mean'] for r in lr]), np.mean([r['ab_mean'] for r in lr])))
        bad = [r['name'] for r in rows if not r['mono_ok']]
        L.append('  strength blend toward identity monotonic: %s' % ('all films' if not bad else 'NOT for ' + ', '.join(bad)))
        L.append('    strength 50 / 100 dE(b, ref): median ratio %.2f' % np.median([r['strength'][2] / max(1e-6, r['strength'][4]) for r in rows]))
    L.append('  (a)-(b) on the held-out half of the owner photos (odd-indexed, not used by the fit): median mean %.2f, max mean %.2f, max p95 %.2f' % (
        np.median([r['ab_held'] for r in rows]), max(r['ab_held'] for r in rows), max(r['ab_held95'] for r in rows)))
    worst = sorted(rows, key=lambda r: -r['ab_p95'])[:6]
    L.append('  worst (a)-(b): ' + ', '.join('%s %.2f/%.2f' % (r['name'], r['ab_mean'], r['ab_p95']) for r in worst))
    L.append('  films over mean 2.5 or p95 6 for (a)-(b): %s' % (', '.join(r['name'] for r in rows if r['ab_mean'] > 2.5 or r['ab_p95'] > 6) or 'none'))
    if 'bf_mean' in rows[0]:
        L.append('  grid-only fit -> photo-weighted fit (mkluts.photo_samples), (a)-(b) all photos: mean of means %.2f -> %.2f, mean p95 %.2f -> %.2f;' % (
            np.mean([r['bf_mean'] for r in rows]), np.mean(ab), np.mean([r['bf_p95'] for r in rows]), np.mean([r['ab_p95'] for r in rows])))
        L.append('    held-out photos only: mean of means %.2f -> %.2f, mean p95 %.2f -> %.2f' % (np.mean([r['bf_held'] for r in rows]), np.mean([r['ab_held'] for r in rows]),
                 np.mean([r['bf_held95'] for r in rows]), np.mean([r['ab_held95'] for r in rows])))
        for r in sorted(rows, key=lambda r: -r['bf_p95'])[:8]:
            L.append('    %-17s mean %.2f -> %.2f   p95 %.2f -> %.2f   (held-out %.2f -> %.2f)' % (r['name'], r['bf_mean'], r['ab_mean'], r['bf_p95'], r['ab_p95'], r['bf_held'], r['ab_held']))
    low = [r['name'] for r in rows if r['br_mean'] < THRESH]
    L.append('  below threshold (mean dE(b, ref) < %.1f): %s' % (THRESH, ', '.join(low) if low else 'none'))
    L.append('  subtle check (build 3): film vs unprocessed with the SOURCE (a) and with our 9^3 table (b), mean / p95 over all images; owner photos only:')
    for r in rows:
        if r['br_mean'] < THRESH or r['ar_mean'] < THRESH:
            L.append('    %-17s source %.2f / %.2f   table %.2f / %.2f   ratio %.2f   photos: source %.2f table %.2f   (a-b %.2f)' % (r['name'], r['ar_mean'], r['ar_p95'], r['br_mean'], r['br_p95'], r['br_mean'] / r['ar_mean'], r['ar_img2'], r['br_img2'], r['ab_mean']))
    lr = [r['br_mean'] / r['ar_mean'] for r in rows if r['ar_mean'] > 0.5]
    L.append('  table effect / source effect over all films: median %.3f, min %.3f, max %.3f' % (np.median(lr), min(lr), max(lr)))
    open(os.path.join(MOD, 'out', 'film_report.txt'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L[-40:]))


def shelf_sheet(shelf, films, refs):
    """one column per film (unprocessed first), one row per photo"""
    TW = 220; ths = [int(r.shape[0] * TW / r.shape[1]) for r in refs]; LH = 36; COLS = 8
    cols = [('Unprocessed', None, refs)] + films
    nb = (len(cols) + COLS - 1) // COLS; bh = sum(ths) + LH
    S = Image.new('RGB', (COLS * TW, nb * bh), (24, 24, 24)); dr = ImageDraw.Draw(S)
    fdir = os.path.join(MOD, 'gen', 'fonts')
    try: f1 = ImageFont.truetype(os.path.join(fdir, 'BarlowCondensed-SemiBold.ttf'), 17); f2 = ImageFont.truetype(os.path.join(fdir, 'Barlow-Medium.ttf'), 13)
    except Exception: f1 = f2 = ImageFont.load_default()
    for i, (name, d, row) in enumerate(cols):
        x = (i % COLS) * TW; y = (i // COLS) * bh
        for im, th in zip(row, ths):
            S.paste(Image.fromarray(np.clip(im + 0.5, 0, 255).astype(np.uint8)).resize((TW, th), Image.LANCZOS), (x, y)); y += th
        dr.text((x + 6, y + 2), name, fill=(235, 235, 235), font=f1)
        dr.text((x + 6, y + 20), 'reference' if d is None else 'dE00 %.1f (all photos)' % d, fill=(255, 120, 100) if d is not None and d < THRESH else (170, 170, 170), font=f2)
    S.save(os.path.join(MOD, 'out', 'films_sheet_%s.png' % shelf.replace('&', '')))


def sheet(tiles, ref):
    TW = 240; th = int(ref.shape[0] * TW / ref.shape[1]); LH = 34; COLS = 10
    allt = [('Unprocessed', None, ref)] + tiles
    rows = (len(allt) + COLS - 1) // COLS
    S = Image.new('RGB', (COLS * TW, rows * (th + LH)), (24, 24, 24)); dr = ImageDraw.Draw(S)
    fdir = os.path.join(MOD, 'gen', 'fonts')
    try:
        f1 = ImageFont.truetype(os.path.join(fdir, 'BarlowCondensed-SemiBold.ttf'), 17); f2 = ImageFont.truetype(os.path.join(fdir, 'Barlow-Medium.ttf'), 13)
    except Exception:
        f1 = f2 = ImageFont.load_default()
    for i, (name, d, im) in enumerate(allt):
        x = (i % COLS) * TW; y = (i // COLS) * (th + LH)
        S.paste(Image.fromarray(np.clip(im + 0.5, 0, 255).astype(np.uint8)).resize((TW, th), Image.LANCZOS), (x, y))
        dr.text((x + 6, y + th + 2), name, fill=(235, 235, 235), font=f1)
        dr.text((x + 6, y + th + 19), 'reference' if d is None else 'dE00 %.1f' % d, fill=(255, 120, 100) if d is not None and d < THRESH else (170, 170, 170), font=f2)
    S.save(os.path.join(MOD, 'out', 'films_sheet.png'))


if __name__ == '__main__':
    main()
