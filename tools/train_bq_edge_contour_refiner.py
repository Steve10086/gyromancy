"""Refine both sides of a matched stroke using its synthetic edge and width labels."""

import argparse
import json

import numpy as np
import torch
import torch.nn.functional as F

import eval_bq_edge_refiner as geometry
import eval_bq_fp_refiner as fp_eval
import eval_bq_velocity_field as standard
import topo_bq_tran_quadrant_equal_data as quad
from topo_vector_template import stroke_pixel_width
import train_bq_edge_refiner as edge
import train_bq_fp_refiner as fp
import train_bq_staged_edge_refiner as staged


OUT = staged.OUT.parent / 'bq_s200_edge_contour_refiner_150'
CONTOUR_WEIGHT = .6
BACKGROUND_MARGIN = .75
ARMS = {'contour': 0., 'contour_pixels': .35}


def normals(points):
    tangent = points[:, :, 2:] - points[:, :, :-2]
    unit = F.normalize(tangent, dim=-1, eps=1e-6)
    return torch.stack((-unit[..., 1], unit[..., 0]), dim=-1), tangent.norm(dim=-1) > 1e-6


def isolated(points, edges, side, separation):
    batch, count, _ = points.shape[:3]
    centers = points[:, :, 1:-1]
    slots = centers.shape[2]
    max_edges = int(edges.sum(1).max())
    subset = points[:, :max_edges]
    distances = geometry.distance_to_segments(centers[:, :max_edges].flatten(1, 2),
                                              subset[:, :, :-1].flatten(1, 2), subset[:, :, 1:].flatten(1, 2))
    distances = distances.reshape(batch, max_edges, slots, max_edges, -1).amin(-1)
    own = torch.eye(max_edges, device=edges.device, dtype=torch.bool)[None, :, None]
    closest_other = distances.masked_fill(own | ~edges[:, None, None, :max_edges], torch.inf).amin(-1) * (side / 2)
    result = torch.zeros((batch, count, slots), dtype=torch.bool, device=edges.device)
    result[:, :max_edges] = closest_other > separation[:, None, None]
    return result & edges[:, :, None]


def probes(target, query, edges, template_side, input_side, width):
    """Build both side probes wherever the labeled stroke is isolated."""
    offsets = target.new_tensor((-.5 - BACKGROUND_MARGIN, -.5, .5, .5 + BACKGROUND_MARGIN))
    target_normal, target_valid = normals(target)
    input_normal, input_valid = normals(query)
    t_center, q_center = target[:, :, 1:-1], query[:, :, 1:-1]
    target_delta = offsets * (2 / template_side)
    input_delta = offsets[None] + offsets.sign()[None] * ((width - 1) / 2)[:, None]
    t_probe = t_center[..., None, :] + target_normal[..., None, :] * target_delta[None, None, None, :, None]
    in_bounds = (t_probe.abs() <= 1 - 1 / template_side).all(dim=(-1, -2))
    clean = target_valid & input_valid & in_bounds
    clean &= isolated(target, edges, template_side, torch.full_like(width, 1 + BACKGROUND_MARGIN))
    clean &= isolated(query, edges, input_side, width + BACKGROUND_MARGIN)
    return t_probe, q_center, input_normal, input_delta, clean


def normal_errors(grid, target_probe, q_center, input_normal, input_delta, input_side):
    mapped = edge.sample(grid, target_probe.flatten(2, 3)).reshape_as(target_probe)
    # Tangential alignment stays with the centerline loss. The signed normal
    # prevents an offset on the left from matching a stroke's right boundary.
    actual = ((mapped - q_center[..., None, :]) * input_normal[..., None, :]).sum(-1) * (input_side / 2)
    return actual - input_delta[:, None, None, :]


def contour_loss(grid, target, query, edges, input_side, width):
    target_probe, q_center, input_normal, input_delta, clean = probes(target, query, edges, grid.shape[1], input_side, width)
    delta = normal_errors(grid, target_probe, q_center, input_normal, input_delta, input_side)
    error = F.smooth_l1_loss(delta, torch.zeros_like(delta), beta=.75, reduction='none').mean(-1)
    return (error * clean).sum() / clean.sum().clamp_min(1), clean


@torch.inference_mode()
def measure(models, data, contour, device):
    rec = staged.rigid.rec
    selected = geometry.indices(data, staged.CAP.SEED)
    items = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in selected]
    totals = {name: np.zeros(2) for name in models}
    accepted = candidates = 0
    for side, part in staged.CAP.batching.split_batches(data, items):
        query, _, template, _ = rec.make_batch(data, part, device)
        target, coords, edges = contour.labels.batch(part)
        width = contour.width[torch.tensor([i for i, _ in part], device=device)]
        target_probe, q_center, input_normal, input_delta, clean = probes(target, coords, edges, 32, side, width)
        candidates += int(edges.sum()) * (target.shape[2] - 2)
        accepted += int(clean.sum())
        params = models['initial'].coarse.field_parameters(query, template)
        grid = rec.field.field_points(params, rec.base.unit_grid(32, 32, len(part), device))
        coarse = F.grid_sample(query, grid, align_corners=False)
        for name, model in models.items():
            mapped = model.details(query, template, params, coarse)['forward']
            delta = normal_errors(mapped, target_probe, q_center, input_normal, input_delta, side)[clean].abs()
            totals[name] += torch.stack((delta[:, [0, 3]].sum(), delta[:, [1, 2]].sum())).cpu().numpy()
    return {'accepted_points': accepted, 'candidate_points': candidates,
            'models': {name: {'boundary_error_px': float(values[1] / (2 * accepted)),
                              'outside_probe_error_px': float(values[0] / (2 * accepted))} for name, values in totals.items()}}


