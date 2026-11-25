"""Separate misplaced local evidence from score aggregation on known family errors."""

import json
import time
from collections import Counter

import numpy as np
import torch
from PIL import Image
from scipy.ndimage import distance_transform_edt
from torch.nn import functional as F

import diag_bq_exact_edit_warp as exact
import eval_bq_stroke_graph_rerank as graph
import s200_edit_warp_targets as targets
import train_bq_local_connectivity as connectivity


ROOT = connectivity.OUT.parent
OUT = connectivity.OUT / 'edit_position_diagnostic'
PRIOR = ROOT / 'bq_junction_assignment'
trial, original, replay = connectivity.trial, connectivity.original, connectivity.labels
INTERVENTIONS = ('normal', 'shared_positive_predicted', 'shared_rival_predicted', 'local_edit', 'whole_pair')


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def native_coordinates(points, side):
    return (points + 1) * (side / 2)


def rotate(points, quarter):
    x, y = points.unbind(-1)
    return torch.stack(((x, y), (-y, x), (-x, -y), (y, -x))[quarter], -1)


def family_frame(points, source, target):
    source_gain, source_offset = source[:2]
    target_gain, target_offset = target[:2]
    xy = (native_coordinates(points, 32) - source_offset) / source_gain
    return ((xy * target_gain + target_offset) / 16 - 1).astype(np.float32)


def observed_labels(atlas, row, index, condition):
    name = row['structure'][2:]
    template = atlas.templates[name]
    if condition == 'jitter':
        image, anchors = connectivity.render(template, dict(row, structure=name))
        path = ROOT / 'bq_kept_factor_diag' / 'cases' / 'jitter' / 'true' / f'{index}.png'
    else:
        angle, side, width = float(row['angle']), int(row['resolution']), float(row['stroke_width_32'])
        paths = exact.deformed_paths(row, template)
        image, anchors = replay.labelled(replay.cut(paths, template, angle, side, width), angle, side, width)
        path = row['image_path']
    with Image.open(path) as saved:
        if not np.array_equal(image, np.asarray(saved.convert('L'))):
            return None
    return connectivity.native(image), anchors


def prepare_case(atlas, data, item, condition, device):
    index = item['index']
    row = data['rows'][index]
    p, n = item['structure'], item['winners']['full']
    annotated = atlas.pair(p[2:], n[2:])
    if annotated is None:
        return 'no_distinct_edit'
    case = observed_labels(atlas, row, index, condition)
    if case is None:
        return 'raster_replay_mismatch'
    image, observed = case
    slot = data['name_index'][p]
    canonical = torch.from_numpy(replay.target_labels(atlas.templates[p[2:]])).to(device)
    canonical = original.template_label_frame(data['templates'][slot:slot + 1], canonical[None])[0].cpu().numpy()
    if canonical.shape != observed.shape or len(canonical) < 1:
        return 'different_stroke_label_cardinality'
    edit, ink, changed, operations = annotated
    edit, expected = edit[changed], ink[:, changed].astype(np.float32)
    query_edit = targets.mapped_points(canonical, observed, edit).astype(np.float32)
    side = image.shape[0]
    pixels = native_coordinates(query_edit, side)
    raw = targets.sample(image, pixels)
    sign = expected[0] - expected[1]
    inside = (np.abs(query_edit) < 1).all(-1)
    support = (2 * raw - 1) * sign
    # Aggregate per edit without filtering by the model or by the expected label.
    valid = inside & np.isfinite(support)
    if valid.sum() < 2:
        return 'edit_outside_crop'
    edit, query_edit, expected, support = edit[valid], query_edit[valid], expected[:, valid], support[valid]
    # Check actual correspondence accuracy at held-out interior samples on each stroke.
    predicted = targets.mapped_points(canonical[:, ::2], observed[:, ::2], canonical[:, 1::2].reshape(-1, 2))
    landmark_errors = np.linalg.norm(predicted - observed[:, 1::2].reshape(-1, 2), axis=1) * side / 2
    return {
        'index': index, 'condition': condition, 'truth': p, 'rival': n, 'image': image,
        'edit': edit, 'query_edit': query_edit, 'expected': expected, 'metadata_support': support,
        'operations': operations, 'side': int(row['resolution']), 'canonical': canonical, 'observed': observed,
        'landmark_median_px': float(np.median(landmark_errors)),
        'landmark_p90_px': float(np.quantile(landmark_errors, .9)),
        'positive_frame': atlas.frame(p[2:]), 'negative_frame': atlas.frame(n[2:])
    }


