#!/usr/bin/env python3
"""Build out/NOVALUTS.BIN: the Live LUT pack read by NOVA from the card (a:\\NOVALUTS.BIN).
Each LUT is the camera's native 9x9x9 YCbCr table (729 x {Y,Cb,Cr}, 6 bit) — see map/lut3d-and-sections.md.
File: 'NLUT', u16 count, u16 record size, then records {char name[20]; u8 group; u8 flags; u8 pad[2]; u8 table[2187]; pad to 2212}.
Sources: generated tables (exposure aids, tests, a few grades) and the film emulation LUTs of the Film-Luts collection
(MIT licence, Yahia 2024; original HaldCLUTs by Pat David, CC BY-SA) converted with tools/cube2gx3.py.
Build 2: Film-Luts entries and the NOVA recipe LUTs (group "NOVA recipes", appended after record 310 so all earlier
indices stay where they were) use the fitted conversion cube2gx3.fit_table(); --point = the old point sampling.
The fit weights the dense RGB grid plus the colour distribution of real photos (photo_samples, PHOTO_W).
Record names are now unique, readable and <= 19 characters (short_name()); the record ORDER is unchanged.
Build 3: four of the twelve recipe records (Gold 200, UltraMax 400, CineStill 800T, CineStill 50D) are now
t3mujinpack film emulations (MIT, (c) 2017 Joao Almeida; darktable styles evaluated by gen/t3mujin.py, data in
gen/films_src/t3mujinpack/): same record index and name, group "Negative colour"; the other eight stay recipes."""
import sys,os,json,struct,colorsys
import numpy as np
HERE=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,os.path.join(HERE,'..','tools'))
ROOT=os.path.abspath(os.environ.get('GX80_ROOT', os.path.join(HERE,'..','..')))   # firmware workspace (bring your own, see developer/DEVELOPERS.md)
import cube2gx3 as C
FILM=os.path.join(ROOT,'tmp','nightFEAT','clones','Film-Luts')
GROUPS=['NOVA','Exposure aids','Negative colour','Negative new','Negative old','Colour slide','Print film','Instant','Fuji X-Trans','Black & white','NOVA recipes','My LUTs']
G_RECIPE=10
CAT={'negative_color':2,'negative_new':3,'negative_old':4,'colorslide':5,'print':6,'instant_consumer':7,'instant_pro':7,'fujixtransiii':8,'bw':9}
def from_rgb_fn(fn):
    """table from a function on display-referred RGB (0..1 arrays) -> RGB, same out-of-gamut handling as cube2gx3"""
    Y,CB,CR=C.lattice_inputs(); rgb=C.ycc_to_rgb(Y,CB,CR); rgbc=np.clip(rgb,0,255)
    out=rgb+(np.clip(fn(rgbc/255.0),0,1)*255.0-rgbc); ycc=C.rgb_to_ycc(out)
    return np.clip(np.floor(ycc/4.0+0.5),0,63).astype(np.uint8)
def from_ycc_fn(fn):
    Y,CB,CR=C.lattice_inputs(); y,cb,cr=fn(Y,CB,CR)
    return np.clip(np.floor(np.stack([y,cb,cr],-1)/4.0+0.5),0,63).astype(np.uint8)
def lum(rgb): return (0.299*rgb[...,0]+0.587*rgb[...,1]+0.114*rgb[...,2])[...,None]
def sat(rgb,s): l=lum(rgb); return l+(rgb-l)*s
def teal_orange(rgb):
    l=lum(rgb); warm=np.array([1.0,0.62,0.32]); cool=np.array([0.20,0.62,0.72])
    t=np.clip((l-0.25)/0.55,0,1); tint=cool*(1-t)+warm*t; tint=tint/ (0.299*tint[...,0:1]+0.587*tint[...,1:2]+0.114*tint[...,2:3])
    return sat(rgb,1.08)*0.72+ (l*tint)*0.28
