#!/usr/bin/env python3
"""Render edited S200 families and preserve matched stroke correspondences."""

from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import tempfile
import time

import numpy as np
from scipy.ndimage import distance_transform_edt

import bq_s200_edge_labels as edges
import build_s200_local_variants as variants
import s200_local_edits as edit


OUT = variants.OUT.parent / 's200_edited_pretrain_inputs_v1'
SEED = 961278
SECTORS = 6


def dense(p, scale):
    stride = scale / 64
    chunks = [np.linspace(a, b, max(2, int(np.ceil(np.linalg.norm(a - b) / stride)) + 1))[:-1]
              for a, b in zip(p, p[1:])]
    return np.concatenate([*chunks, p[-1:]])


def make_deformation(center, scale, rng):
    diagonal = rng.uniform(.86, 1.14, 2)
    matrix = np.diag(diagonal) + np.array([[0., rng.uniform(-.08, .08)], [rng.uniform(-.08, .08), 0.]])
    amplitudes = rng.uniform(.012, .033, 2)
    phase = rng.uniform(-np.pi, np.pi, 2)
    frequency = rng.uniform(2.5, 4.8, 2)

    def deform(paths):
        result = []
        for path in paths:
            normalized = (path - center) / scale
            changed = normalized @ matrix + amplitudes * np.sin(normalized[:, ::-1] * frequency + phase)
            result.append(changed * scale + center)
        return result

    return deform


def render(paths, resolution, angle, width):
    fitted, native_width = edges.fitted(paths, angle, resolution, width)
    raw = variants.raster.fitted_mask(fitted, resolution, native_width)
    if raw is None or not (raw < 128).any():
        raise ValueError('The fitted edited glyph is empty')
    low, high = edges.bounds(raw)
    cropped = raw[low[1]:high[1], low[0]:high[0]]
    return cropped, edges.label_points(fitted, low, high)


def on_canvas(bitmap, side):
    canvas = np.zeros((side, side), bool)
    h, w = bitmap.shape
    y, x = (side - h) // 2, (side - w) // 2
    canvas[y:y + h, x:x + w] = bitmap < 128
    return canvas


def visible_pairs(bitmaps, hashes, resolution):
    side = max(32, *(max(bitmap.shape) for bitmap in bitmaps))
    masks = [on_canvas(bitmap, side) for bitmap in bitmaps]
    distances = [distance_transform_edt(~bitmap) for bitmap in masks]
    allowed = [[] for _ in masks]
    for i, a in enumerate(masks):
        for j in range(i + 1, len(masks)):
            b = masks[j]
            unmatched = max(int((distances[i][b] > 1.001).sum()), int((distances[j][a] > 1.001).sum()))
            if hashes[i] != hashes[j] and unmatched >= max(2, resolution // 16):
                allowed[i].append(j)
                allowed[j].append(i)
    return allowed


def csv_table(path, rows):
    with path.open('w', newline='', encoding='utf8') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter='\t')
        writer.writeheader()
        writer.writerows(rows)


def label_archive(path, names, targets, query, manifest):
    count = np.array([len(targets[name]) for name in names], dtype=np.int32)
    shape = (int(count.max()), edges.POINTS, 2)
    t = np.zeros((len(names), *shape), dtype=np.float32)
    q = np.zeros((len(query), *shape), dtype=np.float32)
    for j, name in enumerate(names):
        t[j, :count[j]] = targets[name]
    for j, points in enumerate(query):
        q[j, :len(points)] = points
    np.savez_compressed(path, names=np.array(names), target=t, query=q, edges=count,
                        manifest_sha256=variants.symbolic.sha256(manifest))


