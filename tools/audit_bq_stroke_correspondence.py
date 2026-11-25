"""Compare pixel overlap with homologous stroke alignment for the trained refiner."""

from collections import Counter
import json
import random

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image
from scipy import ndimage

import audit_bq_refiner_distortion as distortion
import eval_bq_rigid_local_refiner as evaluation
import probe_bq_velocity_field as probe
import topo_bq_sync_pretrain_corpus as generator
import topo_bq_sync_pretrain_corpus_symbolic as symbolic
import topo_bq_tran_reconstruct as rec
import train_bq_rigid_local_refiner as trial
from topo_synthetic_generator import fit_paths
from topo_vector_template import _stroke_margin, stroke_pixel_width


def star_regions(old, new, device):
    """Separate cavity-to-cavity lines from template strokes facing the exterior."""
    aligner = distortion.CaptureWarp().to(device)
    aligner.field = new.coarse
    results = []
    for info in sorted((probe.post.ROOT / 'run/debug/gyromancy/bq-liquid').glob('*/info.txt')):
        meta = dict(line.split('=', 1) for line in info.read_text(encoding='utf8').splitlines() if '=' in line)
        symbol = meta.get('matched_template', '')
        if symbol.split(':')[-1] != 'star' or meta.get('mainline') != 'star':
            continue
        query = probe.read_mask(info.parent / 'input.png', device)
        template = probe.read_mask(info.parent / 'template.png', device)
        aligner.cache_templates(template)
        coarse, _ = aligner.align(query, aligner.query_tokens(query), torch.zeros((1, 1), device=device, dtype=torch.long))
        params, direction = aligner.chosen
        _, images = evaluation.evaluate_pair(old, new, query, template, params, coarse, direction)
        target = template[0, 0].cpu().numpy() >= 0.5
        adjacency = ndimage.generate_binary_structure(2, 1)
        outside = ~ndimage.binary_fill_holes(np.pad(target, 1), structure=adjacency)
        boundary = ndimage.binary_dilation(outside, structure=adjacency)[1:-1, 1:-1] & target
        interior = target & ~boundary
        results.append(dict(case=info.parent.name, stages={}))
        for stage, image in zip(('coarse', 'old_local', 'rigid', 'rigid_local'), images[1:5]):
            mask = image[0, 0].cpu().numpy() >= 0.5
            distance = ndimage.distance_transform_edt(~mask)
            results[-1]['stages'][stage] = {k: {'points': int(region.sum()), 'covered_within_1px': float((distance[region] <= 1).mean()),
                                               'mean_distance_px': float(distance[region].mean())}
                                            for k, region in (('exterior_facing', boundary), ('interior', interior))}
    return results


def original_paths(row, stored):
    name, res, group = row['structure'], int(row['resolution']), int(row['group'])
    structure, template, canonical, snap = generator.load_structure(name)
    baseline = generator.topology_signature(template) if template is not None and template['edges'] else None
    content, _, _, _ = generator.sample_deformation(name, structure, template, baseline, res, group, Counter())
    seed = generator.deterministic(name, res, group, 'jitter', int(row['jitter_attempt']))
    rng = random.Random(seed)
    if template is None:
        raw = generator.case_paths_v2(structure, rng)
        paths = generator.linked_paths(structure, raw, scales=content, snap=snap)
    else:
        paths = generator.case_paths_with_jitter(content, rng, .018, .12, .12)
    angle, width = float(row['angle']), float(row['stroke_width_32'])
    if np.array_equal(generator.raster.render(paths, angle, res, width)[0], stored):
        return canonical, paths, False
    if np.array_equal(generator.raster.render(canonical, angle, res, width)[0], stored):
        return canonical, canonical, True
    raise ValueError(f'geometry replay mismatch for {row["image_path"]}')


def rasterize_fitted(paths, side, width):
    """Calculate uncropped raster bounds from replayed continuous coordinates."""
    positions = np.indices((side, side), dtype=np.float64)[::-1].reshape(2, -1).T + 0.5
    edges = np.concatenate([np.stack((p[:-1], p[1:]), axis=1) for p in map(np.asarray, paths)])
    start, end = edges.transpose(1, 0, 2)
    vec = end - start
    relative = positions[:, None] - start
    fraction = ((relative * vec).sum(2) / np.maximum(1e-12, (vec * vec).sum(1))).clip(0, 1)
    distance = np.sqrt(((relative - fraction[..., None] * vec) ** 2).sum(2).min(1))
    return (np.float32(width / 2 + .5 - distance) >= .5).reshape(side, side)


