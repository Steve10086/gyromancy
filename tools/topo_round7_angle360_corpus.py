#!/usr/bin/env python3
"""Add three vector-rendered full-circle variants per round7 train case."""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import json
import os
import random
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
sys.path.insert(0,str(ROOT/'build/topo_research/p4/pretrain_length'))
from topo_angle360_corpus import random_angle
from build_32px_cavity_corpus import structural_counts
from topo_length_perturbation import perturb_template_lengths,topology_signature
from topo_synthetic_generator import fit_paths
from topo_vector_template import template_to_structure,stroke_pixel_width,_stroke_margin
from topo_vector_template_corpus import case_paths_with_jitter,render_case_with_width,prepared_hash
from topo_vector_raster import connected_components,border_pixels,crop_foreground

SOURCE=ROOT/'build/topo_vector_calibration_round7/corpus_train'
SPLIT=ROOT/'build/topo_vector_calibration_round7/split.json'
OUT=ROOT/'build/topo_vector_calibration_round9/corpus_train_angle360'
VARIANTS=3
STATE={}


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def fast_render(paths,angle,resolution,stroke_width_32):
    """Vectorized equivalent of the round7 variable-width method-B rasterizer."""
    width=stroke_pixel_width(stroke_width_32,resolution)
    fitted=fit_paths(paths,angle,resolution,_stroke_margin(width))
    y,x=np.indices((resolution,resolution),dtype=np.float64);x+=0.5;y+=0.5
    nearest=np.full((resolution,resolution),np.inf,dtype=np.float64)
    for stroke in fitted:
        for (ax,ay),(bx,by) in zip(stroke,stroke[1:]):
            vx,vy=bx-ax,by-ay;den=vx*vx+vy*vy
            if den==0:dist2=(x-ax)**2+(y-ay)**2
            else:
                t=np.clip(((x-ax)*vx+(y-ay)*vy)/den,0,1)
                dist2=(x-(ax+t*vx))**2+(y-(ay+t*vy))**2
            np.minimum(nearest,dist2,out=nearest)
    coverage=np.clip(width/2+0.5-np.sqrt(nearest),0,1).astype(np.float32)
    image=np.where(coverage>=0.5,0,255).astype(np.uint8)
    return crop_foreground(image),{'connected':connected_components(image)==1,'border_pixels':border_pixels(image)}


def init_worker():
    records=json.loads((SOURCE/'templates.json').read_text(encoding='utf8'))
    STATE['templates']={key:value['template'] for key,value in records.items()}
    STATE['signatures']={}


def original_paths(row):
    """Recover the actual pre-rotation paths; verify every original pixel."""
    template=STATE['templates'][row['template_id']]
    structure=template_to_structure(template)
    if row['length_applied']=='1':
        if row['template_id'] not in STATE['signatures']:
            STATE['signatures'][row['template_id']]=topology_signature(template)
        result=perturb_template_lengths(template,random.Random(int(row['length_seed'])),
            float(row['length_sigma']),float(row['length_min']),float(row['length_max']),
            baseline=STATE['signatures'][row['template_id']])
        if not result.applied or result.attempts!=int(row['length_attempts']):
            raise RuntimeError(f'length replay mismatch: {row["path"]}')
        case_structure=template_to_structure(result.template)
    else:case_structure=structure
    paths=case_paths_with_jitter(case_structure,random.Random(int(row['case_seed'])),
        float(row['position_jitter']),float(row['curve_jitter']),float(row['radial_jitter']))
    angle=float(row['rotation']);resolution=int(row['resolution']);width=float(row['stroke_width_32'])
    original=np.asarray(Image.open(SOURCE/row['path'].replace('\\','/')).convert('L'))
    rendered,_=fast_render(paths,angle,resolution,width)
    fallback=False
    if not np.array_equal(original,rendered):
        # Existing generator can fall back to unjittered canonical template
        # paths when no cavity-safe 32px jittered sample is found.
        candidate=structure.paths
        rendered,_=fast_render(candidate,angle,resolution,width)
        if not np.array_equal(original,rendered):
            raise RuntimeError(f'original case cannot be reproduced: {row["path"]}')
        paths=candidate;fallback=True
    return paths,structure.paths,fallback


