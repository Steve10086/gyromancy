"""Replay the post-training corpus and label preserved vector junctions and spans."""

import argparse
import csv
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import hashlib
from itertools import combinations
import json
import os

import numpy as np
from PIL import Image

import bq_s200_edge_labels as coordinates
import topo_bq_fast_raster as raster
import topo_round7_quadrant_post_corpus as post


SOURCE = post.source
CORPUS = post.OUT
OUT = CORPUS.parent / 'bq_posttrain_junction_refiner_150'
CACHE = OUT / 'JUNCTION_LABELS.npz'
CONTACT, CROSSING, SPAN = 1, 2, 3
EPS = 1e-6
SPAN_FRACTIONS = np.array([.25, .5, .75])


def read_rows(root):
    with (root / 'manifest.tsv').open(encoding='utf8', newline='') as f:
        return list(csv.DictReader(f, delimiter='\t'))


def mask(path):
    with Image.open(path) as image:
        return np.array(image.convert('L'))


def init_worker():
    SOURCE.init_worker()
    # Same renderer and byte comparison as the original replay, using its C implementation.
    if raster.LIB.exists():
        SOURCE.fast_render = raster.render


def cross(a, b):
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def is_closed(path):
    return np.linalg.norm(path[0] - path[-1]) <= EPS


def endpoints(parameter, path):
    if is_closed(path):
        return 0
    if parameter < EPS:
        return 1
    return 2 if parameter > len(path) - 1 - EPS else 0


def pair_hits(a, b):
    r = np.diff(a, axis=0)[:, None]
    s = np.diff(b, axis=0)[None]
    diff = b[None, :-1] - a[:-1, None]
    denom = cross(r, s)
    nonparallel = np.abs(denom) > 1e-12
    denominator = np.where(nonparallel, denom, 1.)
    t, u = cross(diff, s) / denominator, cross(diff, r) / denominator
    intersects = nonparallel & (t >= -EPS) & (t <= 1 + EPS) & (u >= -EPS) & (u <= 1 + EPS)
    hits = [(i + np.clip(t[i, j], 0, 1), j + np.clip(u[i, j], 0, 1)) for i, j in zip(*np.where(intersects))]
    if not is_closed(a) and not is_closed(b):
        # A shared endpoint remains a graph junction even for a straight continuation.
        for i in (0, len(a) - 1):
            for j in (0, len(b) - 1):
                if np.linalg.norm(a[i] - b[j]) <= EPS:
                    hits.append((float(i), float(j)))
    unique = []
    for ta, tb in sorted(hits):
        ta = 0. if is_closed(a) and ta >= len(a) - 1 - EPS else ta
        tb = 0. if is_closed(b) and tb >= len(b) - 1 - EPS else tb
        if not any(abs(ta - ea) <= EPS and abs(tb - eb) <= EPS for ea, eb in unique):
            unique.append((ta, tb))
    return sorted(unique)


def order(values):
    delta = values[:, None] - values[None]
    return np.sign(np.where(np.abs(delta) <= EPS, 0., delta))


def all_hits(paths):
    return {(a, b): found for a, b in combinations(range(len(paths)), 2) if (found := pair_hits(paths[a], paths[b]))}


def matched_hits(template, case, template_hits, query_hits, counts):
    matched = []
    for (a, b), target_hits in template_hits.items():
        queries = query_hits.get((a, b), ())
        counts['template_pair_hits'] += len(target_hits)
        if len(queries) != len(target_hits):
            counts['excluded_pair_hit_count_changed'] += len(target_hits)
            continue
        t, q = np.asarray(target_hits), np.asarray(queries)
        if not np.array_equal(order(t[:, 1]), order(q[:, 1])):
            counts['excluded_pair_order_changed'] += len(target_hits)
            continue
        t_roles = [(endpoints(ta, template[a]), endpoints(tb, template[b])) for ta, tb in t]
        q_roles = [(endpoints(qa, case[a]), endpoints(qb, case[b])) for qa, qb in q]
        for tp, qp, t_role, q_role in zip(t, q, t_roles, q_roles):
            if t_role != q_role:
                counts['excluded_contact_role_changed'] += 1
                continue
            matched.append(((a, b), tp, qp, CONTACT if any(t_role) else CROSSING))
    by_edge = defaultdict(list)
    for index, (edges, tp, qp, _) in enumerate(matched):
        for i, edge in enumerate(edges):
            by_edge[edge].append((index, tp[i], qp[i]))
    rejected = set()
    for entries in by_edge.values():
        index, t, q = map(np.asarray, zip(*entries))
        ambiguous = (order(t) != order(q)).any(1)
        rejected.update(index[ambiguous].tolist())
    counts['excluded_global_order_changed'] += len(rejected)
    return [hit for i, hit in enumerate(matched) if i not in rejected]


