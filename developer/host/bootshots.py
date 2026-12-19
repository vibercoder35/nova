#!/usr/bin/env python3
"""phase 3: renders the start-up indicator (HUD chip) with the PC simulator -> PNGs (default out/s3/shots/).
usage: python3 host/bootshots.py [outdir]   (builds host/sim first)"""
import os, sys, subprocess
from PIL import Image
from sim_sources import SIM_SOURCES
MOD = os.path.abspath(os.path.dirname(os.path.abspath(__file__)) + '/..'); os.chdir(MOD)
OUT = sys.argv[1] if len(sys.argv) > 1 else 'out/s3/shots'; os.makedirs(OUT, exist_ok=True); TMP = 'out/sim/bootshots'; os.makedirs(TMP, exist_ok=True)
subprocess.run([os.environ.get('CC', 'cc'), '-O2', '-w', '-DCUBE_HOST', '-o', 'host/sim'] + SIM_SOURCES, check=True)
def run(script): subprocess.run(['host/sim', TMP, script], check=True, stdout=subprocess.DEVNULL)
# themes: Interface > Accent colour is cfg.theme (0 Lumix yellow, 1 Leica red, 2 Teal, 3 Mono) -- driven through the menu keys is long;
# the sim script language has no direct setter, so only the default theme is rendered in sequence, plus each stage once.
run('H b3 Zi Zp1 b2 !p1 Zp2 b1 !p2 Zp3 b1 !p3 Zr b30 @r1 b49 @f1 b6 @f2 b20 @gone')
names = [('p1', 'starting, settings loaded'), ('p2', 'hooks in'), ('p3', 'features applied'), ('r1', 'ready'), ('f1', 'fading (2.6 s)'), ('f2', 'fading (2.8 s)'), ('gone', 'gone (3.5 s)')]
crops = []
for n, _ in names:
    im = Image.open('%s/%s.ppm' % (TMP, n)).convert('RGB'); im.save('%s/indicator_%s_full.png' % (OUT, n)) if n in ('p2', 'r1') else None
    crops.append(im.crop((200, 112, 392, 156)).resize((192 * 3, 44 * 3), Image.NEAREST))
sheet = Image.new('RGB', (192 * 3, len(crops) * (44 * 3 + 6)), (30, 30, 30))
for i, c in enumerate(crops): sheet.paste(c, (0, i * (44 * 3 + 6)))
sheet.save(OUT + '/indicator_sequence_x3.png'); print('wrote', OUT)
