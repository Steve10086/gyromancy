#!/usr/bin/env python3
"""Add three deterministic random vector-rendered angles per existing case."""
from __future__ import annotations
import argparse
import concurrent.futures
import csv
import hashlib
import json
import math
import os
import random
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
P4_LENGTH = ROOT / 'build/topo_research/p4/pretrain_length'
sys.path.insert(0, str(P4_LENGTH))
sys.path.insert(0, str(ROOT / 'tools'))
import build_32px_cavity_corpus as old
from topo_vector_raster import (_draw_reference, _fitted, border_pixels,
    connected_components, crop_foreground, effective_stroke_width, render_case)

SOURCE = old.OUT
OUT = ROOT / 'build/topo_synthetic_vector_expanded_cavity32_angle360'
SEED = 4401
VARIANTS = 3
STATE = {}


def load_rows(path):
    with path.open(encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f, delimiter='\t'))


def fast_render(paths, angle, resolution):
    """Vectorized numerical equivalent of existing method-B coverage rasterizer."""
    fitted = _fitted(paths, angle, resolution)
    if resolution == 32:
        image = _draw_reference(fitted, resolution)
    else:
        y, x = np.indices((resolution, resolution), dtype=np.float64)
        x += 0.5; y += 0.5
        min_distance2 = np.full((resolution, resolution), np.inf, dtype=np.float64)
        for stroke in fitted:
            for (ax, ay), (bx, by) in zip(stroke, stroke[1:]):
                vx, vy = bx - ax, by - ay
                denominator = vx * vx + vy * vy
                if denominator == 0:
                    distance2 = (x - ax) ** 2 + (y - ay) ** 2
                else:
                    t = np.clip(((x - ax) * vx + (y - ay) * vy) / denominator, 0, 1)
                    distance2 = (x - (ax + t * vx)) ** 2 + (y - (ay + t * vy)) ** 2
                np.minimum(min_distance2, distance2, out=min_distance2)
        coverage = np.clip(effective_stroke_width(resolution) / 2 + 0.5 - np.sqrt(min_distance2), 0, 1).astype(np.float32)
        image = np.where(coverage >= 0.5, 0, 255).astype(np.uint8)
    return crop_foreground(image), {'connected': connected_components(image) == 1,
                                     'border_pixels': border_pixels(image)}


def init_worker():
    old_data = json.loads((old.OLD / 'structures.json').read_text(encoding='utf-8'))
    branch_data = json.loads((old.BRANCH / 'structures.json').read_text(encoding='utf-8'))
    meta = {}
    for path in (old.OLD / 'render_metadata.tsv', old.BRANCH / 'render_metadata.tsv'):
        for row in load_rows(path):
            meta[(row['structure'], int(row['resolution']), int(row['group']))] = row
    source32 = [r for r in load_rows(old.SOURCE / 'manifest.tsv') if int(r['resolution']) == 32]
    STATE.update(old_data=old_data, branch_data=branch_data, meta=meta,
                 source32={(r['structure'], int(r['group'])): i for i, r in enumerate(source32)})


def recover_replacement(row, structure):
    """Replay cavity builder's seeded accepted 32px geometry, including resumes."""
    name, group = row['structure'], int(row['group'])
    metadata = STATE['meta'][(name, 32, group)]
    angle, width = float(metadata['rotation']), float(metadata['width'])
    provenance_dir = OUT / 'recovered_vectors'
    provenance_dir.mkdir(parents=True, exist_ok=True)
    provenance = provenance_dir / f'{name}_g{group:02d}.json'
    if provenance.exists():
        stored = json.loads(provenance.read_text(encoding='utf-8'))
        paths = stored['paths']
        image, _ = fast_render(paths, angle, 32)
        actual = np.asarray(Image.open(SOURCE / row['path']).convert('L'))
        if not np.array_equal(image, actual):
            raise RuntimeError(f'cached recovery does not match {row["path"]}')
        return paths
    canonical = structure.paths if name.startswith('s') else structure.strokes
    can_image, _ = old.render_paths(canonical, angle, 32, width)
    source_image = old.foreground_crop(old.mask01(old.SOURCE / row['path']))
    target_counts = old.structural_counts(can_image if can_image is not None else source_image)
    template = old.old_template(STATE['old_data'][name]) if name.startswith('s') else None
    baseline = old.topology_signature(template) if template is not None else None
    index = STATE['source32'][(name, group)]
    for seed_index in range(old.MAX_SEEDS):
        seed = 800000 + index * 1000 + seed_index
        rng = random.Random(seed)
        for factor in old.FACTORS:
            for attempt in range(old.MAX_ATTEMPTS):
                if template is not None:
                    paths, _ = old.make_old_case(template, baseline, rng, factor)
                else:
                    paths, _ = old.make_branch_case(structure, rng, factor)
                if paths is None:
                    continue
                image, _ = old.render_paths(paths, angle, 32, width)
                if image is not None and old.structural_counts(image) == target_counts:
                    actual = np.asarray(Image.open(SOURCE / row['path']).convert('L'))
                    if not np.array_equal(image, actual):
                        raise RuntimeError(f'replacement replay does not match {row["path"]}')
                    payload = {'source_case':row['path'], 'seed':seed, 'factor':factor,
                               'attempt':attempt,
                               'paths':[[[float(x),float(y)] for x,y in stroke] for stroke in paths]}
                    temporary = provenance.with_suffix(f'.{os.getpid()}.tmp')
                    temporary.write_text(json.dumps(payload),encoding='utf-8')
                    os.replace(temporary, provenance)
                    return paths
    raise RuntimeError(f'replacement replay failed: {row["path"]}')


