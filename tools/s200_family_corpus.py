#!/usr/bin/env python3
"""Perturbed input corpus for the edited-family hard set (s200_family_templates_v2).

The case procedure is topo_bq_sync_pretrain_corpus.generate_structure, unchanged:
per resolution GROUPS groups; each group = one official length deformation
(.35/.6/1.6, topology-signature acceptance) + one width U(1,3) + 4 sector views from a
per-resolution sector permutation; 24 jitter retries (.018/.12/.12) where all 4 views
must pass with up to 96 angle retries each; 32 px cavity counts vs the canonical render;
canonical fallback otherwise. Templates are rendered at 32 px, width 1, uncropped.

Exemptions that maintain local features (the only differences from the official rules):
  1. connectivity: the image must have as many 8-connected components as the canonical
     render at the same angle/resolution/width (official: exactly 1). Templates with one
     component are judged exactly as before.
  2. negative elements (cuts) are applied after jitter and never perturbed; at render time
     every gap is floored to (stroke width + GAP_PX) pixels so cuts stay open at 16 px.
Length solves use s200_fast_length with the analytic Jacobian (same objective, sampling and
acceptance; 189/192 identical attempt decisions vs the numeric one, nodes within 0.005).
Solver LinAlgError (also raised by the official solver) counts as length not applied.

Runs stop submitting work after --minutes and resume from recovery/ on the next run.

    python tools/s200_family_corpus.py [--groups 9] [--workers 10] [--minutes 50] [--limit N]
"""
import argparse
import concurrent.futures
import csv
import hashlib
import json
import os
import random
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

import s200_fast_length
s200_fast_length.install()
s200_fast_length.EXACT_JACOBIAN = True
import topo_bq_fast_raster as raster
import topo_round7_angle360_corpus as post
from s200_strokes_to_template import apply_negatives
from topo_length_perturbation import perturb_template_lengths, topology_signature
from topo_synthetic_generator import rotate
from topo_vector_raster import connected_components
from topo_vector_template import _stroke_margin, render_vector_paths, stroke_pixel_width, template_to_structure
from topo_vector_template_corpus import case_paths_with_jitter

R11 = Path(__file__).resolve().parent.parent / 'build/topo_vector_calibration_round11'
TEMPLATES = R11 / 's200_family_templates_v2'
OUT = R11 / 's200_family_corpus_v1'
RESOLUTIONS = (16, 24, 32, 48)
SEED = 6203
GAP_PX = 1.5
STATE = {}


def det(*parts):
    return int.from_bytes(hashlib.sha256('|'.join(map(str, (SEED, *parts))).encode()).digest()[:8], 'big')


def gap_floor(paths, angle, resolution, width32):
    """Template-unit gap that renders as stroke width + GAP_PX pixels (fit_paths scale)."""
    width = stroke_pixel_width(width32, resolution)
    pts = [p for s in paths for p in rotate(s, angle)]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    span = max(1e-6, max(xs) - min(xs), max(ys) - min(ys))
    return (width + GAP_PX) * span / max(1, resolution - 1 - 2 * _stroke_margin(width))


def draw(paths, template, angle, resolution, width32):
    floor = gap_floor(paths, angle, resolution, width32) if template.get('negatives') else 0.
    return raster.render(apply_negatives(paths, template, floor), angle, resolution, width32)


def legal(image, meta, ref_components):
    return not meta['border_pixels'] and connected_components(image) == ref_components


