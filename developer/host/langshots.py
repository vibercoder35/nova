#!/usr/bin/env python3
"""phase 4: contact sheets of both menus per language (PC simulator, out/NOVALANG.BIN) -> out/s4/shots/<code>_sheet.png
and a truncation report (texts cut with an ellipsis per screen, from g_text_cut is not visible here: the sheets are checked
by eye; the long-text screens are the Interface and Video pages and the S9 NOVA tab).
usage: python3 host/langshots.py [codes...]   (default: en it de fr es fi pl ru)"""
import os, sys, subprocess
from PIL import Image, ImageDraw
from sim_sources import SIM_SOURCES
MOD = os.path.abspath(os.path.dirname(os.path.abspath(__file__)) + '/..'); os.chdir(MOD)
OUT = 'out/s4/shots'; os.makedirs(OUT, exist_ok=True); TMP = 'out/sim/langshots'; os.makedirs(TMP, exist_ok=True)
subprocess.run([os.environ.get('CC', 'cc'), '-O2', '-w', '-DCUBE_HOST', '-o', 'host/sim'] + SIM_SOURCES, check=True)
IDX = {'en': 1, 'it': 2, 'de': 3, 'fr': 4, 'es': 5, 'pt': 6, 'nl': 7, 'sv': 8, 'da': 9, 'nb': 10, 'fi': 11, 'pl': 12, 'cs': 13, 'hu': 14, 'ro': 15, 'tr': 16, 'ru': 17, 'uk': 18, 'el': 19}
SHOTS = [('home', 'NOVA home'), ('video', 'NOVA Video'), ('iface', 'NOVA Interface'), ('tools', 'NOVA Tools'), ('expo', 'NOVA Exposure & Focus'), ('s9photo', 'S9 Photo tab'), ('s9nova', 'S9 NOVA tab'), ('s9iface', 'S9 NOVA > Interface')]
codes = sys.argv[1:] or ['en', 'it', 'de', 'fr', 'es', 'fi', 'pl', 'ru']
for code in codes:
    d = '%s/%s' % (TMP, code); os.makedirs(d, exist_ok=True)
    script = 'Zl%d b20 M1 !home T1 !video T5 !iface T6 !tools T2 !expo B B B H b5 E1 O b6 !s9photo Z4,0,0,2 b6 !s9nova Z4,5,0,2 b6 !s9iface' % IDX[code]
    subprocess.run(['host/sim', d, script], check=True, stdout=subprocess.DEVNULL)
    ims = [Image.open('%s/%s.ppm' % (d, n)).convert('RGB') for n, _ in SHOTS]
    W, H = 360, 240; sheet = Image.new('RGB', (W * 4, (H + 18) * 2), (24, 24, 24)); dr = ImageDraw.Draw(sheet)
    for i, (im, (n, t)) in enumerate(zip(ims, SHOTS)):
        x, y = (i % 4) * W, (i // 4) * (H + 18); sheet.paste(im.resize((W, H), Image.LANCZOS), (x, y + 18)); dr.text((x + 4, y + 3), '%s  %s' % (code, t), fill=(230, 230, 230))
    sheet.save('%s/%s_sheet.png' % (OUT, code))
    for n, _ in SHOTS[:3] + SHOTS[6:]: Image.open('%s/%s.ppm' % (d, n)).save('%s/%s_%s.png' % (OUT, code, n))
    print('wrote', code)
