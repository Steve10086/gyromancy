#!/usr/bin/env python3
"""Check corner and connection evidence with the frozen integrated S200 matcher."""

from collections import defaultdict
import csv
from dataclasses import dataclass
import json

import numpy as np
from PIL import Image, ImageDraw
import torch
from torch.nn import functional as F

import audit_bq_quadrant_warp_effect as warp
import bq_same_outline_corpus as outline
from topo_pm45_aspect_preserved import resize32_aspect


trial, original = warp.trial, warp.original
correction = warp.audit.correction
OUT = warp.OUT / 'controlled_shape'
RESOLUTIONS = (16, 24, 32, 48)
SEED = 78133
SHAPE_FAMILIES = 24
VIEWS_PER_RESOLUTION = 3
MODES = ('shared_pose', 'fitted_similarity', 'given_quarter_liquid', 'automatic_liquid')


@dataclass
class Case:
    group: str
    family: str
    sample: str
    variant: int
    resolution: int
    angle: float
    query: np.ndarray
    common: np.ndarray | None = None


def ink_gap(a, b):
    one, two = int(a.sum()), int(b.sum())
    return abs(one - two) / max(1., (one + two) / 2.)


def extent(mask):
    ys, xs = np.where(mask)
    return np.array([np.ptp(xs) + 1, np.ptp(ys) + 1])


def rendered_pair(paths, resolution, angle, target, canonical=False):
    options = []
    for drawing in paths:
        group = {}
        for width in np.linspace(.95, 3.85, 30):
            image = outline.raster.full_raster(drawing, angle, resolution, float(width))[1] < 128
            mask = resize32_aspect(image) if canonical else trial.base.native_square(image)
            key = (int(mask.sum()), *extent(mask))
            group.setdefault(key, (mask, key[0], extent(mask)))
        options.append(list(group.values()))
    candidates = []
    for a, ma, ba in options[0]:
        for b, mb, bb in options[1]:
            delta = np.abs(ba - bb).max()
            mean = (ma + mb) / 2.
            if delta <= 2 and abs(ma - mb) <= max(2, .065 * mean):
                loss = abs(mean - target) / target + 1.5 * abs(ma - mb) / max(1, mean) + .015 * delta
                candidates.append((loss, a, b))
    if not candidates:
        return None
    _, a, b = min(candidates, key=lambda row: row[0])
    return a, b


def frame_paths(rng):
    theta = np.linspace(0, 2 * np.pi, 161)
    x, y = np.cos(theta), np.sin(theta)
    power = rng.uniform(7., 15.)
    ratio = rng.uniform(.87, 1.13, 2)
    shift = rng.uniform(-.1, .1, 2)
    anchor = np.array([[-.49, -.28], [-.18, -.26], [-.12, -.02]]) + shift
    circle = np.stack((x, y), axis=-1) * ratio
    squircle = np.stack((np.sign(x) * abs(x) ** (2. / power),
                         np.sign(y) * abs(y) ** (2. / power)), -1) * ratio
    return ([squircle, anchor], [circle, anchor])


def frames(seed=SEED, families=SHAPE_FAMILIES, views=VIEWS_PER_RESOLUTION):
    rng = np.random.default_rng(seed)
    templates, cases = {}, []
    for index in range(families):
        name = f'frame_{index:03d}'
        paths = frame_paths(rng)
        density = rng.uniform(.185, .265)
        reference = rendered_pair(paths, 32, 0., density * 1024, canonical=True)
        if reference is None:
            raise RuntimeError(f'Could not balance canonical ink for {name}')
        templates[name] = (*reference, None)
        for side in RESOLUTIONS:
            for view in range(views):
                for attempt in range(24):
                    quadrant = (index + view + RESOLUTIONS.index(side)) % 4
                    angle = float(quadrant * 90 + rng.uniform(0., 90.))
                    scale = np.diag(rng.uniform(.94, 1.06, 2))
                    phase = rng.uniform(-np.pi, np.pi, 2)
                    amplitude = rng.uniform(.0, .055, 2)
                    query_paths = [[p @ scale + amplitude * np.sin(2 * p[:, ::-1] + phase) for p in shape]
                                   for shape in paths]
                    pair = rendered_pair(query_paths, side, angle, density * (side - 3) ** 2)
                    if pair is not None:
                        break
                if pair is None:
                    raise RuntimeError(f'Could not balance native ink for {name} {side} {view}')
                key = f'{name}_{side}_{view}'
                cases.extend(Case('corners', name, key, label, side, angle, mask) for label, mask in enumerate(pair))
    return templates, cases


