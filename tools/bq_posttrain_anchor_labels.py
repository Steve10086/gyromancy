"""Label cacheable template junction anchors, including cases with no reliable mate."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import os

import numpy as np
from scipy.ndimage import binary_fill_holes, distance_transform_edt, generate_binary_structure

import bq_posttrain_junction_labels as junction


OUT = junction.OUT.parent / 'bq_posttrain_anchor_abstention'
CACHE = OUT / 'ANCHOR_LABELS.npz'
MAX_ANCHORS = 12
RELIABLE, CHANGED_TOPOLOGY, UNRESOLVED = 1, 2, 3
MIN_SEPARATION = 1.5


def groups(paths, hits):
    result = []
    for (a, b), positions in hits.items():
        for ta, tb in positions:
            xy = junction.point(paths[a], ta)
            key = (a, b, ta, tb)
            found = next((keys for point, keys in result if np.linalg.norm(point - xy) <= junction.EPS), None)
            if found is None:
                result.append((xy, [key]))
            else:
                found.append(key)
    return result


def select(template, fitted, target_frame, mask, hits):
    foreground = mask < 128
    exterior = ~binary_fill_holes(np.pad(foreground, 1), structure=generate_binary_structure(2, 1))
    distance = distance_transform_edt(~exterior)[1:-1, 1:-1]
    anchors = []
    for _, keys in groups(template, hits):
        a, _, ta, _ = keys[0]
        x, y = np.floor(junction.point(fitted[a], ta)).astype(int).clip(0, 31)
        internal = distance[y, x] >= 2
        anchors.append((junction.point(target_frame[a], ta), keys, internal))
    # Prefer interior points, then space anchors apart so one dense knot cannot
    # consume the template budget. This uses only immutable template geometry.
    chosen = []
    while anchors and len(chosen) < MAX_ANCHORS:
        def priority(anchor):
            xy, keys, inside = anchor
            separation = min((np.linalg.norm(xy - old[0]) for old in chosen), default=2.)
            return float(separation) + .35 * inside + .04 * len(keys)
        i = max(range(len(anchors)), key=lambda index: priority(anchors[index]))
        xy, keys, internal = anchors.pop(i)
        if any(np.linalg.norm(xy - old[0]) * 16 < MIN_SEPARATION for old in chosen):
            continue
        chosen.append((xy, keys, internal))
    return chosen


def statuses(anchors, matches, fitted, frame, actual_hits, image):
    low, high = junction.coordinates.bounds(image)
    canvas = max(32, *(high - low))
    points = np.array([xy for xy, _ in groups(frame, actual_hits)]).reshape(-1, 2)
    y, x = np.where(image < 128)
    ink = np.stack((x + .5, y + .5), axis=-1)
    result = []
    for target, keys, internal in anchors:
        matched = [matches[key] for key in keys if key in matches]
        state = CHANGED_TOPOLOGY
        q = np.zeros(2)
        if len(matched) == len(keys):
            a, p = matched[0]
            q = junction.point(frame[a], p)
            if all(np.linalg.norm(junction.point(frame[b], u) - q) <= junction.EPS for b, u in matched):
                distance = np.linalg.norm(points - q, axis=1) * (canvas / 2)
                has_neighbor = np.any((distance > 1e-4) & (distance < MIN_SEPARATION))
                point = junction.point(fitted[a], p)
                near_ink = np.linalg.norm(ink - point, axis=1).min() <= 1.
                state = UNRESOLVED if has_neighbor or not near_ink else RELIABLE
        result.append((target, q, state, internal))
    return result


def replay(task):
    name, originals = task
    first = next(iter(originals.values()))[1][0][1]
    source = junction.SOURCE
    template = source.template_to_structure(source.STATE['templates'][name]).paths
    fitted, target = junction.full_raster(template, 0., 32, 1.)
    if not np.array_equal(junction.mask(junction.CORPUS / first['template_path']), target):
        raise ValueError(f'template raster mismatch: {name}')
    template = list(map(np.asarray, template))
    hits = junction.all_hits(template)
    anchors = select(template, fitted, junction.template_frame(fitted, target), target, hits)
    pairs = []
    for original, rows in originals.values():
        paths, _, fallback = source.original_paths(original)
        paths = list(map(np.asarray, paths))
        if len(paths) != len(template) or any(bool(int(row['canonical_fallback'])) != fallback for _, row in rows):
            raise ValueError(f'path replay mismatch: {original["path"]}')
        actual = junction.all_hits(paths)
        kept = junction.matched_hits(template, paths, hits, actual, Counter())
        matches = {(a, b, tp[0], tp[1]): (a, qp[0]) for (a, b), tp, qp, _ in kept}
        for i, row in rows:
            fitted, rendered = junction.full_raster(paths, float(row['angle']), int(row['resolution']), float(row['stroke_width_32']))
            if not np.array_equal(source.crop_foreground(rendered), junction.mask(junction.CORPUS / row['image_path'])):
                raise ValueError(f'case raster mismatch: {row["image_path"]}')
            frame = junction.query_frame(fitted, rendered)
            pairs.append((i, statuses(anchors, matches, fitted, frame, actual, rendered)))
    return pairs


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--workers', type=int, default=8)
    args = parser.parse_args()
    for variable in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
        os.environ[variable] = '1'
    rows = junction.read_rows(junction.CORPUS)
    originals = {row['path'].replace('\\', '/'): row for row in junction.read_rows(junction.SOURCE.SOURCE)}
    tasks = defaultdict(dict)
    for i, row in enumerate(rows):
        key = row['source_case']
        tasks[row['template_id']].setdefault(key, (originals[key], []))[1].append((i, row))
    target = np.zeros((len(rows), MAX_ANCHORS, 2), dtype=np.float32)
    input_points = np.zeros_like(target)
    state = np.zeros(target.shape[:2], dtype=np.uint8)
    internal = np.zeros_like(state, dtype=bool)
    verified = set()
    with ProcessPoolExecutor(max_workers=args.workers, initializer=junction.init_worker) as pool:
        for result in pool.map(replay, tasks.items()):
            for i, points in result:
                verified.add(i)
                for j, (t, q, kind, inside) in enumerate(points):
                    target[i, j], input_points[i, j] = t, q
                    state[i, j], internal[i, j] = kind, inside
    if len(verified) != len(rows):
        raise ValueError('missing replayed anchor examples')
    digest = hashlib.sha256((junction.CORPUS / 'manifest.tsv').read_bytes()).hexdigest()
    OUT.mkdir(parents=True, exist_ok=True)
    temp = CACHE.with_suffix('.tmp.npz')
    np.savez(temp, manifest_sha256=digest, template=target, query=input_points, state=state, internal=internal)
    temp.replace(CACHE)
    summary = {'cases_verified': len(verified), 'templates': len(tasks), 'status_per_split': {}}
    for split in ('train', 'val'):
        indices = np.array([row['split'] == split for row in rows])
        subset = state[indices]
        summary['status_per_split'][split] = {key: {'total': int((subset == value).sum()),
                                                    'internal': int(((subset == value) & internal[indices]).sum())}
                                              for key, value in (('reliable', RELIABLE), ('changed_topology', CHANGED_TOPOLOGY),
                                                                 ('unresolved', UNRESOLVED))}
    (OUT / 'LABEL_AUDIT.json').write_text(json.dumps(summary, indent=2), encoding='utf8')
    print(json.dumps(summary), flush=True)


if __name__ == '__main__':
    main()
