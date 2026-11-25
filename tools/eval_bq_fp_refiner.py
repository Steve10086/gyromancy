"""Evaluate matched FP-budget tuning on held-out samples and actual game rasters."""

import json

import numpy as np
import torch
import torch.nn.functional as F

import audit_bq_refiner_distortion as distortion
import audit_bq_warp_false_positives as audit
import eval_bq_velocity_field as standard
import probe_bq_velocity_field as probe
import topo_bq_local_refiner as local
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec
import train_bq_fp_refiner as trial


STAGES = ('initial', *trial.ARMS)


def predict(models, query, template, params, coarse, direction=None):
    outputs, extras = [], {}
    for name, model in models.items():
        detail = model.details(query, template, params, coarse, direction)
        out = detail['output']
        outputs.append(out)
        dice, _, iou = rec.reconstruction_scores(out, template)
        extras[name] = {'dice': dice, 'hard_iou': iou, 'fallback': ~detail['valid'],
                        'high_anisotropy': distortion.strain_fraction(detail['forward'], template, relative_to='anisotropy')}
    measurements = audit.stage_metrics(outputs, template, stages=tuple(models))
    for name, values in extras.items():
        measurements[name].update(values)
    return outputs, {stage: {k: v.cpu() for k, v in values.items()} for stage, values in measurements.items()}


def result_summary(rows, stages=STAGES):
    summary = audit.summarize(rows, stages=stages)
    for stage in stages:
        extras = {k: np.array([r[f'{stage}_{k}'] for r in rows]) for k in ('dice', 'hard_iou', 'high_anisotropy', 'fallback')}
        summary[stage].update({name: float(values.mean()) for name, values in extras.items()})
        count = np.array([r[f'{stage}_fp'] for r in rows])
        recall = 1 - np.array([r[f'{stage}_fn'] / max(1, r[f'{stage}_target_ink']) for r in rows])
        summary[stage]['at_most_30_fp'] = int((count <= 30).sum())
        summary[stage]['at_most_40_fp'] = int((count <= trial.BUDGET).sum())
        summary[stage]['at_most_40_fp_and_at_least_75pct_template_recall'] = int(((count <= trial.BUDGET) & (recall >= .75)).sum())
    return summary


def heldout(models, device):
    data = post.load_data(post.FIELD_DATA, device)
    excluded = set(post.subset(data, data['split']['val'], 16, post.SEED + 9))
    items = [(i, [data['field_target_index'][data['rows'][i]['template_id']]])
             for name in data['split']['val'] for i in data['groups'][name] if i not in excluded]
    rows = []
    for _, part in post.batching.split_batches(data, items):
        query, _, template, _ = rec.make_batch(data, part, device)
        params = models['initial'].coarse.field_parameters(query, template)
        grid = rec.field.field_points(params, rec.base.unit_grid(32, 32, len(query), device))
        coarse = F.grid_sample(query, grid, align_corners=False)
        _, values = predict(models, query, template, params, coarse)
        for j, (i, _) in enumerate(part):
            meta = data['rows'][i]
            rows.append({'case': meta['image_path'], 'symbol': meta['symbol'], 'resolution': int(meta['resolution']),
                         'angle': float(meta['angle']), **audit.evaluation.flatten(values, j)})
    return rows


def from_game(models, device, *, initial_key='initial'):
    aligner = distortion.CaptureWarp().to(device)
    aligner.field = models[initial_key].coarse
    results, images = [], []
    for info in sorted((post.ROOT / 'run/debug/gyromancy/bq-liquid').glob('*/info.txt')):
        meta = dict(line.split('=', 1) for line in info.read_text(encoding='utf8').splitlines() if '=' in line)
        symbol = meta.get('matched_template', '')
        if symbol.split(':')[-1] not in ('star', 'wind') or symbol.split(':')[-1] != meta.get('mainline'):
            continue
        query = probe.read_mask(info.parent / 'input.png', device)
        template = probe.read_mask(info.parent / 'template.png', device)
        aligner.cache_templates(template)
        coarse, view = aligner.align(query, aligner.query_tokens(query), torch.zeros((1, 1), device=device, dtype=torch.long))
        params, direction = aligner.chosen
        predictions, metrics = predict(models, query, template, params, coarse, direction)
        results.append({'symbol': symbol, 'case': info.parent.name, 'view': view.item(),
                        'metrics': result_summary([audit.evaluation.flatten(metrics, 0)], stages=tuple(models)),
                        'background_regions': audit.region_counts(predictions, template, stages=tuple(models))})
        images.append((query, *predictions, template))
    return results, images


def load_models(device):
    initial = trial.build(128).to(device).eval()
    models = {'initial': initial}
    for name in trial.ARMS:
        model = trial.build(128).to(device).eval()
        checkpoint = torch.load(trial.OUT / name / 'LAST.pt', map_location='cpu', weights_only=False)
        if checkpoint['step'] != trial.STEPS:
            raise RuntimeError('repeatable comparison requires both final step checkpoints')
        model.load_state_dict(checkpoint['model'], strict=True)
        for part in ('coarse', 'angle_head'):
            reference = getattr(initial, part).state_dict()
            if any(not torch.equal(value, reference[key]) for key, value in getattr(model, part).state_dict().items()):
                raise RuntimeError(f'frozen module changed in {name}: {part}')
        models[name] = model
    return models


def main():
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    device = torch.device('cuda')
    models = load_models(device)
    with torch.inference_mode():
        rows = heldout(models, device)
        game, pictures = from_game(models, device)
        audit.preview(game, pictures, labels=('Input', 'Initial', 'Control', 'FP budget', 'FP with guard', 'Template'),
                      output=trial.OUT / 'GAME_FP_OVERLAY.png')
    report = {'fp_budget_px': trial.BUDGET, 'heldout': result_summary(rows), 'game': game,
              'by_resolution': {str(side): result_summary([row for row in rows if row['resolution'] == side])
                                for side in (16, 24, 32, 48)}}
    probe.write_csv(trial.OUT / 'HELDOUT_FP_CASES.csv', rows)
    path = trial.OUT / 'COMPARISON.json'
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'heldout': report['heldout'], 'game': game}), flush=True)
    arms = {name: models[name] for name in trial.ARMS}
    report['frozen_main_ranking'] = standard.ranking(arms, device, make_aligner=make_aligner, out=trial.OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


def make_aligner(name, field, device):
    return local.RefinedWarp(field).to(device).eval()


if __name__ == '__main__':
    main()
