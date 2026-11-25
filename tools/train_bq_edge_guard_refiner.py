"""Refine the strongest scorer while protecting its already matched landmarks."""

import argparse
from functools import partial
import json
import math

import torch
import torch.nn.functional as F

import eval_bq_edge_refiner as geometry
import eval_bq_fp_refiner as fp_eval
import eval_bq_velocity_field as standard
import topo_bq_tran_quadrant_equal_data as quad
import train_bq_edge_refiner as edge
import train_bq_fp_refiner as fp
import train_bq_staged_edge_refiner as staged


OUT = edge.OUT.parent / 'bq_s200_edge_guard_75'
SOURCE = edge.OUT / 'edges' / 'LAST.pt'
STEPS = 75
OFFSET = 1150 + fp.STEPS
PEAK_LR = .00015
TRUSTED_ERROR_PX = 1.
REGRESSION_PX = .25
GUARD_WEIGHT = 3.
ARMS = ('continued', 'guarded')
rigid, SWEEP, CAP = staged.rigid, staged.SWEEP, staged.CAP


def rate(step):
    if step < 6:
        return PEAK_LR * (step + 1) / 6
    return PEAK_LR * .5 * (1 + math.cos(math.pi * (step - 6) / (STEPS - 6)))


def guard_cost(predicted, reference, true, mask, side):
    true_error = (reference - true).norm(dim=-1) * (side / 2)
    error = (predicted - true).norm(dim=-1) * (side / 2)
    trusted = mask[..., None] & (true_error <= TRUSTED_ERROR_PX)
    cost = F.relu(error - true_error - REGRESSION_PX)
    return GUARD_WEIGHT * (cost * trusted).sum() / trusted.sum().clamp_min(1)


def guard(grid, reference_grid, items, side, labels):
    target, true, mask = labels.batch(items)
    return guard_cost(edge.sample(grid, target), edge.sample(reference_grid, target), true, mask, side)


def step(model, data, items, opt, scaler, device, *, labels, reference=None):
    penalty = None if reference is None else partial(guard, labels=labels)
    objective = partial(rigid.losses, reference_model=reference, reference_field_penalty=penalty,
                        field_penalty=partial(labels.penalty, weight=staged.EDGE_WEIGHT))
    return quad.do_step(model, data, items, opt, scaler, device, loss_fn=objective)


def build(width):
    model = fp.build(width)
    state = staged.read(SOURCE)
    if state['step'] != fp.STEPS:
        raise ValueError('expected final weights of the original edge and pixel run')
    model.load_state_dict(state['model'], strict=True)
    return model


@torch.inference_mode()
def measure(models, data, labels, device):
    rec = rigid.rec
    selected = geometry.indices(data, CAP.SEED)
    items = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in selected]
    trusted = valid = 0
    regressions = dict.fromkeys(ARMS, 0)
    for model in models.values():
        model.eval()
    for side, part in CAP.batching.split_batches(data, items):
        query, _, template, _ = rec.make_batch(data, part, device)
        target, points, edges = labels.batch(part)
        params = models['early_pixels'].coarse.field_parameters(query, template)
        grid = rec.field.field_points(params, rec.base.unit_grid(32, 32, len(part), device))
        coarse = F.grid_sample(query, grid, align_corners=False)
        errors = {}
        for name in ('early_pixels', *ARMS):
            mapped = models[name].details(query, template, params, coarse)['forward']
            errors[name] = (edge.sample(mapped, target) - points).norm(dim=-1) * (side / 2)
        reference = errors['early_pixels']
        mask = edges[..., None] & (reference <= TRUSTED_ERROR_PX)
        valid += int(edges.sum()) * target.shape[2]
        trusted += int(mask.sum())
        for name in ARMS:
            regressions[name] += int((mask & (errors[name] > reference + REGRESSION_PX)).sum())
    return {'trusted_points': trusted, 'total_points': valid, 'regressions_beyond_margin': regressions,
            'regression_rate_pct': {name: 100 * count / trusted for name, count in regressions.items()}}


