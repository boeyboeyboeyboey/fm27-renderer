"""Stadium triangles with their mean colour for bake.cpp: python export_soup.py 728"""
import sys, io, json, mmap, numpy as np
from pathlib import Path
sid=sys.argv[1]; H=Path(__file__).resolve().parent; sys.path.insert(0,str(H.parent))
import stadium_pack_checks as S; from PIL import Image
OUT=H.parents[2]/'ue5/FM27Gate2/Saved/StoredLight'; d=Path(r"E:\Projects\fm27-renderer\stadiums")/sid; yaw,off=S._spec_transform(json.loads((d/'stadium.json').read_text('utf-8'))); T=[];C=[]
with (d/'stadium.glb').open('rb') as f, mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as data:
    g=S._GlbGeometry(data,len(data),d/'stadium.glb'); D=g.doc; M=D['materials']; mean={}
    import struct
    jl=struct.unpack('<I',data[12:16])[0]; base=20+jl+8
    def colour(mt):
        p=mt.get('pbrMetallicRoughness',{}); c=np.array(p.get('baseColorFactor',[1,1,1,1])[:3],float); t=p.get('baseColorTexture')
        if t:
            i=D['textures'][t['index']]['source']
            if i not in mean:
                v=D['bufferViews'][D['images'][i]['bufferView']]; o=base+v.get('byteOffset',0); im=Image.open(io.BytesIO(data[o:o+v['byteLength']])).convert('RGBA'); im.thumbnail((128,128),Image.BOX); a=np.asarray(im,float)/255
                l=np.where(a[...,:3]<=.04045,a[...,:3]/12.92,((a[...,:3]+.055)/1.055)**2.4); mean[i]=l.reshape(-1,3).mean(0)
            c=c*mean[i]
        return np.clip(c,0.01,0.85)
    for m in g.transforms:
        B,P=g._ue_transform(m,yaw,off)
        for pr,(_,loc,idx) in zip(D['meshes'][m]['primitives'],g._primitives(m)):
            mt=M[pr['material']]
            if mt.get('alphaMode','OPAQUE')!='OPAQUE': continue
            t=(loc@B.T+P)[idx].astype(np.float32); T.append(t); C.append(np.tile(colour(mt).astype(np.float32),(len(t),1)))
# our own pitch: the stadium's is hidden
q=lambda x0,y0,x1,y1:[[[x0,y0,0],[x1,y0,0],[x1,y1,0]],[[x0,y0,0],[x1,y1,0],[x0,y1,0]]]
G=np.array(q(-5800,-3900,5800,3900),np.float32); T.append(G); C.append(np.tile(np.array([.060,.100,.020],np.float32),(2,1)))
T=np.concatenate(T); C=np.concatenate(C); ok=np.isfinite(T).all((1,2)); T,C=T[ok],C[ok]
with open(OUT/f'{sid}.soup','wb') as f: f.write(np.int32(len(T)).tobytes()); f.write(T.tobytes()); f.write(C.tobytes())
print(len(T),'triangles, mean colour',C.mean(0).round(3))