def generate(name):
    done = OUT / 'recovery' / f'{name}.json'
    if done.exists():
        return json.loads(done.read_text(encoding='utf8'))
    template, groups = STATE['templates'][name], STATE['groups']
    canonical = template_to_structure(template).paths
    counts = Counter()
    rel_template = f'templates/{name}_template.png'
    Image.fromarray(render_vector_paths(apply_negatives(canonical, template, gap_floor(canonical, 0, 32, 1.)), 0, 32, 1.).mask
                    ).save(OUT / rel_template)
    baseline = topology_signature(template) if template['edges'] else None
    rows = []
    for resolution in RESOLUTIONS:
        sector_permutation = np.random.default_rng(det(name, resolution, 'sectors')).permutation(6)
        for group in range(1, groups + 1):
            try:
                outcome = perturb_template_lengths(template, random.Random(det(name, resolution, group, 'length')),
                                                   .35, .6, 1.6, baseline=baseline)
            except np.linalg.LinAlgError:
                # the official solver raises on rare inputs (SVD did not converge); treat as not applied
                counts['length_solver_error_cases'] += 1
                outcome = SimpleNamespace(applied=False, template=template, ratios=[1.0] * len(template['edges']))
            counts['length_applied_cases'] += int(outcome.applied)
            content = template_to_structure(outcome.template) if outcome.applied else template_to_structure(template)
            width = round(random.Random(det(name, resolution, group, 'width')).uniform(1., 3.), 4)
            sectors = [int(sector_permutation[(4 * (group - 1) + j) % 6]) for j in range(4)]
            source_case = f'{name}_{resolution:03d}_g{group:02d}'
            ref_cache = {}

            def reference(angle):
                if angle not in ref_cache:
                    ref, refmeta = draw(canonical, template, angle, resolution, width)
                    ref_cache[angle] = (connected_components(ref), refmeta,
                                        post.structural_counts(ref) if resolution == 32 else None)
                return ref_cache[angle]

            if resolution == 32:
                zero_components, zero_meta, zero_regions = reference(0.)
            success = False
            for jitter_attempt in range(24):
                paths = case_paths_with_jitter(content, random.Random(det(name, resolution, group, 'jitter', jitter_attempt)),
                                               .018, .12, .12)
                trial = []
                for variant, sector in enumerate(sectors):
                    found = False
                    for attempt in range(96):
                        angle = 15 * sector + det(name, resolution, group, variant, sector, jitter_attempt, attempt) / 2 ** 64 * 15
                        image, meta = draw(paths, template, angle, resolution, width)
                        ref_components, refmeta, regions = reference(angle)
                        if not legal(image, meta, ref_components):
                            counts['rejected_components_or_border'] += 1
                            continue
                        if resolution == 32:
                            if refmeta['border_pixels']:
                                regions = zero_regions
                                counts['reference_fallback'] += 1
                            if post.structural_counts(image) != regions:
                                counts['rejected_cavity'] += 1
                                continue
                        trial.append((variant, sector, angle, image, attempt))
                        found = True
                        break
                    if not found:
                        break
                if len(trial) == 4:
                    success = True
                    break
            if not success:
                counts['canonical_fallback_cases'] += 1
                trial = []
                for variant, sector in enumerate(sectors):
                    for attempt in range(256):
                        angle = 15 * sector + det(name, resolution, group, variant, sector, 'fallback', attempt) / 2 ** 64 * 15
                        image, meta = draw(canonical, template, angle, resolution, width)
                        if not meta['border_pixels']:
                            trial.append((variant, sector, angle, image, attempt))
                            break
                    else:
                        raise RuntimeError(f'no valid sector: {source_case} {sector}')
            for variant, sector, angle, image, attempt in trial:
                rel = f'cases/{source_case}_v{variant}_s{sector}.png'
                Image.fromarray(image).save(OUT / rel)
                rows.append({'structure': name, 'parent': template['family_parent'], 'split': template['family_split'],
                             'cut_representation': template['cut_representation'],
                             'resolution': resolution, 'group': group, 'source_case': source_case, 'variant': variant,
                             'angle': angle, 'image_path': rel, 'template_path': rel_template, 'sector': sector,
                             'stroke_width_32': width, 'length_applied': int(outcome.applied and success),
                             'length_fallback': int(not success), 'jitter_attempt': jitter_attempt if success else -1,
                             'angle_attempt': attempt, 'components': connected_components(image),
                             'length_ratios': ','.join(f'{x:.6f}' for x in outcome.ratios)})
    saved = {'structure': name, 'rows': rows, 'counts': dict(counts)}
    tmp = done.with_suffix('.tmp')
    tmp.write_text(json.dumps(saved), encoding='utf8')
    os.replace(tmp, done)
    return saved