def bleach(rgb): l=lum(rgb); c=0.5+(rgb-0.5)*1.25; return sat(c,0.45)*0.8+np.clip(0.5+(l-0.5)*1.5,0,1)*0.2
def matte_cool(rgb): l=lum(rgb); c=0.06+0.90*rgb; return sat(c,0.85)+np.array([-0.015,0.0,0.03])*(1-l)
def warm_film(rgb): l=lum(rgb); return sat(rgb,0.95)+np.array([0.035,0.012,-0.03])*np.sin(np.pi*l)
def sepia(rgb): l=lum(rgb); return np.concatenate([l*1.07,l*0.95,l*0.78],-1)
def day_for_night(rgb): l=lum(rgb); return sat(rgb,0.45)*np.array([0.55,0.72,1.0])*0.75
def false_colour(Y,CB,CR):
    """Exposure map on luma (8-bit display codes): black clip purple, shadows blue, 18% grey zone green, skin zone pink,
    highlights yellow, near clip red; everything else neutral grey so the bands stand out."""
    y=Y.copy(); cb=np.full_like(Y,128.0); cr=np.full_like(Y,128.0)
    def band(lo,hi,rgb):
        m=(Y>=lo)&(Y<=hi); yy,bb,rr=C.rgb_to_ycc(np.array(rgb,float)*255.0)[...,0],C.rgb_to_ycc(np.array(rgb,float)*255.0)[...,1],C.rgb_to_ycc(np.array(rgb,float)*255.0)[...,2]
        cb[m]=bb; cr[m]=rr
    band(0,8,(0.5,0.0,0.9)); band(9,40,(0.1,0.3,1.0)); band(96,128,(0.1,0.85,0.2)); band(129,160,(1.0,0.55,0.7)); band(224,244,(1.0,0.95,0.1)); band(245,255,(1.0,0.05,0.05))
    return y,cb,cr
def zebra_clip(Y,CB,CR):
    m=Y>=255; cb=np.where(m,90.0,CB); cr=np.where(m,240.0,CR); m2=Y<=0; cb=np.where(m2,240.0,cb); cr=np.where(m2,110.0,cr)
    return Y,cb,cr

import re
_FIX=[(r'\bGeneric\b','Gen'),(r'^Fuji Xtrans Iii ','X-T3 '),(r'Classic Chrome','Cl. Chrome'),(r'Pro Neg Std','ProNeg Std'),(r'Pro Neg Hi','ProNeg Hi'),(r'\bNegative\b','Neg'),(r'\bExpired\b','Exp'),(r'\bTime Zero\b','TimeZero'),
      (r'\bConstlclip\b','CL-clip'),(r'\bConstlmap\b','CL-map'),(r'\bCuspclip\b','Cusp-clip'),(r'\bE-100 Gx Ektachrome 100\b','E100GX'),
      (r'\bEktachrome 100 Vs\b','E100VS'),(r'\bElite Extracolor 100\b','ExtraColor 100'),(r'\bHp 5 Plus 400\b','HP5 Plus 400'),(r'\bHp 5\b','HP5'),
      (r'\bHps\b','HPS'),(r'\bFp 4 Plus 125\b','FP4 Plus 125'),(r'\bXp 2\b','XP2'),(r'\bApx\b','APX'),(r'\bBw 400 Cn\b','BW400CN'),
      (r'\bHie Hs Infra\b','HIE Infrared'),(r'\bIr 400\b','IR 400'),(r'\bTmax\b','T-Max'),(r'\bFp-','FP-'),(r'\bFp 100C\b','FP-100C'),
      (r'\bPx-','PX-'),(r'Uv\+','UV+'),(r'\bXpro\b','X-Pro'),(r'\bHg 1600\b','HG 1600'),(r'\bX-Tra\b','X-TRA'),(r'\bNc\b','NC'),(r'\bVc\b','VC'),
      (r'\bUc\b','UC'),(r'\bHc\b','HC'),(r'\bAcros\+R\b','Acros+R'),(r'\bUltra Color 100\b','Ultra 100'),(r'\bSuperia Reala 100\b','Reala 100'),
      (r'Lomography ','Lomo '),(r'\bNeopan Acros 100\b','Acros 100'),(r'\bRetro 100 Tonal\b','Retro 100 Tonal')]
_DROP=['Kodak ','Fuji ','Polaroid ','Ilford ','Agfa ','Rollei ','Lomo ']
_CATL={'negative_new':' N','negative_old':' O','colorslide':' S','negative_color':' C','instant_pro':' I','instant_consumer':' I','bw':' B','print':' P','fujixtransiii':' X'}
def short_name(full,cat,used):
    n=full
    for a,b in _FIX: n=re.sub(a,b,n)
    n=' '.join(n.split())
    if len(n)>19:
        for d in _DROP:
            if n.startswith(d): n=n[len(d):]; break
    if len(n)>19: n=n.replace(' Cold',' Cl').replace(' Warm',' Wm')
    if n in used or len(n)+2>19 and (n+_CATL.get(cat,' 2')) in used:
        sfx=_CATL.get(cat,' 2')
        if len(n)+len(sfx)>19:
            for d in _DROP:
                if n.startswith(d): n=n[len(d):]; break
        n=n+sfx
    assert len(n)<=19 and n not in used,(full,n)
    used.add(n); return n
RECIPE_PACK=[('gold200','Gold 200'),('ultramax400','UltraMax 400'),('classicneg','Classic Neg'),('cinestill800t','CineStill 800T'),
             ('cinestill50d','CineStill 50D'),('vision250d','Vision3 250D'),('vision500t','Vision3 500T'),('eterna','Eterna'),
             ('bleach','Bleach Bypass 2'),('aerochrome','Aerochrome IR'),('linear','Linear'),('night','Night')]
