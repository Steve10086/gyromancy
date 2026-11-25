#!/usr/bin/env python3
"""Measure a known edit in the isolated projection head, with or without a shared warp."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
import json
import random

import numpy as np
from PIL import Image
from scipy.ndimage import distance_transform_edt
import torch
from torch.nn import functional as F

import train_bq_verified_edit_warp as experiment
from topo_synthetic_generator import rotate
from topo_vector_template import _stroke_margin, stroke_pixel_width


reference, original, replay = experiment.reference, experiment.original, experiment.replay
OUT = experiment.OUT / 'head_diagnostic'
THRESHOLD = .25


@dataclass
class Pair:
    index: int
    name: str
    resolution: int
    query: np.ndarray
    query_delta: np.ndarray
    templates: np.ndarray


def fixed_frame(opened, filled, angle, side, width32):
    width = stroke_pixel_width(width32, side)
    a, b = ([np.array(rotate(p, angle)) for p in paths] for paths in (opened, filled))
    xy = np.concatenate(a)
    lo, hi = xy.min(0), xy.max(0)
    pixels = max(1, side - 1 - 2 * _stroke_margin(width))
    scale = pixels / (hi - lo).max()
    offset = (side - 1) / 2 - (hi + lo) * (scale / 2)
    masks = [replay.corpus.raster.fitted_mask([p * scale + offset for p in paths], side, width) < 128
             for paths in (a, b)]
    return masks


def deformed_paths(row, template):
    content = replay.template_to_structure(template)
    name, side, group, attempt = row['structure'][2:], *(int(row[k]) for k in ('resolution', 'group', 'jitter_attempt'))
    if attempt < 0:
        return content.paths
    try:
        result = replay.perturb_template_lengths(template, random.Random(replay.corpus.det(name, side, group, 'length')),
                                                .35, .6, 1.6, baseline=replay.topology_signature(template) if template['edges'] else None)
        if result.applied:
            content = replay.template_to_structure(result.template)
    except np.linalg.LinAlgError:
        pass
    return replay.case_paths_with_jitter(content, random.Random(replay.corpus.det(name, side, group, 'jitter', attempt)),
                                       .018, .12, .12)


def bounds(mask):
    start, stop = replay.edges.bounds(np.where(mask, 0, 255))
    return tuple(slice(int(a), int(b)) for a, b in zip(start[::-1], stop[::-1]))


def crop_and_pad(mask, box):
    tile = mask[box]
    h, w = tile.shape
    side = max(32, h, w)
    canvas = np.zeros((side, side), dtype=bool)
    y, x = (side - h) // 2, (side - w) // 2
    canvas[y:y + h, x:x + w] = tile
    return canvas


def canonical_pair(opened, filled):
    box = bounds(opened)
    h, w = opened[box].shape
    width, height = (int(32 * n / max(h, w) + .5) for n in (w, h))
    canvas = np.zeros((2, 32, 32), dtype=bool)
    x, y = (32 - width) // 2, (32 - height) // 2
    for i, mask in enumerate((opened, filled)):
        image = Image.fromarray(mask[box].astype(np.uint8) * 255)
        canvas[i, y:y + height, x:x + width] = np.asarray(image.resize((width, height), Image.Resampling.BICUBIC)) > 127
    return canvas


def collect(data, indices):
    config = json.loads((replay.corpus.TEMPLATES / 'templates.json').read_text(encoding='utf8'))
    results, counts = [], Counter()

    @lru_cache(maxsize=None)
    def source_pair(name):
        template = config[name]
        # Exactly one gap is toggled, while the other edits stay put.
        alternate = {**template, 'negatives': template['negatives'][1:]}
        canonical = replay.template_to_structure(template).paths
        a = replay.cut(canonical, template, 0., 32, 1.)
        b = replay.cut(canonical, alternate, 0., 32, 1.)
        masks = canonical_pair(*fixed_frame(a, b, 0., 32, 1.))
        return alternate, masks

    for i in indices:
        row = data['rows'][i]
        name = row['structure'][2:]
        template = config[name]
        if not template['negatives']:
            continue
        counts['explicit_cut_views'] += 1
        alternate, masks = source_pair(name)
        expected = data['target_masks'][data['name_index'][row['structure']], 0].cpu().numpy().astype(bool)
        if not np.array_equal(masks[0], expected):
            counts['template_replay_mismatch'] += 1
            continue
        if (masks[0] & ~masks[1]).any() or (masks[1] & ~masks[0]).sum() < 2:
            counts['template_delta_unusable'] += 1
            continue
        side = int(row['resolution'])
        angle, width = float(row['angle']), float(row['stroke_width_32'])
        paths = deformed_paths(row, template)
        opened = replay.cut(paths, template, angle, side, width)
        filled = replay.cut(paths, alternate, angle, side, width)
        before, after = fixed_frame(opened, filled, angle, side, width)
        box = bounds(before)
        query = crop_and_pad(before, box)
        delta = crop_and_pad(after & ~before, box)
        actual = experiment.trial.base.load_frame(row['image_path']).astype(bool)
        if not np.array_equal(query, actual):
            counts['query_replay_mismatch'] += 1
            continue
        if (before & ~after).any() or delta.sum() < 2:
            counts['input_delta_unusable'] += 1
            continue
        results.append(Pair(i, name, side, query, delta, masks))
    return results, counts


def measure(case, shared, independent, doubled):
    roi = case.query_delta
    location = distance_transform_edt(~roi)
    a, b = shared[roi], independent[roi]
    visible = shared > THRESHOLD
    return {'index': case.index, 'name': case.name, 'resolution': case.resolution,
            'reference_pixels': int(roi.sum()), 'template_pixels': int((case.templates[1] & ~case.templates[0]).sum()),
            'shared_mean_at_edit': float(a.mean()), 'independent_mean_at_edit': float(b.mean()),
            'shared_pixel_fraction_at_edit': float((a > THRESHOLD).mean()),
            'independent_pixel_fraction_at_edit': float((b > THRESHOLD).mean()),
            'shared_visible_at_edit': bool((a > THRESHOLD).any()),
            'independent_visible_at_edit': bool((b > THRESHOLD).any()),
            'shared_visible_anywhere': bool(visible.any()),
            'supersampled_shared_visible_anywhere': bool((doubled > THRESHOLD).any()),
            'shared_nearest_distance_px': float(location[visible].min()) if visible.any() else None}


@torch.inference_mode()
def evaluate(model, cases, device):
    model.eval()
    by_size = defaultdict(list)
    for case in cases:
        by_size[case.query.shape[0]].append(case)
    result = []
    for side, candidates in by_size.items():
        for i in range(0, len(candidates), 16):
            group = candidates[i:i + 16]
            query = torch.tensor(np.stack([c.query for c in group]), device=device, dtype=torch.float32)[:, None]
            masks = torch.tensor(np.stack([c.templates for c in group]), device=device, dtype=torch.float32)[:, :, None]
            templates = tuple(t.unflatten(0, (-1, 2)) for t in model.template_state(masks.flatten(0, 1)))
            projected, coarse, local = model.compare(model.encode_query(query), templates, 1.)
            independent = (projected[:, 1, 0] - projected[:, 0, 0]).cpu().numpy()
            difference = masks[:, 1] - masks[:, 0]
            direct = []
            for n in (side, 2 * side):
                grid = original.base.unit_grid(n, n, len(group), device)
                grid = original.compose(coarse[:, 0], local[:, 0], grid, inverse=True)
                direct.append(F.grid_sample(difference, grid, align_corners=False)[:, 0].cpu().numpy())
            result.extend(measure(case, shared, diff, doubled) for case, shared, diff, doubled in
                          zip(group, direct[0], independent, direct[1]))
    return result


def summary(rows):
    metrics = ('shared_mean_at_edit', 'independent_mean_at_edit', 'shared_pixel_fraction_at_edit',
               'independent_pixel_fraction_at_edit', 'shared_visible_anywhere', 'shared_visible_at_edit',
               'independent_visible_at_edit', 'supersampled_shared_visible_anywhere')

    def reduce(group):
        offsets = [r['shared_nearest_distance_px'] for r in group if r['shared_nearest_distance_px'] is not None]
        return {'cases': len(group), **{key: float(np.mean([r[key] for r in group])) for key in metrics},
                'median_shared_offset_px': float(np.median(offsets)) if offsets else None}

    return {'all': reduce(rows), 'by_resolution': {str(side): reduce(group) for side in (16, 24, 32, 48)
                                                  if (group := [r for r in rows if r['resolution'] == side])}}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    device, base, _, model, _ = experiment.trial.prepare()
    data, indices = reference.evaluation.bank_data(base, device)
    verified = [i for i in indices if reference.verified(data['rows'][i])]
    if len(verified) != 544:
        raise ValueError('The verified validation cohort changed')
    cases, exclusions = collect(data, verified)
    if not cases:
        raise ValueError('No edit pairs could be replayed and verified')
    print(json.dumps({'paired': len(cases), 'exclusions': exclusions}), flush=True)
    result = {}
    for name, path in [('control', experiment.views.OUT / 'MORE_VIEWS.pt'), ('edit_warp', experiment.OUT / 'EDIT_WARP.pt')]:
        model.load_state_dict(torch.load(path, map_location='cpu', weights_only=True)['model'])
        rows = evaluate(model, cases, device)
        result[name] = {'summary': summary(rows), 'cases': rows}
        print(name, json.dumps(result[name]['summary']), flush=True)
    (OUT / 'RESULTS.json').write_text(json.dumps({'threshold': THRESHOLD, 'eligibility': dict(exclusions),
                                              'models': result}, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
