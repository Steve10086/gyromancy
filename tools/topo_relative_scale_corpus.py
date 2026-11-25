#!/usr/bin/env python3
"""Isolated vector-rendered scale probe; never alters the existing corpus."""
from __future__ import annotations
import concurrent.futures
import csv
import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from PIL import Image

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
import topo_round7_angle360_corpus as vectors
from topo_raster_data import read_mask
from topo_pm45_aspect_preserved import resize32_aspect
from topo_synthetic_generator import fit_paths
from topo_vector_template import stroke_pixel_width, _stroke_margin
from topo_vector_raster import connected_components

SOURCE=ROOT/'build/topo_vector_calibration_round9/corpus_train_angle360'
OUT=ROOT/'build/topo_vector_calibration_round10/relative_scale_corpus'
SCALES=(1.0,0.8,0.6)
STATE={}


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1<<20),b''):h.update(block)
    return h.hexdigest().upper()


def rows(path):
    with path.open(encoding='utf8',newline='') as f:return list(csv.DictReader(f,delimiter='\t'))


def init_worker():
    vectors.init_worker()
    STATE['original']={r['path'].replace('\\','/'):r for r in rows(vectors.SOURCE/'manifest.tsv')}


def vector_frame(paths, angle, resolution, stroke_width, scale):
    """Draw scaled vectors directly into a fixed native canvas, then rasterize to 32."""
    width=stroke_pixel_width(stroke_width,resolution)
    margin=_stroke_margin(width)
    # Undo the source renderer's safety margin: the existing adapter crops it
    # away before fitting the foreground to 32. Without this compensation a
    # requested 0.8 scale would be substantially smaller, especially at 16px.
    fitted=fit_paths(paths,angle,resolution,0)
    original_usable=max(1,resolution-1-2*margin)
    width*=max(1,resolution-1)/original_usable
    center=(resolution-1)/2
    fitted=[[(center+(x-center)*scale,center+(y-center)*scale) for x,y in path] for path in fitted]
    width=max(1.0,width*scale)
    y,x=np.indices((resolution,resolution),dtype=np.float64);x+=0.5;y+=0.5
    nearest=np.full((resolution,resolution),np.inf,dtype=np.float64)
    for path in fitted:
        for (ax,ay),(bx,by) in zip(path,path[1:]):
            dx,dy=bx-ax,by-ay;den=dx*dx+dy*dy
            if den==0:distance=(x-ax)**2+(y-ay)**2
            else:
                t=np.clip(((x-ax)*dx+(y-ay)*dy)/den,0,1)
                distance=(x-(ax+t*dx))**2+(y-(ay+t*dy))**2
            np.minimum(nearest,distance,out=nearest)
    mask=(np.clip(width/2+0.5-np.sqrt(nearest),0,1)>=0.5).astype(np.uint8)
    if not mask.any():raise RuntimeError('rendered empty input')
    if resolution!=32:
        method=Image.Resampling.BOX if resolution>32 else Image.Resampling.BICUBIC
        mask=(np.asarray(Image.fromarray(mask*255).resize((32,32),method))>127).astype(np.uint8)
    if not mask.any():raise RuntimeError('empty after rasterizing')
    ys,xs=np.where(mask);extent=max(int(xs.max()-xs.min()+1),int(ys.max()-ys.min()+1))
    components=connected_components(np.where(mask,0,255).astype(np.uint8))
    return mask,extent,components


def structure_block(task):
    name,items=task;cache={};frames=[];metadata=[];counts=Counter()
    for item in items:
        key=item['source_case']
        if key not in cache:
            paths,_,_=vectors.original_paths(STATE['original'][key]);cache[key]=paths;counts['source_vectors_verified']+=1
        paths=cache[key];angle=float(item['angle']);resolution=int(item['resolution']);width=float(item['stroke_width_32'])
        for scale in SCALES:
            if scale==1.0:
                image=(resize32_aspect(read_mask(SOURCE/item['image_path']))>0).astype(np.uint8)
                ys,xs=np.where(image);extent=max(int(xs.max()-xs.min()+1),int(ys.max()-ys.min()+1))
                comps=connected_components(np.where(image,0,255).astype(np.uint8))
            else:
                image,extent,comps=vector_frame(paths,angle,resolution,width,scale)
            frames.append(image);metadata.append({'symbol':item['symbol'],'template_id':item['template_id'],
                'split':item['split'],'source_case':key,'angle_variant':int(item['variant']),'angle':angle,
                'resolution':resolution,'group':int(item['group']),'scale':scale,'extent':extent,'components':comps})
            counts[f'scale_{scale}']+=1
            if comps!=1:counts[f'components_not_one_{scale}']+=1
    return name,np.stack(frames),metadata,dict(counts)


def main():
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--workers',type=int,default=4);args=parser.parse_args()
    if OUT.exists() and any(OUT.iterdir()):raise FileExistsError('refusing to overwrite isolated data')
    OUT.mkdir(parents=True,exist_ok=True)
    original=rows(SOURCE/'manifest.tsv');grouped=defaultdict(list)
    for r in original:grouped[r['template_id']].append(r)
    assert len(original)==10840 and len(grouped)==73
    start=time.time();frames=np.lib.format.open_memmap(OUT/'frames.npy',mode='w+',dtype=np.uint8,shape=(len(original)*len(SCALES),32,32))
    counts=Counter();all_rows=[];offset=0
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers,initializer=init_worker) as pool:
        tasks=[pool.submit(structure_block,(name,grouped[name])) for name in sorted(grouped)]
        for count,future in enumerate(tasks,1):
            name,block,meta,stats=future.result();frames[offset:offset+len(block)]=block;offset+=len(block)
            all_rows.extend(meta);counts.update(stats)
            if count%10==0:print(json.dumps({'templates_done':count,'frames':offset,'elapsed':round(time.time()-start,1)}),flush=True)
    frames.flush();assert offset==32520 and counts['source_vectors_verified']==2710
    with (OUT/'manifest.tsv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(all_rows[0]),delimiter='\t');w.writeheader();w.writerows(all_rows)
    (OUT/'split.json').write_bytes((SOURCE/'split.json').read_bytes())
    extent_stats={}
    for scale in SCALES:
        ext=np.asarray([r['extent'] for r in all_rows if r['scale']==scale]);extent_stats[str(scale)]={'min':int(ext.min()),'median':float(np.median(ext)),'max':int(ext.max())}
    report={'source_cases':2710,'source_angle_inputs':len(original),'frames':offset,'scales':SCALES,
        'generation':'scaled vector paths rendered into fixed native canvas then rasterized to 32; scale 1.0 uses the exact existing adapter output',
        'loader':'read 32x32 canvas without recropping; no image-space augmentation in training',
        'scope':'isolated scale probe; smaller whole glyph approximates body scale and does not reproduce a real long branch',
        'counts':dict(counts),'extent':extent_stats,'source_manifest_sha256':sha(SOURCE/'manifest.tsv'),
        'frames_sha256':sha(OUT/'frames.npy'),'manifest_sha256':sha(OUT/'manifest.tsv'),'elapsed_seconds':round(time.time()-start,2)}
    (OUT/'AUDIT.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8');print(json.dumps(report,indent=2),flush=True)


if __name__=='__main__':main()
