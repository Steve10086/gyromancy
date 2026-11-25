"""Teach the existing 4x4 coarse cross-attention to match labeled geometry."""

import argparse
import csv
from functools import partial
import json

import numpy as np
import torch
import torch.nn.functional as F

import train_bq_posttrain_junction_refiner as trial


OUT = trial.OUT.parent / 'bq_posttrain_coarse_junction_attention_150'
ARMS = ('pixel', 'field', 'attention')
ATTENTION_WEIGHT = .35
rec, rigid = trial.rec, trial.rigid


def token_mass(points):
    centers = torch.arange(4, device=points.device, dtype=points.dtype)
    pixel = (points + 1) * 2 - .5
    weights = (1 - (pixel[..., None] - centers).abs()).clamp_min(0)
    x, y = weights.unbind(-2)
    result = (y[..., :, None] * x[..., None, :]).flatten(-2)
    return result / result.sum(-1, keepdim=True).clamp_min(1e-8)


def token_targets(template, query, types):
    # The existing cross-attention uses input tokens as queries and template
    # tokens as keys. Its rows therefore represent P(template token | input token).
    weights = torch.where(types == trial.geometry.SPAN, .5, (types != 0).float())
    q = token_mass(query) * weights[..., None]
    t = token_mass(template)
    with torch.autocast(device_type=query.device.type, enabled=False):
        votes = q.transpose(1, 2) @ t
    mass = votes.sum(-1, keepdim=True)
    return votes / mass.clamp_min(1e-8), mass[..., 0] > 0


def attention_terms(weights, target, active):
    cross_entropy = -(target * weights.float().clamp_min(1e-7).log()).sum(-1)
    return (cross_entropy * active).sum() / active.sum().clamp_min(1)


def new_model(device):
    model = trial.new_model(device).requires_grad_(False)
    model.coarse.field_cross.requires_grad_(True)
    model.coarse.field_head.requires_grad_(True)
    return model


def losses(model, data, items, device, *, labels, arm, raster_weight):
    query, qdist, template, tdist = rec.make_batch(data, items, device)
    params, weights = model.coarse.field_parameters(query, template, return_attention=True)
    pts = rec.base.unit_grid(32, 32, len(items), device)
    grid = rec.field.field_points(params, pts)
    pixel = geometry = grid.new_zeros(())
    if raster_weight:
        output = F.grid_sample(query, grid, align_corners=False)
        pixel = raster_weight * (1 - rec.reconstruction_scores(output, template)[0].mean())
        native = rec.base.unit_grid(*query.shape[-2:], len(items), device)
        inv = rec.field.field_points(params, native, inverse=True)
        geometry = raster_weight * .5 * (rigid.probe.distance(qdist, grid, template)
                                         + rigid.probe.distance(tdist, inv, query)).mean()
    if arm != 'pixel':
        geometry = geometry + labels.loss(grid, items, query.shape[-1], with_junction=True)
    if arm == 'attention':
        t, q, types, *_ = labels.batch(items)
        target, active = token_targets(t, q, types)
        geometry = geometry + ATTENTION_WEIGHT * attention_terms(weights, target, active)
    labels_deg = torch.tensor([float(data['rows'][i]['angle']) for i, _ in items], device=device).deg2rad()
    dirs, norm = trial.quad.field_orientation(grid)
    angular = 1 - (F.normalize(dirs, dim=1, eps=1e-4) * rigid.rotation(labels_deg)).sum(1)
    return pixel, geometry, params[:, 2:].float().square().mean(), angular.mean(), norm.min()


def step(model, data, items, opt, scaler, device, labels, arm, index):
    objective = partial(losses, labels=labels, arm=arm, raster_weight=trial.raster_weight(arm, index))
    return trial.quad.do_step(model, data, items, opt, scaler, device, loss_fn=objective)


