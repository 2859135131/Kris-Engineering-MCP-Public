"""Read recorded STAR-CCM+ derived sections, never a reconstructed volume.

Only local, ordinary HDF5 datasets are supported. Scalar samples are the saved
face values, displayed at vertices by averaging incident faces within a piece.
The palette endpoints are the original face extrema across the selected pieces.
"""
from __future__ import annotations
import json
import os
import sys
from pathlib import Path

import h5py
import numpy as np
from numba import njit
from PIL import Image, ImageDraw, ImageFont
from matplotlib import font_manager
from matplotlib.colors import LinearSegmentedColormap

FIELDS = ("TemperatureFieldFunction", "VelocityMagnitudeFieldFunction")
WIDTH, HEIGHT = 3200, 1440
SERIF = font_manager.findfont(font_manager.FontProperties(family="DejaVu Serif", weight="bold"))
ITALIC = font_manager.findfont(font_manager.FontProperties(family="DejaVu Sans",style="italic"))

def local(parent, name, dataset=False):
    if "/" in name or name in (".","..","") or not isinstance(parent.get(name, getlink=True),h5py.HardLink):
        raise ValueError(f"Missing or non-local object {name!r}")
    obj=parent[name]
    if dataset:
        if (not isinstance(obj,h5py.Dataset) or obj.external or obj.is_virtual or
            obj.dtype.kind not in "iuf" or obj.size>24_000_000):
            raise ValueError(f"Unsupported recorded array {name!r}")
        return obj[()]
    if not isinstance(obj,h5py.Group):
        raise ValueError(f"Expected group {name!r}")
    return obj

def series(states):
    if not 1<=len(states)<=100_000:
        raise ValueError("Empty or oversized state list")
    items=[]
    for key in states:
        obj=local(states,key)
        t=float(np.asarray(obj.attrs["PhysicalTime"]).item())
        if np.isfinite(t):
            items.append((key,t))
    if not items:
        raise ValueError("No states have a finite physical time")
    return items

def piece(group):
    xyz=local(group,"Coord",True).astype(np.float64)
    topo=local(group,"VertexList")
    sizes=local(topo,"VertexList_lengths",True)
    indices=local(topo,"VertexList",True)
    faces=local(group,"FaceData")
    scalars=np.stack([local(faces,k,True) for k in FIELDS],axis=1).astype(float)
    if (xyz.ndim!=2 or xyz.shape[1]!=3 or sizes.ndim!=1 or indices.ndim!=1
        or not len(sizes) or not len(indices) or sizes.dtype.kind not in "iu"
        or indices.dtype.kind not in "iu" or sizes.min()<3 or sizes.max()>64
        or sizes.sum()!=len(indices) or indices.max()>=len(xyz) or indices.min()<0
        or scalars.shape!=(len(sizes),2) or not np.isfinite(scalars).all() or not np.isfinite(xyz).all()):
        raise ValueError("Incompatible connectivity or missing/non-finite face samples")
    # Parallel STAR files carry separate copies of shared partition vertices.
    # Weld exact duplicates only within this one saved piece before classifying
    # free edges. Otherwise rank boundaries appear as false lines in the field.
    xyz,remap=np.unique(xyz,axis=0,return_inverse=True)
    indices=remap.ravel()[indices].astype(np.int32)
    sizes=sizes.astype(np.int32)
    counts=np.bincount(indices,minlength=len(xyz)).clip(1)
    vals=np.stack([np.bincount(indices,weights=np.repeat(col,sizes),minlength=len(xyz))/counts
                   for col in scalars.T],axis=1)
    # Each saved planar polygon is triangulated independently, so gaps between
    # distinct channels and sections can never be bridged by a point cloud fit.
    first=np.cumsum(sizes)-sizes
    edges=[]; tri=[]
    for j in range(int(sizes.max())):
        offset=first[sizes>j]
        ends=np.where(sizes[sizes>j]==j+1,offset,offset+j+1)
        edges.append(np.column_stack((indices[offset+j],indices[ends])))
        if j>=2:
            tri.append(np.column_stack((indices[offset],indices[offset+j-1],indices[offset+j])))
    edges=np.sort(np.concatenate(edges),axis=1)
    unique,degree=np.unique(edges,axis=0,return_counts=True)
    return xyz,vals,np.concatenate(tri),unique[degree==1],scalars.min(0),scalars.max(0),len(sizes)