def connections(split='test'):
    records = json.loads((outline.CORPUS / 'templates.json').read_text(encoding='utf-8'))
    available = {}
    for record in records:
        if record['split'] == split:
            source = trial.base.load_frame(str(outline.CORPUS / record['path']))
            available[record['family'], record['variant']] = resize32_aspect(source)
    templates = {}
    for family in sorted({name for name, _ in available}):
        masks = tuple(available[family, v] for v in ('a', 'b', 'common'))
        if not outline.matched_outline(tuple(m > 0 for m in masks)):
            raise ValueError(f'Preprocessing changed the common template outline for {family}')
        templates[family] = masks
    with (outline.CORPUS / 'manifest.tsv').open(newline='', encoding='utf-8') as f:
        records = [r for r in csv.DictReader(f, delimiter='\t') if r['split'] == split]
    masks = {r['image_path']: trial.base.load_frame(str(outline.CORPUS / r['image_path'])) for r in records}
    common = {r['source_case']: masks[r['image_path']] for r in records if r['variant'] == 'missing'}
    cases = []
    for row in records:
        query = masks[row['image_path']]
        shell = common[row['source_case']]
        if query.shape != shell.shape or np.any(shell & ~query.astype(bool)):
            raise ValueError(f'Unmatched input outline: {row["image_path"]}')
        cases.append(Case('connections', row['family'], row['source_case'], ('a', 'b', 'missing').index(row['variant']),
                          int(row['resolution']), float(row['angle']), query, shell))
    return templates, cases


def support_box(points, mask):
    use = mask.flatten(1).bool()[..., None]
    lo = points.masked_fill(~use, torch.inf).amin(1)
    hi = points.masked_fill(~use, -torch.inf).amax(1)
    return (lo + hi) / 2, hi - lo


def shared_similarity(query, template_masks, payload, angle, variant):
    """Oracle angle and one position/scale, shared by both candidates."""
    batch, _, height, width = query.shape
    theta = angle.deg2rad()[:, None]
    c, s = theta.cos(), theta.sin()
    origin = trial.base.unit_grid(32, 32, batch, query.device).flatten(1, 2)
    x, y = origin.unbind(-1)
    rotated = torch.stack((c * x - s * y, s * x + c * y), -1)
    ids = torch.arange(batch, device=query.device)
    template_center, template_span = support_box(rotated, template_masks[ids, variant.clamp(max=1)])
    grid = trial.base.unit_grid(height, width, batch, query.device).flatten(1, 2)
    query_center, query_span = support_box(grid, query)
    scale = query_span.amax(-1) / template_span.amax(-1).clamp_min(1e-4)
    shifted = (grid - query_center[:, None]) / scale[:, None, None] + template_center[:, None]
    x, y = shifted.unbind(-1)
    inverse = torch.stack((c * x + s * y, c * y - s * x), -1).unflatten(1, (height, width))
    aligned = F.grid_sample(payload.flatten(0, 1).float(), inverse.repeat_interleave(2, dim=0), align_corners=False)
    return aligned.unflatten(0, (batch, 2))


def select_views(cache, ids, phase):
    return [level[ids, phase] for level in cache]


def margins(values, variants):
    return torch.where(variants == 1, values[:, 1] - values[:, 0], values[:, 0] - values[:, 1])


