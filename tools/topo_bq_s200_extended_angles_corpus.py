#!/usr/bin/env python3
"""Append balanced -15..0 and 90..105 views to the S200 training cases.

Existing images, templates, validation rows and splits are never altered. New
views reproduce the source group's original paths and stroke width and apply
the existing generator's connectivity and cavity checks.
"""
import argparse
import concurrent.futures
import csv
import hashlib
import json
import os
import random
import time
from collections import Counter,defaultdict

import numpy as np
from PIL import Image

import topo_bq_sync_pretrain_corpus as gen
import topo_bq_sync_pretrain_corpus_symbolic as symbolic

SOURCE=symbolic.ARMS['S200']
OUT=gen.ROOT/'build/topo_vector_calibration_round11/corpus_pretrain_S200_extended_minus15_105'
STATE={}


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def worker_init():
    gen.init_worker()
    gen.STATE['old_data'].update(json.loads(symbolic.TEMPLATES.read_text(encoding='utf8')))
    with (SOURCE/'manifest.tsv').open(encoding='utf8',newline='') as f:
        rows=list(csv.DictReader(f,delimiter='\t'))
    groups=defaultdict(list)
    for row in rows:
        if row['split']=='train':groups[row['structure']].append(row)
    STATE['groups']=groups


def same_image(paths,row):
    actual,_=gen.raster.render(paths,float(row['angle']),int(row['resolution']),float(row['stroke_width_32']))
    with Image.open(SOURCE/row['image_path']) as f:expected=np.asarray(f.convert('L'))
    return np.array_equal(actual,expected)


def generate_one(name):
    recovery=OUT/'recovery'/f'{name}.json'
    if recovery.exists():
        saved=json.loads(recovery.read_text(encoding='utf8'))
        if len(saved['rows'])!=48 or not all((SOURCE/r['image_path']).is_file() for r in saved['rows']):
            raise RuntimeError(f'incomplete recovery for {name}')
        return saved
    structure,template,canonical,snap=gen.load_structure(name)
    baseline=gen.topology_signature(template) if template is not None and template['edges'] else None
    grouped=defaultdict(list)
    for row in STATE['groups'][name]:grouped[(int(row['resolution']),int(row['group']))].append(row)
    counts=Counter();rows=[]
    for resolution in gen.RESOLUTIONS:
        groupids=sorted(np.random.default_rng(gen.deterministic(name,resolution,'extended-groups')).choice(
            np.arange(1,10),6,replace=False).tolist())
        groupids.extend(g for g in range(1,10) if g not in groupids)
        completed=0
        for group in groupids:
            if completed==6:break
            orig=sorted(grouped[(resolution,group)],key=lambda r:int(r['variant']))
            if len(orig)!=4:raise ValueError('original group does not have four angles')
            row=orig[0];width=float(row['stroke_width_32']);jitter=int(row['jitter_attempt'])
            content,_,_,_=gen.sample_deformation(name,structure,template,baseline,resolution,group,Counter())
            rng=random.Random(gen.deterministic(name,resolution,group,'jitter',jitter))
            if template is not None:paths=gen.case_paths_with_jitter(content,rng,.018,.12,.12)
            else:paths=gen.linked_paths(structure,gen.case_paths_v2(structure,rng),scales=content,snap=snap)
            # Verify reconstructed geometry against all four existing views;
            # the source generator may have fallen back to canonical paths.
            if all(same_image(paths,r) for r in orig):counts['source_geometry_verified']+=1
            elif all(same_image(canonical,r) for r in orig):
                paths=canonical;counts['source_canonical_fallback']+=1
            else:raise ValueError(f'cannot reproduce source geometry: {name} {resolution} {group}')
            if resolution==32:
                zero,_=gen.raster.render(canonical,0,32,width)
                zero_regions=gen.post.structural_counts(zero)
            trial=[]
            for variant,sector in ((4,-1),(5,6)):
                found=False
                for attempt in range(96):
                    fraction=gen.deterministic(name,resolution,group,variant,sector,'extended',attempt)/2**64
                    angle=sector*15+fraction*15
                    image,meta=gen.raster.render(paths,angle,resolution,width)
                    if not meta['connected'] or meta['border_pixels']:
                        counts['rejected_connectivity_or_border']+=1;continue
                    if resolution==32:
                        ref,refmeta=gen.raster.render(canonical,angle,32,width)
                        regions=(gen.post.structural_counts(ref) if refmeta['connected'] and not refmeta['border_pixels']
                            else zero_regions)
                        if gen.post.structural_counts(image)!=regions:
                            counts['rejected_cavity']+=1;continue
                    found=True;break
                if not found:break
                trial.append((variant,sector,angle,image,attempt))
            if len(trial)!=2:
                counts['skipped_group_no_valid_extended_angle']+=1
                continue
            for variant,sector,angle,image,attempt in trial:
                rel=f'cases/{row["source_case"]}_v{variant}_s{sector}.png'
                Image.fromarray(image).save(OUT/rel)
                new=dict(row);new.update({'variant':variant,'sector':sector,'angle':angle,
                    'image_path':os.path.relpath(OUT/rel,SOURCE).replace('\\','/'),'angle_attempt':attempt})
                rows.append(new)
            completed+=1
        if completed!=6:raise RuntimeError(f'only {completed} groups fit extended ranges for {name} {resolution}')
    if len(rows)!=48:raise AssertionError(f'{name}: expected 48 extended views')
    saved={'structure':name,'rows':rows,'counts':dict(counts)}
    tmp=recovery.with_suffix('.tmp');tmp.write_text(json.dumps(saved),encoding='utf8');os.replace(tmp,recovery)
    return saved


