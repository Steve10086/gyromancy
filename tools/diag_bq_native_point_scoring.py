"""Score unchanged ink directly in native coordinates under a similarity pose."""

import json
import time
from functools import lru_cache

import numpy as np
import torch
from scipy.spatial import cKDTree

import train_bq_shared_query_warp as shared
from s200_glyph_topology import zhang_suen
from train_bq_point_match_and_bound_warp import fitted_similarity


original, trial, graph, oracle = shared.original, shared.trial, shared.graph, shared.oracle
OUT = shared.OUT.parent / 'bq_native_point_scoring'
SETTINGS = ('raster_ink', 'raster_skeleton', 'liquid_pose_ink', 'liquid_pose_skeleton')
SIGMA = 1.25


def pixels(mask, skeleton=False):
    if skeleton:
        thin = zhang_suen(mask)
        mask = thin if thin.any() else mask
    return np.argwhere(mask)[:, ::-1].astype(np.float64) + .5


def bbox_pose(template, query, angle):
    radians = np.deg2rad(angle)
    c, s = np.cos(radians), np.sin(radians)
    rotation = np.array(((c, -s), (s, c)))
    t = template @ rotation.T
    t_min, t_max = t.min(0), t.max(0)
    q_min, q_max = query.min(0), query.max(0)
    scale = (np.ptp(query, axis=0).max() + 1.) / (np.ptp(t, axis=0).max() + 1.)
    return scale * rotation, (q_min + q_max - scale * (t_min + t_max)) / 2


def field_pose(parameters, side):
    a, b, x, y = parameters
    matrix = np.array(((a, -b), (b, a))) * side / 32
    shift = (np.array((x, y)) + 1) * side / 2 - matrix @ np.array((16., 16.))
    return matrix, shift


def read_ink(q, q_tree, t, pose):
    matrix, translation = pose
    points = t @ matrix.T + translation
    nearest_input = q_tree.query(points)[0]
    nearest_template = cKDTree(points).query(q)[0]
    support_input = np.exp(-.5 * (nearest_template / SIGMA) ** 2).mean()
    support_template = np.exp(-.5 * (nearest_input / SIGMA) ** 2).mean()
    overlap = 2 * support_input * support_template / max(support_input + support_template, 1e-8)
    return float(overlap), float(support_input), float(support_template)


@torch.inference_mode()
def evaluate(model, bank, rows, device, *, compute_field):
    names = sorted(bank['split']['val'])
    lookup = {name: i for i, name in enumerate(names)}
    ids = [bank['name_index'][n] for n in names]
    masks = bank['target_masks'][ids].float()
    template_views = trial.bank_views(model, masks) if compute_field else None
    raster = shared.graph.topology.edited.correction
    raster_bank = raster.build_raster_bank(masks)
    arrays = masks[:, 0].cpu().numpy().astype(bool)
    items = [(r['index'], [lookup[n] for n in r['candidates']]) for r in rows]
    by_index = {r['index']: r for r in rows}
    gain = float(model.log_geom_gain.exp())

    @lru_cache(maxsize=None)
    def cached_points(index, phase, skeleton):
        return pixels(np.rot90(arrays[index], -phase), skeleton=skeleton)

    result = []
    for part in original.main.post.frozen.grouped_batches(bank, items, 12):
        q = original.previous.batch_queries(bank, part, device)
        candidates = torch.tensor([group for _, group in part], device=device)
        curves = raster.raster_scores(q, raster_bank)
        evidence, angle = curves.max(-1)
        chosen_angles = angle.gather(1, candidates)
        phases = chosen_angles // raster.PER_QUARTER
        scores = evidence.gather(1, candidates).cpu().numpy() * 64
        if compute_field:
            qstate = model.encode_query(q)
            tokens, detail, _ = (level[candidates, phases] for level in template_views)
            c, r = model.predict_fields(qstate[1], qstate[2], tokens, detail)
            fields = fitted_similarity(c.flatten(0, 1), r.flatten(0, 1)).unflatten(0, c.shape[:2]).cpu().numpy()
        phases, chosen_angles = phases.cpu().numpy(), chosen_angles.cpu().numpy()
        input_masks = q[:, 0].cpu().numpy().astype(bool)
        for k, (index, group) in enumerate(part):
            old = by_index[index]
            ink, thin = pixels(input_masks[k]), pixels(input_masks[k], skeleton=True)
            ink_tree, thin_tree = cKDTree(ink), cKDTree(thin)
            rel = np.asarray(old['relations'])
            evidence = {}
            for j, template in enumerate(group):
                phase = int(phases[k, j])
                angle = (int(chosen_angles[k, j]) % raster.PER_QUARTER) * raster.ANGLE_STEP
                a = cached_points(template, phase, False)
                b = cached_points(template, phase, True)
                rigid = bbox_pose(a, ink, angle)
                methods = {'raster_ink': read_ink(ink, ink_tree, a, rigid),
                           'raster_skeleton': read_ink(thin, thin_tree, b, rigid)}
                if compute_field:
                    predicted = field_pose(fields[k, j], q.shape[-1])
                    methods.update(liquid_pose_ink=read_ink(ink, ink_tree, a, predicted),
                                   liquid_pose_skeleton=read_ink(thin, thin_tree, b, predicted))
                for name, values in methods.items():
                    evidence.setdefault(name, []).append(values)
            result.append(dict(old, raster_graph=(scores[k] + 8 * rel).tolist(),
                               evidence={name: v for name, v in evidence.items()},
                               native_scores={name: (scores[k] + 8 * rel + gain * np.asarray(v)[:, 0]).tolist()
                                              for name, v in evidence.items()}))
    return result


