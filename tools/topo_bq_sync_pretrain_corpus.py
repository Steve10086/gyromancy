#!/usr/bin/env python3
"""Rebuild the original 400-structure corpus using post-training raster rules.

Graph templates use the exact post-training edge-length solver. Older branch
templates use their existing hierarchical path representation, so their branch
lengths are sampled with the same distribution while preserving parent links.
Those representations and all fallbacks are recorded explicitly in the audit.
"""
import argparse
import concurrent.futures
import csv
import hashlib
import json
import math
import os
import random
import time
from collections import Counter

import numpy as np
from PIL import Image

import topo_angle360_corpus as prior
import topo_round7_angle360_corpus as post
import topo_bq_fast_raster as raster
from topo_branch_generator_v3 import case_paths_v2, point_at_fraction, case_topology_ok_v2
from topo_length_perturbation import perturb_template_lengths, topology_signature
from topo_vector_template import template_to_structure
from topo_vector_template_corpus import case_paths_with_jitter

ROOT=prior.ROOT
OUT=ROOT/'build/topo_vector_calibration_round11/corpus_pretrain_postrules_independent_0_90'
SPLIT=ROOT/'build/topo_synthetic_vector_expanded_cavity32_angle0_90_balanced_equal/split.json'
RESOLUTIONS=(16,24,32,48)
SEED=8706
STATE={}


def deterministic(*parts):
    return int.from_bytes(hashlib.sha256('|'.join(map(str,(SEED,*parts))).encode()).digest()[:8],'big')


def init_worker():
    prior.init_worker()
    STATE.update(prior.STATE)


def linked_paths(structure,raw,scales=None,snap=False):
    """Apply branch scales and propagate parent movement to all descendants."""
    output=[];initials=len(structure.initials)
    for i,stroke in enumerate(raw):
        points=[(float(x),float(y)) for x,y in stroke]
        item=structure.initials[i] if i<initials else structure.branches[i-initials]
        if item.parent<0:
            output.append(points);continue
        oldp=point_at_fraction(raw[item.parent],item.attach_frac)[0]
        newp=point_at_fraction(output[item.parent],item.attach_frac)[0]
        start=points[0]
        anchor=newp if snap else (start[0]+newp[0]-oldp[0],start[1]+newp[1]-oldp[1])
        scale=1.0 if i<initials or scales is None else scales[i-initials]
        output.append([(anchor[0]+(x-start[0])*scale,anchor[1]+(y-start[1])*scale) for x,y in points])
    return output


def load_structure(name):
    if name.startswith('s'):
        original=prior.old.old_structure(STATE['old_data'][name])
        template=prior.old.old_template(STATE['old_data'][name])
        return original,template,original.paths,False
    original=prior.old.load_branch_structure(STATE['branch_data'][name])
    paths=original.strokes
    _,meta=raster.render(paths,0,32,1.)
    snap=not meta['connected']
    canonical=linked_paths(original,paths,snap=True) if snap else paths
    _,after=raster.render(canonical,0,32,1.)
    if not after['connected'] or after['border_pixels']:
        raise ValueError(f'1px connected template cannot be constructed: {name}')
    return original,None,canonical,snap


def sample_deformation(name,structure,template,baseline,resolution,group,counts):
    rng=random.Random(deterministic(name,resolution,group,'length'))
    if template is not None:
        outcome=perturb_template_lengths(template,rng,.35,.6,1.6,baseline=baseline)
        counts['length_applied_cases']+=int(outcome.applied)
        counts['length_fallback_cases']+=int(outcome.fallback)
        return (template_to_structure(outcome.template) if outcome.applied else structure,
            outcome.applied,outcome.fallback,outcome.ratios)
    scales=[min(1.6,max(.6,math.exp(rng.gauss(0,.35)))) for _ in structure.branches]
    counts['branch_scaled_cases']+=1
    return scales,True,False,scales


def audit_templates():
    init_worker();counts=Counter();failed=[]
    for name in sorted({**STATE['old_data'],**STATE['branch_data']}):
        try:
            _,_,paths,snap=load_structure(name)
            _,meta=raster.render(paths,0,32,1.)
            if not meta['connected'] or meta['border_pixels']:raise ValueError('invalid 1px template')
            counts[('snapped_' if snap else 'unchanged_')+name[0]]+=1
        except Exception as error:failed.append({'structure':name,'error':str(error)})
    print(json.dumps({'counts':counts,'failed':failed}),flush=True)
    if failed:raise RuntimeError('template audit failed')


