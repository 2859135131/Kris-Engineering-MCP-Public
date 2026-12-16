"""Plate-bundle report plots from the bundled read-only native extractor.

This profile expects a single C3D8RT instance in SI units, with a longitudinal
Y axis. SDV2..5 are tabulated volumetric heat generation (W/cm³); SDV8 is
interaction layer thickness (micrometres), SDV11 creep and SDV14 swelling.
Use the generic Viewer tool instead if these conventions do not match.
"""
from __future__ import annotations
import argparse
import csv
import json
import os
import shutil
import warnings
from pathlib import Path
import numpy as np
from numba import njit
from PIL import Image, ImageDraw, ImageFont
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt, font_manager, ticker

BANDS = np.array([(0,0,219),(0,64,240),(0,137,255),(0,198,247),(0,228,189),
                  (0,207,93),(25,204,0),(117,222,0),(190,227,0),(249,221,0),
                  (255,147,0),(241,21,0)], dtype=np.float32)
EDGE = (28,38,50)
FACES=np.array([(0,1,2,3),(4,5,6,7),(0,4,5,1),(1,5,6,2),(2,6,7,3),(3,7,4,0)])
WINDIR=Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"
CJK=next((str(p) for p in (WINDIR/"simsun.ttc",WINDIR/"msyh.ttc",
            Path("/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc")) if p.is_file()),None)
LATIN=str(WINDIR/"times.ttf") if (WINDIR/"times.ttf").is_file() else font_manager.findfont("DejaVu Serif")
def fnt(size,cjk=False):
    return ImageFont.truetype((CJK if cjk and CJK else LATIN),int(size))

def outer(conn):
    """Keep only faces incident on exactly one brick in the selected domain."""
    q=np.ascontiguousarray(conn[:,FACES].reshape(-1,4),dtype=np.int32)
    keys=np.sort(q,axis=1).view('V16').ravel()
    _,i,n=np.unique(keys,return_index=True,return_counts=True)
    return np.ascontiguousarray(q[i[n==1]])

def to_nodes(conn,vals,n):
    """C3D8RT has one IP. Interpolate from incident elements in one material."""
    idx=conn.ravel()
    num=np.bincount(idx,weights=np.repeat(vals,8),minlength=n)
    den=np.bincount(idx,minlength=n)
    return np.divide(num,den,out=np.zeros(n),where=den>0)

def unit(v):
    return v/np.linalg.norm(v)

def camera(eye,up):
    z=unit(np.array(eye,dtype=float))
    x=unit(np.cross(up,z))
    return np.column_stack((x,np.cross(z,x),z))