def fit_normalized(paths, original_mask, angle, side, width, *, template):
    width_px = stroke_pixel_width(width, side)
    fitted = fit_paths(paths, angle, side, _stroke_margin(width_px))
    if template:
        mask = original_mask < 128
    else:
        mask = rasterize_fitted(fitted, side, width_px)
    y, x = np.where(mask)
    bounds = np.array((x.min(), y.min())), np.array((x.max() + 1, y.max() + 1))
    start, end = bounds
    if not template:
        crop = mask[start[1]:end[1], start[0]:end[0]]
        if not np.array_equal(crop, original_mask < 128):
            raise ValueError('full raster replay does not match stored query crop')
    size = end - start
    canvas = 32 if template else max(32, *size)
    resized = np.floor(size * (32 / size.max()) + .5).clip(1, 32) if template else size
    padding = (canvas - resized) // 2
    return [2 * ((np.asarray(p) - start) * (resized / size) + padding) / canvas - 1 for p in fitted]


def length_and_landmarks(path):
    lengths = np.r_[0., np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))]
    positions = lengths[-1] * np.array((.2, .4, .6, .8))
    samples = np.stack([np.interp(positions, lengths, path[:, axis]) for axis in (0, 1)], axis=1)
    return lengths[-1], samples


def path_distance(points, path):
    start, end = path[:-1], path[1:]
    delta, vec = points[:, None] - start, end - start
    fraction = np.clip((delta * vec).sum(2) / np.maximum(1e-12, (vec * vec).sum(1)), 0, 1)
    return np.linalg.norm(delta - fraction[..., None] * vec, axis=2).min(1)


def selected_indices(data):
    rng = np.random.default_rng(56139)
    chosen = []
    for family in ('b', 'sy'):
        names = [name for name in sorted(data['split']['val']) if name.startswith(family)]
        for name in rng.choice(names, size=12, replace=False):
            for resolution in (32, 48):
                candidates = [i for i in data['groups'][name] if int(data['rows'][i]['resolution']) == resolution]
                chosen.append(int(rng.choice(candidates)))
    return chosen


def low_resolution_shortening_indices(data):
    chosen = []
    for family in ('b', 'sy'):
        names = [name for name in sorted(data['split']['val']) if name.startswith(family)]
        for resolution in (16, 24):
            candidates = [i for name in names for i in data['groups'][name]
                          if int(data['rows'][i]['resolution']) == resolution and data['rows'][i]['length_ratios']]

            def score(i):
                row = data['rows'][i]
                ratios = [float(x) for x in row['length_ratios'].split(',')]
                return (int(row['length_fallback']), min(ratios), -max(ratios), i)

            selected_structures = set()
            for i in sorted(candidates, key=score):
                name = data['rows'][i]['structure']
                if name not in selected_structures:
                    chosen.append(i)
                    selected_structures.add(name)
                    if len(selected_structures) == 12:
                        break
    return chosen


