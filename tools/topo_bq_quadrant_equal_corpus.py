#!/usr/bin/env python3
"""Keep 4 variants per source case and balance rotations from 0 to 90 degrees.

The isolated training manifest has exactly the same 46,080 examples as the
original, including exactly four variants of each original source case and the
same resolution counts. For every structure and resolution, each of six
15-degree sectors gets four cases. Existing compatible variants are retained; other slots
are rendered from the same recovered vector case by the existing generator.
The held-out validation records and images are preserved unchanged.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import json
import os
import random
import time
from collections import Counter,defaultdict
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.optimize import linear_sum_assignment

import topo_angle360_corpus as gen


ROOT=gen.ROOT
SOURCE=ROOT/'build/topo_synthetic_vector_expanded_cavity32_angle360_balanced_equal'
OUT=ROOT/'build/topo_synthetic_vector_expanded_cavity32_angle0_90_balanced_equal'
SEED=gen.SEED
STATE={}


def load_rows(path):
    with path.open(encoding='utf8',newline='') as f:
        return list(csv.DictReader(f,delimiter='\t'))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def initialize():
    # Reuse the existing exact vector reconstruction, provenance and renderer.
    # gen.OUT intentionally stays on the existing corpus so its cached
    # recovered vectors are read instead of changed.
    gen.init_worker()
    originals=load_rows(gen.SOURCE/'manifest.tsv')
    STATE['originals']={(r['structure'],int(r['resolution']),int(r['group'])):r for r in originals}


def candidate_angle(name,resolution,group,variant,sector,attempt):
    key=f'quadrant-equal-v1|{SEED}|{name}|{resolution}|{group}|{variant}|{sector}|{attempt}'.encode()
    frac=int.from_bytes(hashlib.sha256(key).digest()[:8],'big')/2**64
    return sector*15.+frac*15.


def reference_path(path):
    return os.path.relpath((SOURCE/path).resolve(),OUT.resolve()).replace('\\','/')


def process_structure(task):
    name,rows=task
    structure=(gen.old.old_structure(gen.STATE['old_data'][name]) if name.startswith('s')
               else gen.old.load_branch_structure(gen.STATE['branch_data'][name]))
    canonical=structure.paths if name.startswith('s') else structure.strokes
    groups=defaultdict(list)
    for row in rows:
        groups[int(row['resolution'])].append(row)
    result={};counts=Counter();paths32={}
    for resolution in (16,24,32,48,64,128):
        block=sorted(groups[resolution],key=lambda r:(int(r['group']),int(r['variant'])))
        if len(block)!=24:raise ValueError(f'expected 24 source variants: {name} {resolution}')
        # Assign each of the 24 original records to one of six sectors, four
        # slots each, all restricted to [0,90).
        # The first objective maximizes retention of original images; a fixed
        # jitter breaks ties. Each original source case still has four records.
        rng=np.random.default_rng(int.from_bytes(hashlib.sha256(f'{SEED}|{name}|{resolution}'.encode()).digest()[:8],'big'))
        present=np.asarray([int((float(row['angle'])%360)//15) for row in block])
        slots=np.repeat(np.arange(6),4)
        cost=(present[:,None]!=slots[None,:]).astype(float)+rng.random((24,24))*1e-4
        paths_by_group={}
        for group in range(1,7):
            original=STATE['originals'][(name,resolution,group)]
            base_resolution=32 if resolution>=64 else resolution
            base_row=STATE['originals'][(name,base_resolution,group)]
            if base_resolution==32 and group in paths32:
                paths=paths32[group]
            elif base_row.get('replacement')=='1':
                paths=gen.recover_replacement(base_row,structure)
            else:
                meta=gen.STATE['meta'][(name,base_resolution,group)]
                random_source=random.Random(int(meta['case_seed']))
                paths=(gen.old.case_paths(structure,random_source) if name.startswith('s')
                       else gen.old.case_paths_v2(structure,random_source))
            if base_resolution==32:paths32[group]=paths
            metadata=gen.STATE['meta'][(name,base_resolution,group)]
            recreated,_=gen.fast_render(paths,float(metadata['rotation']),resolution)
            actual=np.asarray(Image.open(gen.SOURCE/original['path']).convert('L'))
            if not np.array_equal(recreated,actual):
                alternate,_=gen.fast_render(canonical,float(metadata['rotation']),resolution)
                if not np.array_equal(alternate,actual):raise RuntimeError(f'original reconstruction differs: {original["path"]}')
                paths=canonical;counts['canonical_backfill']+=1
            source_counts=(gen.old.structural_counts(gen.old.foreground_crop(gen.old.mask01(gen.old.SOURCE/base_row['path'])))
                           if resolution==32 else None)
            paths_by_group[group]=(paths,source_counts)
        plans={}
        impossible=set()
        def candidate(i,sector):
            if (i,sector) in plans:return plans[(i,sector)]
            row=block[i];group=int(row['group']);variant=int(row['variant'])
            if present[i]==sector:
                plans[(i,sector)]=('retained',)
                return plans[(i,sector)]
            if (group,sector) in impossible:return None
            paths,source_counts=paths_by_group[group]
            for attempt in range(128):
                    angle=candidate_angle(name,resolution,group,variant,sector,attempt)
                    image,meta=gen.fast_render(paths,angle,resolution)
                    if not meta['connected'] or meta['border_pixels']:
                        counts['rejected_connectivity_or_border']+=1;continue
                    if resolution==32:
                        reference,ref_meta=gen.fast_render(canonical,angle,32)
                        target=(gen.old.structural_counts(reference) if ref_meta['connected'] and not ref_meta['border_pixels']
                                else source_counts)
                        if gen.old.structural_counts(image)!=target:
                            counts['rejected_cavity']+=1;continue
                    break
            else:
                impossible.add((group,sector));return None
            plans[(i,sector)]=(angle,image,meta,attempt)
            return plans[(i,sector)]

        # Certain 32px topologies cannot pass the original cavity/connectivity
        # checks at a particular narrow sector. Reassign that sector to a
        # different source case; never weaken the original validity rules.
        while True:
            row_id,sector_id=linear_sum_assignment(cost)
            if max(cost[row_id,sector_id])>=1e5:
                raise RuntimeError(f'no valid balanced assignment for {name=} {resolution=}')
            assignment={int(i):int(slots[s]) for i,s in zip(row_id,sector_id)}
            invalid=[]
            for i,sector in assignment.items():
                if candidate(i,sector) is None:invalid.append((i,sector))
            if not invalid:break
            for i,sector in invalid:
                group=block[i]['group']
                for j,row in enumerate(block):
                    if row['group']==group and present[j]!=sector:cost[j,slots==sector]=1e6
            counts['sector_reassignments']+=len(invalid)

        for i,row in enumerate(block):
            sector=assignment[i];group=int(row['group']);variant=int(row['variant'])
            updated=dict(row)
            updated['image_path']=reference_path(row['image_path'])
            updated['template_path']=reference_path(row['template_path'])
            plan=candidate(i,sector)
            if plan==('retained',):
                counts['original_images_retained']+=1
            else:
                angle,image,meta,attempt=plan
                rel=f'cases/{name}_{resolution:03d}_g{group:02d}_v{variant}_s{sector:02d}.png'
                path=OUT/rel
                if path.exists():
                    if not np.array_equal(np.asarray(Image.open(path).convert('L')),image):
                        raise RuntimeError(f'existing rendered case differs: {path}')
                else:
                    Image.fromarray(image).save(path)
                updated.update(angle=str(angle),image_path=rel,angle_attempt=str(attempt),
                               components='1',border_pixels=str(meta['border_pixels']))
                counts['new_rotated_images']+=1
            result[(name,resolution,group,variant)]=updated
    return result,dict(counts)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--workers',type=int,default=6)
    parser.add_argument('--resume',action='store_true');args=parser.parse_args()
    if OUT.exists() and not args.resume:raise FileExistsError(f'refusing to overwrite {OUT}')
    if (OUT/'AUDIT.json').exists():raise FileExistsError('completed corpus will not be overwritten')
    (OUT/'cases').mkdir(parents=True,exist_ok=args.resume)
    rows=load_rows(SOURCE/'manifest.tsv')
    split=json.loads((SOURCE/'split.json').read_text(encoding='utf8'))
    training=set(split['train']);validation=set(split['val'])
    blocks=defaultdict(list)
    for row in rows:
        if row['structure'] in training:blocks[row['structure']].append(row)
    if len(rows)!=57600 or len(blocks)!=320:raise ValueError('unexpected original corpus')
    start=time.monotonic();updates={};counts=Counter()
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers,initializer=initialize) as pool:
        futures=[pool.submit(process_structure,(name,block)) for name,block in sorted(blocks.items())]
        for n,future in enumerate(concurrent.futures.as_completed(futures),1):
            replacement,part=future.result();updates.update(replacement);counts.update(part)
            if n%20==0 or n==len(futures):
                print(json.dumps({'structures_done':n,'total':len(futures),'counts':dict(counts),
                                  'elapsed_seconds':round(time.monotonic()-start,1)}),flush=True)
    output=[]
    for row in rows:
        if row['structure'] in training:
            key=(row['structure'],int(row['resolution']),int(row['group']),int(row['variant']))
            output.append(updates[key])
        elif row['structure'] in validation:
            item=dict(row);item['image_path']=reference_path(row['image_path']);item['template_path']=reference_path(row['template_path']);output.append(item)
        else:raise ValueError('structure is absent from split')
    with (OUT/'manifest.tsv').open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]),delimiter='\t');writer.writeheader();writer.writerows(output)
    (OUT/'split.json').write_bytes((SOURCE/'split.json').read_bytes())
    train=[r for r in output if r['structure'] in training]
    sector_counts=Counter(int(float(r['angle'])%360//15) for r in train)
    bins=Counter(int(float(r['angle'])%360//45) for r in train)
    source_count=Counter((r['structure'],r['source_case']) for r in train)
    structure_resolution_sector=Counter((r['structure'],r['resolution'],int(float(r['angle'])%360//15)) for r in train)
    if (len(train)!=46080 or len(source_count)!=11520 or set(source_count.values())!={4}
        or dict(sector_counts)!={i:7680 for i in range(6)} or dict(bins)!={0:23040,1:23040}
        or set(structure_resolution_sector.values())!={4}
        or any(not 0<=float(r['angle'])<=90 for r in train)):
        raise AssertionError('equal-size balanced corpus audit failed')
    for before,after in zip(rows,output):
        if before['structure'] in validation:
            if any(before[k]!=after[k] for k in before if k not in ('image_path','template_path')):raise AssertionError('validation metadata changed')
            if (SOURCE/before['image_path']).resolve()!=(OUT/after['image_path']).resolve():raise AssertionError('validation image changed')
    audit={'source_manifest_sha256':sha(SOURCE/'manifest.tsv'),'manifest_sha256':sha(OUT/'manifest.tsv'),
           'training_cases':len(train),'original_training_cases':46080,'validation_cases':len(output)-len(train),
           'training_structures':320,'validation_structures':80,'unique_original_training_cases':len(source_count),
           'variants_per_original_case':4,'per_45_degree_bin':dict(sorted(bins.items())),
           'per_15_degree_sector':dict(sorted(sector_counts.items())),
           'angle_range_degrees':'[0,90)', 'per_structure_resolution_sector':4,
           'validation_preserved':True,'counts':dict(counts),
           'existing_renderer':'topo_angle360_corpus.fast_render (existing vector method B and its topology acceptance)',
           'case_allocation':'four source variants per 15-degree sector per structure/resolution; maximum retention of matching existing images',
           'elapsed_seconds':time.monotonic()-start}
    (OUT/'AUDIT.json').write_text(json.dumps(audit,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'complete':True,**audit}),flush=True)


if __name__=='__main__':main()
