"""Measure matched edges independently of foreground overlap and replay game cases."""

import json

import numpy as np
import torch
import torch.nn.functional as F

import audit_bq_warp_false_positives as audit_fp
import eval_bq_fp_refiner as fp_eval
import eval_bq_velocity_field as standard
import probe_bq_velocity_field as probe
import topo_bq_tran_reconstruct as rec
import train_bq_edge_refiner as trial
import train_bq_fp_refiner as fp
import train_bq_rigid_local_refiner as rigid


def indices(data, seed):
    rng = np.random.default_rng(seed + 731)
    selection_rng = np.random.default_rng(seed)
    excluded = {int(i) for name in sorted(data['split']['val'])
                for i in selection_rng.choice(data['groups'][name], 4, replace=False)}
    return [int(i) for name in sorted(data['split']['val']) for side in (16, 24, 32, 48)
            for i in rng.choice([i for i in data['groups'][name] if i not in excluded
                                 and int(data['rows'][i]['resolution']) == side], 4, replace=False)]


def distance_to_segments(points, starts, ends):
    difference = points.unsqueeze(-2) - starts.unsqueeze(-3)
    vectors = (ends - starts).unsqueeze(-3)
    fraction = (difference * vectors).sum(-1) / vectors.square().sum(-1).clamp_min(1e-12)
    return (difference - fraction.clamp(0, 1).unsqueeze(-1) * vectors).norm(dim=-1)


def correspondence(predicted, query, valid, side):
    predicted = predicted * (side / 2)
    query = query * (side / 2)
    difference = (predicted - query).norm(dim=-1)
    starts, ends = query[:, :, :-1], query[:, :, 1:]
    own = distance_to_segments(predicted, starts, ends).amin(-1)
    # Restrict the pairwise comparison to this batch's actual edges.
    valid_count = valid.sum(1)
    width = int(valid_count.max())
    near = distance_to_segments(predicted[:, :width].flatten(1, 2), starts[:, :width].flatten(1, 2),
                                ends[:, :width].flatten(1, 2))
    near = near.masked_fill(~valid[:, :width].repeat_interleave(starts.shape[-2], dim=1)[:, None], torch.inf)
    near = near.amin(-1).reshape(len(query), width, -1)
    wrong = torch.zeros_like(own, dtype=torch.bool)
    wrong[:, :width] = (near <= 1) & (own[:, :width] > 2)
    return {'corresponding_point_px': difference.mean(-1), 'same_edge_px': own.mean(-1),
            'endpoints_px': (difference[..., 0] + difference[..., -1]) / 2,
            'mapped_span_over_actual': span(predicted) / span(query).clamp_min(1e-6),
            'wrong_edge_points': wrong.sum(-1)}


def span(points):
    return torch.diff(points, dim=-2).norm(dim=-1).sum(-1)


def evaluate_strokes(models, data, labels, selected, device):
    items = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in selected]
    cases, strokes = [], []
    for side, part in rigid.prior.sweep.cap.batching.split_batches(data, items):
        query, _, template, _ = rec.make_batch(data, part, device)
        params = models['initial'].coarse.field_parameters(query, template)
        grid = rec.field.field_points(params, rec.base.unit_grid(32, 32, len(part), device))
        coarse = F.grid_sample(query, grid, align_corners=False)
        target_points, query_points, mask = labels.batch(part)
        fields = {name: model.details(query, template, params, coarse) for name, model in models.items()}
        raster = audit_fp.stage_metrics([d['output'] for d in fields.values()], template, stages=tuple(fields))
        stats = {name: {k: v.cpu().numpy() for k, v in correspondence(trial.sample(d['forward'], target_points),
                                                                    query_points, mask, side).items()}
                 for name, d in fields.items()}
        length = span(query_points)
        ratio = length / span(target_points).clamp_min(1e-6)
        ratio = (ratio / ratio.masked_fill(~mask, torch.nan).nanmedian(1).values[:, None].clamp_min(1e-6)).cpu().numpy()
        native_length = (length * side / 2).cpu().numpy()
        counts = mask.sum(1).cpu().tolist()
        raster = {s: {k: v.cpu() for k, v in values.items()} for s, values in raster.items()}
        for batch_index, (case_index, _) in enumerate(part):
            meta = data['rows'][case_index]
            keys = {key: meta[key] for key in ('structure', 'resolution', 'angle', 'source_case', 'stroke_width_32')}
            keys['case'] = meta['image_path']
            cases.append({**keys, **audit_fp.evaluation.flatten(raster, batch_index)})
            for edge_index in range(counts[batch_index]):
                strokes.append({**keys, 'edge': edge_index, 'relative_length': float(ratio[batch_index, edge_index]),
                                'native_length_px': float(native_length[batch_index, edge_index]),
                                **{f'{name}_{key}': float(values[batch_index, edge_index])
                                   for name, results in stats.items() for key, values in results.items()}})
    return strokes, cases