@njit(cache=True)
def raster(p,q,data,lower,upper,h,w,faceshade):
    """Opaque orthographic projection, interpolated nodal scalars, discrete LUT."""
    depth=np.full((h,w),-1.e15,np.float32)
    band=np.zeros((h,w),np.uint8)
    shade=np.ones((h,w),np.float32)
    k=12./max(upper-lower,1.e-18)
    for fi in range(len(q)):
        for j in range(2):
            a,b,c=q[fi,0],q[fi,1+j],q[fi,2+j]
            x,y,z=p[a,0],p[a,1],p[a,2]
            bx,by,bz=p[b,0]-x,p[b,1]-y,p[b,2]-z
            cx,cy,cz=p[c,0]-x,p[c,1]-y,p[c,2]-z
            det=bx*cy-cx*by
            if abs(det)<1e-10: continue
            lx=max(0,int(np.ceil(min(x,p[b,0],p[c,0]))))
            ux=min(w-1,int(np.floor(max(x,p[b,0],p[c,0]))))
            ly=max(0,int(np.ceil(min(y,p[b,1],p[c,1]))))
            uy=min(h-1,int(np.floor(max(y,p[b,1],p[c,1]))))
            if lx>ux or ly>uy: continue
            nx,ny=by*cz-bz*cy,bz*cx-bx*cz
            co=abs(det)/np.sqrt(nx*nx+ny*ny+det*det)
            light=1.-faceshade*(1.-np.sqrt(co))
            va=data[a]
            vb,vc=data[b]-va,data[c]-va
            for iy in range(ly,uy+1):
                for ix in range(lx,ux+1):
                    u=((ix-x)*cy-(iy-y)*cx)/det
                    v=((iy-y)*bx-(ix-x)*by)/det
                    if u< -1.e-7 or v< -1.e-7 or u+v>1.0000001: continue
                    zz=z+u*bz+v*cz
                    if zz<=depth[iy,ix]: continue
                    depth[iy,ix]=zz
                    band[iy,ix]=min(11,max(0,int((va+u*vb+v*vc-lower)*k)))
                    shade[iy,ix]=light
    rgb=np.full((h,w,3),255,np.uint8)
    for iy in range(1,h-1):
        for ix in range(1,w-1):
            d=depth[iy,ix]
            if d < -1.e12: continue
            edge=False
            for j,k1 in ((-1,0),(0,-1),(0,1),(1,0)):
                t=depth[iy+j,ix+k1]
                if d-t>36. or abs(shade[iy,ix]-shade[iy+j,ix+k1])>0.094:
                    edge=True
            for n in range(3):
                rgb[iy,ix,n]=int(BANDS[band[iy,ix],n]*shade[iy,ix]*(0.40 if edge else 1.))
    return rgb

def render(pos,quads,data,limits,size,matrix,shade=.23,aa=2):
    wid,hei=size
    p=np.asarray(pos,dtype=float)@matrix
    p[:,1]*=-1
    selected=p[np.unique(quads)]
    lo,hi=selected.min(0),selected.max(0)
    scale=min((wid-8)/(hi[0]-lo[0]),(hei-8)/(hi[1]-lo[1]))*aa
    p=(p-(lo+hi)*.5)*scale
    p[:,:2]+=[wid*aa/2,hei*aa/2]
    image=raster(np.ascontiguousarray(p),np.ascontiguousarray(quads,dtype=np.int32),
                 np.ascontiguousarray(data,dtype=float),float(limits[0]),float(limits[1]),hei*aa,wid*aa,shade)
    return Image.fromarray(image).resize(size, Image.Resampling.LANCZOS)

def legend(im,box,title,eng,subtitle,limits,fmt=".3e"):
    x,y,w,h=box
    d=ImageDraw.Draw(im)
    d.rectangle((x,y,x+w,y+h),fill="white",outline=EDGE,width=2)
    text=title if CJK else eng
    fs=min(int(w*.102),int(h*.065))
    while d.textlength(text,font=fnt(fs,True))>w*.92: fs-=1
    d.text((x+w*.5,y+h*.055),text,fill=EDGE,font=fnt(fs,True),anchor="mm")
    d.text((x+w*.5,y+h*.134),subtitle,fill=EDGE,font=fnt(min(w*.075,h*.047)),anchor="mm")
    x0,x1=x+int(w*.09),x+int(w*.245)
    y0,y1=y+int(h*.207),y+int(h*.94)
    for k in range(12):
        d.rectangle((x0,round(y0+(y1-y0)*k/12),x1,round(y0+(y1-y0)*(k+1)/12)),
                    fill=tuple(int(i) for i in BANDS[11-k]),outline=EDGE,width=1)
    for k,val in enumerate(np.linspace(limits[1],limits[0],13)):
        yy=round(y0+(y1-y0)*k/12)
        d.line((x1,yy,x1+int(.033*w),yy),fill=EDGE,width=2)
        txt=format(val,fmt).replace("e","E")
        sz=int(min(h*.052,w*.10))
        while d.textlength(txt,font=fnt(sz))>w*.63: sz-=1
        d.text((x1+w*.075,yy),txt,font=fnt(sz),anchor="lm",fill=EDGE)