def point_sample(masks, points):
    """Read one channel at the same input locations for every candidate."""
    grid = points.expand(len(masks), -1, -1, -1)
    return F.grid_sample(masks[:, :1], grid, align_corners=False)[:, 0, :, 0]


def edit_region(case):
    side = case['image'].shape[0]
    cells = native_coordinates(case['query_edit'], side).astype(int).clip(0, side - 1)
    centers = np.zeros((side, side), dtype=bool)
    centers[cells[:, 1], cells[:, 0]] = True
    distance = distance_transform_edt(~centers)
    # Full replacement on the edit pixels, then blend into the original warp over two pixels.
    return np.clip((3. - distance) / 2., 0., 1.).astype(np.float32)


@torch.inference_mode()
def score_cases(model, data, cases, device):
    names = sorted(data['split']['val'])
    lookup = {n: j for j, n in enumerate(names)}
    masks = data['target_masks'][[data['name_index'][name] for name in names]]
    cache = trial.bank_views(model, masks)
    scorer = graph.topology.edited
    raster_cache = scorer.correction.validation_bank(data, scorer.correction.build_raster_bank(data['target_masks']))
    choose = scorer.audit.choose_angles(raster_cache)
    snapshot = {}

    def capture(_, __, output):
        snapshot['learned'] = output.squeeze(-1)[0]

    hook = model.scorer.register_forward_hook(capture)
    rows = []
    for case in cases:
        image = case['image']
        side = image.shape[0]
        tensor = lambda arr: torch.as_tensor(arr, device=device, dtype=torch.float32)
        query = tensor(image)[None, None]
        state = model.encode_query(query)
        phase, raster = choose(query, state)
        payloads, coarses, residuals = [], [], []
        for start in range(0, len(names), 16):
            picked = phase[:, start:start + 16]
            selected = trial.select_view([v[start:start + 16] for v in cache], picked, 1)
            projection, coarse, residual = model.compare(state, selected, 1.)
            payloads.append(projection)
            coarses.append(coarse)
            residuals.append(residual)
        projected, coarse, residual = (torch.cat(parts, dim=1) for parts in (payloads, coarses, residuals))
        a, b = [lookup[case[key]] for key in ('truth', 'rival')]
        both = [a, b]
        qa, qb = phase[0, both].tolist()
        query_points = tensor(case['query_edit'])[None, :, None, :]
        truth_points = rotate(tensor(case['edit']), qa)[None, :, None, :]
        actual_points = original.compose(coarse[:, a], residual[:, a], truth_points)
        prediction_ink = point_sample(query, actual_points)[0]
        metadata_ink = point_sample(query, query_points)[0]
        sign = tensor(case['expected'][0] - case['expected'][1])
        assert torch.allclose((2 * metadata_ink - 1) * sign, tensor(case['metadata_support']), atol=2e-4)
        grid = original.base.unit_grid(side, side, 1, device)[0].cpu().numpy()
        positive_grid = targets.mapped_points(case['observed'], case['canonical'], grid.reshape(-1, 2)).reshape(side, side, 2)
        rival_grid = family_frame(positive_grid, case['positive_frame'], case['negative_frame'])
        inverse = torch.stack([rotate(tensor(positive_grid), qa), rotate(tensor(rival_grid), qb)])
        candidate_payload = torch.stack([cache[2][a, qa], cache[2][b, qb]])
        oracle_projection = F.grid_sample(candidate_payload, inverse, align_corners=False)
        shared = []
        frames = case['positive_frame'], case['negative_frame']
        for slot in range(2):
            order = (slot, 1 - slot)
            idx = both[slot]
            q0, q1 = [phase[0, both[j]].item() for j in order]
            predicted_grid = original.compose(coarse[:, idx], residual[:, idx], tensor(grid)[None], inverse=True)[0]
            unrotated = rotate(predicted_grid, -q0 % 4).cpu().numpy()
            other = rotate(tensor(family_frame(unrotated, frames[slot], frames[1 - slot])), q1)
            ordered = torch.stack((predicted_grid, other))[list(order)]
            shared_projection = F.grid_sample(candidate_payload, ordered, align_corners=False)
            assert torch.allclose(shared_projection[slot], projected[0, idx], atol=1e-5)
            shared.append(shared_projection)
        weight = tensor(edit_region(case))[None, None]
        local_projection = torch.lerp(projected[0, both], oracle_projection, weight)

        def project_metrics(pair):
            prediction = point_sample(pair, query_points)
            names_ink = (2 * metadata_ink - 1) * (prediction[0] - prediction[1])
            tracks = pair[:, 0]
            dice = (2 * (tracks * query[0]).sum((-2, -1)) /
                    (tracks.sum((-2, -1)) + query[0].sum()).clamp(min=1e-6))
            return {'signed_edit_ink': float(names_ink.mean()), 'both_positive_dice': dice.tolist()}

        result = {
            'index': case['index'], 'condition': case['condition'], 'truth': case['truth'], 'rival': case['rival'],
            'side': case['side'], 'point_count': len(case['edit']), 'operations': case['operations'],
            'metadata_support': float(((2 * metadata_ink - 1) * sign).mean()),
            'predicted_location_support': float(((2 * prediction_ink - 1) * sign).mean()),
            'median_edit_position_shift_px': float((actual_points - query_points).norm(dim=-1).median() * side / 2),
            'landmark_median_px': case['landmark_median_px'], 'landmark_p90_px': case['landmark_p90_px'],
            'phase': [qa, qb], 'interventions': {}
        }
        base_logits = None
        for kind, update in zip(INTERVENTIONS, (None, *shared, local_projection, oracle_projection)):
            work = projected
            if update is not None:
                work = projected.clone()
                work[0, both] = update
            logits = model.score(query, state, work, residual)
            calibrated = scorer.audit.old_rank(logits, raster)['calibrated_rank'][0]
            if base_logits is None:
                base_logits = calibrated
            learned = snapshot['learned']
            result['interventions'][kind] = {
                'bq_gap': float(calibrated[a] - calibrated[b]), 'learned_gap': float(learned[a] - learned[b]),
                'initial_rank': int((base_logits > base_logits[a]).sum()) + 1,
                'rank': int((calibrated > calibrated[a]).sum()) + 1,
                **project_metrics(work[0, both])
            }
        rows.append(result)
    hook.remove()
    return rows


