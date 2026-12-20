#!/usr/bin/env python3
"""Make NOVA look files (.GXL) for the GX80 from curves or LUTs.  Copy the result to the card as  a:\\LOOK01.GXL ... LOOK12.GXL
  mklook.py name out.GXL --cube file.cube [--sat N]     from a 1D or 3D .cube LUT (3D: the neutral axis gives the tone curve,
                                                        the mean chroma gain gives the saturation; hue shifts are NOT reproduced)
  mklook.py name out.GXL --points "0:0,0.18:0.42,1:0.9" [--input scene|display] [--sat N]
  mklook.py name out.GXL --gamma 0.8 --contrast 1.1 --toe 0.2 --shoulder 0.4 --lift 0.02 --white 0.98 [--sat N]
A LUT/curve defined on a displayed image (--input display, the default for .cube) is applied AFTER the camera's Standard
curve; a curve defined on scene-linear light (--input scene) replaces it.
File format (64 bytes): 'GXL1', 16-byte name, 42-byte tone record in the firmware's gamma format, int16 saturation %."""
import sys,os,math,struct,argparse
HERE=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,os.path.join(HERE,'..','gen'))
import mklooks as M


def interp(pts):
    pts=sorted(pts)
    def f(x):
        if x<=pts[0][0]: return pts[0][1]
        for (x0,y0),(x1,y1) in zip(pts,pts[1:]):
            if x<=x1: return y0+(y1-y0)*(x-x0)/(x1-x0) if x1>x0 else y1
        return pts[-1][1]
    return f


def load_cube(path):
    size1=size3=0; rows=[]; lo=[0.0,0.0,0.0]; hi=[1.0,1.0,1.0]
    for l in open(path,errors='replace'):
        l=l.strip()
        if not l or l.startswith('#'): continue
        t=l.split()
        if t[0]=='LUT_1D_SIZE': size1=int(t[1])
        elif t[0]=='LUT_3D_SIZE': size3=int(t[1])
        elif t[0]=='DOMAIN_MIN':
            if len(t)<4: raise ValueError('DOMAIN_MIN needs three values')
            lo=[float(v) for v in t[1:4]]
        elif t[0]=='DOMAIN_MAX':
            if len(t)<4: raise ValueError('DOMAIN_MAX needs three values')
            hi=[float(v) for v in t[1:4]]
        elif t[0][0] in '-0123456789.': rows.append([float(v) for v in t[:3]])
    if size1 and size3: raise ValueError('cube has both LUT_1D_SIZE and LUT_3D_SIZE')
    if not size1 and not size3: raise ValueError('cube has no LUT_1D_SIZE or LUT_3D_SIZE')
    if any(hi[c] <= lo[c] for c in range(3)): raise ValueError('invalid DOMAIN_MIN/DOMAIN_MAX')
    span=[hi[c]-lo[c] for c in range(3)]
    lo0=sum(lo)/3.0; span0=sum(span)/3.0
    lum=lambda c: 0.2126*c[0]+0.7152*c[1]+0.0722*c[2]
    if size1:
        n=size1
        if n < 2: raise ValueError('LUT_1D_SIZE must be at least 2')
        if len(rows) < n: raise ValueError('LUT_1D_SIZE %d needs %d rows, got %d' % (n,n,len(rows)))
        return interp([(lo0+span0*i/(n-1),lum(rows[i])) for i in range(n)]),100
    n=size3
    if n < 2: raise ValueError('LUT_3D_SIZE must be at least 2')
    need=n*n*n
    if len(rows) < need: raise ValueError('LUT_3D_SIZE %d needs %d rows, got %d' % (n,need,len(rows)))
    at=lambda r,g,b: rows[r+g*n+b*n*n]
    tone=interp([(lo0+span0*i/(n-1),lum(at(i,i,i))) for i in range(n)])
    # saturation: how much a mid-level pure-ish colour keeps its chroma relative to the input
    gains=[]; d=max(1,n//6); m=max(0,min(n-1-d,n//2))
    for dr,dg,db in ((d,0,0),(0,d,0),(0,0,d),(d,d,0),(0,d,d),(d,0,d)):
        o=at(m+dr,m+dg,m+db); cin=span0*d/(n-1); cout=max(o)-min(o); gains.append(cout/cin if cin else 1.0)
    x0=lo0+span0*(m-d/2.0)/(n-1); x1=lo0+span0*(m+d/2.0)/(n-1)
    slope=(tone(x1)-tone(x0))/(x1-x0) if x1 != x0 else 1.0
    if not slope: slope=1.0
    return tone,round(100*sum(gains)/len(gains)/slope)


def main(argv=None):
    ap=argparse.ArgumentParser()
    ap.add_argument('name'); ap.add_argument('out'); ap.add_argument('--cube'); ap.add_argument('--points'); ap.add_argument('--input',choices=('scene','display'),default='display')
    ap.add_argument('--sat',type=int); ap.add_argument('--gamma',type=float,default=1.0); ap.add_argument('--contrast',type=float,default=1.0); ap.add_argument('--toe',type=float,default=0.0)
    ap.add_argument('--shoulder',type=float,default=0.0); ap.add_argument('--lift',type=float,default=0.0); ap.add_argument('--white',type=float,default=1.0)
    a=ap.parse_args(argv); sat=100
    if a.cube:
        try: g,sat=load_cube(a.cube)
        except (OSError,ValueError,IndexError) as e: ap.error(str(e))
    elif a.points: g=interp([tuple(float(v) for v in p.split(':')) for p in a.points.split(',')])
    else: g=None
    if g is None: f=M.shape(contrast=a.contrast,toe=a.toe,shoulder=a.shoulder,lift=a.lift,white=a.white,gamma=a.gamma)
    elif a.input=='scene': f=g
    else: f=lambda x: g(M.std(x))
    if a.sat is not None: sat=a.sat
    rec=M.encode(f); name=a.name.encode('ascii','replace')[:15]
    open(a.out,'wb').write(b'GXL1'+name.ljust(16,b'\0')+rec+struct.pack('<h',max(0,min(300,sat))))
    cv=M.decode(rec); print(a.name,'sat',sat,'| out% at in 0.2 1 5 9 18 35 50 75 100%:',' '.join('%.1f'%(100*M.at(cv,x*16384)/16384) for x in (.002,.01,.05,.09,.18,.35,.5,.75,1)))


if __name__=='__main__':
    main()
