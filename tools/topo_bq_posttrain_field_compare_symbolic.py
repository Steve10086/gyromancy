#!/usr/bin/env python3
"""Liquid (field) module only: previous-generation vs S200-initialised posttraining.

Evaluates FIELD_SELECTION_BEST.pt of both posttrain runs (trained on the 60 fit
symbols only; FIELD_FINAL is refit on all 70 so it is not clean on validation)
on the same 1320 held-out field cases used by the pretrain comparison
(10 validation symbols minus the 160-case selection subset). The two pretrain
checkpoints are included zero-shot for reference. Reports soft Dice, soft IoU,
hard IoU and angle error overall and per 15-degree input-angle sector, plus a
symbol-cluster paired bootstrap of new - previous.

    python tools/topo_bq_posttrain_field_compare_symbolic.py
"""
import json

import numpy as np
import torch

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_rank_batch256 as batching

R11 = post.ROOT / 'build/topo_vector_calibration_round11'
CHECKPOINTS = {
    'previous_pretrain': post.ROOT / 'build/topo_vector_calibration_round10/bq_tran_reconstruct_quadrant_equal_data/BEST.pt',
    'S200_pretrain': R11 / 'bq_sync_pretrain_4x4_symbolic_S200/BEST.pt',
    'previous_posttrain': R11 / 'bq_quadrant_posttrain/FIELD_SELECTION_BEST.pt',
    'S200_posttrain': R11 / 'bq_quadrant_posttrain_symbolic_S200/FIELD_SELECTION_BEST.pt',
}
OUT = R11 / 'bq_quadrant_posttrain_symbolic_S200/FIELD_COMPARISON.json'
METRICS = ('soft_dice', 'soft_iou', 'hard_iou', 'angle_err')


def per_case(model, data, indices, device):
    rows = {k: [] for k in METRICS}
    model.eval()
    items = [(i, [data['field_target_index'][data['rows'][i]['template_id']]]) for i in indices]
    order = []
    with torch.inference_mode():
        for _, part in batching.split_batches(data, items):
            q, _, t, _ = rec.make_batch(data, part, device)
            out, params = model(q, t)
            for k, v in zip(METRICS, rec.reconstruction_scores(out, t)):
                rows[k].extend(v.cpu().tolist())
            grid = rec.field.field_points(params, rec.base.unit_grid(32, 32, len(part), device))
            vec, _ = quad.field_orientation(grid)
            pred = torch.rad2deg(torch.atan2(vec[:, 1], vec[:, 0])).cpu().numpy()
            true = np.asarray([float(data['rows'][i]['angle']) for i, _ in part])
            rows['angle_err'].extend(np.abs((pred - true + 180) % 360 - 180).tolist())
            order.extend(i for i, _ in part)
    return order, {k: np.asarray(v) for k, v in rows.items()}


def summary(values, mask):
    return {k: float(values[k][mask].mean()) for k in METRICS} | {'cases': int(mask.sum())}


def main():
    torch.set_num_threads(1)
    device = torch.device('cuda')
    data = post.load_data(post.FIELD_DATA, device)
    selection = set(post.subset(data, data['split']['val'], 16, post.SEED + 9))
    indices = [i for n in data['split']['val'] for i in data['groups'][n] if i not in selection]
    results, order = {}, None
    for name, path in CHECKPOINTS.items():
        model = rec.ReconstructionField().to(device)
        model.load_state_dict(torch.load(path, map_location='cpu', weights_only=False)['model'], strict=True)
        o, v = per_case(model, data, indices, device)
        assert order is None or o == order, 'case order differs'
        order, results[name] = o, v
    angle = np.asarray([float(data['rows'][i]['angle']) for i in order])
    symbol = np.asarray([data['rows'][i]['symbol'] for i in order])
    sector = (angle // 15).astype(int)
    report = {'cases': len(order), 'models': {}}
    for name, v in results.items():
        report['models'][name] = {'all': summary(v, np.ones(len(order), bool)),
                                  'by_sector': {f'{15*s}-{15*s+15}': summary(v, sector == s) for s in range(6)}}
    # symbol-cluster paired bootstrap, posttrained new - previous
    rng = np.random.default_rng(0)
    syms = np.unique(symbol)
    idx = {s: np.flatnonzero(symbol == s) for s in syms}
    new, old = results['S200_posttrain'], results['previous_posttrain']
    boot = {}
    for scope, mask in [('all', np.ones(len(order), bool))] + [(f'{15*s}-{15*s+15}', sector == s) for s in range(6)]:
        boot[scope] = {}
        for k in METRICS:
            d = new[k] - old[k]
            draws = []
            for _ in range(10000):
                pick = np.concatenate([idx[s] for s in rng.choice(syms, len(syms))])
                pick = pick[mask[pick]]
                draws.append(d[pick].mean())
            boot[scope][k] = {'delta': float(d[mask].mean()), 'ci95': [float(np.percentile(draws, 2.5)), float(np.percentile(draws, 97.5))]}
    report['posttrain_delta_S200_minus_previous'] = boot
    OUT.write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
    print(json.dumps(report['models'] | {'delta': boot}, indent=1))


if __name__ == '__main__':
    main()