def read_state(state,sections,region):
    derived=local(local(state,"Parts"),"Derived")
    all_parts=[]
    for key in sections:
        section=local(derived,key)
        names=[k for k in section if k.startswith("OutputPiece") and k.partition("::")[2]==region]
        if not names:
            raise ValueError(f"No saved geometry for {region!r} in {key!r}")
        for name in names:
            all_parts.append(piece(local(section,name)))
    points,values,triangles,edges,lo,hi,counts=zip(*all_parts)
    offsets=np.cumsum([0]+[len(a) for a in points[:-1]])
    return (np.concatenate(points),np.concatenate(values),
            np.concatenate([t+i for t,i in zip(triangles,offsets)]).astype(np.int32),
            np.concatenate([e+i for e,i in zip(edges,offsets)]).astype(np.int32),
            np.min(lo,axis=0),np.max(hi,axis=0),int(sum(counts)))

@njit(cache=True)
def paint(points,tri,edges,data,low,high,w,h,pal):
    depth=np.full((h,w),-1.e10,np.float32)
    rgb=np.full((2,h,w,3),255,np.uint8)
    for a,b,c in tri:
        x,y,z=points[a]
        x1,y1,z1=points[b]
        x2,y2,z2=points[c]
        bx,by,bz=x1-x,y1-y,z1-z
        cx,cy,cz=x2-x,y2-y,z2-z
        det=bx*cy-cx*by
        if abs(det)<1.e-10: continue
        left=max(0,int(np.ceil(min(x,x1,x2))))
        right=min(w-1,int(np.floor(max(x,x1,x2))))
        top=max(0,int(np.ceil(min(y,y1,y2))))
        bottom=min(h-1,int(np.floor(max(y,y1,y2))))
        for j in range(top,bottom+1):
            for i in range(left,right+1):
                u=((i-x)*cy-(j-y)*cx)/det
                v=((j-y)*bx-(i-x)*by)/det
                if u< -1.e-8 or v< -1.e-8 or u+v>1.00000001: continue
                d=z+u*bz+v*cz
                if d<depth[j,i]: continue
                depth[j,i]=d
                for f in range(2):
                    q=(1-u-v)*data[a,f]+u*data[b,f]+v*data[c,f]
                    color=int((q-low[f])*len(pal[f])/max(1.e-16,high[f]-low[f]))
                    color=min(max(color,0),len(pal[f])-1)
                    for k in range(3): rgb[f,j,i,k]=pal[f,color,k]
    for a,b in edges:
        x,y,z=points[a]
        x1,y1,z1=points[b]
        steps=max(1,int(np.ceil(max(abs(x-x1),abs(y-y1))*1.5)))
        for i in range(steps+1):
            u=i/steps
            ix=int(round(x+(x1-x)*u));iy=int(round(y+(y1-y)*u))
            if 0<=ix<w and 0<=iy<h and z+(z1-z)*u>=depth[iy,ix]-3.5:
                for f in range(2):
                    for k in range(3): rgb[f,iy,ix,k]=36
    return rgb

def project(xyz,w,h):
    # Oblique view of a Y-aligned bundle. The plot stretches the transverse
    # projection for readability. It is not a dimensionally scaled drawing.
    span=np.ptp(xyz,axis=0)
    longitudinal=span[1]>max(span[0],span[2])
    if longitudinal:
        view=np.column_stack((xyz[:,1]-.50*xyz[:,0],-xyz[:,2],xyz[:,0]+.50*xyz[:,1]))
        stretch=2.9
    else:
        view=np.column_stack((xyz[:,0],xyz[:,2],xyz[:,1]))
        stretch=1.
    view-=.5*(view.min(axis=0)+view.max(axis=0))
    view[:,1]*=stretch
    sx,sy=np.ptp(view,axis=0)[:2]
    if min(sx,sy)<=0:
        raise ValueError("Section is edge-on to the supported projection")
    view*=min((w-20)/sx,(h-20)/sy)
    view[:,:2]+=[w/2,h/2]
    return view,stretch

def palettes():
    t=LinearSegmentedColormap.from_list("thermal",["#0000e8","#007aff","#00dfef","#00d975",
        "#00cc00","#82ed00","#f1ff00","#ffad00","#ff0800"])
    v=LinearSegmentedColormap.from_list("speed",["#19338e","#2967bb","#4ba8d0",
        "#84af75","#d7cf56","#ee9845","#dc5f36","#9a231c"])
    return np.array([c(np.linspace(0,1,40))[:,:3]*255 for c in (t,v)],dtype=np.uint8)