def preflight(data, labels, device):
    target = torch.zeros((1, 1, 2, 2), device=device)
    reference = target.clone()
    reference[:, :, 1, 0] = .20
    shifted = reference + reference.new_tensor((.10, 0.))
    mask = torch.ones((1, 1), dtype=torch.bool, device=device)
    assert guard_cost(reference, reference, target, mask, 32) == 0
    torch.testing.assert_close(guard_cost(shifted, reference, target, mask, 32), torch.tensor(4.05, device=device))
    model = build(128).to(device)
    frozen = build(128).to(device).eval().requires_grad_(False)
    opt = staged.optimizer(model)
    items = quad.sample_queries(data, quad.build_buckets(data), OFFSET)
    stats = step(model, data, items, opt, torch.amp.GradScaler('cuda'), device, labels=labels, reference=frozen)
    assert all(parameter.grad is None for parameter in frozen.parameters())
    print(json.dumps({'preflight': 'only accurate reference points constrain the update',
                      'batch': stats['cases'], 'gradient_norm': stats['gradient_norm']}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--audit-guard', action='store_true')
    args = parser.parse_args()
    torch.set_num_threads(1)
    rigid.shared.configure()
    SWEEP.install_cache()
    device = torch.device('cuda')
    data, audit = CAP.load_s200(device)
    labels = edge.EdgeLabels(data, audit, device)
    if args.preflight:
        preflight(data, labels, device)
        return
    reference = build(128).to(device).eval().requires_grad_(False)
    models = {'initial': fp.build(128).to(device), 'control': staged.load_model(staged.read(fp.OUT / 'control' / 'LAST.pt'), device),
              'early_pixels': reference}
    path = OUT / 'COMPARISON.json'
    if args.audit_guard:
        for name in ARMS:
            models[name] = staged.load_model(staged.read(OUT / name / 'LAST.pt'), device)
        report = json.loads(path.read_text(encoding='utf8'))
        report['anchor_audit'] = measure(models, data, labels, device)
        path.write_text(json.dumps(report, indent=2), encoding='utf8')
        print(json.dumps(report['anchor_audit']), flush=True)
        return
    for name in ARMS:
        guarded = name == 'guarded'
        objective = partial(step, labels=labels, reference=reference if guarded else None)
        SWEEP.train(128, data, audit, device, directory=OUT / name, model_factory=build, step_fn=objective,
                    evaluate_fn=rigid.prior.evaluate, steps=STEPS, step_offset=OFFSET, lr_fn=rate,
                    config_overrides={'steps': STEPS, 'name': name, 'source_checkpoint': str(SOURCE),
                                      'schedule': '6-step warmup to 0.00015, cosine to 75',
                                      'loss': 'rigid-local + matched centerlines' + (' + landmark regression guard' if guarded else ''),
                                      'trusted_error_px': TRUSTED_ERROR_PX if guarded else None,
                                      'regression_margin_px': REGRESSION_PX if guarded else None,
                                      'guard_weight': GUARD_WEIGHT if guarded else 0.})
        weights = staged.read(OUT / name / 'LAST.pt')
        if weights['step'] != STEPS:
            raise ValueError(f'incomplete matching continuation: {name}')
        models[name] = staged.load_model(weights, device)
    report = staged.evaluate(models, data, labels, device, directory=OUT, overlay='GAME_EDGE_GUARD_OVERLAY.png',
                             titles={'early_pixels': 'Starting model', 'continued': 'Continue', 'guarded': 'Protect matched points'})
    report['anchor_audit'] = measure(models, data, labels, device)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({name: report['all_edges'][name] for name in ARMS}), flush=True)
    report['frozen_main_ranking'] = standard.ranking({name: models[name] for name in ARMS}, device,
                                                    make_aligner=fp_eval.make_aligner, out=OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