def summarize(rows):
    def median(values):
        return round(float(np.median(values)), 4)

    out = {'cases': len(rows), 'per_mode': {}}
    if not rows:
        return out
    for key in ('metadata_support', 'predicted_location_support', 'median_edit_position_shift_px',
                'landmark_median_px', 'landmark_p90_px'):
        out[key] = median([r[key] for r in rows])
    normal = [r['interventions']['normal']['bq_gap'] for r in rows]
    out['locations_where_metadata_helps'] = sum(r['metadata_support'] > r['predicted_location_support'] + .2 for r in rows)
    for k in INTERVENTIONS:
        mode = [r['interventions'][k] for r in rows]
        gap = [r['bq_gap'] for r in mode]
        stats = {'bq_gap_positive': sum(v > 0 for v in gap), 'rank1': sum(r['rank'] == 1 for r in mode),
                 'bq_gap_median': median(gap), 'localized_evidence_median': median([r['signed_edit_ink'] for r in mode]),
                 'learned_gap_median': median([r['learned_gap'] for r in mode]),
                 'truth_dice_median': median([r['both_positive_dice'][0] for r in mode]),
                 'formerly_wrong_bq_now_beats_rival': sum(a <= 0 < b for a, b in zip(normal, gap)),
                 'observed_visibility_gap_remains_wrong': sum(r['signed_edit_ink'] > .2 and r['bq_gap'] <= 0 for r in mode)}
        if k != 'normal':
            stats['cases_where_local_evidence_improved_but_rival_remains_ahead'] = sum(
                m['signed_edit_ink'] > r['interventions']['normal']['signed_edit_ink'] + .2 and m['bq_gap'] <= 0
                for r, m in zip(rows, mode))
        if all('fixed_graph_rerank_pair_gap' in r for r in mode):
            stats['bq_with_graph_gap_positive'] = sum(r['fixed_graph_rerank_pair_gap'] > 0 for r in mode)
        out['per_mode'][k] = stats
    return out