T3M={'gold200':'dtstyle:t3mujinpack - Color Negative_Kodak Gold 200.dtstyle',
     'ultramax400':'dtstyle:t3mujinpack - Color Negative_Kodak Ultra Max 400.dtstyle',
     'cinestill800t':'dtstyle:t3mujinpack - Color Negative_CineStill 800T.dtstyle',
     'cinestill50d':'dtstyle:t3mujinpack - Color Negative_CineStill 50D.dtstyle'}   # build 3: recipe id -> real source
BOOST_PACK=[('negative_color/kodak_ektar_100',1.5,'Ektar 100 Boost'),('colorslide/fuji_velvia_100_generic',1.35,'Velvia 100 Boost'),
            ('colorslide/agfa_precisa_100',1.5,'Precisa 100 Boost')]
def film_meta():
    if not os.path.isdir(FILM): return []
    meta=json.load(open(os.path.join(FILM,'film_luts.json')))['filmLUTs']
    return [m for m in sorted(meta,key=lambda m:(CAT.get(m['lut_file'].split('/')[1],9),m['name'])) if os.path.exists(os.path.join(FILM,m['lut_file']))]
GEN_NAMES=['Identity (test)','Tint test Cr+','Tint test Cb+','Teal & Orange','Bleach bypass','Cool matte','Warm film','Sepia','Day for night',
           'Mono (luma only)','False colour','Clipping warning','High contrast view','Shadow boost view','V-Log to 709']
def pack_plan():
    """[(name, group, source)] in pack order without building tables; source = 'gen', 'cat/file' (Film-Luts, no
    .cube) or 'recipe:<id>'. mklooks.py uses it to find a film's record index."""
    plan=[(n,1 if n in ('False colour','Clipping warning','High contrast view','Shadow boost view') else 0,'gen') for n in GEN_NAMES]
    used=set(n for n,_,_ in plan)
    for m in film_meta():
        cat=m['lut_file'].split('/')[1]; src=m['lut_file'][len('luts/'):-len('.cube')]
        plan.append((short_name(m['name'],cat,used),CAT.get(cat,9),src))
    for rid,nm in RECIPE_PACK:
        assert nm not in used; used.add(nm)
        plan.append((nm,CAT['negative_color'],T3M[rid]) if rid in T3M else (nm,G_RECIPE,'recipe:'+rid))
    for src,k,nm in BOOST_PACK:
        assert nm not in used; used.add(nm); plan.append((nm,G_RECIPE,'boost:'+src))
    return plan
_STD=None
def std_funcs():
    """camera Standard curve as vectorised display functions: std(x) raw->display, std_inv(v), and mklooks.shape"""
    global _STD
    if _STD is None:
        import mklooks as MK
        xs=np.linspace(0,1,4097); ys=np.array([MK.std(x) for x in xs]); ys=np.maximum.accumulate(ys)
        std=lambda x: np.interp(x,xs,ys)
        yu,iu=np.unique(ys,return_index=True)
        std_inv=lambda v: np.interp(v,yu,xs[iu])
        _STD=(std,std_inv,MK.shape)
    return _STD
def recipe_fn(rid):
    import looks_lib as LL
    std,std_inv,shape=std_funcs()
    return lambda rgb: LL.recipe_rgb(rid,rgb,std=std,std_inv=std_inv,shape=shape)
def cube_fn(src):
    cube,dmin,dmax=C.read_cube(os.path.join(FILM,'luts',src+'.cube'))
    return lambda rgb: C.apply_cube(cube,dmin,dmax,rgb)
def boost_fn(src):
    k=[b[1] for b in BOOST_PACK if b[0]==src][0]; f=cube_fn(src)
    return lambda rgb: np.clip(rgb+k*(f(rgb)-rgb),0,1)
def source_fn(src):
    if src.startswith('dtstyle:'):
        import t3mujin; return t3mujin.dtstyle_fn(src[8:])
    if src.startswith('recipe:'): return recipe_fn(src[7:])
    if src.startswith('boost:'): return boost_fn(src[6:])
    return cube_fn(src)
PHOTO_DIR=os.path.join(ROOT,'dumps','shots','filmtest','dev')
_PS=None
def photo_samples():
    """colour distribution of real photos for the weighted fit: the Film-Luts test image + every second owner photo of
    dumps/shots/filmtest/dev (sorted; the other half is held out by test/film/verify.py), 15000 pixels, fixed seed"""
    global _PS
    if _PS is None:
        from PIL import Image
        fs=[os.path.join(FILM,'test_image.jpg')]+([os.path.join(PHOTO_DIR,f) for f in sorted(os.listdir(PHOTO_DIR))[0::2]] if os.path.isdir(PHOTO_DIR) else [])
        px=[]
        for f in fs:
            if not os.path.exists(f): continue
            im=Image.open(f); im.draft('RGB',(300,300)); im=im.convert('RGB'); im.thumbnail((150,150)); px.append(np.asarray(im,np.float64).reshape(-1,3)/255.0)
        px=np.concatenate(px); _PS=px[np.random.default_rng(0).choice(len(px),min(15000,len(px)),replace=False)]
    return _PS