def generate_structure(name):
    done=OUT/'recovery'/f'{name}.json'
    previous=None
    if done.exists():
        saved=json.loads(done.read_text(encoding='utf8'))
        if not all((OUT/r['image_path']).is_file() for r in saved['rows']):
            raise RuntimeError(f'incomplete previous structure: {name}')
        if len(saved['rows'])==144:return saved
        if len(saved['rows'])!=96:raise ValueError(f'unexpected previous case count: {name}')
        previous=saved
    structure,template,canonical,snap=load_structure(name)
    split=STATE['split'];counts=Counter(previous['counts'] if previous else {})
    rows=list(previous['rows']) if previous else []
    existing={(int(r['resolution']),int(r['group'])) for r in rows}
    if previous and snap!=previous['template_snapped']:raise AssertionError('template correction changed')
    template_image,template_meta=raster.render(canonical,0,32,1.)
    # Unlike cropped case images, templates stay on their native 32 canvas.
    from topo_vector_template import render_vector_paths
    template_full=render_vector_paths(canonical,0,32,1.).mask
    rel_template=f'templates/{name}_template.png'
    Image.fromarray(template_full).save(OUT/rel_template)
    baseline=topology_signature(template) if template is not None and template['edges'] else None
    for resolution in RESOLUTIONS:
        # Four slots per sector, just like the previous balanced pretraining.
        sector_permutation=np.random.default_rng(deterministic(name,resolution,'sectors')).permutation(6)
        for group in range(1,10):
            if (resolution,group) in existing:continue
            content,applied,fallback,ratios=sample_deformation(name,structure,template,baseline,resolution,group,counts)
            width=round(random.Random(deterministic(name,resolution,group,'width')).uniform(1.,3.),4)
            if resolution==32:
                refzero,refzero_meta=raster.render(canonical,0,32,width)
                if not refzero_meta['connected'] or refzero_meta['border_pixels']:
                    raise ValueError(f'invalid same-width 32px reference: {name}, {width}')
                zero_regions=post.structural_counts(refzero)
            sectors=[int(sector_permutation[(4*(group-1)+j)%6]) for j in range(4)]
            source_case=f'{name}_{resolution:03d}_g{group:02d}'
            success=False
            # The same source geometry serves four views; retry its jitter if
            # any required sector cannot satisfy posttraining's raster checks.
            for jitter_attempt in range(24):
                rng=random.Random(deterministic(name,resolution,group,'jitter',jitter_attempt))
                if template is not None:
                    paths=case_paths_with_jitter(content,rng,.018,.12,.12)
                else:
                    raw=case_paths_v2(structure,rng)
                    paths=linked_paths(structure,raw,scales=content,snap=snap)
                    if not case_topology_ok_v2(structure,paths):
                        counts['branch_topology_rejected']+=1;continue
                trial=[]
                for variant,sector in enumerate(sectors):
                    found=False
                    for attempt in range(96):
                        angle=15*sector+(deterministic(name,resolution,group,variant,sector,jitter_attempt,attempt)/2**64)*15
                        image,meta=raster.render(paths,angle,resolution,width)
                        if not meta['connected'] or meta['border_pixels']:
                            counts['rejected_connectivity_or_border']+=1;continue
                        if resolution==32:
                            ref,refmeta=raster.render(canonical,angle,32,width)
                            regions=(post.structural_counts(ref) if refmeta['connected'] and not refmeta['border_pixels']
                                else zero_regions)
                            if not refmeta['connected'] or refmeta['border_pixels']:counts['reference_fallback']+=1
                            if post.structural_counts(image)!=regions:
                                counts['rejected_cavity']+=1;continue
                        trial.append((variant,sector,angle,image,attempt));found=True;break
                    if not found:break
                if len(trial)==4:success=True;break
            if not success:
                # Post-training corpus falls back to the canonical paths where
                # jitter/length cannot meet topology constraints. Record it.
                counts['canonical_fallback_cases']+=1;paths=canonical;trial=[]
                for variant,sector in enumerate(sectors):
                    for attempt in range(256):
                        angle=15*sector+(deterministic(name,resolution,group,variant,sector,'fallback',attempt)/2**64)*15
                        image,meta=raster.render(paths,angle,resolution,width)
                        if meta['connected'] and not meta['border_pixels']:
                            trial.append((variant,sector,angle,image,attempt));break
                    else:raise RuntimeError(f'no valid sector: {source_case} {sector}')
            for variant,sector,angle,image,attempt in trial:
                rel=f'cases/{source_case}_v{variant}_s{sector}.png'
                Image.fromarray(image).save(OUT/rel)
                rows.append({'structure':name,'split':'train' if name in split['train'] else 'val',
                    'resolution':resolution,'group':group,'source_case':source_case,'variant':variant,
                    'angle':angle,'image_path':rel,'template_path':rel_template,'sector':sector,
                    'stroke_width_32':width,'length_applied':int(applied and success),
                    'length_fallback':int(fallback or not success),'template_snapped':int(snap),
                    'jitter_attempt':jitter_attempt,'angle_attempt':attempt,
                    'length_ratios':','.join(f'{x:.6f}' for x in ratios)})
    if len(rows)!=144:raise AssertionError('incorrect case count')
    saved={'structure':name,'rows':rows,'counts':dict(counts),'template_snapped':snap}
    tmp=done.with_suffix('.tmp');tmp.write_text(json.dumps(saved),encoding='utf8');os.replace(tmp,done)
    return saved