def s200(new, device, select=selected_indices, suffix=''):
    data, _ = trial.prior.sweep.cap.load_s200(device)
    generator.init_worker()
    generator.STATE['old_data'].update(json.loads(symbolic.TEMPLATES.read_text(encoding='utf8')))
    rows, exceptions = [], []
    chosen = select(data)
    for i in chosen:
        row = data['rows'][i]
        with Image.open(data['corpus'] / row['image_path']) as f:
            stored = np.asarray(f.convert('L'))
        with Image.open(data['corpus'] / row['template_path']) as f:
            template_image = np.asarray(f.convert('L'))
        try:
            original, deformed, fallback = original_paths(row, stored)
            if len(original) != len(deformed):
                raise ValueError('path count changed')
            tpaths = fit_normalized(original, template_image, 0, 32, 1, template=True)
            qpaths = fit_normalized(deformed, stored, float(row['angle']), int(row['resolution']),
                                    float(row['stroke_width_32']), template=False)
        except ValueError as error:
            exceptions.append({'case': row['image_path'], 'reason': str(error)})
            continue
        query, _, template, _ = rec.make_batch(data, [(i, [data['name_index'][row['structure']]])], device)
        params = new.coarse.field_parameters(query, template)
        grid = rec.field.field_points(params, rec.base.unit_grid(32, 32, 1, device))
        output = F.grid_sample(query, grid, align_corners=False)
        detail = new.details(query, template, params, output)
        measured = [(length_and_landmarks(t), length_and_landmarks(q)) for t, q in zip(tpaths, qpaths)]
        ratios = [q[0] / t[0] for t, q in measured if t[0] > 1e-4 and q[0] > 1e-4]
        if not ratios:
            continue
        relative_scale = np.median(ratios)
        for stroke, ((tlen, points), (qlen, homologous_points)) in enumerate(measured):
            if tlen < 0.125 or qlen < 0.04:
                continue
            node = torch.from_numpy(points).float().to(device)[None, None]
            metrics = {'case': row['image_path'], 'structure': row['structure'], 'stroke': stroke,
                       'resolution': int(row['resolution']), 'relative_length': float(qlen / tlen / relative_scale),
                       'input_length_native_px': qlen * query.shape[-1] / 2, 'canonical_fallback': fallback}
            for stage, maps in (('coarse', grid), ('rigid_local', detail['forward'])):
                predicted = F.grid_sample(maps.movedim(-1, 1), node, padding_mode='border', align_corners=False)
                predicted = predicted[0, :, 0].T.cpu().numpy()
                target_span = np.linalg.norm(np.diff(homologous_points, axis=0), axis=1).sum()
                predicted_span = np.linalg.norm(np.diff(predicted, axis=0), axis=1).sum()
                all_distances = np.stack([path_distance(predicted, path) for path in qpaths]) * 16
                homologous, closest = all_distances[stroke], all_distances.min(0)
                metrics[f'{stage}_homologous_mean_px'] = float(homologous.mean())
                metrics[f'{stage}_any_stroke_mean_px'] = float(closest.mean())
                metrics[f'{stage}_corresponding_point_mean_px'] = float(np.linalg.norm(predicted - homologous_points, axis=1).mean() * 16)
                metrics[f'{stage}_mapped_span_over_actual'] = float(predicted_span / max(1e-6, target_span))
                metrics[f'{stage}_points_close_to_wrong_not_homologous'] = int(((closest <= 1) & (homologous > 2)).sum())
            rows.append(metrics)
    probe.write_csv(trial.OUT / f'STROKE_CORRESPONDENCE_CASES{suffix}.csv', rows)
    groups = {'shortened': [row for row in rows if row['relative_length'] <= .70],
              'shortened_under_3px': [row for row in rows if row['relative_length'] <= .70 and row['input_length_native_px'] < 3],
              'other': [row for row in rows if row['relative_length'] > .70]}
    overview = {}
    for label, group in groups.items():
        averages = {'strokes': len(group), 'points': 4 * len(group)}
        for stage in ('coarse', 'rigid_local'):
            for key in ('homologous_mean_px', 'any_stroke_mean_px', 'corresponding_point_mean_px'):
                averages[f'{stage}_{key}'] = float(np.mean([r[f'{stage}_{key}'] for r in group])) if group else None
            averages[f'{stage}_mapped_span_over_actual_median'] = (
                float(np.median([r[f'{stage}_mapped_span_over_actual'] for r in group])) if group else None)
            key = f'{stage}_points_close_to_wrong_not_homologous'
            averages[key] = sum(row[key] for row in group)
        overview[label] = averages
    return {'requested_cases': len(chosen), 'verified_cases': len(chosen) - len(exceptions),
            'excluded': exceptions, 'groups': overview}


def main():
    torch.set_num_threads(1)
    trial.shared.configure()
    device = torch.device('cuda')
    old, new = evaluation.load_models(device)
    with torch.inference_mode():
        result = {'star': star_regions(old, new, device), 's200': s200(new, device),
                  's200_targeted_low_resolution': s200(new, device, low_resolution_shortening_indices, '_LOW_RES')}
    (trial.OUT / 'STROKE_CORRESPONDENCE_AUDIT.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    main()