PHOTO_W=1.0
def build(point=False):
    recs=[]
    def add(name,group,t,flags=0): recs.append((name[:19],group,flags,np.asarray(t,dtype=np.uint8).reshape(-1).tobytes()))
    add('Identity (test)',0,C.identity_table())
    add('Tint test Cr+',0,from_ycc_fn(lambda Y,CB,CR:(Y,CB,np.minimum(255,CR+40))))
    add('Tint test Cb+',0,from_ycc_fn(lambda Y,CB,CR:(Y,np.minimum(255,CB+40),CR)))
    add('Teal & Orange',0,from_rgb_fn(teal_orange)); add('Bleach bypass',0,from_rgb_fn(bleach)); add('Cool matte',0,from_rgb_fn(matte_cool))
    add('Warm film',0,from_rgb_fn(warm_film)); add('Sepia',0,from_rgb_fn(sepia)); add('Day for night',0,from_rgb_fn(day_for_night))
    add('Mono (luma only)',0,from_ycc_fn(lambda Y,CB,CR:(Y,np.full_like(Y,128.0),np.full_like(Y,128.0))))
    add('False colour',1,from_ycc_fn(false_colour)); add('Clipping warning',1,from_ycc_fn(zebra_clip))
    add('High contrast view',1,from_ycc_fn(lambda Y,CB,CR:(np.clip(128+(Y-128)*1.6,0,255),CB,CR)))
    add('Shadow boost view',1,from_ycc_fn(lambda Y,CB,CR:(255*(Y/255.0)**0.6,CB,CR)))
    vl=os.path.join(ROOT,'tmp','nightFEAT','sec5_dl','vlog709','VLog_to_V709_forV35_EN','VLog_to_V709_forV35_ver100.cube')
    cube,dmin,dmax=C.read_cube(vl); add('V-Log to 709',0,C.build_table(cube,dmin,dmax))
    plan=pack_plan()
    for i,(name,g,src) in enumerate(plan):
        if src=='gen': assert recs[i][0]==name; continue
        fn=source_fn(src)
        if point: t=C.build_table(*C.read_cube(os.path.join(FILM,'luts',src+'.cube'))) if ':' not in src else C.table_point(fn)
        else: t=C.fit_table(fn,extra=photo_samples(),extra_w=PHOTO_W)
        add(name,g,t)
    assert [r[0] for r in recs]==[p[0] for p in plan]
    return recs
def write(recs,path=None):
    RS=2212; out=b'NLUT'+struct.pack('<HH',len(recs),RS)
    for name,g,fl,data in recs: out+=(name.encode('ascii').ljust(20,b'\0')+bytes([g,fl,0,0])+data).ljust(RS,b'\0')
    path=path or os.path.join(HERE,'..','out','NOVALUTS.BIN')
    d=os.path.dirname(path)
    if d: os.makedirs(d,exist_ok=True)
    open(path,'wb').write(out); return len(out)
def read_pack(path=None):
    d=open(path or os.path.join(HERE,'..','out','NOVALUTS.BIN'),'rb').read(); n,rs=struct.unpack_from('<HH',d,4)
    return [(d[8+i*rs:8+i*rs+20].rstrip(b'\0').decode(),d[8+i*rs+20],np.frombuffer(d[8+i*rs+24:8+i*rs+24+2187],np.uint8).reshape(9,9,9,3)) for i in range(n)]
if __name__=='__main__':
    point='--point' in sys.argv
    recs=build(point); assert len(recs)<=340
    n=write(recs,sys.argv[sys.argv.index('--out')+1] if '--out' in sys.argv else None)
    if '--out' not in sys.argv:
        open(os.path.join(HERE,'..','src','lutgroups.h'),'w').write('/* generated by gen/mkluts.py */\nstatic const char *const LUT_GROUP[] = {%s};\n#define N_LUT_GROUPS %d\n#define LUT_GROUP_RECIPES %d\n#define LUT_GROUP_CARD %d   /* card LUTs (.GX3 / .cube): always the last group */\n'%(','.join('"%s"'%g for g in GROUPS),len(GROUPS),G_RECIPE,len(GROUPS)-1))
    import collections; print('NOVALUTS.BIN: %d LUTs, %d bytes;'%(len(recs),n),dict(collections.Counter(GROUPS[r[1]] for r in recs)))
