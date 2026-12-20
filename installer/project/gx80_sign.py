#!/usr/bin/env python3
"""Re-sign a GX80 UPD directory with a locally generated P-256 key.

Conventions recovered from the native verifier (program v1.2, 0x182d36):
  signed extent = file[0x2a0 : 0x2a0 + 0x4c + n*0x5c], n = u32 file[0x2e8]
  e = SHA-256(extent) read as LITTLE-endian integer
  signature = r||s, each 32-byte little-endian, at file 0x220
  public key = X||Y, each 32-byte little-endian
The body CRC32 (file 0x40, over file[0x200:]) is recomputed.
"""
import argparse,hashlib,hmac,json,os,struct,sys,zlib
from pathlib import Path
p=0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
n=0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
a=p-3
Gx=0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296
Gy=0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5
def add(P,Q):
    if P is None: return Q
    if Q is None: return P
    if P[0]==Q[0]:
        if (P[1]+Q[1])%p==0: return None
        l=(3*P[0]*P[0]+a)*pow(2*P[1],-1,p)%p
    else: l=(Q[1]-P[1])*pow(Q[0]-P[0],-1,p)%p
    x=(l*l-P[0]-Q[0])%p
    return x,(l*(P[0]-x)-P[1])%p
def mul(k,P):
    R=None
    while k:
        if k&1: R=add(R,P)
        P=add(P,P); k>>=1
    return R
def keyfile(path):
    path=Path(path)
    if not path.exists():
        d=int.from_bytes(os.urandom(48),'big')%(n-1)+1
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps({"curve":"P-256","d":"%064x"%d})+"\n"); path.chmod(0o600)
        return d
    raw=json.loads(path.read_text())["d"]
    if not isinstance(raw,str):
        raise ValueError("private key 'd' is not a hex string")
    d=int(raw,16)
    if not 0<d<n:
        raise ValueError("private key 'd' is outside 1..n-1")
    return d
def pub_le(d):
    x,y=mul(d,(Gx,Gy)); return x.to_bytes(32,'little')+y.to_bytes(32,'little')
def extent(fw):
    cnt=struct.unpack_from('<I',fw,0x2e8)[0]
    return bytes(fw[0x2a0:0x2a0+0x4c+cnt*0x5c])
def sign(d,ext):
    h=hashlib.sha256(ext).digest(); e=int.from_bytes(h,'little')
    k=int.from_bytes(hmac.new(d.to_bytes(32,'big'),h,hashlib.sha512).digest(),'big')%(n-1)+1
    r=mul(k,(Gx,Gy))[0]%n; s=pow(k,-1,n)*(e+r*d)%n
    assert r and s
    return r.to_bytes(32,'little')+s.to_bytes(32,'little')
def verify(pub,ext,sig):
    Q=(int.from_bytes(pub[:32],'little'),int.from_bytes(pub[32:],'little'))
    e=int.from_bytes(hashlib.sha256(ext).digest(),'little')
    r=int.from_bytes(sig[:32],'little'); s=int.from_bytes(sig[32:],'little')
    if not(0<r<n and 0<s<n): return False
    w=pow(s,-1,n); X=add(mul(e*w%n,(Gx,Gy)),mul(r*w%n,Q))
    return X is not None and X[0]%n==r
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('firmware',type=Path); ap.add_argument('output',type=Path,nargs='?')
    ap.add_argument('--key',default=str(Path(__file__).resolve().parent / 'keys' / 'gx80_custom_p256.json'))
    ap.add_argument('--verify-with',help='hex LE X||Y public key: only verify')
    a_=ap.parse_args()
    if not a_.verify_with and a_.output is None:
        print('error: output file is required unless --verify-with is used', file=sys.stderr)
        return 2
    try:
        fw=bytearray(a_.firmware.read_bytes()); ext=extent(fw)
    except (OSError,struct.error) as e:
        print(f'error: cannot read firmware {a_.firmware}: {e}', file=sys.stderr)
        return 2
    if a_.verify_with:
        try:
            pub_bytes=bytes.fromhex(a_.verify_with)
            valid=len(pub_bytes)==64 and len(fw)>=0x260 and verify(pub_bytes,ext,bytes(fw[0x220:0x260]))
        except ValueError as e:
            print(f'error: invalid --verify-with public key: {e}', file=sys.stderr)
            return 2
        print('valid' if valid else 'INVALID')
        return 0 if valid else 1
    try:
        d=keyfile(a_.key); pub=pub_le(d)
        sig=sign(d,ext); assert verify(pub,ext,sig)
        fw[0x220:0x260]=sig
        struct.pack_into('<I',fw,0x40,zlib.crc32(bytes(fw[0x200:]))&0xffffffff)
        a_.output.write_bytes(fw)
    except (OSError,ValueError,KeyError,TypeError,struct.error) as e:
        print(f'error: cannot sign {a_.firmware}: {e}', file=sys.stderr)
        return 2
    print(json.dumps({"output":str(a_.output),"sha256":hashlib.sha256(fw).hexdigest(),"public_key_le":pub.hex(),
        "extent_sha256":hashlib.sha256(ext).hexdigest(),"crc32":"%08x"%struct.unpack_from('<I',fw,0x40)[0]},indent=1))
    return 0
if __name__=='__main__': sys.exit(main())
