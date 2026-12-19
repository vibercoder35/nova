#!/usr/bin/env python3
"""S9 menu screenshots and comparisons (pass eveS9UI): builds host/sim, runs the scenarios below, writes PNGs to
tmp/eveS9UI/shots/ and side-by-side comparisons with the S9 references (compare_*.png).
    python3 host/s9shots.py [name-filter]"""
import subprocess, os, sys
from PIL import Image, ImageDraw, ImageFont
from sim_sources import SIM_SOURCES
HERE = os.path.dirname(os.path.abspath(__file__)); MOD = os.path.join(HERE, '..'); ROOT = os.path.join(MOD, '..')
# build 3: shots in mod/out/b3_shots, scratch in tmp/build3, references from the S9 pass (tmp/eveS9UI/refs)
SHOTS = os.path.join(MOD, 'out', 'b3_shots'); PPM = os.path.join(MOD, 'out', 'sim', 's9ppm'); REFS = os.path.join(ROOT, 'tmp', 'eveS9UI', 'refs')
os.makedirs(SHOTS, exist_ok=True); os.makedirs(PPM, exist_ok=True)
env = dict(os.environ)
subprocess.run([os.environ.get('CC', 'cc'), '-O2', '-w', '-DCUBE_HOST', '-o', 'host/sim'] + SIM_SOURCES, cwd=MOD, check=True, env=env)
O = 'E1 H O '          # S9 option on, leave the M-Film menu the simulator opens at start, open (= MENU)
G0 = 'V0 '             # guide line off: exact S9 pitch, used for the comparisons
# tab indices: 0 Photo, 1 Video, 2 Custom, 3 Setup, 4 NOVA, 5 My Menu, 6 Playback
SCEN = [
    ('photo_iq1', G0 + O + 'Z0,0,3,2'), ('photo_iq1_guide', 'V1 ' + O + 'Z0,0,3,2'),
    ('photo_iq2', G0 + O + 'Z0,1,0,2'), ('photo_focus', G0 + O + 'Z0,2,0,2'), ('photo_flash', G0 + O + 'Z0,3,0,2'),
    ('photo_other1', G0 + O + 'Z0,4,1,2'), ('photo_other2', G0 + O + 'Z0,5,0,2'),
    ('photo_focus_tabs', G0 + O + 'Z0,0,0,0'), ('photo_focus_subs', G0 + O + 'Z0,0,0,1'),
    ('video_iq1', G0 + O + 'Z1,0,0,2'), ('video_iq2', G0 + O + 'Z1,1,0,2'), ('video_format', G0 + O + 'Z1,2,2,2'), ('video_focus', G0 + O + 'Z1,3,0,2'),
    ('video_audio', G0 + O + 'Z1,4,0,2'), ('video_other', G0 + O + 'Z1,5,0,2'),
    ('custom_iq', G0 + O + 'Z2,0,0,2'), ('custom_fs_p1', G0 + O + 'Z2,1,0,2'), ('custom_fs_p2', G0 + O + 'Z2,1,9,2'), ('custom_op', G0 + O + 'Z2,2,0,2'),
    ('custom_mon_photo_p1', G0 + O + 'Z2,3,0,2'), ('custom_mon_photo_p2', G0 + O + 'Z2,3,8,2'), ('custom_mon_video', G0 + O + 'Z2,4,0,2'), ('custom_lens', G0 + O + 'Z2,5,0,2'),
    ('setup_card', G0 + O + 'Z3,0,0,2'), ('setup_monitor', G0 + O + 'Z3,1,0,2'), ('setup_inout', G0 + O + 'Z3,2,0,2'), ('setup_setting', G0 + O + 'Z3,3,0,2'),
    ('setup_others_p1', G0 + O + 'Z3,4,0,2'), ('setup_others_p2', G0 + O + 'Z3,4,8,2'),
    ('playback_mode', G0 + O + 'Z6,0,0,2'), ('playback_process', G0 + O + 'Z6,1,0,2'), ('playback_info', G0 + O + 'Z6,2,0,2'), ('playback_edit', G0 + O + 'Z6,3,0,2'), ('playback_other', G0 + O + 'Z6,4,0,2'),
    ('nova_film', O + 'Z4,0,0,2'), ('nova_lut', O + 'Z4,1,0,2'), ('nova_video', O + 'Z4,2,1,2'), ('nova_expo_p1', O + 'Z4,3,0,2'), ('nova_expo_p2', O + 'Z4,3,8,2'),
    ('nova_overlays', O + 'Z4,4,0,2'), ('nova_interface', O + 'Z4,5,0,2'), ('nova_tools', O + 'Z4,6,0,2'),
    ('nova_shelf', O + 'Z4,0,0,2 S b20'), ('nova_shelf_back', O + 'Z4,0,0,2 S b20 B b6'), ('nova_lutscreen', O + 'Z4,1,0,2 S b20'),
    ('nova_popup_choice', O + 'Z4,2,1,2 S'), ('nova_num', O + 'Z4,0,1,2 S U U'), ('nova_subpage', O + 'Z4,6,9,2 S'), ('nova_panelpage', O + 'Z4,6,3,2 S'), ('nova_confirm', O + 'Z4,6,2,2 S'), ('nova_popup_long', O + 'Z4,2,1,2 S D'),
    # pop-ups, help, greyed, messages
    ('popup_quality', G0 + O + 'Z0,0,3,2 S'), ('popup_quality_moved', G0 + O + 'Z0,0,3,2 S D'), ('popup_quality_set', G0 + O + 'Z0,0,3,2 S D S'),
    ('popup_metering', G0 + O + 'Z0,0,1,2 S'), ('popup_aspect', G0 + O + 'Z0,0,2,2 S'), ('popup_idynamic', G0 + O + 'Z0,1,0,2 U U U U U U U U S'),
    ('popup_guideline', G0 + O + 'Z2,3,3,2 S'), ('popup_flicker', G0 + O + 'Z1,0,8,2 S'), ('popup_long', G0 + O + 'Z2,1,13,2 S'),
    ('help_quality', G0 + O + 'Z0,0,3,2 P'), ('help_low', G0 + O + 'Z0,0,7,2 P'),
    ('greyed_iq2', G0 + O + 'Z0,1,0,2'), ('greyed_message', G0 + O + 'Z0,1,5,2 S'), ('recording_message', G0 + O + 'r1 Z0,0,1,2 S S'),
    # hand-over to firmware screens
    ('native_photostyle_open', G0 + O + 'Z0,0,0,2 S b4'), ('native_photostyle_back', G0 + O + 'Z0,0,0,2 S b4 N b6'),
    ('native_format_open', G0 + O + 'Z3,0,0,2 S b4'),
    # My Menu
    ('mymenu_empty', G0 + O + 'Z5,0,0,2'), ('mymenu_edit', G0 + O + 'Z5,1,0,2'),
    ('mymenu_add_mode', G0 + O + 'Z5,1,0,2 S b6 R R b6'), ('mymenu_add_done', G0 + O + 'Z5,1,0,2 S R R S D S D D S b6'),
    ('mymenu_page1', G0 + O + 'Y3 Y12 Y10 Y50 Y221 Y223 Y277 Y187 Y231 Y35 Z5,0,0,2'),
    ('mymenu_page2', G0 + O + 'Y3 Y12 Y10 Y50 Y221 Y223 Y277 Y187 Y231 Y35 Z5,1,0,2'),
    ('mymenu_sort', G0 + O + 'Y3 Y12 Y10 Y50 Y221 Z5,1,1,2 S S D D'), ('mymenu_delete', G0 + O + 'Y3 Y12 Y10 Y50 Z5,1,2,2 S S'),
    ('mymenu_delete_confirm', G0 + O + 'Y3 Y12 Y10 Y50 Z5,1,2,2 S S D S'), ('mymenu_deleteall', G0 + O + 'Y3 Y12 Z5,1,2,2 S D S'),
    ('mymenu_display_popup', G0 + O + 'Z5,1,3,2 S'),
    # Italian
    ('it_photo_iq1', G0 + 'i ' + O + 'Z0,0,3,2'), ('it_custom_fs', G0 + 'i ' + O + 'Z2,1,0,2'), ('it_setup_others', G0 + 'i ' + O + 'Z3,4,0,2'),
    ('it_help', G0 + 'i ' + O + 'Z0,0,3,2 P'), ('it_mymenu_edit', 'i ' + O + 'Z5,1,0,2'), ('it_nova_film', 'i ' + O + 'Z4,0,0,2'), ('it_greyed_message', G0 + 'i ' + O + 'Z0,1,5,2 S'),
    # touch
    ('touch_tab_video', G0 + O + 'Z0,0,0,2 t50,148'), ('touch_subtab', G0 + O + 'Z1,0,0,2 t128,173'), ('touch_row', G0 + O + 'Z0,0,0,2 t300,260'),
    ('touch_row_twice_popup', G0 + O + 'Z0,0,0,2 t300,260 t300,260'), ('touch_value_popup', G0 + O + 'Z0,0,0,2 t650,212'),
    ('touch_drag_mid', G0 + O + 'Z2,1,0,2 d400,400,400,250,400'), ('touch_drag_page2', G0 + O + 'Z2,1,0,2 d400,420,400,150,180 b30'),
    # build 3: G9 ports in their S9 places and the NOVA tab
    ('b3_photo_iq3_g9', O + 'Z0,2,0,2'), ('b3_custom_op_novafn', O + 'Z2,2,3,2'), ('b3_custom_iq_eo', O + 'Z2,0,2,2'), ('b3_setup_setting_camset', O + 'Z3,3,1,2'),
    ('b3_nova_film_graintype', O + 'Z4,0,6,2'), ('b3_amber', O + 'Z4,5,2,2 S D S Z0,0,3,2'),
    ('touch_pagetab', G0 + O + 'Z2,1,0,2 t672,20'), ('touch_back', G0 + O + 'Z0,0,3,2 t44,454 t44,454'),
]
REFS_CMP = [  # (our shot, reference image, caption)
    ('photo_iq1', 'gui_menu5_eng_720.png', 'Photo > Image Quality 1, list focus'),
    ('photo_focus_tabs', 'gui_menu1_eng_720.png', 'main-tab focus'),
    ('photo_focus_subs', 'gui_menu2_eng_720.png', 'sub-tab focus'),
    ('popup_quality_moved', 'gui_menu4_eng_720.png', 'value pop-up'),
    ('help_quality', 'gui_menu6_eng_720.png', 'help (DISP.)'),
    ('greyed_message', 'gui_menu7_eng_720.png', 'greyed item message'),
    ('custom_fs_p1', 'gui_menu0_eng_720.png', 'Custom > Focus/Shutter, page tabs'),
    ('nova_subpage', 'gui_lut-library-03_eng_720.png', 'sub-screen list'),
    ('mymenu_edit', 'gui_lut-library-03_eng_720.png', 'My Menu edit vs S9 list'),
]