@torch.inference_mode()
def run_cases(model, cases, templates, device):
    names = {name: i for i, name in enumerate(sorted(templates))}
    masks = torch.tensor(np.stack([np.stack(templates[name][:2]) for name in sorted(names)]), device=device).float()
    marks = np.stack([np.zeros_like(templates[name][0]) if templates[name][2] is None else templates[name][2]
                      for name in sorted(names)])
    new_ink = (masks - torch.tensor(marks, device=device)[:, None]).clamp_min(0)
    for name in names:
        if templates[name][2] is None:
            new_ink[names[name]].zero_()
    masks, new_ink = [v.flatten(0, 1)[:, None] for v in (masks, new_ink)]
    cache = trial.bank_views(model, masks)
    markings = torch.stack([new_ink.rot90(-q, (-2, -1)) for q in range(4)], 1)
    cache[2] = torch.cat((cache[2], markings), 2)
    raster = correction.build_raster_bank(masks)
    groups = defaultdict(list)
    for sample in cases:
        groups[sample.query.shape].append(sample)
    rows = []
    for samples in groups.values():
        for start in range(0, len(samples), 32):
            portion = samples[start:start + 32]
            variant = torch.tensor([s.variant for s in portion], device=device)
            angle = torch.tensor([s.angle for s in portion], device=device)
            base = 2 * torch.tensor([names[s.family] for s in portion], device=device)
            ids = base[:, None] + torch.arange(2, device=device)[None, :]
            query = torch.tensor(np.stack([s.query for s in portion]), device=device).float()[:, None]
            disputed = torch.tensor(np.stack([np.zeros_like(s.query) if s.common is None else (s.query & ~s.common.astype(bool))
                                             for s in portion]), device=device).float()[:, None]
            state = model.encode_query(query)
            evidence = correction.raster_scores(query, raster[ids])
            prior = evidence.amax(-1)
            automatic = correction.raster_vote(evidence)
            phase = (angle // 90).long()[:, None].expand(-1, 2)
            given = select_views(cache, ids, phase)
            full, coarse, residual = model.compare(state, given, 1.)
            similar, no_residual = warp.similarity_view(state, given, coarse, residual)
            exact = shared_similarity(query, masks[ids], cache[2][ids, 0], angle, variant)
            auto, _, auto_residual = model.compare(state, select_views(cache, ids, automatic), 1.)
            measured = {'shape_prior': margins(prior, variant),
                        'true_quarter': (automatic.gather(1, variant.clamp(max=1)[:, None]) == phase[:, :1]).flatten()}
            for mode, projected, r in zip(MODES, (exact, similar, full, auto),
                                           (no_residual, no_residual, residual, auto_residual)):
                geometry, overlap, _, _ = original.main.spatial_evidence(query, projected[:, :, 0])
                logit = model.score(query, state, projected[:, :, :-1], r)
                target, novel = disputed.flatten(1), projected[:, :, -1].flatten(2)
                connector = (2 * (target[:, None] * novel).sum(-1) /
                             (target.sum(-1, keepdim=True) + novel.sum(-1)).clamp_min(1e-6))
                scores = {'dice': geometry[:, :, 0], 'geometry': overlap, 'scorer': logit,
                          'calibrated': logit + warp.audit.OLD_WEIGHT * prior, 'connector_dice': connector}
                measured.update({f'{mode}_{key}': margins(val, variant) for key, val in scores.items()})
            columns = {key: values.tolist() for key, values in measured.items()}
            for i, example in enumerate(portion):
                rows.append({'group': example.group, 'family': example.family, 'sample': example.sample,
                             'variant': example.variant, 'resolution': example.resolution, 'angle': example.angle,
                             **{key: values[i] for key, values in columns.items()}})
    return rows


def accuracy(rows, key):
    values = np.asarray([r[key] for r in rows])
    return {'correct': int((values > 1e-7).sum()), 'ties': int((abs(values) <= 1e-7).sum()),
            'mean_margin': float(values.mean())}


def report(rows):
    count = {'cases': len(rows), 'shape_prior': accuracy(rows, 'shape_prior'),
             'literal_quarter_correct': sum(r['true_quarter'] for r in rows)}
    for mode in MODES:
        count[mode] = {key: accuracy(rows, f'{mode}_{key}') for key in ('dice', 'geometry', 'scorer', 'calibrated')}
        if rows[0]['group'] == 'connections':
            count[mode]['connector_dice'] = accuracy(rows, f'{mode}_connector_dice')
    return count


def montage(templates, cases):
    width, cell_height = 475, 115
    image = Image.new('L', (width, 42 + cell_height * 8), 255)
    draw = ImageDraw.Draw(image)
    for x, label in zip((132, 217, 302, 387), ('Template A', 'Template B', 'Input A', 'Input B')):
        draw.text((x, 15), label, fill=20)
    for i, family in enumerate(['frame_000', 'frame_006', 'frame_012', 'frame_018',
                                'test_000', 'test_006', 'test_012', 'test_018']):
        similar = [c for c in cases if c.family == family and c.resolution == 32 and c.variant < 2]
        chosen = [c for c in similar if c.sample == similar[0].sample]
        draw.text((8, 60 + i * cell_height), family, fill=20)
        for x, mask in zip((132, 217, 302, 387), (*templates[family][:2], *(c.query for c in chosen))):
            tile = Image.fromarray((1 - mask.astype(np.uint8)) * 255)
            image.paste(tile.resize((75, 75), Image.Resampling.NEAREST), (x, 42 + i * cell_height))
    image.save(OUT / 'CONTROL_EXAMPLES.png')


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    device, _, provenance, model, step = trial.prepare()
    t_frame, c_frame = frames()
    t_topo, c_topo = connections()
    templates = {**t_frame, **t_topo}
    cases = c_frame + c_topo
    montage(templates, cases)
    print(json.dumps({'corner_cases': len(c_frame), 'connection_cases': len(c_topo)}), flush=True)
    rows = run_cases(model, cases, templates, device)
    warp.audit.save_csv(OUT / 'CASES.csv', rows)
    ink_inputs = [ink_gap(a.query, b.query) for a, b in zip(c_frame[::2], c_frame[1::2])]
    ink_templates = [ink_gap(a, b) for a, b, _ in t_frame.values()]
    matched = [int(np.abs(extent(a.query) - extent(b.query)).max()) for a, b in zip(c_frame[::2], c_frame[1::2])]
    result = {'checkpoint_step': step, 'manifest_sha256': provenance['manifest_sha256'],
              'controls': {'corner_families': len(t_frame), 'connection_families': len(t_topo),
                           'mean_relative_ink_gap_templates': float(np.mean(ink_templates)),
                           'max_relative_ink_gap_templates': float(np.max(ink_templates)),
                           'mean_relative_ink_gap_inputs': float(np.mean(ink_inputs)),
                           'max_relative_ink_gap_inputs': float(np.max(ink_inputs)),
                           'max_extent_gap_px_inputs': max(matched)},
              'families': {}}
    for group in ('corners', 'connections'):
        clear = [r for r in rows if r['group'] == group and r['variant'] < 2]
        result['families'][group] = {'all': report(clear),
                                     'by_resolution': {str(side): report([r for r in clear if r['resolution'] == side])
                                                       for side in RESOLUTIONS},
                                     'by_variant': {str(v): report([r for r in clear if r['variant'] == v]) for v in (0, 1)}}
    missing = [r for r in rows if r['variant'] == 2]
    result['missing_connections'] = {'cases': len(missing),
                                     'mean_abs_margin': {mode: float(np.mean([abs(r[f'{mode}_calibrated']) for r in missing]))
                                                         for mode in MODES}}
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({'controls': result['controls'], 'all': {k: v['all'] for k, v in result['families'].items()}}), flush=True)


if __name__ == '__main__':
    run()
