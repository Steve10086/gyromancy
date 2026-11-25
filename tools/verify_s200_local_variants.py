#!/usr/bin/env python3
"""Replay exported edits and audit collisions again with the finished template bank."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import time

import numpy as np
from PIL import Image
import torch

import build_s200_local_variants as build
import s200_local_edits as edit


def replay(row, parent):
    strokes = {s.id: s for s in parent['strokes']}
    scale = build.span(parent['strokes'])
    for operation in row['edits']:
        before = edit.geometry_key(list(strokes.values()))
        kind = operation['operation']
        if kind == 'remove_short_edge' and not 0 < operation['removed_arc_length'] < .25 * scale:
            raise ValueError(f"Short-edge threshold changed: {row['id']}")
        if kind == 'connect_nearby_endpoints' and not 0 < operation['distance'] < .25 * scale:
            raise ValueError(f"Endpoint threshold changed: {row['id']}")
        if kind == 'add_parallel_line' and not .085 * scale <= operation['offset'] <= .115 * scale:
            raise ValueError(f"Parallel offset threshold changed: {row['id']}")
        for name in operation['removed']:
            del strokes[name]
        for name, path in zip(operation['added'], operation['added_paths']):
            if name in strokes:
                raise ValueError(f"An edit reused a path ID: {row['id']}")
            strokes[name] = edit.Stroke(name, np.array(path))
        if edit.geometry_key(list(strokes.values())) == before:
            raise ValueError(f"An operation leaves identical vector linework: {row['id']}")
    expect = {s['id']: np.asarray(s['points']) for s in row['paths']}
    if set(expect) != set(strokes) or any(not np.array_equal(s.points, expect[s.id]) for s in strokes.values()):
        raise ValueError(f"Stored vector paths do not match the history: {row['id']}")
    return list(strokes.values())


def read_mask(path):
    with Image.open(path) as image:
        return np.asarray(image.convert('L')) < 128


def complete_bank_audit(registry, n_original):
    indices = set()
    overlaps = []
    for i in range(n_original, len(registry.names)):
        query = registry.inks[i]
        curves = registry.coarse(query.mask)
        ranked = [int(j) for j in np.argsort(-curves.max(1)) if j != i][:build.NEIGHBORS]
        for j in dict.fromkeys([*registry.neighbors[registry.parents[i]], *ranked]):
            if i == j:
                continue
            key = min(i, j), max(i, j)
            if key in indices:
                continue
            indices.add(key)
            # The broad search runs on the finished inventory. A previously
            # absent neighbor can enter this shortlist after generation.
            angles = build.peaks(curves[j], dense=curves[j].max() > .982)
            metric, _, angle = build.pose_similarity(query, registry.inks[j], angles)
            if metric >= build.NEAR_LIMIT:
                overlaps.append({'template': registry.names[i], 'neighbor': registry.names[j],
                                 'symmetric_1px_support': metric, 'rotation_degrees': angle})
        if (i + 1 - n_original) % 200 == 0:
            print(json.dumps({'checked_templates': i + 1 - n_original, 'near_overlaps': len(overlaps)}), flush=True)
    return len(indices), overlaps


@torch.inference_mode()
def validate(folder, full_bank):
    start = time.monotonic()
    torch.set_num_threads(1)
    metadata = json.loads((folder / 'structures.json').read_text(encoding='utf8'))
    report = json.loads((folder / 'AUDIT.json').read_text(encoding='utf8'))
    for path, digest in report['outputs_sha256'].items():
        if build.symbolic.sha256(folder / path) != digest:
            raise ValueError(f'Generation output changed: {path}')
    parents = build.metadata_table()
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    registry = build.Registry(len(parents) + len(metadata), device)
    build.source_checks(parents, registry)
    counts = defaultdict(Counter)
    entries = []
    for row in metadata:
        parent = parents[row['parent']]
        if row['split'] != parent['split'] or len(row['edits']) not in (2, 3):
            raise ValueError(f"Parent split/edit count changed: {row['id']}")
        strokes = replay(row, parent)
        actual = {side: read_mask(folder / row['rasters'][str(side)]['path']) for side in build.RESOLUTIONS}
        for side, bitmap in actual.items():
            if not np.array_equal(build.render(strokes, side), bitmap):
                raise ValueError(f"Raster replay mismatch: {row['id']} at {side}px")
        frame = build.resize32_aspect(actual[32]) > 0
        keys = registry.signatures(strokes, actual | {32: frame})
        if keys[0] != row['metadata_hash'] or {str(k): v for k, v in keys[1].items()} != row['rot90_raster_hashes']:
            raise ValueError(f"Stored collision key mismatch: {row['id']}")
        if (reason := registry.conflict(keys)) is not None:
            raise ValueError(f"{reason}: {row['id']}")
        registry.geometry[keys[0]].append(row['id'])
        for side, digest in keys[1].items():
            registry.rasters[side][digest].append(row['id'])
        entries.append((row['id'], row['parent'], keys, frame, False))
        counts[row['split']][row['parent']] += 1
    if full_bank:
        registry.add_many(entries)
        examined, overlaps = complete_bank_audit(registry, len(parents))
    else:
        examined, overlaps = 0, []
    status = {'templates': len(metadata), 'parents_by_split': {k: len(v) for k, v in counts.items()},
              'exact_geometry_overlaps_with_added_ids': 0, 'exact_quarter_rotated_raster_overlaps_with_added_ids': 0,
              'replayed_resolutions': build.RESOLUTIONS, 'approximate_audit_pairs': examined,
              'near_overlaps': overlaps, 'seconds': round(time.monotonic() - start, 1)}
    build.write_json(folder / 'VERIFICATION.json', status)
    print(json.dumps({**status, 'near_overlaps': len(overlaps)}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, default=build.OUT, nargs='?')
    parser.add_argument('--exact-only', action='store_true')
    args = parser.parse_args()
    validate(args.directory, not args.exact_only)