def run(name, script):
    out = subprocess.run(['./host/sim', PPM, script + ' !' + name], cwd=MOD, capture_output=True, text=True)
    Image.open(os.path.join(PPM, name + '.ppm')).save(os.path.join(SHOTS, name + '.png'))
    return out.stdout


def compare(ours, ref, cap):
    a = Image.open(os.path.join(SHOTS, ours + '.png')).convert('RGB')
    rp = os.path.join(REFS, ref)
    if not os.path.exists(rp): return
    b = Image.open(rp).convert('RGB').resize((720, 480), Image.LANCZOS)
    f = ImageFont.truetype('/usr/share/fonts/noto/NotoSans-Regular.ttf', 18)
    im = Image.new('RGB', (1460, 512), (40, 40, 40)); im.paste(b, (0, 32)); im.paste(a, (740, 32)); d = ImageDraw.Draw(im)
    d.text((8, 6), 'S9 reference (%s)' % ref, font=f, fill=(255, 255, 0)); d.text((748, 6), 'NOVA S9 menu: ' + cap, font=f, fill=(255, 255, 0))
    im.save(os.path.join(SHOTS, 'compare_%s.png' % ours))


if __name__ == '__main__':
    flt = sys.argv[1] if len(sys.argv) > 1 else ''
    log = []
    for n, s in SCEN:
        if flt and flt not in n: continue
        log.append('== %s: %s\n%s' % (n, s, run(n, s)))
    for o, r, c in REFS_CMP:
        if flt and flt not in o: continue
        compare(o, r, c)
    open(os.path.join(SHOTS, 'shots.log'), 'w').write('\n'.join(log))
    print('done', len(SCEN))
