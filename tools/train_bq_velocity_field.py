"""Train the compact velocity predictor with the S200 width-sweep protocol."""

import argparse
import csv
import json
import math

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import probe_bq_velocity_field as probe
import topo_bq_s200_width_pareto as sweep
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
import topo_bq_velocity_field as velocity


OUT = sweep.cap.ROOT / 'bq_s200_velocity_compact_800'
WIDTH = 128
BARRIER_WEIGHT = 2.0
BARRIER_TARGET = 0.2


class VelocityField(rec.ReconstructionField):
    def __init__(self, width):
        super().__init__()
        if width != WIDTH:
            raise ValueError('expected the c128 control architecture')
        self.field_head[-1] = nn.Linear(192, velocity.SIMILARITY_PARAMETERS)
        sweep.cap.init_field_head(self.field_head)


def configure():
    velocity.FLOW_SIDE = 32
    velocity.SQUARINGS = 4
    sweep.cap.batching.parallel_cap = lambda side: 256


def losses(model, data, items, device):
    query, qdist, template, tdist = rec.make_batch(data, items, device)
    params = model.field_parameters(query, template).float()
    template_grid = rec.base.unit_grid(*template.shape[-2:], len(items), device)
    query_grid = rec.base.unit_grid(*query.shape[-2:], len(items), device)
    forward, reverse, integrated = probe.maps(params, template_grid, query_grid, 'similarity_velocity')
    output = F.grid_sample(query, forward, align_corners=False)
    dice, _, _ = rec.reconstruction_scores(output, template)
    geometry = (probe.distance(qdist, forward, template) + probe.distance(tdist, reverse, query)) * 0.5
    displacement, inverse, lattice = integrated
    minima = torch.stack([velocity.minimum_determinant(lattice + field.movedim(1, -1))
                          for field in (displacement, inverse)])
    barrier = F.relu(BARRIER_TARGET - minima).square().mean()
    direction, magnitude = quad.field_orientation(forward)
    angle = torch.tensor([float(data['rows'][i]['angle']) for i, _ in items], device=device)
    angle = torch.deg2rad(angle)
    target = torch.stack((angle.cos(), angle.sin()), -1)
    angular = 1 - (F.normalize(direction, dim=1, eps=1e-4) * target).sum(1)
    regularizer = params[:, 2:].square().mean()
    return 1 - dice.mean(), geometry.mean() + BARRIER_WEIGHT * barrier, regularizer, angular.mean(), magnitude.min()


def train_step(model, data, items, optimizer, scaler, device):
    return quad.do_step(model, data, items, optimizer, scaler, device, loss_fn=losses)


def predict(model, query, template, local=True):
    params = model.field_parameters(query, template).float()
    points = rec.base.unit_grid(*template.shape[-2:], len(query), query.device)
    if local:
        grid, _, valid = velocity.checked_grid(params, points)
    else:
        grid = velocity.similarity_map(params, points)
        valid = torch.ones(len(query), dtype=torch.bool, device=query.device)
    return F.grid_sample(query, grid, align_corners=False), grid, valid


def case_metrics(output, template, grid, angle):
    dice, _, hard = rec.reconstruction_scores(output, template)
    vector, _ = quad.field_orientation(grid)
    predicted = torch.rad2deg(torch.atan2(vector[:, 1], vector[:, 0]))
    error = (predicted - angle + 180).remainder(360) - 180
    return dice, hard, error.abs()


def summarize(rows):
    metrics = ('soft_dice', 'hard_iou', 'angle_error', 'fallback', 'similarity_only_dice')
    return {'count': len(rows), **{key + '_mean': float(np.mean([row[key] for row in rows]))
                                  for key in metrics if rows and key in rows[0]}}


def evaluate(model, data, indices, device, csv_path):
    items = [(int(i), [data['name_index'][data['rows'][i]['structure']]]) for i in indices]
    rows = []
    model.eval()
    with torch.inference_mode():
        for _, part in sweep.cap.batching.split_batches(data, items):
            query, _, template, _ = rec.make_batch(data, part, device)
            params = model.field_parameters(query, template).float()
            points = rec.base.unit_grid(32, 32, len(part), device)
            grid, _, valid = velocity.checked_grid(params, points)
            out = F.grid_sample(query, grid, align_corners=False)
            global_out = F.grid_sample(query, velocity.similarity_map(params, points), align_corners=False)
            angle = torch.tensor([float(data['rows'][i]['angle']) for i, _ in part], device=device)
            dice, hard, error = case_metrics(out, template, grid, angle)
            global_dice = rec.reconstruction_scores(global_out, template)[0]
            values = torch.stack((dice, hard, error, (~valid).float(), global_dice)).T.cpu().tolist()
            for (i, _), (soft, iou, degrees, fallback, global_score) in zip(part, values):
                row = data['rows'][i]
                rows.append(dict(case=row['image_path'], structure=row['structure'],
                                 resolution=int(row['resolution']), angle=float(row['angle']),
                                 soft_dice=soft, hard_iou=iou, angle_error=degrees,
                                 fallback=fallback, similarity_only_dice=global_score))
    with csv_path.open('w', encoding='utf8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    overall = summarize(rows)
    all_errors = [row['angle_error'] for row in rows]
    return {'all': overall, 'final_field_angle': {'all': {'mae_deg': overall['angle_error_mean'],
            'within_15_deg': sum(error <= 15 for error in all_errors)}},
            'by_resolution': {str(side): summarize([r for r in rows if r['resolution'] == side])
                              for side in sorted({r['resolution'] for r in rows})}}


def preflight(data, device):
    sweep.cap.base.previous.seed_everything(sweep.cap.SEED)
    model = VelocityField(WIDTH).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=sweep.lr(0), weight_decay=sweep.cap.base.previous.BQ_WD)
    scaler = torch.amp.GradScaler('cuda')
    items = quad.sample_queries(data, quad.build_buckets(data), 0)
    for _ in range(2):
        stats = train_step(model, data, items, optimizer, scaler, device)
    weights = model.field_head[-1].weight.detach()
    if not torch.isfinite(weights).all() or not (weights[2:velocity.PARAMETERS].abs().max() > 0):
        raise RuntimeError('local field did not receive a finite update')
    print(json.dumps({'preflight': {'effective_batch': stats['cases'], 'local_head_update': True,
                                    'params': sum(p.numel() for p in model.parameters())}}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    torch.set_num_threads(1)
    configure()
    sweep.install_cache()
    device = torch.device('cuda')
    data, audit = sweep.cap.load_s200(device)
    if args.preflight:
        preflight(data, device)
        return
    sweep.train(WIDTH, data, audit, device, directory=OUT, model_factory=VelocityField,
                step_fn=train_step, evaluate_fn=evaluate,
                config_overrides={'output_parameters': velocity.SIMILARITY_PARAMETERS,
                                  'warp': 'global similarity and 8x8 stationary velocity, 32x32 integration, 4 squarings',
                                  'loss': 'S200 base loss plus the direct-fit determinant barrier',
                                  'determinant_barrier': {'weight': BARRIER_WEIGHT, 'target': BARRIER_TARGET},
                                  'inference_min_determinant': velocity.MIN_DET})


if __name__ == '__main__':
    main()