def worker_init(templates, groups):
    os.environ['OMP_NUM_THREADS'] = '1'
    STATE['templates'], STATE['groups'] = templates, groups


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--groups', type=int, default=6)
    p.add_argument('--workers', type=int, default=10)
    p.add_argument('--minutes', type=float, default=50.)
    p.add_argument('--limit', type=int, default=0, help='first N templates (every k-th), for timing')
    args = p.parse_args()
    if os.name == 'nt':  # below-normal priority, inherited by the workers
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
    for sub in ('cases', 'templates', 'recovery'):
        (OUT / sub).mkdir(parents=True, exist_ok=True)
    config = {'groups': args.groups, 'seed': SEED, 'gap_px': GAP_PX, 'templates': str(TEMPLATES), 'exact_jacobian': True}
    cfg = OUT / 'CONFIG.json'
    if cfg.exists() and json.loads(cfg.read_text(encoding='utf8')) != config:
        raise ValueError('existing corpus was built with a different configuration')
    cfg.write_text(json.dumps(config, indent=2) + '\n', encoding='utf8')
    templates = json.loads((TEMPLATES / 'templates.json').read_text(encoding='utf8'))
    failed = set(json.loads((TEMPLATES / 'ROUNDTRIP.json').read_text(encoding='utf8'))['summary']['failed'])
    names = sorted(n for n in templates if n not in failed)
    if args.limit:
        names = names[::max(1, len(names) // args.limit)][:args.limit]
    begin = time.monotonic()
    pending = [n for n in names if not (OUT / 'recovery' / f'{n}.json').exists()]
    print(json.dumps({'templates': len(names), 'pending': len(pending)}), flush=True)
    finished = len(names) - len(pending)
    with concurrent.futures.ProcessPoolExecutor(args.workers, initializer=worker_init,
                                                initargs=(templates, args.groups)) as pool:
        queue = iter(pending)
        running = set()
        while True:
            while len(running) < 2 * args.workers and time.monotonic() - begin < args.minutes * 60:
                name = next(queue, None)
                if name is None:
                    break
                running.add(pool.submit(generate, name))
            if not running:
                break
            done, running = concurrent.futures.wait(running, return_when=concurrent.futures.FIRST_COMPLETED)
            for f in done:
                f.result()
                finished += 1
                if finished % 50 == 0:
                    print(json.dumps({'finished': finished, 'of': len(names), 'seconds': round(time.monotonic() - begin)}),
                          flush=True)
    complete = [n for n in names if (OUT / 'recovery' / f'{n}.json').exists()]
    print(json.dumps({'complete': len(complete), 'of': len(names), 'seconds': round(time.monotonic() - begin)}), flush=True)
    if len(complete) < len(names) or args.limit:
        return
    rows, counts = [], Counter()
    for n in names:
        saved = json.loads((OUT / 'recovery' / f'{n}.json').read_text(encoding='utf8'))
        rows += saved['rows']
        counts.update(saved['counts'])
    with open(OUT / 'manifest.tsv', 'w', newline='', encoding='utf8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter='\t')
        w.writeheader()
        w.writerows(rows)
    audit = {'config': config, 'templates': len(names), 'excluded_roundtrip_failures': sorted(failed),
             'cases': len(rows), 'counts': dict(counts)}
    (OUT / 'AUDIT.json').write_text(json.dumps(audit, indent=2) + '\n', encoding='utf8')
    print(json.dumps(audit['counts']), flush=True)


if __name__ == '__main__':
    main()
