"""Train the local correspondence readout over the frozen S200 c128 field."""

import argparse
import json
import math

import torch
import torch.nn.functional as F

import probe_bq_velocity_field as probe
import topo_bq_local_refiner as local
import topo_bq_s200_width_pareto as sweep
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
import topo_bq_velocity_field as velocity
import train_bq_velocity_field as shared


OUT = sweep.cap.ROOT / 'bq_s200_local_refiner_350'
BASELINE = sweep.OUT / 'c128/LAST.pt'
STEPS = 350
PEAK_LR = 0.0008


def build(width):
    weights = torch.load(BASELINE, map_location='cpu', weights_only=False)
    if weights['step'] != 800:
        raise ValueError('expected the matched step-800 c128 checkpoint')
    coarse = sweep.WidthField(width)
    coarse.load_state_dict(weights['model'], strict=True)
    return local.LocalRefiner(coarse)


def rate(step):
    if step < 20:
        return PEAK_LR * (step + 1) / 20
    return PEAK_LR * (1 + math.cos(math.pi * (step - 20) / (STEPS - 20))) * 0.5


def losses(model, data, items, device):
    query, qdist, template, tdist = rec.make_batch(data, items, device)
    output, grid, coarse, controls, minimum, _ = model(query, template)
    dice = rec.reconstruction_scores(output, template)[0]
    qgrid = rec.base.unit_grid(*query.shape[-2:], len(items), device)
    coarse_inverse = rec.field.field_points(coarse, qgrid, inverse=True)
    reverse, lattice = velocity.integrate(controls, inverse=True)
    inverse_grid = coarse_inverse + velocity.sample(reverse, coarse_inverse)
    geometry = 0.5 * (probe.distance(qdist, grid, template) + probe.distance(tdist, inverse_grid, query))
    reverse_minimum = velocity.minimum_determinant(lattice + reverse.movedim(1, -1))
    barrier = F.relu(shared.BARRIER_TARGET - torch.stack((minimum, reverse_minimum))).square().mean()
    directions, magnitude = quad.field_orientation(grid)
    labels = torch.tensor([float(data['rows'][i]['angle']) for i, _ in items], device=device).deg2rad()
    expected = torch.stack((labels.cos(), labels.sin()), -1)
    angular = 1 - (F.normalize(directions, dim=1, eps=1e-4) * expected).sum(1)
    return (1 - dice.mean(), geometry.mean() + shared.BARRIER_WEIGHT * barrier, controls.square().mean(),
            angular.mean(), magnitude.min())


def step(model, data, items, optimizer, scaler, device):
    # Continue on the deterministic sample stream after the coarse model's 800 updates.
    return quad.do_step(model, data, items, optimizer, scaler, device, loss_fn=losses)


def evaluate(model, data, indices, device, csv_path):
    items = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in indices]
    rows = []
    model.eval()
    with torch.inference_mode():
        for _, part in sweep.cap.batching.split_batches(data, items):
            query, _, template, _ = rec.make_batch(data, part, device)
            output, grid, coarse, _, _, valid = model(query, template)
            angle = torch.tensor([float(data['rows'][i]['angle']) for i, _ in part], device=device)
            dice, hard, error = shared.case_metrics(output, template, grid, angle)
            points = rec.base.unit_grid(32, 32, len(part), device)
            coarse_grid = rec.field.field_points(coarse, points)
            coarse_dice = rec.reconstruction_scores(F.grid_sample(query, coarse_grid, align_corners=False), template)[0]
            for (i, _), values in zip(part, torch.stack((dice, hard, error, (~valid).float(), coarse_dice)).T.cpu().tolist()):
                row = data['rows'][i]
                rows.append(dict(case=row['image_path'], structure=row['structure'], resolution=int(row['resolution']),
                                 angle=float(row['angle']), soft_dice=values[0], hard_iou=values[1],
                                 angle_error=values[2], fallback=values[3], similarity_only_dice=values[4]))
    probe.write_csv(csv_path, rows)
    scores = shared.summarize(rows)
    scores['coarse_dice_mean'] = scores.pop('similarity_only_dice_mean')
    return {'all': scores, 'final_field_angle': {'all': {'mae_deg': scores['angle_error_mean']}}}


def preflight(data, device):
    torch.manual_seed(sweep.cap.SEED)
    model = build(128).to(device).eval()
    items = quad.sample_queries(data, quad.build_buckets(data), 800)
    _, group = sweep.cap.batching.split_batches(data, items)[0]
    q, _, t, _ = rec.make_batch(data, group[:8], device)
    with torch.inference_mode():
        base = model.coarse(q, t)[0]
        refined = model(q, t)[0]
        assert (refined - base).abs().max().item() < 1e-6
        templates = t[:3]
        ids = torch.arange(len(templates), device=device)[None].expand(len(q), -1)
        old = local.pixel.PixelOverlapWarp().to(device)
        old.field = model.coarse
        new = local.RefinedWarp(model).to(device).eval()
        for warp in (old, new):
            warp.cache_templates(templates)
        tokens = old.query_tokens(q)
        old_out, old_view = old.align(q, tokens, ids)
        new_out, new_view = new.align(q, tokens, ids)
        assert torch.equal(old_view, new_view) and (old_out - new_out).abs().max().item() < 2e-5
    optimizer = torch.optim.AdamW(model.parameters(), lr=rate(0))
    stats = step(model, data, items, optimizer, torch.amp.GradScaler('cuda'), device)
    assert not model.coarse.training and model.readout[-1].weight.detach().abs().max() > 0
    print(json.dumps({'preflight': 'identity including four views, finite update, frozen coarse', 'batch': stats['cases'],
                      'trainable_parameters': sum(p.numel() for p in model.parameters() if p.requires_grad)}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    torch.set_num_threads(1)
    shared.configure()
    sweep.install_cache()
    device = torch.device('cuda')
    data, audit = sweep.cap.load_s200(device)
    if args.preflight:
        preflight(data, device)
        return
    sweep.train(128, data, audit, device, directory=OUT, model_factory=build,
                step_fn=step, evaluate_fn=evaluate, steps=STEPS, step_offset=800, lr_fn=rate,
                config_overrides={'steps': STEPS, 'output_parameters': 128, 'base_step': 800,
                                  'schedule': '20-step warm-up to 0.0008, cosine to zero at 350',
                                  'architecture': 'frozen c128 + local 16x16 correspondence + composed 8x8 velocity',
                                  'loss': 'S200 reconstruction loss plus determinant barrier'})


if __name__ == '__main__':
    main()