def main():
    p=argparse.ArgumentParser();p.add_argument('--workers',type=int,default=6);p.add_argument('--preview',action='store_true')
    args=p.parse_args();audit=json.loads((SOURCE/'AUDIT.json').read_text(encoding='utf8'))
    if sha(SOURCE/'manifest.tsv')!=audit['manifest_sha256']:raise ValueError('S200 manifest mismatch')
    split=json.loads((SOURCE/'split.json').read_text(encoding='utf8'));names=sorted(split['train'])
    if len(names)!=320:raise ValueError('unexpected training structure count')
    if args.preview:
        names=[next(n for n in names if n.startswith('b')),next(n for n in names if n.startswith('sy'))]
    if (OUT/'AUDIT.json').exists() and not args.preview:raise FileExistsError('corpus already complete')
    (OUT/'cases').mkdir(parents=True,exist_ok=True);(OUT/'recovery').mkdir(parents=True,exist_ok=True)
    start=time.monotonic();rows=[];counts=Counter()
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers,initializer=worker_init) as pool:
        futures=[pool.submit(generate_one,n) for n in names]
        for i,future in enumerate(concurrent.futures.as_completed(futures),1):
            block=future.result();rows.extend(block['rows']);counts.update(block['counts'])
            if i%10==0 or i==len(names):print(json.dumps({'structures':i,'total':len(names),'seconds':round(time.monotonic()-start,1),'counts':counts}),flush=True)
    if args.preview:return
    rows.sort(key=lambda r:(r['structure'],int(r['resolution']),int(r['group']),int(r['variant'])))
    bins=Counter((r['structure'],int(r['resolution']),int(r['sector'])) for r in rows)
    if len(rows)!=15360 or len(bins)!=320*4*2 or set(bins.values())!={6}:raise AssertionError('unbalanced extensions')
    manifest=OUT/'extra_manifest.tsv'
    with manifest.open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]),delimiter='\t');w.writeheader();w.writerows(rows)
    result={'source_manifest_sha256':audit['manifest_sha256'],'extra_manifest_sha256':sha(manifest),
        'train_structures':320,'original_train_cases':46080,'extra_train_cases':len(rows),
        'cases_per_sector':7680,'train_sector_count':8,'validation':'original S200 unchanged',
        'resolutions':list(gen.RESOLUTIONS),'counts':dict(counts),'seconds':round(time.monotonic()-start,1)}
    (OUT/'AUDIT.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