def summarize(strokes, models):
    results = {'edge_count': len(strokes), 'points_per_edge': trial.labels.POINTS}
    for name in models:
        results[name] = {key: float(np.mean([r[f'{name}_{key}'] for r in strokes])) for key in
                         ('corresponding_point_px', 'same_edge_px', 'endpoints_px')}
        results[name]['median_mapped_span_over_actual'] = float(np.median([r[f'{name}_mapped_span_over_actual'] for r in strokes]))
        results[name]['wrong_edge_points_pct'] = 100 * sum(r[f'{name}_wrong_edge_points'] for r in strokes) / (len(strokes) * trial.labels.POINTS)
    return results


def load_models(device):
    models = fp_eval.load_models(device)
    for arm, weight in trial.WEIGHTS.items():
        new = fp.build(128).to(device).eval()
        state = torch.load(trial.OUT / arm / 'LAST.pt', map_location='cpu', weights_only=False)
        if state['step'] != fp.STEPS or state['config']['edge_loss_weight'] != weight:
            raise ValueError(f'edge arm does not match the expected final step and weight: {arm}')
        new.load_state_dict(state['model'], strict=True)
        for part in ('coarse', 'angle_head'):
            original = getattr(models['initial'], part).state_dict()
            if any(not torch.equal(value, original[key]) for key, value in getattr(new, part).state_dict().items()):
                raise ValueError(f'frozen module changed: {arm} {part}')
        models[arm] = new
    return models


def main():
    torch.set_num_threads(1)
    rigid.shared.configure()
    device = torch.device('cuda')
    models = load_models(device)
    sweep = rigid.prior.sweep
    sweep.install_cache()
    data, audit = sweep.cap.load_s200(device)
    edge_labels = trial.EdgeLabels(data, audit, device)
    selected = indices(data, sweep.cap.SEED)
    with torch.inference_mode():
        strokes, cases = evaluate_strokes(models, data, edge_labels, selected, device)
        postrule_cases = fp_eval.heldout(models, device)
        game, pictures = fp_eval.from_game(models, device)
        audit_fp.preview(game, pictures, labels=('Input', 'Initial', 'Control', 'FP budget', 'FP with guard',
                                                 'Edges (0.4)', 'Edges (0.1)', 'Template'),
                         output=trial.OUT / 'GAME_EDGE_OVERLAY.png')
    groups = {'all': strokes, 'shortened': [row for row in strokes if row['relative_length'] <= .70],
              'shortened_under_3px': [row for row in strokes if row['relative_length'] <= .70 and row['native_length_px'] < 3]}
    raster_groups = {width: [] for width in ('1–1.5', '1.5–2', '2–2.5', '2.5–3')}
    for row in cases:
        index = min(3, int(2 * (float(row['stroke_width_32']) - 1)))
        raster_groups[tuple(raster_groups)[index]].append(row)
    report = {'s200_heldout_cases': len(selected), 'correspondence': {key: summarize(rows, models) for key, rows in groups.items()},
              'by_resolution': {str(side): summarize([row for row in strokes if int(row['resolution']) == side], models)
                                for side in (16, 24, 32, 48)},
              's200_raster': audit_fp.summarize(cases, stages=tuple(models)),
              's200_raster_by_input_width': {name: audit_fp.summarize(rows, stages=tuple(models))
                                            for name, rows in raster_groups.items()},
              'postrule_raster': fp_eval.result_summary(postrule_cases, stages=tuple(models)), 'game': game}
    probe.write_csv(trial.OUT / 'S200_HELDOUT_STROKES.csv', strokes)
    probe.write_csv(trial.OUT / 'S200_HELDOUT_RASTERS.csv', cases)
    path = trial.OUT / 'COMPARISON.json'
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report['correspondence']['all']), flush=True)
    report['frozen_main_ranking'] = standard.ranking({name: models[name] for name in trial.WEIGHTS}, device,
                                                    make_aligner=fp_eval.make_aligner, out=trial.OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