def random_angle(source_path, variant, attempt):
    key = f'angle360-v1|{SEED}|{source_path}|{variant}|{attempt}'.encode('utf-8')
    return int.from_bytes(hashlib.sha256(key).digest()[:8], 'big') / 2**64 * 360.0


def process_structure(task):
    name, rows, split = task
    structure = (old.old_structure(STATE['old_data'][name]) if name.startswith('s')
                 else old.load_branch_structure(STATE['branch_data'][name]))
    by_base = {(int(r['resolution']), int(r['group'])): r for r in rows}
    cached32 = {}
    output, counts = [], Counter()
    canonical = structure.paths if name.startswith('s') else structure.strokes
    for row in rows:
        resolution, group = int(row['resolution']), int(row['group'])
        base_resolution = 32 if resolution >= 64 else resolution
        base_row = by_base[(base_resolution, group)]
        if base_resolution == 32 and group in cached32:
            paths = cached32[group]
        elif base_row.get('replacement') == '1':
            paths = recover_replacement(base_row, structure)
        else:
            metadata = STATE['meta'][(name, base_resolution, group)]
            seed = int(metadata['case_seed'])
            paths = (old.case_paths(structure, random.Random(seed)) if name.startswith('s')
                     else old.case_paths_v2(structure, random.Random(seed)))
        if base_resolution == 32:
            cached32[group] = paths
        metadata = STATE['meta'][(name, base_resolution, group)]
        original_angle = float(metadata['rotation'])
        recreated, _ = fast_render(paths, original_angle, resolution)
        actual = np.asarray(Image.open(SOURCE / row['path']).convert('L'))
        if not np.array_equal(recreated, actual):
            # A historical backfill can use canonical geometry instead of the
            # base32 deformation. Accept it only after an exact pixel match.
            canonical_image, _ = fast_render(canonical, original_angle, resolution)
            if not np.array_equal(canonical_image, actual):
                raise RuntimeError(f'original case reconstruction mismatch: {row["path"]}')
            paths = canonical
            counts['canonical_backfill_recovered'] += 1
        counts['reconstructed'] += 1
        if base_row.get('replacement') == '1' and resolution == 32:
            counts['replacement_recovered'] += 1
        original = {'structure':name, 'split':split, 'resolution':resolution, 'group':group,
                    'source_case':row['path'], 'variant':0, 'angle':float(row['rotation']),
                    'image_path':f'../{SOURCE.name}/{row["path"]}',
                    'template_path':f'../{SOURCE.name}/{row["template"]}',
                    'angle_attempt':0, 'components':1, 'border_pixels':0}
        output.append(original)
        source_counts = (old.structural_counts(old.foreground_crop(old.mask01(old.SOURCE / base_row['path'])))
                         if resolution == 32 else None)
        for variant in range(1, VARIANTS + 1):
            for attempt in range(128):
                angle = random_angle(row['path'], variant, attempt)
                image, meta = fast_render(paths, angle, resolution)
                if not meta['connected'] or meta['border_pixels']:
                    counts['rejected_connectivity_or_border'] += 1
                    continue
                if resolution == 32:
                    reference, ref_meta = fast_render(canonical, angle, 32)
                    target_counts = (old.structural_counts(reference) if ref_meta['connected'] and not ref_meta['border_pixels']
                                     else source_counts)
                    if old.structural_counts(image) != target_counts:
                        counts['rejected_cavity'] += 1
                        continue
                break
            else:
                raise RuntimeError(f'no eligible rotation in 128 attempts: {row["path"]} variant {variant}')
            rel = f'cases/{Path(row["path"]).stem}_angle{variant}.png'
            path = OUT / rel
            if path.exists():
                existing = np.asarray(Image.open(path).convert('L'))
                if not np.array_equal(existing, image):
                    raise RuntimeError(f'previous variant does not match replay: {rel}')
            else:
                Image.fromarray(image).save(path)
            output.append({**original, 'variant':variant, 'angle':angle,
                           'image_path':rel, 'angle_attempt':attempt,
                           'components':1, 'border_pixels':meta['border_pixels']})
            counts['variants'] += 1
    return output, dict(counts)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--audit-only', action='store_true')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--recover', nargs=2, metavar=('STRUCTURE','GROUP'))
    parser.add_argument('--defer', default='')
    args=parser.parse_args()
    rows=load_rows(SOURCE/'manifest.tsv')
    split=json.loads((SOURCE/'split.json').read_text(encoding='utf-8'))
    mapping={s:'train' for s in split['train']}; mapping.update({s:'val' for s in split['val']})
    by_structure={s:[] for s in mapping}
    for row in rows: by_structure[row['structure']].append(row)
    assert len(rows)==14400 and len(by_structure)==400 and all(len(v)==36 for v in by_structure.values())
    if args.recover:
        name, group = args.recover[0], int(args.recover[1])
        init_worker()
        row=next(r for r in by_structure[name] if int(r['resolution'])==32 and int(r['group'])==group)
        structure=(old.old_structure(STATE['old_data'][name]) if name.startswith('s') else old.load_branch_structure(STATE['branch_data'][name]))
        recover_replacement(row,structure)
        print(f'recovered {name} group {group}',flush=True)
        return
    if args.audit_only:
        init_worker()
        n=0
        for name in ('s000','sA065','b000','b005','bA000'):
            structure=(old.old_structure(STATE['old_data'][name]) if name.startswith('s') else old.load_branch_structure(STATE['branch_data'][name]))
            paths=structure.paths if name.startswith('s') else structure.strokes
            for resolution in (16,24,32,48,64,128):
                for angle in (0.0, 37.165, 135.3, 278.01):
                    fast,_=fast_render(paths,angle,resolution)
                    reference,_=render_case(paths,angle,resolution,method='B')
                    if not np.array_equal(fast,reference):
                        raise RuntimeError(f'fast method-B mismatch {name} {resolution} {angle}')
                    n+=1
        print(json.dumps({'fast_vs_original_pixel_exact':n}),flush=True)
        return
    if OUT.exists() and not args.resume: raise FileExistsError(f'refusing to overwrite {OUT}')
    if (OUT/'AUDIT.json').exists(): raise FileExistsError('completed corpus will not be overwritten')
    (OUT/'cases').mkdir(parents=True,exist_ok=args.resume)
    tasks=[(name, sorted(cases,key=lambda r:(int(r['group']),int(r['resolution']))), mapping[name]) for name,cases in sorted(by_structure.items())]
    if args.defer:
        tasks.sort(key=lambda task: task[0] == args.defer)
    start=time.time(); all_rows=[]; counts=Counter()
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers,initializer=init_worker) as pool:
        futures=[pool.submit(process_structure, task) for task in tasks]
        for index,future in enumerate(concurrent.futures.as_completed(futures),1):
            block, stats=future.result(); all_rows.extend(block); counts.update(stats)
            if index%20==0: print(json.dumps({'structures':index,'counts':dict(counts),'elapsed':round(time.time()-start,1)}),flush=True)
    all_rows.sort(key=lambda r:(r['structure'],r['group'],r['resolution'],r['variant']))
    assert len(all_rows)==57600 and counts['reconstructed']==14400 and counts['variants']==43200 and counts['replacement_recovered']==596
    with (OUT/'manifest.tsv').open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(all_rows[0]),delimiter='\t');writer.writeheader();writer.writerows(all_rows)
    (OUT/'split.json').write_bytes((SOURCE/'split.json').read_bytes())
    stats={'original_cases':14400,'new_rotated_cases':43200,'total':len(all_rows),
           'structures':400,'train_structures':len(split['train']),'val_structures':len(split['val']),
           'seed':SEED,'renderer':'existing vector method B, pixel-validated vectorized coverage',
           'angle_sampling':'independent hash-seeded uniform draws in [0,360), rejected only for existing connectivity/border and 32px cavity criteria',
           'counts':dict(counts),'manifest_sha256':hashlib.sha256((OUT/'manifest.tsv').read_bytes()).hexdigest(),
           'source_manifest_sha256':hashlib.sha256((SOURCE/'manifest.tsv').read_bytes()).hexdigest(),
           'elapsed_seconds':time.time()-start}
    (OUT/'AUDIT.json').write_text(json.dumps(stats,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(stats,indent=2),flush=True)


if __name__=='__main__': main()