def compass(im,center,matrix,r=64):
    d=ImageDraw.Draw(im)
    for i in np.argsort(matrix[:,2]):
        direction=matrix[i,:2]*np.array([1,-1])
        p=np.array(center,dtype=float)
        v=p+r*direction
        col=[(190,32,24),(0,135,75),(25,73,190)][i]
        if np.linalg.norm(direction)>.24:
            u=unit(direction)
            side=np.array([-u[1],u[0]])*(r*.081)
            d.line([tuple(p),tuple(v)],fill=col,width=max(3,int(r*.074)))
            d.polygon([tuple(v+u*r*.14),tuple(v-u*r*.075+side),tuple(v-u*r*.075-side)],fill=col)
            d.text(tuple(v+u*r*.39),"XYZ"[i],font=fnt(r*.4),fill=EDGE,anchor="mm")
        else:
            d.ellipse([*list(p-5),*list(p+5)],fill=col)
            d.text(tuple(p+[-.26*r,-.25*r]),"XYZ"[i],font=fnt(r*.4),fill=EDGE,anchor="mm")

def save(im,path):
    path.parent.mkdir(parents=True,exist_ok=True)
    im.save(path,dpi=(320,320),compress_level=4)
    print(path.name,flush=True)

def limits(values):
    a=np.asarray(values)
    if not np.all(np.isfinite(a)): raise ValueError("Nonfinite field in selected domain")
    return float(a.min()),float(a.max())

def temperature_curve(path,ts,temp):
    with plt.rc_context({"font.family":"serif","font.serif":["Times New Roman","DejaVu Serif"],
                         "font.size":14,"axes.linewidth":1.35,"axes.labelweight":"bold"}):
        fig,ax=plt.subplots(figsize=(8.8,5.8),layout="constrained")
        ax.plot(ts,temp,color="#d62524",lw=1.7,label="Max temperature")
        ax.set_xlabel("Time (s)",labelpad=12)
        ax.set_ylabel("Max temperature (K)",labelpad=10)
        ax.yaxis.set_major_locator(ticker.MaxNLocator(9,steps=[1,2,2.5,5,10]))
        ax.set_ylim(np.floor(min(temp)/10)*10-1,np.ceil((max(temp)+6)/10)*10)
        ax.set_xlim(-.03*max(ts),1.035*max(ts))
        ax.ticklabel_format(axis="x",style="plain",useOffset=False)
        ax.xaxis.set_major_locator(ticker.MaxNLocator(6,steps=[1,2,2.5,5,10]))
        ax.tick_params(which="major",length=7,width=1.2,pad=6)
        ax.minorticks_on()
        ax.legend(loc="best",frameon=True,facecolor="white",edgecolor="black",fancybox=False)
        fig.savefig(path,dpi=320,bbox_inches="tight",pad_inches=.12)
        plt.close(fig)