def process_template(task):
    template_id,rows,validation_symbols=task
    metadata=OUT/'recovery'/f'{template_id}.json'
    if metadata.exists():
        block=json.loads(metadata.read_text(encoding='utf8'))
        if all((OUT/item['image_path']).is_file() for item in block['rows']):
            return block
        raise RuntimeError(f'partial saved metadata: {template_id}')
    counts=Counter();result=[]
    for row in rows:
        paths,canonical,fallback=original_paths(row)
        counts['originals_verified']+=1;counts['canonical_fallbacks']+=int(fallback)
        source_case=row['path'].replace('\\','/')
        resolution=int(row['resolution']);width=float(row['stroke_width_32'])
        source_path=os.path.relpath(SOURCE/source_case,OUT).replace('\\','/')
        template_path=os.path.relpath(SOURCE/row['template'].replace('\\','/'),OUT).replace('\\','/')
        split='val' if row['symbol'] in validation_symbols else 'train'
        original_regions=(structural_counts(np.asarray(Image.open(SOURCE/source_case).convert('L')))
                          if resolution==32 else None)
        use_case_reference=False
        if resolution==32:
            source_ref,source_ref_meta=fast_render(canonical,float(row['rotation']),32,width)
            source_ref_regions=(structural_counts(source_ref)
                                if source_ref_meta['connected'] and not source_ref_meta['border_pixels'] else None)
            use_case_reference=source_ref_regions!=original_regions
            counts['source_cavity_reference_cases']+=int(use_case_reference)
        cavity_reference=('original_case' if use_case_reference else 'rotated_template') if resolution==32 else 'not_checked'
        original={'symbol':row['symbol'],'template_id':template_id,'split':split,
            'resolution':resolution,'group':int(row['group']),'source_case':source_case,
            'variant':0,'angle':float(row['rotation']),'image_path':source_path,
            'template_path':template_path,'stroke_width_32':width,'angle_attempt':0,
            'source_case_seed':int(row['case_seed']),'length_applied':int(row['length_applied']),
            'canonical_fallback':int(fallback),'cavity_reference':cavity_reference,
            'prepared_sha256':row['prepared_sha256']}
        result.append(original)
        for variant in range(1,VARIANTS+1):
            for attempt in range(2048):
                angle=random_angle(source_case,variant,attempt)
                image,meta=fast_render(paths,angle,resolution,width)
                if not meta['connected'] or meta['border_pixels']:
                    counts['rejected_connectivity_or_border']+=1;continue
                if resolution==32:
                    if use_case_reference:
                        target_regions=original_regions
                    else:
                        reference,ref_meta=fast_render(canonical,angle,32,width)
                        target_regions=(structural_counts(reference) if ref_meta['connected'] and not ref_meta['border_pixels']
                                        else original_regions)
                    if structural_counts(image)!=target_regions:
                        counts['rejected_cavity']+=1;continue
                break
            else:raise RuntimeError(f'no eligible rotation for {source_case} variant {variant}')
            rel=f'cases/{Path(source_case).stem}_angle{variant}.png';path=OUT/rel
            if path.exists():
                if not np.array_equal(np.asarray(Image.open(path).convert('L')),image):
                    raise RuntimeError(f'previous variant mismatch: {rel}')
            else:Image.fromarray(image).save(path)
            result.append({**original,'variant':variant,'angle':angle,'image_path':rel,
                'angle_attempt':attempt,'prepared_sha256':prepared_hash(image)})
            counts['variants']+=1
    block={'template_id':template_id,'rows':result,'counts':dict(counts)}
    temp=metadata.with_suffix(f'.{os.getpid()}.tmp');temp.write_text(json.dumps(block),encoding='utf8');os.replace(temp,metadata)
    return block


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('--audit-only',action='store_true');parser.add_argument('--resume',action='store_true')
    args=parser.parse_args()
    with (SOURCE/'manifest.tsv').open(encoding='utf8',newline='') as f:rows=list(csv.DictReader(f,delimiter='\t'))
    split=json.loads(SPLIT.read_text(encoding='utf8'));validation=set(split['validation_symbols'])
    grouped={}
    for row in rows:grouped.setdefault(row['template_id'],[]).append(row)
    assert len(rows)==2710 and len(grouped)==73 and len({r['symbol'] for r in rows})==70
    if args.audit_only:
        init_worker();matched=0
        # Different templates, widths and resolutions; compare new fast path to
        # the unchanged round7 renderer for both original and random angles.
        for index in np.linspace(0,len(rows)-1,25,dtype=int):
            row=rows[int(index)];paths,_,_=original_paths(row)
            for angle in (float(row['rotation']),random_angle(row['path'].replace('\\','/'),1,0)):
                fast,_=fast_render(paths,angle,int(row['resolution']),float(row['stroke_width_32']))
                reference,_=render_case_with_width(paths,angle,int(row['resolution']),float(row['stroke_width_32']))
                if not np.array_equal(fast,reference):raise RuntimeError(f'render parity failed: {row["path"]}, {angle}')
                matched+=1
        print(json.dumps({'fast_vs_existing_renderer_pixel_exact':matched}),flush=True);return
    if OUT.exists() and not args.resume:raise FileExistsError(f'refusing to overwrite {OUT}')
    if (OUT/'AUDIT.json').exists():raise FileExistsError('finished corpus will not be overwritten')
    (OUT/'cases').mkdir(parents=True,exist_ok=args.resume)
    (OUT/'recovery').mkdir(exist_ok=args.resume)
    tasks=[(name,block,validation) for name,block in sorted(grouped.items())]
    started=time.time();collected=[];counts=Counter()
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers,initializer=init_worker) as pool:
        for i,future in enumerate(concurrent.futures.as_completed([pool.submit(process_template,t) for t in tasks]),1):
            result=future.result();collected.extend(result['rows']);counts.update(result['counts'])
            if i%5==0:print(json.dumps({'templates':i,'counts':dict(counts),'elapsed':round(time.time()-started,1)}),flush=True)
    collected.sort(key=lambda r:(r['template_id'],r['resolution'],r['group'],r['variant']))
    assert len(collected)==10840 and counts['originals_verified']==2710 and counts['variants']==8130
    with (OUT/'manifest.tsv').open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(collected[0]),delimiter='\t');writer.writeheader();writer.writerows(collected)
    (OUT/'split.json').write_bytes(SPLIT.read_bytes())
    audit={'source_cases':2710,'new_rotations':8130,'total':len(collected),'templates':73,
        'train_symbols':70,'heldout_validation_symbols':len(validation),'seed':4401,
        'renderer':'round7 variable-width method B, pixel-validated vectorized implementation',
        'angle_sampling':'hash-seeded [0,360) with connectivity/border and 32px filtered-cavity checks; legacy cases with source/template cavity mismatch use source-case reference',
        'counts':dict(counts),'source_manifest_sha256':sha(SOURCE/'manifest.tsv'),
        'source_template_metadata_sha256':sha(SOURCE/'templates.json'),
        'manifest_sha256':sha(OUT/'manifest.tsv'),'split_sha256':sha(OUT/'split.json'),
        'elapsed_seconds':time.time()-started}
    (OUT/'AUDIT.json').write_text(json.dumps(audit,indent=2)+'\n',encoding='utf8')
    print(json.dumps(audit,indent=2),flush=True)


if __name__=='__main__':main()
