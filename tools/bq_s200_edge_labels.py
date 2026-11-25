"""Replay the S200 generator to recover the same stroke before and after deformation."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
import hashlib
import json
import os
import random
import time

import numpy as np
from PIL import Image

import topo_bq_sync_pretrain_corpus as generator
import topo_bq_sync_pretrain_corpus_symbolic as symbolic
from topo_synthetic_generator import fit_paths
from topo_vector_template import _stroke_margin, render_vector_paths, stroke_pixel_width


CORPUS = symbolic.ARMS['S200']
OUT = CORPUS.parent / 'bq_s200_edge_refiner_150'
CACHE = OUT / 'EDGE_LABELS.npz'
POINTS = 13
FRACTIONS = np.linspace(0, 1, POINTS)


def init_worker():
    generator.init_worker()
    generator.STATE['old_data'].update(json.loads(symbolic.TEMPLATES.read_text(encoding='utf8')))


def bounds(mask):
    y, x = np.where(mask < 128)
    return np.array((x.min(), y.min())), np.array((x.max() + 1, y.max() + 1))


def read_mask(path):
    with Image.open(CORPUS / path) as f:
        return np.array(f.convert('L'))


def fitted(paths, angle, resolution, width):
    native_width = stroke_pixel_width(width, resolution)
    return fit_paths(paths, angle, resolution, _stroke_margin(native_width)), native_width


def label_points(paths, low, high):
    size = high - low
    canvas = max(32, *size)
    pad = (canvas - size) // 2
    points = []
    for path in map(np.asarray, paths):
        # Generator vertices preserve edge parameter (Bezier t, circle phase,
        # or the semantic corners of a polyline) across the two images.
        index = np.arange(len(path))
        t = FRACTIONS * index[-1]
        samples = np.stack([np.interp(t, index, path[:, axis]) for axis in (0, 1)], axis=1)
        points.append(2 * (samples - low + pad) / canvas - 1)
    return np.asarray(points, dtype=np.float32)


def uses_canonical(row):
    name, res, group, variant, sector, attempt = (row['structure'], int(row['resolution']), int(row['group']),
                                                int(row['variant']), int(row['sector']), int(row['angle_attempt']))
    angle = 15 * sector + (generator.deterministic(name, res, group, variant, sector, 'fallback', attempt) / 2**64) * 15
    return float(row['angle']) == angle


def replay_paths(name, structure, template, baseline, canonical, snap, rows):
    if any(uses_canonical(row) for row in rows):
        if not all(uses_canonical(row) for row in rows):
            raise ValueError(f'inconsistent canonical fallback: {name}')
        return canonical, True
    row = rows[0]
    res, group, attempt = (int(row[k]) for k in ('resolution', 'group', 'jitter_attempt'))
    rng = random.Random(generator.deterministic(name, res, group, 'jitter', attempt))
    content = structure
    if template is None or int(row['length_applied']):
        content, _, _, _ = generator.sample_deformation(name, structure, template, baseline, res, group, Counter())
    if template is not None:
        return generator.case_paths_with_jitter(content, rng, .018, .12, .12), False
    raw = generator.case_paths_v2(structure, rng)
    return generator.linked_paths(structure, raw, scales=content, snap=snap), False


def replay_structure(task):
    name, rows = task
    structure, template, canonical, snap = generator.load_structure(name)
    baseline = generator.topology_signature(template) if template is not None and template['edges'] else None
    target_image = read_mask(rows[0][1]['template_path'])
    if not np.array_equal(render_vector_paths(canonical, 0, 32, 1.).mask, target_image):
        raise ValueError(f'template raster replay mismatch: {name}')
    target_paths, _ = fitted(canonical, 0, 32, 1.)
    target = label_points(target_paths, *bounds(target_image))
    groups = defaultdict(list)
    for item in rows:
        groups[item[1]['source_case']].append(item)
    res = []
    for group in groups.values():
        paths, fallback = replay_paths(name, structure, template, baseline, canonical, snap, [row for _, row in group])
        if [len(p) for p in paths] != [len(p) for p in canonical]:
            raise ValueError(f'vertex correspondence changed: {group[0][1]["source_case"]}')
        for index, row in group:
            side, angle, width = int(row['resolution']), float(row['angle']), float(row['stroke_width_32'])
            coordinates, native_width = fitted(paths, angle, side, width)
            mask = generator.raster.fitted_mask(coordinates, side, native_width)
            if mask is None:
                raise FileNotFoundError(f'full raster replay requires {generator.raster.LIB}')
            low, high = bounds(mask)
            if not np.array_equal(mask[low[1]:high[1], low[0]:high[0]], read_mask(row['image_path'])):
                raise ValueError(f'case raster replay mismatch: {row["image_path"]}')
            res.append((index, label_points(coordinates, low, high), fallback))
    return target, res


def build(workers):
    start = time.monotonic()
    manifest = CORPUS / 'manifest.tsv'
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    with manifest.open(encoding='utf8', newline='') as f:
        rows = list(csv.DictReader(f, delimiter='\t'))
    structures = defaultdict(list)
    for index, row in enumerate(rows):
        structures[row['structure']].append((index, row))
    names = sorted(structures)
    name_index = {name: index for index, name in enumerate(names)}
    tasks = [(name, structures[name]) for name in names]
    targets, samples, fallbacks = {}, {}, set()
    # Prevent workers from each starting their own BLAS thread pool.
    for variable in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
        os.environ[variable] = '1'
    with ProcessPoolExecutor(max_workers=workers, initializer=init_worker) as executor:
        for name, (target, results) in zip(names, executor.map(replay_structure, tasks)):
            targets[name] = target
            for index, points, fallback in results:
                samples[index] = points
                if fallback:
                    fallbacks.add(index)
            if len(targets) % 40 == 0:
                print(json.dumps({'structures_verified': len(targets), 'cases_verified': len(samples),
                                  'elapsed_seconds': round(time.monotonic() - start, 1)}), flush=True)
    if len(samples) != len(rows):
        raise ValueError('missing replayed cases')
    max_edges = max(map(len, targets.values()))
    t = np.zeros((len(names), max_edges, POINTS, 2), dtype=np.float32)
    q = np.zeros((len(rows), max_edges, POINTS, 2), dtype=np.float32)
    lengths = np.zeros(len(names), dtype=np.int32)
    for name, points in targets.items():
        i = name_index[name]
        t[i, :len(points)] = points
        lengths[i] = len(points)
    for i, points in samples.items():
        q[i, :len(points)] = points
    OUT.mkdir(parents=True, exist_ok=True)
    temporary = CACHE.with_suffix('.tmp.npz')
    np.savez(temporary, source_sha256=digest, names=np.array(names), target=t, query=q, edges=lengths)
    temporary.replace(CACHE)
    report = {'manifest_sha256': digest, 'verified_templates': len(names), 'verified_cases': len(rows),
              'canonical_fallback_cases': len(fallbacks), 'largest_edge_count': max_edges, 'points_per_edge': POINTS,
              'elapsed_seconds': round(time.monotonic() - start, 1)}
    (OUT / 'LABEL_AUDIT.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--workers', type=int, default=8)
    build(parser.parse_args().workers)