def point(path, parameter):
    vertices = np.arange(len(path))
    return np.stack([np.interp(parameter, vertices, path[:, axis]) for axis in (0, 1)], axis=-1)


def span_parameters(path, start, end):
    """Interpolate by arclength within the junction-delimited span."""
    distances = np.r_[0., np.linalg.norm(np.diff(path, axis=0), axis=1).cumsum()]
    vertices = np.arange(len(path))
    positions = np.interp([start, end], vertices, distances)
    sample = positions[0] + np.diff(positions) * SPAN_FRACTIONS
    return np.interp(sample, distances, vertices)


def along_edges(pair_locations):
    positions = defaultdict(list)
    for edges, hits in pair_locations.items():
        for hit in hits:
            for edge, location in zip(edges, hit):
                positions[edge].append(location)
    return positions


def landmarks(template, case, hits, template_hits, query_hits, counts):
    result, by_edge = [], defaultdict(list)
    junction_positions = []
    for (a, b), tp, qp, kind in hits:
        for edge, t, q in zip((a, b), tp, qp):
            by_edge[edge].append((t, q))
        target, query = point(template[a], tp[0]), point(case[a], qp[0])
        if not any(np.linalg.norm(target - old_t) <= EPS and np.linalg.norm(query - old_q) <= EPS
                   for old_t, old_q in junction_positions):
            result.append((a, tp[0], qp[0], kind))
            junction_positions.append((target, query))
    occupied_t, occupied_q = along_edges(template_hits), along_edges(query_hits)
    for edge, entries in by_edge.items():
        aligned = []
        for t, q in sorted(entries):
            if not aligned or t - aligned[-1][0] > EPS:
                aligned.append((t, q))
        for (ta, qa), (tb, qb) in zip(aligned, aligned[1:]):
            if qb - qa <= EPS:
                continue
            if (any(ta + EPS < p < tb - EPS for p in occupied_t[edge])
                    or any(qa + EPS < p < qb - EPS for p in occupied_q[edge])):
                counts['excluded_span_with_unmatched_junction'] += 1
                continue
            t = span_parameters(template[edge], ta, tb)
            q = span_parameters(case[edge], qa, qb)
            result.extend((edge, a, b, SPAN) for a, b in zip(t, q))
    return result


def full_raster(paths, angle, side, width):
    fitted, native_width = coordinates.fitted(paths, angle, side, width)
    image = raster.fitted_mask(fitted, side, native_width)
    if image is None:
        raise FileNotFoundError(raster.LIB)
    return [np.asarray(stroke) for stroke in fitted], image