def annotate(im,field,pal,lo,hi,time,stretch):
    d=ImageDraw.Draw(im)
    font=lambda size:ImageFont.truetype(SERIF,size)
    ink=(17,28,41)
    left,right,y=2110,3090,1216
    for j,col in enumerate(pal):
        d.rectangle([left+round((right-left)*j/len(pal)),y,left+round((right-left)*(j+1)/len(pal)),y+74],
                    fill=tuple(map(int,col)))
    for k,t in enumerate(np.linspace(lo,hi,3)):
        d.text((left+k*(right-left)//2,y-40),f"{t:.2f}",anchor="mm",fill=ink,font=font(34))
    d.text(((left+right)//2,y-115),("Temperature (K)","Velocity: Magnitude (m/s)")[field],
           anchor="mm",fill=ink,font=font(43))
    d.text((74,1332),f"Solution Time  {time:,.6f}".rstrip("0").rstrip(".")+" s",
           font=ImageFont.truetype(ITALIC,58),anchor="lm",fill=ink)
    x0,y0=188,1190
    dirs=[("X",(-.50,0)),("Y",(1,0)),("Z",(0,-1))] if stretch>1 else [("X",(1,0)),("Y",(0,0)),("Z",(0,1))]
    for (letter,(dx,dy)),color in zip(dirs,("#d0362c","#168341","#2154be")):
        if not (dx or dy):continue
        x,y=x0+dx*115,y0+dy*105
        d.line((x0,y0,x,y),fill=color,width=5)
        u,v=np.sign(dx),np.sign(dy)
        d.polygon(((x+u*9,y+v*9),(x-u*16-v*8,y-v*16+u*8),(x-u*16+v*8,y-v*16-u*8)),fill=color)
        d.text((x+u*32,y+v*32),letter,fill=color,font=font(32),anchor="mm")
    if stretch>1:
        d.text((right,1362),f"Transverse display scale  ×{stretch:g}",fill="#51606f",
               font=ImageFont.truetype(ITALIC,31),anchor="rm")

def execute(req):
    src=Path(req["history_path"]).resolve(strict=True)
    dest=Path(req["output_dir"])
    dest.mkdir(parents=True,exist_ok=True)
    times=np.asarray(req["times_s"],dtype=float)
    sections=req["sections"]; region=req["region"]
    if (src.suffix.lower()!=".simh" or times.ndim!=1 or not 1<=len(times)<=16
        or not np.isfinite(times).all() or not 1<=len(sections)<=8 or len(set(sections))!=len(sections)):
        raise ValueError("Expected a SIMH, 1–16 times and 1–8 different recorded sections")
    before=src.stat()
    pal=palettes()
    records=[]
    with h5py.File(src,"r") as fp:
        states=local(fp,"States")
        available=series(states)
        for index,target in enumerate(times,1):
            name,actual=min(available,key=lambda item:(abs(item[1]-target),item[1]))
            state=local(states,name)
            xyz,values,triangles,edges,lo,hi,n=read_state(state,sections,region)
            p,stretch=project(xyz,6220,1910)
            rgb=paint(p,triangles,edges,values,lo,hi,6220,1910,pal)
            files=[]
            for f,letter in enumerate(("T","V")):
                canvas=Image.new("RGB",(WIDTH,HEIGHT),"white")
                canvas.paste(Image.fromarray(rgb[f]).resize((3110,955),Image.Resampling.LANCZOS),(45,76))
                annotate(canvas,f,pal[f],lo[f],hi[f],actual,stretch)
                filename=f"{letter}{index}.png"
                canvas.save(dest/filename,dpi=(320,320),compress_level=4)
                files.append(filename)
            del rgb
            records.append(dict(state=name,requested_time_s=float(target),time_s=actual,
                            temperature_K=[float(lo[0]),float(hi[0])],velocity_m_s=[float(lo[1]),float(hi[1])],
                            face_count=n,files=files,transverse_scale=stretch))
            print(f"{name}  {actual:.9g} s  {files}",flush=True)
    after=src.stat()
    if (after.st_size,after.st_mtime_ns)!=(before.st_size,before.st_mtime_ns):
        raise RuntimeError("Source metadata changed while reading")
    result=dict(frames=records,sections=sections,region=region,state_count=len(available),
                sampling="Recorded face values, incident-face mean at vertices, same-piece triangle interpolation",
                palette_range="Raw saved face extrema; separate automatic range per figure")
    (dest/"sections.json").write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")
    return result

if __name__=="__main__":
    os.environ["HDF5_PLUGIN_PATH"]=""
    execute(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig")))