def build():
    if OUT.exists():
        raise FileExistsError(OUT)
    begin = time.monotonic()
    records_file = variants.OUT / 'structures.json'
    approved = json.loads((variants.OUT / 'VERIFICATION.json').read_text(encoding='utf8'))
    if approved['templates'] != 1200 or approved['near_overlaps']:
        raise ValueError('The edited templates have unresolved validation findings')
    records = json.loads(records_file.read_text(encoding='utf8'))
    source_hash = variants.symbolic.sha256(records_file)
    generation = json.loads((variants.OUT / 'AUDIT.json').read_text(encoding='utf8'))
    if source_hash != generation['outputs_sha256']['structures.json']:
        raise ValueError('Edited metadata differs from the audited dataset')
    by_parent = defaultdict(list)
    parents = variants.metadata_table()
    for row in records:
        by_parent[row['parent']].append(row)
    if set(by_parent) != set(parents) or set(map(len, by_parent.values())) != {3}:
        raise ValueError('Each S200 parent must have exactly three edited descendants')
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f'.{OUT.name}_', dir=OUT.parent) as scratch:
        stage = Path(scratch) / 'data'
        (stage / 'cases').mkdir(parents=True)
        rows, query, targets = [], [], {}
        conflicts = defaultdict(set)
        family_pairs = Counter()
        for number, (parent, info) in enumerate(parents.items(), 1):
            mother = [s.points for s in info['strokes']]
            span = variants.span(info['strokes'])
            points = np.concatenate(mother)
            center = (points.min(0) + points.max(0)) / 2
            children = sorted(by_parent[parent], key=lambda row: row['id'])
            roster = [parent] + [row['id'] for row in children]
            original = [mother] + [[np.array(s['points']) for s in row['paths']] for row in children]
            paths = [[dense(stroke, span) for stroke in group] for group in original]
            for name, lines in zip(roster, paths):
                _, targets[name] = render(lines, 32, 0., 1.)
            (stage / 'cases' / parent).mkdir()
            base_rng = np.random.default_rng([SEED, number])
            for resolution in variants.RESOLUTIONS:
                # A single view perturbation shared by all four class labels.
                draw = make_deformation(center, span, base_rng)
                stretched = [draw(group) for group in paths]
                width = float(base_rng.uniform(1., 2.7))
                for sector in range(SECTORS):
                    angle = float(sector * 15 + base_rng.uniform(0., 15.))
                    rendered = [render(lines, resolution, angle, width) for lines in stretched]
                    bitmaps = [image for image, _ in rendered]
                    hashes = [variants.orbit_key(image < 128) for image in bitmaps]
                    legal = visible_pairs(bitmaps, hashes, resolution)
                    view = f'{parent}_{resolution:02d}_{sector}'
                    for k, (name, (bitmap, points)) in enumerate(zip(roster, rendered)):
                        relative = f'cases/{parent}/{name}_{resolution:02d}_{sector}.png'
                        variants.image(bitmap < 128).save(stage / relative)
                        rows.append({'structure': name, 'parent': parent, 'split': info['split'],
                                     'resolution': resolution, 'angle': angle, 'sector': sector,
                                     'stroke_width_32': width, 'image_path': relative, 'source_case': view,
                                     'visible_family_negatives': ','.join(roster[j] for j in legal[k]), 'orbit_key': hashes[k]})
                        conflicts[hashes[k]].add(name)
                        query.append(points)
                        family_pairs[info['split'], resolution, len(legal[k])] += 1
            if number % 50 == 0 or number == len(parents):
                print(json.dumps({'families': number, 'views': len(rows), 'seconds': round(time.monotonic()-begin, 1)}), flush=True)
        for row in rows:
            aliases = conflicts[row.pop('orbit_key')] - {row['structure']}
            row['ambiguous_templates'] = ','.join(sorted(aliases))
            allowed = set(filter(None, row['visible_family_negatives'].split(','))) - aliases
            row['visible_family_negatives'] = ','.join(sorted(allowed))
        keys = {(r['parent'], r['resolution'], r['sector'], r['structure']) for r in rows}
        if len(rows) != 38400 or len(keys) != len(rows) or source_hash != variants.symbolic.sha256(records_file):
            raise ValueError('Incomplete family views or changed source metadata')
        csv_table(stage / 'manifest.tsv', rows)
        label_archive(stage / 'EDGE_LABELS.npz', sorted(targets), targets, query, stage / 'manifest.tsv')
        audit = {'source_sha256': source_hash, 'manifest_sha256': variants.symbolic.sha256(stage / 'manifest.tsv'),
                 'query_cases': len(rows), 'by_split': dict(Counter(r['split'] for r in rows)),
                 'cases_with_ambiguous_rasters': sum(bool(r['ambiguous_templates']) for r in rows),
                 'cases_with_visible_family_negatives': sum(bool(r['visible_family_negatives']) for r in rows),
                 'visible_before_alias_filter': {f'{split}_{side}_{count}': n for (split, side, count), n in family_pairs.items()},
                 'geometry': 'shared mild affine and smooth deformation per parent + resolution; all six S200 15-degree bins',
                 'seconds': round(time.monotonic() - begin, 1)}
        variants.write_json(stage / 'AUDIT.json', audit)
        stage.rename(OUT)
    print(json.dumps(audit), flush=True)


if __name__ == '__main__':
    build()