def plate_report(source,dest,power=True):
    dest.mkdir(exist_ok=True,parents=True)
    out=dest/"Abaqus"
    out.mkdir(exist_ok=True)
    with (source/"temperature_peaks.csv").open(encoding="utf-8-sig",newline="") as file:
        rows=list(csv.DictReader(file))
    ts=np.array([float(r["step_time_s"]) for r in rows])
    tv=np.array([float(r["core_max_K"]) for r in rows])
    if not len(ts) or not np.isfinite(tv).all() or not np.isfinite(ts).all():
        raise ValueError("Invalid core temperature series")
    shutil.copyfile(source/"temperature_peaks.csv",out/"temperature_peaks.csv")
    warnings.filterwarnings("ignore",message=r"Reading .*additional header parsing as it was created on Python 2.*",category=UserWarning)
    d=np.load(source/"final_fields.npz",allow_pickle=False)
    xyz=d["coordinates"].astype(float)
    conn=d["connectivity"].astype(np.int32)
    u=d["U"].astype(float)
    t=d["NT11"].astype(float)
    n=len(xyz)
    core=d["core_element_mask"].astype(bool)
    clad=d["clad_element_mask"].astype(bool)
    if (not core.any() or not clad.any() or not (core^clad).all()
        or conn.shape!=(len(core),8) or not np.all(d["mises_ip_count"]==1)):
        raise ValueError("Requires one-IP brick elements with distinct core and clad domains")
    if np.any(conn<0) or np.any(conn>=n) or not np.isfinite(xyz).all() or not np.isfinite(u).all():
        raise ValueError("Invalid mesh or displacement field")
    core_conn=conn[core]
    nc=np.unique(core_conn)
    nl=np.unique(conn[clad])
    peak=nc[np.argmax(t[nc])]
    ys=xyz[peak,1]
    if not np.isclose(tv[-1],t[peak],atol=1e-4):
        raise ValueError("Peak history and final field are inconsistent")
    meta=dict(time_s=float(ts[-1]),frame=int(rows[-1]["frame_index"]),increment=int(rows[-1]["increment"]),
              frame_count=len(rows),peak_K=float(tv.max()),peak_time_s=float(ts[np.argmax(tv)]),
              final_K=float(t[peak]),clad_final_K=float(t[nl].max()),section_y_m=float(ys),
              node=int(d["node_labels"][peak]),section_positions="reference",deformation_scale_mises=20,
              displacement="sqrt(U1^2 + U3^2) [m]",element_plot="one IP, same-domain incident-element mean at nodes",
              fields={})
    full_q=outer(conn)
    core_q=outer(core_conn)
    clad_q=outer(conn[clad])
    # A common projection for the three material maps, with a more oblique
    # view for the magnified displacement in the equivalent-stress figure.
    oblique=camera([-.110,1,-.082],[0,0,-1])
    stress_cam=camera([-.226,1,-.094],[0,0,-1])
    # No averaging across the junction: all visible exterior faces in this
    # profile are cladding. Interior cut faces are not used for stress.
    s=d["mises"]
    if len(np.setdiff1d(np.unique(full_q),nl)):
        raise ValueError("Expected a closed cladding layer around the plate core")
    sm=to_nodes(conn[clad],s[clad],n)
    sc=to_nodes(core_conn,s[core],n)
    lim=limits(np.r_[sm[nl],sc[nc]])
    meta["fields"]["S_Mises"]={"nodal_range":lim,"IP_range":limits(s),"unit":"Pa"}
    canvas=Image.new("RGB",(2600,1150),"white")
    canvas.paste(render(xyz+20*u,full_q,sm,lim,(1960,1090),stress_cam,.26),(602,30))
    legend(canvas,(44,119,522,911),"等效应力 / Pa","Equivalent stress / Pa","S, Mises     |     20×",lim)
    compass(canvas,(695,972),stress_cam,72)
    save(canvas,out/"01_mises.png")
    upright=camera([-.61,.32,-1],[0,1,0])
    canvas=Image.new("RGB",(2440,1400),"white")
    for j,(name,ename,faces,ids) in enumerate([("芯体","Core",core_q,nc),("包壳","Cladding",clad_q,nl)]):
        lim=limits(t[ids])
        meta["fields"]["NT11_"+ename]={"nodal_range":lim,"unit":"K"}
        chart=render(xyz,faces,t,lim,(521,1320),upright,.34)
        canvas.paste(chart,[(626,40),(1290,40)][j])
        legend(canvas,([65,1875][j],246,500,907),name+"温度 / K",ename+" temperature / K","NT11",lim,".2f")
    compass(canvas,(1218,1262),upright,66)
    save(canvas,out/"02_temperature.png")
    for field,title,en,sub,file in [
        ("sdv8","相互作用层厚度 / μm","Layer thickness / µm","SDV8","03_layer.png"),
        ("sdv11","蠕变应变","Creep strain","SDV11","04_creep.png"),
        ("sdv14","辐照肿胀","Irradiation swelling","SDV14","05_swelling.png")]:
        if not np.all(d[field+"_ip_count"][core]==1):
            raise ValueError("Invalid IP count for "+field)
        vals=d[field][core]
        a=to_nodes(core_conn,vals,n)
        lim=limits(a[nc])
        meta["fields"][field]={"nodal_range":lim,"IP_range":limits(vals),"unit":"µm" if field=="sdv8" else "1"}
        canvas=Image.new("RGB",(2450,1150),"white")
        canvas.paste(render(xyz,core_q,a,lim,(1775,1080),oblique,.21),(637,35))
        legend(canvas,(47,101,548,948),title,en,sub,lim)
        compass(canvas,(749,983),oblique,74)
        save(canvas,out/file)
    # Cut on a true mesh layer. Never project nearby nodes onto the section.
    plane=np.isclose(xyz[:,1],ys,atol=2.e-7,rtol=0.)
    candidates=conn[np.sum(plane[conn],axis=1)==4][:,FACES].reshape(-1,4)
    secq=candidates[plane[candidates].all(axis=1)]
    _,unique=np.unique(np.sort(secq,axis=1),axis=0,return_index=True)
    secq=secq[unique]
    if len(secq)==0 or peak not in secq:
        raise ValueError("Expected a complete Y-normal brick layer at the hottest node")
    secnodes=np.unique(secq)
    meta["section_quads"]=len(secq)
    section=camera([0,1,0],[0,0,-1])
    for key,title,en,sub,file,vals,fmt in [
        ("NT11_section","截面温度 / K","Temperature / K","NT11","06_section_T.png",t,".2f"),
        ("U_section","截面位移 / m","Displacement / m","(U1² + U3²)½","07_section_U.png",np.hypot(u[:,0],u[:,2]),".3e")]:
        lim=limits(vals[secnodes])
        meta["fields"][key]={"nodal_range":lim}
        if key=="U_section" and lim[0]<lim[1]*1.e-12:
            lim=(0.,lim[1])
        canvas=Image.new("RGB",(2490,1190),"white")
        canvas.paste(render(xyz,secq,vals,lim,(1860,1120),section,0.),(598,35))
        legend(canvas,(42,146,509,898),title,en,sub,lim,fmt)
        save(canvas,out/file)
    temperature_curve(out/"08_max_T.png",ts,tv)
    if power:
        cams=[camera(v,[0,1,0]) for v in [(-.74,.52,-1),(-.67,.52,1),(.66,-.52,-1),(.67,-.52,1)]]
        for i,lab in enumerate(("0 h","2 d","15 d","29 d")):
            field="sdv"+str(2+i)
            vals=d[field][core]
            if not np.all(d[field+"_ip_count"][core]==1):
                raise ValueError("Invalid power density field")
            a=to_nodes(core_conn,vals,n)
            lim=limits(a[nc])
            meta["fields"][field]={"nominal_time":lab,"nodal_range":lim,"IP_range":limits(vals),"unit":"W/cm³"}
            canvas=Image.new("RGB",(2580,1580),"white")
            legend(canvas,(46,138,525,935),"功率密度  "+lab,"Power density  "+lab,field.upper()+"     |     W/cm³",lim)
            for j,cam in enumerate(cams):
                canvas.paste(render(xyz,core_q,a,lim,(461,1397),cam,.35),(603+j*492,44))
                compass(canvas,(648+j*492,1459),cam,53)
            save(canvas,dest/"Power"/("%02d.png"%(i+1)))
    (dest/"meta.json").write_text(json.dumps(meta,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")
    d.close()
    return meta

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",type=Path)
    p.add_argument("dest",type=Path)
    p.add_argument("--no-power",action="store_true")
    args=p.parse_args()
    plate_report(args.source,args.dest,not args.no_power)