def summarize(rows, contrasts):
    report = {}
    for label in ('raster_graph', *[name for name in SETTINGS if name in rows[0]['native_scores']]):
        def scores(r):
            return r['raster_graph'] if label == 'raster_graph' else r['native_scores'][label]

        top = sum(r['candidates'][np.argmax(scores(r))] == r['structure'] for r in rows)
        contrast = []
        for row in rows:
            if row['index'] not in contrasts:
                continue
            true, wrong = contrasts[row['index']]
            if true not in row['candidates'] or wrong not in row['candidates']:
                continue
            a, b = (row['candidates'].index(n) for n in (true, wrong))
            score = scores(row)
            contrast.append(score[a] - score[b])
        report[label] = {'top1': top, 'cases': len(rows), 'compared_pairs': len(contrast),
                         'positives_above_old_rival': sum(v > 0 for v in contrast),
                         'median_pair_margin': float(np.median(contrast)) if contrast else None}
    return report


def main():
    begin = time.monotonic()
    OUT.mkdir(exist_ok=True)
    device, base, _, model, _ = trial.prepare()
    model.load_state_dict(torch.load(shared.baseline.SOURCE, map_location='cpu', weights_only=True)['model'])
    bank, paired, landmarks = shared.baseline.eval_bank(base, device)
    contrasts = {r['index']: (r['truth'], r['rival']) for r in landmarks}
    path = shared.OUT / 'matched120'
    groups, summary = {}, {}
    for condition in ('full', 'jitter'):
        recorded = oracle.read(path / f'{condition.upper()}_ROWS.json')
        for shortlist, key in [('fixed_shortlist', 'initial'), ('raster_shortlist', 'raster_only')]:
            names = f'{condition}_{shortlist}'
            use_field = shortlist == 'fixed_shortlist'
            rows = evaluate(model, bank, recorded[shortlist][key], device, compute_field=use_field)
            groups[names] = rows
            summary[names] = summarize(rows, contrasts)
            if condition == 'full':
                subset = set(paired['full'])
                summary[f'paired_{names}'] = summarize([r for r in rows if r['index'] in subset], contrasts)
            print(json.dumps({'condition': names, 'results': summary[names]}), flush=True)
    assert summary['full_raster_shortlist']['raster_graph']['top1'] == 221
    assert summary['jitter_raster_shortlist']['raster_graph']['top1'] == 236
    result = {'sigma_px': SIGMA, 'bq_gain': float(model.log_geom_gain.exp()), 'summary': summary,
              'seconds': round(time.monotonic() - begin, 1)}
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    (OUT / 'ROWS.json').write_text(json.dumps(groups), encoding='utf-8')


if __name__ == '__main__':
    main()