def main():
    p=argparse.ArgumentParser();p.add_argument('--audit-templates',action='store_true')
    p.add_argument('--workers',type=int,default=6);p.add_argument('--limit',type=int,default=0)
    args=p.parse_args()
    if args.audit_templates:audit_templates();return
    if (OUT/'AUDIT.json').exists():raise FileExistsError('completed corpus already exists')
    for d in ('cases','templates','recovery'):(OUT/d).mkdir(parents=True,exist_ok=True)
    split=json.loads(SPLIT.read_text(encoding='utf8'))
    names=sorted(split['train']+split['val'])
    if len(names)!=400 or len(split['train'])!=320 or len(split['val'])!=80:raise ValueError('split mismatch')
    if args.limit:
        # Representative sample across both source families and splits.
        names=([n for n in names if n.startswith('s')][:args.limit//2]
              +[n for n in names if n.startswith('b')][:args.limit-args.limit//2])
    start=time.monotonic();result=[];counts=Counter();snapped=[]
    def initializer():pass
    # Windows requires a module-level initializer; load split per worker.
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers,initializer=worker_init) as pool:
        futures=[pool.submit(generate_structure,n) for n in names]
        for i,future in enumerate(concurrent.futures.as_completed(futures),1):
            block=future.result();result.extend(block['rows']);counts.update(block['counts'])
            if block['template_snapped']:snapped.append(block['structure'])
            if i%10==0 or i==len(names):print(json.dumps({'structures':i,'total':len(names),
                'seconds':round(time.monotonic()-start,1),'counts':counts}),flush=True)
    if args.limit:
        print(json.dumps({'preview_only':True,'structures':len(names),'cases':len(result),
            'seconds':round(time.monotonic()-start,1),'counts':counts}),flush=True);return
    result.sort(key=lambda r:(r['structure'],r['resolution'],r['group'],r['variant']))
    if len(result)!=57600:raise AssertionError('case count mismatch')
    sectors=Counter(r['sector'] for r in result if r['split']=='train')
    if set(sectors.values())!={7680}:raise AssertionError(f'angle balance mismatch {sectors}')
    with (OUT/'manifest.tsv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(result[0]),delimiter='\t');w.writeheader();w.writerows(result)
    (OUT/'split.json').write_text(json.dumps(split,indent=2),encoding='utf8')
    report={'train_structures':320,'validation_structures':80,'train_cases':46080,'validation_cases':11520,
        'resolutions':RESOLUTIONS,'angle_range':'[0,90)','per_sector_train':dict(sectors),
        'template_stroke32':1.,'case_width32':[1.,3.],'length_sigma':.35,'length_bounds':[.6,1.6],
        'case_geometry':'s: posttrain graph solver; b: hierarchical branch length factors with preserved parent links',
        'source_groups_per_structure_resolution':9,'rotations_per_source_group':4,
        'length_factor_sampling':'independent per structure/resolution/group',
        'snapped_templates':sorted(snapped),'counts':counts,'seconds':round(time.monotonic()-start,1),
        'manifest_sha256':hashlib.sha256((OUT/'manifest.tsv').read_bytes()).hexdigest()}
    (OUT/'AUDIT.json').write_text(json.dumps(report,indent=2),encoding='utf8');print(json.dumps(report),flush=True)


def worker_init():
    init_worker();STATE['split']=json.loads(SPLIT.read_text(encoding='utf8'))


if __name__=='__main__':main()