def main():
    begin = time.monotonic()
    OUT.mkdir(exist_ok=True)
    baseline = read(PRIOR / 'ERRORS_BY_EDIT_AND_GEOMETRY.json')['cases']
    raw = {r['index']: r for r in read(PRIOR / 'CONNECTED_ROWS.json')}
    errors = [r for r in baseline if r['winners'].get('jitter') == r['structure'] and
              r['winners']['full'] != r['structure'] and r['truth_in_top8']['full']]
    pairs = [r for r in errors if r['full_error_relation'] in ('mistaken_for_child', 'mistaken_for_parent')]
    assert len(errors) == 48 and len(pairs) == 33
    device, base, _, model, _ = trial.prepare()
    data, _ = graph.reference.evaluation.bank_data(base, device)
    data['split']['val'] = sorted(n for n in data['split']['val'] if graph.canonical_topology(n)[0] == 1)
    atlas = targets.EditAtlas()
    exclusions = Counter()
    cases = []
    for item in pairs:
        prepared = [prepare_case(atlas, data, item, condition, device) for condition in ('jitter', 'full')]
        if any(isinstance(case, str) for case in prepared):
            exclusions.update(case for case in prepared if isinstance(case, str))
            continue
        cases.extend(prepared)
    print(json.dumps({'pairs': len(cases) // 2, 'excluded': dict(exclusions)}), flush=True)
    result = {'eligibility': {'original_flips_in_top8': len(errors), 'parent_child': len(pairs),
                              'cross_family_or_sibling': len(errors) - len(pairs),
                              'matched_replayed': len(cases) // 2, 'exclusion_reasons_per_view': dict(exclusions)}}
    for label, path in [('source', connectivity.SOURCE),
                        ('local_supervision', connectivity.OUT / 'matched120' / 'PAIRED_CONNECTIVITY.pt')]:
        model.load_state_dict(torch.load(path, map_location='cpu', weights_only=True)['model'])
        rows = score_cases(model, data, cases, device)
        for row in rows:
            saved = raw[row['index']]
            gap = None
            if label == 'source' and row['condition'] == 'full':
                a, b = (saved['candidates'].index(row[k]) for k in ('truth', 'rival'))
                gap = saved['scores'][a] - saved['scores'][b]
                assert abs(row['interventions']['normal']['bq_gap'] - gap) < .02, (row, gap)
            histogram = saved['histogram'][saved['candidates'].index(row['truth'])] - saved['histogram'][saved['candidates'].index(row['rival'])]
            if row['condition'] == 'full':
                for m in row['interventions'].values():
                    m['fixed_graph_rerank_pair_gap'] = m['bq_gap'] + 8 * histogram
        summary = {}
        for condition in ('jitter', 'full'):
            group = [r for r in rows if r['condition'] == condition]
            summary[condition] = {
                'all': summarize(group),
                'visible_metadata_support': summarize([r for r in group if r['metadata_support'] >= .5]),
                'by_resolution': {str(side): summarize([r for r in group if r['side'] == side]) for side in (16, 24, 32, 48)}
            }
        result[label] = {'summary': summary, 'cases': rows}
        print(json.dumps({'arm': label, 'results': {k: v['all'] for k, v in summary.items()}}), flush=True)
        (OUT / 'PROGRESS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    result['seconds'] = round(time.monotonic() - begin, 1)
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