class CoarseOnly(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.coarse = model.coarse

    def details(self, query, template, params, output, direction=None):
        points = rec.base.unit_grid(32, 32, len(query), query.device)
        if direction is not None:
            points = rigid.velocity.rotate(points, direction)
        grid = rec.field.field_points(params, points)
        return {'output': output, 'forward': grid, 'valid': torch.ones(len(query), device=query.device, dtype=torch.bool)}


@torch.inference_mode()
def attention_eval(models, data, labels, indices, device):
    sums = {name: torch.zeros(2, device=device) for name in models}
    total = 0
    for side, part in trial.post.batching.split_batches(data, trial.items_for(data, indices)):
        query, _, template, _ = rec.make_batch(data, part, device)
        t, q, types, *_ = labels.batch(part)
        target, active = token_targets(t, q, types)
        count = int(active.sum())
        total += count
        for name, model in models.items():
            _, weights = model.coarse.field_parameters(query, template, return_attention=True)
            hit = target.gather(-1, weights.argmax(-1, keepdim=True)).squeeze(-1)
            sums[name] += torch.stack((attention_terms(weights, target, active) * count, (hit * active).sum()))
    return {name: {'mean_cross_entropy': float(stats[0] / total),
                   'top1_target_mass': float(stats[1] / total), 'active_query_rows': total} for name, stats in sums.items()}


def preflight(data, labels, device):
    t = torch.tensor([[[-.75, -.75], [.75, .75], [0., 0.]]], device=device)
    q = t[:, [1, 0, 2]]
    typ = torch.tensor([[trial.geometry.CROSSING, trial.geometry.CONTACT, 0]], device=device)
    target, active = token_targets(t, q, typ)
    assert active.sum() == 2 and target[0, 15, 0] == target[0, 0, 15] == 1
    assert attention_terms(target, target, active) == 0
    assert attention_terms(torch.eye(16, device=device)[None], target, active) > 0
    model = new_model(device)
    items = trial.sample(data, trial.post.field_buckets(data, data['split']['train']), 0)
    _, chunk = trial.post.batching.split_batches(data, items)[0]
    query, _, template, _ = rec.make_batch(data, chunk[:8], device)
    with torch.no_grad():
        params, _ = model.coarse.field_parameters(query, template, return_attention=True)
        torch.testing.assert_close(params, model.coarse.field_parameters(query, template), atol=3e-5, rtol=3e-5)
    before = model.coarse.field_cross.in_proj_weight.detach().clone()
    stats = step(model, data, items, trial.staged.optimizer(model), torch.amp.GradScaler('cuda'), device, labels, 'attention', 0)
    assert stats['dice_loss'] == 0 and not torch.equal(before, model.coarse.field_cross.in_proj_weight.detach())
    assert all(parameter.grad is None for parameter in model.descriptor.parameters())
    print(json.dumps({'preflight': 'query-to-template supervision has gradients in existing attention; inference unchanged',
                      'batch': stats['cases'], 'gradient_norm': stats['gradient_norm']}), flush=True)


def compare_points(path, reference):
    with path.open(encoding='utf8', newline='') as stream:
        rows = [row for row in csv.DictReader(stream) if int(row['kind']) != trial.geometry.SPAN]
    ref_wrong = np.array([float(row[f'{reference}_wrong']) > 0 for row in rows])
    ref_correct = np.array([float(row[f'{reference}_px']) <= 1 for row in rows])
    arms = {}
    for name in ARMS:
        correct = np.array([float(row[f'{name}_px']) <= 1 for row in rows])
        wrong = np.array([float(row[f'{name}_wrong']) > 0 for row in rows])
        arms[name] = {'wrong_fixed_within_1px': int((ref_wrong & correct).sum()),
                      'kept_within_1px': int((ref_correct & correct).sum()), 'total_within_1px': int(correct.sum()),
                      'new_wrong': int((~ref_wrong & wrong).sum())}
    return {'reference': reference, 'reference_wrong': int(ref_wrong.sum()), 'reference_within_1px': int(ref_correct.sum()),
            'arms': arms}


@torch.inference_mode()
def game_replay(models, device):
    # Each changed coarse model must select its own view, as it does in game.
    scan = []
    images = []
    for name, model in models.items():
        report, pictures = trial.fp_eval.from_game({name: model}, device, initial_key=name)
        if not scan:
            scan = [{**item, 'view': {name: item['view']}} for item in report]
            images = [[query, output, template] for query, output, template in pictures]
            continue
        for recorded, item, frame, picture in zip(scan, report, images, pictures, strict=True):
            if recorded['case'] != item['case']:
                raise ValueError('game replay samples changed')
            recorded['metrics'].update({name: item['metrics'][name]})
            recorded['background_regions'].update(item['background_regions'])
            recorded['view'][name] = item['view']
            frame.insert(-1, picture[-2])
    return scan, images


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    torch.set_num_threads(1)
    rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    data = trial.post.load_data(trial.post.FIELD_DATA, device)
    labels = trial.Labels(data, device)
    if args.preflight:
        preflight(data, labels, device)
        return
    OUT.mkdir(parents=True, exist_ok=True)
    selection = trial.post.subset(data, data['split']['val'], 16, trial.post.SEED + 9)
    excluded = set(selection)
    heldout = [i for name in data['split']['val'] for i in data['groups'][name] if i not in excluded]
    models = {'initial': trial.new_model(device),
              'local_pixels': trial.staged.load_model(trial.staged.read(trial.OUT / 'pixel.pt'), device)}
    history = {}
    for arm in ARMS:
        config = {'trainable': ['coarse.field_cross', 'coarse.field_head'], 'attention_weight': ATTENTION_WEIGHT if arm == 'attention' else 0.}
        models[arm], history[arm] = trial.train(data, labels, selection, device, arm, directory=OUT, model_factory=new_model,
                                               metric_model=CoarseOnly, step_fn=step, protocol=config)
    coarse_models = {name: CoarseOnly(model) for name, model in models.items() if name != 'local_pixels'}
    raw = OUT / 'COARSE_POINTS.csv'
    final = OUT / 'FINAL_POINTS.csv'
    report = {'history': history, 'coarse': trial.evaluate(coarse_models, data, labels, heldout, device, raw, shared_coarse=False),
              'full': trial.evaluate(models, data, labels, heldout, device, final, shared_coarse=False)}
    report['coarse_outcomes'] = compare_points(raw, 'initial')
    report['full_outcomes'] = compare_points(final, 'local_pixels')
    report['attention'] = attention_eval(coarse_models, data, labels, heldout, device)
    report['game'], pictures = game_replay(models, device)
    trial.fp_audit.preview(report['game'], pictures, labels=('Input', 'Starting model', 'Local pixel training', 'Coarse pixels',
                           'Coarse field targets', 'Coarse attention targets', 'Template'), output=OUT / 'GAME_COARSE_OVERLAY.png')
    path = OUT / 'COMPARISON.json'
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({key: report[key] for key in ('coarse_outcomes', 'full_outcomes', 'attention')}), flush=True)
    report['frozen_main_ranking'] = trial.standard.ranking({name: models[name] for name in ARMS}, device,
                                                          make_aligner=trial.fp_eval.make_aligner, out=OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
