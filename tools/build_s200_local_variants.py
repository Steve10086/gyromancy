#!/usr/bin/env python3
"""Generate S200-derived templates and check collisions across the full inventory."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import itertools
import json
from pathlib import Path
import tempfile
import time

import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import distance_transform_edt, label, map_coordinates
import torch

import s200_local_edits as edit
import topo_bq_fast_raster as raster
import topo_bq_sync_pretrain_corpus_symbolic as symbolic
import train_bq_integrated_quadrant_correction as orientation
from topo_pm45_aspect_preserved import resize32_aspect
from topo_synthetic_generator import fit_paths
from topo_vector_template import _stroke_margin, stroke_pixel_width


SOURCE = symbolic.ARMS['S200']
OUT = SOURCE.parent / 's200_local_template_variants_v1'
SEED = 209873
RESOLUTIONS = (16, 24, 32, 48)
NEIGHBORS = 12
NEAR_LIMIT = .96
OFFSETS = np.array(list(itertools.product((-.75, 0., .75), repeat=2)))
SCALES = np.array([.95, 1., 1.05])


def span(strokes):
    return float(np.ptp(np.concatenate([s.points for s in strokes]), axis=0).max())


def render(strokes, side):
    width = stroke_pixel_width(1., side)
    fitted = fit_paths([stroke.points for stroke in strokes], 0., side, _stroke_margin(width))
    mask = raster.fitted_mask(fitted, side, width)
    if mask is None:
        raise FileNotFoundError(raster.LIB)
    return mask < 128


def image(mask):
    return Image.fromarray(np.where(mask, 0, 255).astype(np.uint8))


def orbit_key(mask):
    y, x = np.where(mask)
    source = (mask[y.min():y.max() + 1, x.min():x.max() + 1] > 0)
    views = [np.rot90(source, k) for k in range(4)]
    key = min(bytes(v.shape) + np.packbits(v).tobytes() for v in views)
    return hashlib.blake2b(key, digest_size=16).hexdigest()


class Ink:
    """Model-frame coordinates and distance field for invariant 1 px comparison."""

    def __init__(self, mask):
        self.mask = mask
        self.points = np.argwhere(mask)[:, ::-1].astype(np.float64)
        self.mean = self.points.mean(0)
        self.distance = distance_transform_edt(~mask)


def rotation_matrices(values):
    cosine, sine = np.cos(np.deg2rad(values)), np.sin(np.deg2rad(values))
    return np.stack((cosine, -sine, sine, cosine), axis=1).reshape(-1, 2, 2)


def pose_similarity(query, target, angles):
    """Match in both directions under shared angle, scale and translation."""
    forward, reverse = rotation_matrices(angles), rotation_matrices(-angles)
    query_centered = query.points - query.mean
    target_centered = target.points - target.mean
    a = np.einsum('aij,nj->ani', forward, query_centered)
    b = np.einsum('aij,nj->ani', reverse, target_centered)
    offsets_back = np.einsum('aij,sj->asi', reverse, OFFSETS)
    points_ab = a[:, None, None] * SCALES[None, :, None, None, None] + OFFSETS[None, None, :, None] + target.mean
    points_ba = (b[:, None, None] - offsets_back[:, None, :, None]) / SCALES[None, :, None, None, None] + query.mean

    def support(dt, coords):
        xy = np.moveaxis(coords[..., ::-1], -1, 0)
        d = map_coordinates(dt, xy, order=1, mode='constant', cval=12., prefilter=False)
        return (d <= 1.001).mean(-1)

    precision, recall = support(target.distance, points_ab), support(query.distance, points_ba)
    conservative = np.minimum(precision, recall)
    index = np.unravel_index(conservative.argmax(), conservative.shape)
    return float(conservative[index]), float(((precision + recall) / 2).max()), float(angles[index[0]])


def peaks(curve, dense=False):
    # raster_scores renders the target toward the query; the inverse maps
    # queries into template coordinates for this explicit pointwise check.
    order = np.argsort(-curve)
    bins = []
    for index in order:
        if any(min(abs(index - old), 72 - abs(index - old)) < 3 for old in bins):
            continue
        bins.append(int(index))
        if len(bins) == (8 if dense else 4):
            break
    offsets = (-5., -2.5, 0., 2.5, 5.) if dense else (-2.5, 0., 2.5)
    return np.unique(np.array([(-5. * k + shift) % 360. for k in bins for shift in offsets] + [0., 90., 180., 270.]))


class Registry:
    def __init__(self, capacity, device):
        self.device = device
        self.names, self.inks, self.parents, self.original = [], [], [], []
        self.indices = {}
        self.geometry = defaultdict(list)
        self.rasters = {side: defaultdict(list) for side in RESOLUTIONS}
        self.neighbors = defaultdict(list)
        self.bank = torch.empty((capacity, 18, 512), dtype=torch.float32, device=device)

    def signatures(self, strokes, bitmaps):
        vector = edit.geometry_key(strokes)
        shapes = {side: orbit_key(bitmap) for side, bitmap in bitmaps.items()}
        return vector, shapes

    def add_many(self, entries):
        offset = len(self.names)
        frames = np.stack([f[3] for f in entries])
        self.bank[offset:offset + len(entries)] = orientation.build_raster_bank(
            torch.tensor(frames, device=self.device)[:, None])
        for name, parent, signatures, mask, original in entries:
            vector, shapes = signatures
            self.indices[name] = len(self.names)
            self.names.append(name)
            self.parents.append(parent)
            self.inks.append(Ink(mask))
            self.original.append(original)
            self.neighbors[parent].append(len(self.names) - 1)
            self.geometry[vector].append(name)
            for side, digest in shapes.items():
                self.rasters[side][digest].append(name)

    def conflict(self, signatures):
        vector, raster_keys = signatures
        if self.geometry.get(vector):
            return 'metadata_duplicate'
        for side, digest in raster_keys.items():
            if self.rasters[side].get(digest):
                return f'raster_duplicate_{side}'
        return None

    @torch.inference_mode()
    def coarse(self, frame):
        q = torch.tensor(frame, device=self.device)[None, None]
        return orientation.raster_scores(q, self.bank[:len(self.names)])[0].cpu().numpy()

    def check(self, parent, frame):
        query = Ink(frame)
        mother = self.indices[parent]
        curves = self.coarse(frame)
        ranked = np.argsort(-curves.max(1))[:NEIGHBORS]
        candidates = dict.fromkeys([mother, *self.neighbors[parent], *map(int, ranked)])
        best, parent_mean = None, None
        for index in candidates:
            curve = curves[index]
            agreement, average, angle = pose_similarity(query, self.inks[index], peaks(curve, dense=curve.max() > .982))
            if index == mother:
                parent_mean = average
                if parent_mean < .65:
                    return None, 'too_different_from_parent'
            if agreement >= NEAR_LIMIT:
                return None, 'near_metadata_overlap'
            info = {'template': self.names[index], 'symmetric_1px_support': agreement, 'rotation': angle}
            if best is None or agreement > best['symmetric_1px_support']:
                best = info
        return {'closest': best, 'parent_mean_1px_support': parent_mean}, None


def all_bitmaps(strokes):
    images = {side: render(strokes, side) for side in RESOLUTIONS}
    return images if all(mask.any() for mask in images.values()) else None


def metadata_table():
    symbolic.sync.init_worker()
    symbolic.sync.STATE['old_data'].update(symbolic.load_templates())
    split = json.loads((SOURCE / 'split.json').read_text(encoding='utf8'))
    parent_split = {name: tag for tag in ('train', 'val') for name in split[tag]}
    path_for = {}
    with (SOURCE / 'manifest.tsv').open(newline='', encoding='utf8') as stream:
        for row in csv.DictReader(stream, delimiter='\t'):
            path_for.setdefault(row['structure'], row['template_path'])
    if set(path_for) != set(parent_split) or len(parent_split) != 400:
        raise ValueError('The source template roster does not match S200')
    result = {}
    for name, partition in sorted(parent_split.items()):
        _, _, paths, snapped = symbolic.sync.load_structure(name)
        strokes = [edit.Stroke(f'p{i}', p) for i, path in enumerate(paths) if (p := edit.clean(path)) is not None]
        result[name] = {'strokes': strokes, 'split': partition, 'template_path': path_for[name], 'snapped': snapped}
    return result


def source_checks(parents, registry):
    originals = []
    for name, parent in parents.items():
        strokes = parent['strokes']
        bitmaps = all_bitmaps(strokes)
        with Image.open(SOURCE / parent['template_path']) as source:
            actual = np.asarray(source.convert('L')) < 128
        if not np.array_equal(actual, bitmaps[32]):
            raise ValueError(f'S200 template geometry does not reproduce the source raster: {name}')
        parent['bitmaps'] = bitmaps
        frame = resize32_aspect(bitmaps[32]) > 0
        signatures = registry.signatures(strokes, bitmaps | {32: frame})
        originals.append((name, name, signatures, frame, True))
    registry.add_many(originals)
    return {'metadata_conflicts': [names for names in registry.geometry.values() if len(names) > 1],
            'exact_raster_conflicts': {side: [names for names in registry.rasters[side].values() if len(names) > 1]
                                       for side in RESOLUTIONS}}


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf8')


def add_variant(folder, parent, index, strokes, history, images, checks, signatures, frames):
    name = f's200e_{parent}_{index:02d}'
    fits = {}
    for side, mask in images.items():
        relative = f'templates/{side}/{name}.png'
        image(mask).save(folder / relative)
        fits[side] = {'path': relative, 'ink_pixels': int(mask.sum()),
                      'components_8': int(label(mask, structure=np.ones((3, 3), int))[1])}
    metadata = {'id': name, 'parent': parent, 'split': frames['split'], 'template_path': fits[32]['path'],
                'source_template_path': frames['template_path'], 'stroke_width_32': 1.,
                'rasters': fits, 'metadata_hash': signatures[0], 'rot90_raster_hashes': signatures[1],
                'paths': [{'id': s.id, 'points': s.points.tolist()} for s in strokes], 'edits': history, **checks}
    return metadata


def table(path, variants):
    records = [{'structure': r['id'], 'parent': r['parent'], 'split': r['split'], 'template_path': r['template_path'],
                'edit_count': len(r['edits']), 'operations': ','.join(x['operation'] for x in r['edits']),
                'metadata_hash': r['metadata_hash'], 'nearest_checked': r['closest']['template'],
                'nearest_1px_support': r['closest']['symmetric_1px_support']} for r in variants]
    with path.open('w', newline='', encoding='utf8') as stream:
        output = csv.DictWriter(stream, fieldnames=records[0], delimiter='\t')
        output.writeheader()
        output.writerows(records)


def preview(path, variants, parents):
    shown, used_parents = [], set()
    for index, operation in enumerate(edit.OPERATIONS):
        pool = [row for row in variants if row['parent'] not in used_parents
                and any(a['operation'] == operation for a in row['edits'])]
        if not pool:
            continue
        prefer_symbolic = index % 2 == 1
        example = min(pool, key=lambda row: (row['parent'].startswith('sy') != prefer_symbolic,
                                             abs(row['parent_mean_1px_support'] - .84), row['id']))
        shown.append(example)
        used_parents.add(example['parent'])
    result = Image.new('L', (500, 30 + len(shown) * 110), 255)
    text = ImageDraw.Draw(result)
    for x, title in ((268, 'S200 parent'), (385, 'Edited template')):
        text.text((x, 7), title, fill=18)
    for i, r in enumerate(shown):
        y = 28 + i * 110
        text.text((9, y + 8), r['id'], fill=16)
        for j, a in enumerate(r['edits']):
            text.text((9, y + 28 + 15 * j), a['operation'], fill=47)
        with Image.open(path.parent / r['template_path']) as other:
            for x, tile in ((268, image(parents[r['parent']]['bitmaps'][32])), (385, other.convert('L'))):
                result.paste(tile.resize((90, 90), Image.Resampling.NEAREST), (x, y))
    result.save(path)


@torch.inference_mode()
def build(out, n, seed, limit):
    if out.exists():
        raise FileExistsError(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    torch.set_num_threads(1)
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    files = (SOURCE / 'manifest.tsv', SOURCE / 'split.json', symbolic.TEMPLATES,
             symbolic.sync.prior.old.BRANCH / 'structures.json')
    fingerprints = {str(p.relative_to(symbolic.ROOT)): symbolic.sha256(p) for p in files}
    start = time.monotonic()
    parents = metadata_table()
    selected = list(parents)
    if limit:
        selected = sorted({*selected[:limit], *[name for name in selected if name.startswith('sy')][:limit]})
    registry = Registry(len(parents) + len(selected) * n, device)
    existing_conflicts = source_checks(parents, registry)
    variants, misses, rejects = [], {}, Counter()
    with tempfile.TemporaryDirectory(prefix=f'.{out.name}_', dir=out.parent) as tmp:
        stage = Path(tmp) / 'data'
        for side in RESOLUTIONS:
            (stage / f'templates/{side}').mkdir(parents=True)
        for parent_no, name in enumerate(selected, 1):
            origin = parents[name]
            scale = span(origin['strokes'])
            rng = np.random.default_rng([seed, registry.indices[name]])
            count = 0
            for _ in range(max(120, n * 75)):
                result = edit.mutate(origin['strokes'], scale, rng, int(rng.integers(2, 4)))
                if result is None:
                    rejects['fewer_than_two_applicable_edits'] += 1
                    continue
                strokes, history = result
                if not .69 <= span(strokes) / scale <= 1.30:
                    rejects['major_extent_changed'] += 1
                    continue
                bitmaps = all_bitmaps(strokes)
                if bitmaps is None or any(mask.sum() < 6 for mask in bitmaps.values()):
                    rejects['empty_or_too_small'] += 1
                    continue
                frame = resize32_aspect(bitmaps[32]) > 0
                keys = registry.signatures(strokes, bitmaps | {32: frame})
                if (reason := registry.conflict(keys)) is not None:
                    rejects[reason] += 1
                    continue
                checked, reason = registry.check(name, frame)
                if checked is None:
                    rejects[reason] += 1
                    continue
                row = add_variant(stage, name, count, strokes, history, bitmaps, checked, keys, origin)
                registry.add_many([(row['id'], name, keys, frame, False)])
                variants.append(row)
                count += 1
                if count == n:
                    break
            if count < n:
                misses[name] = count
            if parent_no % 40 == 0 or parent_no == len(selected):
                print(json.dumps({'parents': parent_no, 'total_parents': len(selected), 'templates': len(variants),
                                  'shortfall_parents': len(misses), 'seconds': round(time.monotonic() - start, 1)}), flush=True)
        if not variants:
            raise RuntimeError(f'No variants passed the checks: {rejects}')
        write_json(stage / 'structures.json', variants)
        write_json(stage / 'split.json', {part: sorted(v['id'] for v in variants if v['split'] == part) for part in ('train', 'val')})
        table(stage / 'templates.tsv', variants)
        preview(stage / 'EXAMPLES.png', variants, parents)
        if fingerprints != {str(p.relative_to(symbolic.ROOT)): symbolic.sha256(p) for p in files}:
            raise ValueError('An upstream S200 input changed')
        counts = Counter(v['split'] for v in variants)
        report = {'requested_per_parent': n, 'requested_parents': len(selected), 'template_count': len(variants),
                  'by_split': dict(counts), 'parents_below_quota': misses, 'operation_counts': Counter(
                      a['operation'] for v in variants for a in v['edits']), 'edits_per_variant': {2: sum(len(v['edits']) == 2 for v in variants),
                                                                                                 3: sum(len(v['edits']) == 3 for v in variants)},
                  'existing_source_conflicts': existing_conflicts, 'rejected': dict(rejects), 'neighbor_candidates': NEIGHBORS,
                  'near_match_exclusion': NEAR_LIMIT, 'source_sha256': fingerprints, 'seed': seed,
                  'outputs_sha256': {name: symbolic.sha256(stage / name) for name in ('structures.json', 'templates.tsv', 'split.json')},
                  'seconds': round(time.monotonic() - start, 1)}
        write_json(stage / 'AUDIT.json', report)
        stage.rename(out)
    print(json.dumps({k: v for k, v in report.items() if k != 'existing_source_conflicts'}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUT)
    parser.add_argument('--per-parent', type=int, default=3)
    parser.add_argument('--seed', type=int, default=SEED)
    parser.add_argument('--limit', type=int, default=0, help='Preview on the first N branch and symbolic parents.')
    args = parser.parse_args()
    if args.per_parent < 1 or args.limit < 0:
        parser.error('Counts must be positive')
    if args.limit and args.output.resolve() == OUT.resolve():
        parser.error('--limit requires a separate --output')
    build(args.output, args.per_parent, args.seed, args.limit)
