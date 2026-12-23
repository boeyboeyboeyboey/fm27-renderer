"""python light_steps.py x.bin ...: walks over the pitch area as the shader reads the file and reports the largest jumps in up-facing and side-facing light."""
import sys, numpy as np
def load(p):
    b=open(p,'rb').read(); h=np.frombuffer(b,'<i4',8); f=np.frombuffer(b,'<f4',9,32); IX,IY,IZ,DX,DY,DZ=h[1:7]; o=68
    ind=np.frombuffer(b,'u1',IX*IY*IZ*4,o).reshape(IZ,IY,IX,4); o+=ind.size; n=DX*DY*DZ
    a=np.frombuffer(b,'<u4',n,o).reshape(DZ,DY,DX); o+=n*4
    co=[np.frombuffer(b,'u1',n*4,o+i*n*4).reshape(DZ,DY,DX,4) for i in range(6)]
    def pf(v,mb): e=(v>>mb).astype(int); m=(v&((1<<mb)-1)); return np.where(e>0,(1+m/(1<<mb))*2.0**(e-15),0)
    amb=np.stack([pf(a&2047,6),pf((a>>11)&2047,6),pf(a>>22,5)],-1); return ind,amb,co,f[:3],f[3:6],(IX,IY,IZ)
def sample(d,P):
    ind,amb,co,lo,hi,(IX,IY,IZ)=d; c=(P-lo)/400.; i=np.floor(c).astype(int); e=ind[i[:,2],i[:,1],i[:,0]]; s=e[:,3].astype(float)[:,None]
    l=(c/s-np.floor(c/s))*4; q=e[:,:3].astype(int)*5; b=np.minimum(np.floor(l).astype(int),3); w=l-b; A=0; C=[0]*2
    for k in range(8):
        o=np.array([k&1,k>>1&1,k>>2]); t=q+b+o; W=np.prod(np.where(o,w,1-w),1); z,y,x=t[:,2],t[:,1],t[:,0]
        A=A+amb[z,y,x]*W[:,None]; C=[C[j]+co[2+j][z,y,x]*W[:,None] for j in range(2)]     # green coefficients
    g=A[:,1]; v=np.concatenate([C[0],C[1]],1)/255*2-1; r=.488603/.282095
    y1,z1,x1=v[:,0]*g*r,v[:,1]*g*r,v[:,2]*g*r
    return np.stack([.886227*g+1.023328*z1, .886227*g-1.023328*x1, .886227*g+1.023328*x1, .886227*g-1.023328*y1, .886227*g+1.023328*y1],1)
if __name__=='__main__':
    for p in sys.argv[1:]:
        d=load(p); print(p)
        for z in (1,50,100,180):
            R=[]
            for y in range(-4000,4001,250): x=np.arange(-6000,6000,5.); R.append((np.stack([x,0*x+y,0*x+z],1)))
            for x0 in range(-5500,5501,250): y=np.arange(-4000,4000,5.); R.append((np.stack([0*y+x0,y,0*y+z],1)))
            worst=[]
            for P in R:
                L=sample(d,P); m=L.mean(0)*.3; j=np.abs(np.diff(L,axis=0))/np.maximum(L[1:],m); k=np.unravel_index(j.argmax(),j.shape); worst.append((j[k],*P[k[0]][:2],k[1]))
            worst.sort(reverse=True); print(f'  height {z:3d} cm: largest change within 5 cm', ', '.join(f'{a*100:.0f}% at x {x:.0f} y {y:.0f} side {s}' for a,x,y,s in worst[:4]), f' median line {np.median([w[0] for w in worst])*100:.1f}%')