class ContourLabels:
    def __init__(self, data, labels, device):
        self.labels = labels
        self.width = torch.tensor([stroke_pixel_width(float(row['stroke_width_32']), int(row['resolution']))
                                   for row in data['rows']], device=device)

    def loss(self, grid, items, side):
        target, query, edges = self.labels.batch(items)
        cases = torch.tensor([i for i, _ in items], device=grid.device)
        contour, _ = contour_loss(grid, target, query, edges, side, self.width[cases])
        return self.labels.penalty(grid, items, side, weight=staged.EDGE_WEIGHT) + CONTOUR_WEIGHT * contour


def preflight(data, labels, contour, start, device):
    grid = staged.rigid.rec.base.unit_grid(32, 32, 1, device)
    line = torch.linspace(-.65, .65, edge.labels.POINTS, device=device)
    points = torch.stack((line, torch.zeros_like(line)), dim=-1)[None, None]
    edges = torch.ones((1, 1), dtype=torch.bool, device=device)
    width = torch.full((1,), 2., device=device)
    # Known continuous piecewise-linear map from a one-pixel stroke to a two-pixel stroke.
    y = grid[..., 1]
    protected = y + y.sign() * y.abs().clamp(max=.5 / 16)
    full = torch.stack((grid[..., 0], protected), dim=-1)
    good, mask = contour_loss(full, points, points, edges, 32, width)
    bad, _ = contour_loss(grid, points, points, edges, 32, width)
    swapped, _ = contour_loss(full * full.new_tensor((1., -1.)), points, points, edges, 32, width)
    assert mask.all() and good < 1e-6 and good < bad < swapped
    items = quad.sample_queries(data, quad.build_buckets(data), 1150 + start['step'])
    model = staged.load_model(start, device)
    opt, scaler = staged.optimizer(model), torch.amp.GradScaler('cuda')
    staged.CAP.restore(start, model, opt, scaler)
    before = model.readout[-1].weight.detach().clone()
    stats = staged.step(model, data, items, opt, scaler, device, labels, 0., contour.loss)
    assert stats['dice_loss'] == 0 and not torch.equal(before, model.readout[-1].weight.detach())
    print(json.dumps({'preflight': 'normal probes distinguish a widened stroke, identity and flipped sides',
                      'test_losses': [float(x) for x in (good, bad, swapped)], 'gradient_norm': stats['gradient_norm']}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--audit-contour', action='store_true')
    args = parser.parse_args()
    torch.set_num_threads(1)
    staged.rigid.shared.configure()
    staged.SWEEP.install_cache()
    device = torch.device('cuda')
    data, audit = staged.CAP.load_s200(device)
    labels = edge.EdgeLabels(data, audit, device)
    contour = ContourLabels(data, labels, device)
    start_path = staged.OUT / 'edge_stage.pt'
    start = staged.read(start_path)
    if not start['history'][-1]['gate_passed'] or start['step'] != 75:
        raise ValueError('expected the step-75 edge alignment checkpoint')
    if args.preflight:
        preflight(data, labels, contour, start, device)
        return
    OUT.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(staged.CAP.SEED)
    selection = [int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name], 4, replace=False)]
    models = {'initial': fp.build(128).to(device), 'control': staged.load_model(staged.read(fp.OUT / 'control' / 'LAST.pt'), device),
              'early_pixels': staged.load_model(staged.read(edge.OUT / 'edges' / 'LAST.pt'), device)}
    for name in ('edge_only', 'staged', 'staged_full'):
        models[name] = staged.load_model(staged.read(staged.OUT / f'{name}.pt'), device)
    path = OUT / 'COMPARISON.json'
    if args.audit_contour:
        for name in ARMS:
            models[name] = staged.load_model(staged.read(OUT / f'{name}.pt'), device)
        for model in models.values():
            model.eval()
        report = json.loads(path.read_text(encoding='utf8'))
        report['contours'] = measure(models, data, contour, device)
        path.write_text(json.dumps(report, indent=2), encoding='utf8')
        print(json.dumps(report['contours']), flush=True)
        return
    histories = {}
    for name, raster in ARMS.items():
        state = staged.train(staged.load_model(start, device), data, audit, labels, selection, start['config']['gate'],
                             device, name, start=start, directory=OUT, field_penalty=contour.loss, raster_peak=raster,
                             protocol={'fork_checkpoint': str(start_path), 'contour_weight': CONTOUR_WEIGHT,
                                       'background_margin_px': BACKGROUND_MARGIN})
        models[name] = staged.load_model(state, device)
        histories[name] = state['history']
    metrics = staged.evaluate(models, data, labels, device, directory=OUT, overlay='GAME_EDGE_CONTOUR_OVERLAY.png',
                              titles={'contour': 'Own contour', 'contour_pixels': 'Own contour + pixels'})
    report = {'transition_step': start['step'], 'history': histories, **metrics,
              'contours': measure(models, data, contour, device)}
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({name: metrics['all_edges'][name] for name in ARMS}), flush=True)
    report['frozen_main_ranking'] = standard.ranking({name: models[name] for name in ARMS}, device,
                                                    make_aligner=fp_eval.make_aligner, out=OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