def query_frame(paths, rendered):
    low, high = coordinates.bounds(rendered)
    size = high - low
    canvas = max(32, *size)
    return [2 * (path - low + (canvas - size) // 2) / canvas - 1 for path in paths]


def template_frame(paths, rendered):
    low, high = coordinates.bounds(rendered)
    size = high - low
    scale = 32 / size.max()
    resized_size = np.floor(size * scale + .5).clip(1, 32).astype(int)
    crop = rendered[low[1]:high[1], low[0]:high[0]]
    resized = np.asarray(Image.fromarray(255 - crop).resize(tuple(resized_size), Image.Resampling.BICUBIC))
    resized_low, resized_high = coordinates.bounds(255 - resized)
    pad = (32 - (resized_high - resized_low)) // 2
    return [2 * ((path - low) * resized_size / size - resized_low + pad) / 32 - 1 for path in paths]


def replay(task):
    name, groups = task
    counts = Counter()
    replayed = []
    first = next(iter(groups.values()))[1][0][1]
    template = SOURCE.template_to_structure(SOURCE.STATE['templates'][name]).paths
    fitted, target = full_raster(template, 0., 32, 1.)
    if not np.array_equal(mask(CORPUS / first['template_path']), target):
        raise ValueError(f'template raster mismatch: {name}')
    target_frame = template_frame(fitted, target)
    template = list(map(np.asarray, template))
    hits = all_hits(template)
    for original, rows in groups.values():
        paths, _, fallback = SOURCE.original_paths(original)
        paths = list(map(np.asarray, paths))
        if len(template) != len(paths) or any(bool(int(row['canonical_fallback'])) != fallback for _, row in rows):
            raise ValueError(f'source stroke order or canonical fallback mismatch: {original["path"]}')
        query_hits = all_hits(paths)
        matched = matched_hits(template, paths, hits, query_hits, counts)
        labels = landmarks(template, paths, matched, hits, query_hits, counts)
        for index, row in rows:
            fitted, rendered = full_raster(paths, float(row['angle']), int(row['resolution']), float(row['stroke_width_32']))
            if not np.array_equal(SOURCE.crop_foreground(rendered), mask(CORPUS / row['image_path'])):
                raise ValueError(f'quadrant case raster mismatch: {row["image_path"]}')
            frame = query_frame(fitted, rendered)
            paired = [(point(target_frame[a], b), point(frame[a], c), kind) for a, b, c, kind in labels]
            centerlines = [(point(t, coordinates.FRACTIONS * (len(t) - 1)),
                            point(q, coordinates.FRACTIONS * (len(q) - 1))) for t, q in zip(target_frame, frame)]
            replayed.append((index, (paired, centerlines)))
    return replayed, counts


def build(workers):
    original = {row['path'].replace('\\', '/'): row for row in read_rows(SOURCE.SOURCE)}
    rows = read_rows(CORPUS)
    tasks = defaultdict(dict)
    for index, row in enumerate(rows):
        key = row['source_case']
        tasks[row['template_id']].setdefault(key, (original[key], []))[1].append((index, row))
    for variable in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
        os.environ[variable] = '1'
    examples, exclusions = {}, Counter()
    with ProcessPoolExecutor(max_workers=workers, initializer=init_worker) as pool:
        for index, (pairs, stats) in enumerate(pool.map(replay, tasks.items()), 1):
            examples.update(pairs)
            exclusions.update(stats)
            if index % 20 == 0 or index == len(tasks):
                print(json.dumps({'templates_verified': index, 'cases_verified': len(examples)}), flush=True)
    if len(examples) != len(rows):
        raise ValueError('incomplete post-training junction labels')
    width = max(len(pairs) for pairs, _ in examples.values())
    max_edges = max(len(paths) for _, paths in examples.values())
    t = np.zeros((len(rows), width, 2), dtype=np.float32)
    q = np.zeros_like(t)
    types = np.zeros((len(rows), width), dtype=np.uint8)
    target_edges = np.zeros((len(rows), max_edges, coordinates.POINTS, 2), dtype=np.float32)
    query_edges = np.zeros_like(target_edges)
    edge_count = np.zeros(len(rows), dtype=np.uint8)
    for i, (pairs, centerlines) in examples.items():
        for j, (ts, qs, kind) in enumerate(pairs):
            t[i, j], q[i, j], types[i, j] = ts, qs, kind
        for j, (ts, qs) in enumerate(centerlines):
            target_edges[i, j], query_edges[i, j] = ts, qs
        edge_count[i] = len(centerlines)
    digest = hashlib.sha256((CORPUS / 'manifest.tsv').read_bytes()).hexdigest()
    OUT.mkdir(parents=True, exist_ok=True)
    temporary = CACHE.with_suffix('.tmp.npz')
    np.savez(temporary, manifest_sha256=digest, target=t, query=q, types=types, target_edges=target_edges,
             query_edges=query_edges, edge_count=edge_count)
    temporary.replace(CACHE)
    summary = {}
    for split in ('train', 'val'):
        group = types[[row['split'] == split for row in rows]]
        summary[split] = {'cases': len(group), 'cases_with_junctions': int(((group > 0) & (group != SPAN)).any(1).sum()),
                          'contacts': int((group == CONTACT).sum()), 'crossings': int((group == CROSSING).sum()),
                          'cases_with_crossings': int((group == CROSSING).any(1).sum()), 'span_points': int((group == SPAN).sum())}
    report = {'manifest_sha256': digest, 'verified_cases': len(rows), 'verified_templates': len(tasks),
              'max_landmark_count': width, 'max_edge_count': max_edges,
              'by_split': summary, 'source_case_audit': dict(exclusions)}
    (OUT / 'LABEL_AUDIT.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--workers', type=int, default=8)
    build(parser.parse_args().workers)
