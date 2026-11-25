"""Train an explicitly supervised rigid correction followed by a strain-limited warp."""

import argparse
import math

import torch
import torch.nn as nn
import torch.nn.functional as F

import probe_bq_velocity_field as probe
import topo_bq_local_refiner as local
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
import topo_bq_velocity_field as velocity
import train_bq_local_refiner as prior
import train_bq_velocity_field as shared


OUT = prior.sweep.cap.ROOT / 'bq_s200_rigid_local_strain_350'
ANGLE_LIMIT = math.pi / 4
RIGID_ANGLE_WEIGHT = 0.5
STRAIN_WEIGHT = 0.45
MIN_STRETCH = 0.8
MAX_STRETCH = 1.25


def rotation(radians):
    return torch.stack((radians.cos(), radians.sin()), dim=1)


def rigid_map(grid, center, radians):
    return center + velocity.rotate(grid - center, rotation(radians))


class RigidLocalRefiner(local.LocalRefiner):
    def __init__(self, coarse):
        super().__init__(coarse)
        self.angle_head = nn.Sequential(
            nn.Conv2d(2, 16, 5, stride=2, padding=2), nn.GroupNorm(4, 16), nn.SiLU(),
            nn.Conv2d(16, 24, 3, stride=2, padding=1), nn.GroupNorm(4, 24), nn.SiLU(),
            nn.Conv2d(24, 32, 3, stride=2, padding=1), nn.GroupNorm(4, 32), nn.SiLU(),
            nn.Flatten(), nn.Linear(32 * 4 * 4, 64), nn.SiLU(), nn.Linear(64, 1),
        )
        nn.init.zeros_(self.angle_head[-1].weight)
        nn.init.zeros_(self.angle_head[-1].bias)

    def details(self, query, template, coarse_params, coarse_output, view=None, template_features=None):
        points = rec.base.unit_grid(32, 32, len(query), query.device)
        oriented = points if view is None else velocity.rotate(points, view)
        coarse_grid = rec.field.field_points(coarse_params, oriented)
        center = coarse_grid.mean((1, 2), keepdim=True)
        radians = ANGLE_LIMIT * self.angle_head(torch.cat((coarse_output, template), dim=1)).float().flatten().tanh()
        # The angle head learns from its rotation target. Reconstruction trains the local field.
        rigid_grid = rigid_map(coarse_grid, center, radians)
        rigid_output = F.grid_sample(query, rigid_grid.detach(), align_corners=False)
        raw = self.controls(rigid_output, template, template_features)
        controls = ((local.MAX_VELOCITY / velocity.VELOCITY_LIMIT) * raw.tanh()).atanh()
        direct, lattice = velocity.integrate(controls)
        minimum = velocity.minimum_determinant(lattice + direct.movedim(1, -1))
        valid = minimum >= velocity.MIN_DET
        if not self.training:
            direct = torch.where(valid[:, None, None, None], direct, 0)
        shifted = points + velocity.sample(direct, points)
        aligned = shifted if view is None else velocity.rotate(shifted, view)
        forward = rigid_map(rec.field.field_points(coarse_params, aligned), center, radians.detach())
        output = F.grid_sample(query, forward, align_corners=False)
        return {'output': output, 'forward': forward, 'controls': controls, 'minimum': minimum, 'valid': valid,
                'coarse_grid': coarse_grid, 'rigid_grid': rigid_grid, 'rigid_output': rigid_output,
                'center': center, 'radians': radians, 'shifted': shifted}

    def refine(self, query, template, coarse_params, coarse_output, rotation=None, template_features=None):
        result = self.details(query, template, coarse_params, coarse_output, rotation, template_features)
        return tuple(result[k] for k in ('output', 'forward', 'controls', 'minimum', 'valid'))


def build(width):
    baseline = prior.build(width)
    model = RigidLocalRefiner(baseline.coarse)
    model.descriptor.load_state_dict(baseline.descriptor.state_dict())
    model.readout.load_state_dict(baseline.readout.state_dict())
    return model


def excessive_strain(grid, template, *, per_case=False):
    """Penalize excess principal stretches of the local map near target strokes."""
    dx = ((grid[:, :-1, 1:] - grid[:, :-1, :-1]) + (grid[:, 1:, 1:] - grid[:, 1:, :-1])) * 8
    dy = ((grid[:, 1:, :-1] - grid[:, :-1, :-1]) + (grid[:, 1:, 1:] - grid[:, :-1, 1:])) * 8
    xx, yy, xy = dx.square().sum(-1), dy.square().sum(-1), (dx * dy).sum(-1)
    radius = ((xx - yy).square() + 4 * xy.square() + 1e-8).sqrt()
    largest = ((xx + yy + radius) * .5).clamp_min(1e-8).sqrt()
    smallest = ((xx + yy - radius) * .5).clamp_min(1e-8).sqrt()
    support = (F.max_pool2d(F.max_pool2d(template, 3, 1, 1), 2, 1)[:, 0] > 0).float()
    cost = F.relu(largest - MAX_STRETCH).square() + F.relu(MIN_STRETCH - smallest).square()
    values = (cost * support).sum((1, 2)) / support.sum((1, 2)).clamp_min(1)
    return values if per_case else values.mean()


def losses(model, data, items, device, *, output_penalty=None, reference_model=None, strain_weight=STRAIN_WEIGHT,
           field_penalty=None, raster_weight=1., reference_field_penalty=None):
    query, qdist, template, tdist = rec.make_batch(data, items, device)
    points = rec.base.unit_grid(32, 32, len(items), device)
    with torch.no_grad():
        coarse = model.coarse.field_parameters(query, template).float()
        coarse_grid = rec.field.field_points(coarse, points)
        coarse_output = F.grid_sample(query, coarse_grid, align_corners=False)
        reference = None if reference_model is None else reference_model.details(query, template, coarse, coarse_output)
    detail = model.details(query, template, coarse, coarse_output)
    grid, controls = detail['forward'], detail['controls']
    reverse, lattice = velocity.integrate(controls, inverse=True)
    pixel = geometry = grid.new_zeros(())
    if raster_weight:
        dice = rec.reconstruction_scores(detail['output'], template)[0]
        pixel = raster_weight * (1 - dice.mean())
        qgrid = rec.base.unit_grid(*query.shape[-2:], len(items), device)
        unrotated = rigid_map(qgrid, detail['center'], -detail['radians'].detach())
        coarse_inverse = rec.field.field_points(coarse, unrotated, inverse=True)
        inverse_grid = coarse_inverse + velocity.sample(reverse, coarse_inverse)
        geometry = raster_weight * (probe.distance(qdist, grid, template) + probe.distance(tdist, inverse_grid, query)).mean() * 0.5
    reverse_minimum = velocity.minimum_determinant(lattice + reverse.movedim(1, -1))
    barrier = F.relu(shared.BARRIER_TARGET - torch.stack((detail['minimum'], reverse_minimum))).square().mean()
    strain = excessive_strain(detail['shifted'], template)

    labels = torch.tensor([float(data['rows'][i]['angle']) for i, _ in items], device=device).deg2rad()
    baseline_direction, _ = quad.field_orientation(coarse_grid)
    base_angle = torch.atan2(baseline_direction[:, 1], baseline_direction[:, 0])
    residual = labels - base_angle
    residual = torch.atan2(residual.sin(), residual.cos()).clamp(-ANGLE_LIMIT, ANGLE_LIMIT)
    rigid_loss = F.smooth_l1_loss(detail['radians'] / ANGLE_LIMIT, residual / ANGLE_LIMIT, beta=0.25)
    directions, magnitude = quad.field_orientation(grid)
    expected = rotation(labels)
    angular = 1 - (F.normalize(directions, dim=1, eps=1e-4) * expected).sum(1)
    extras = shared.BARRIER_WEIGHT * barrier + strain_weight * strain + RIGID_ANGLE_WEIGHT * rigid_loss
    if output_penalty is not None:
        extras = extras + (output_penalty(detail['output'], template) if reference is None
                           else output_penalty(detail['output'], template, reference['output']))
    if field_penalty is not None:
        extras = extras + field_penalty(grid, items, query.shape[-1])
    if reference_field_penalty is not None:
        extras = extras + reference_field_penalty(grid, reference['forward'], items, query.shape[-1])
    return pixel, geometry + extras, controls.square().mean(), angular.mean(), magnitude.min()


def step(model, data, items, optimizer, scaler, device):
    return quad.do_step(model, data, items, optimizer, scaler, device, loss_fn=losses)


def preflight(data, device):
    torch.manual_seed(prior.sweep.cap.SEED)
    model = build(128).to(device).eval()
    items = quad.sample_queries(data, quad.build_buckets(data), 800)
    _, group = prior.sweep.cap.batching.split_batches(data, items)[0]
    q, _, t, _ = rec.make_batch(data, group[:8], device)
    with torch.inference_mode():
        assert torch.allclose(model(q, t)[0], model.coarse(q, t)[0], atol=2e-5)
        original = local.pixel.PixelOverlapWarp().to(device)
        original.field = model.coarse
        refiner = local.RefinedWarp(model).to(device).eval()
        for aligner in (original, refiner):
            aligner.cache_templates(t[:3])
        ids = torch.arange(3, device=device)[None].expand(len(q), -1)
        tokens = original.query_tokens(q)
        first, view = original.align(q, tokens, ids)
        second, alternate_view = refiner.align(q, tokens, ids)
        assert torch.equal(view, alternate_view) and torch.allclose(first, second, atol=2e-5)
    optimizer = torch.optim.AdamW(model.parameters(), lr=prior.rate(0))
    stats = step(model, data, items, optimizer, torch.amp.GradScaler('cuda'), device)
    assert model.angle_head[-1].weight.detach().abs().max().item() > 0
    assert model.readout[-1].weight.detach().abs().max().item() > 0
    print(f'Preflight passed. Both heads updated on {stats["cases"]} samples.', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    torch.set_num_threads(1)
    shared.configure()
    prior.sweep.install_cache()
    device = torch.device('cuda')
    data, audit = prior.sweep.cap.load_s200(device)
    if args.preflight:
        preflight(data, device)
        return
    prior.sweep.train(128, data, audit, device, directory=OUT, model_factory=build, step_fn=step,
                      evaluate_fn=prior.evaluate, steps=prior.STEPS, step_offset=800, lr_fn=prior.rate,
                      config_overrides={'steps': prior.STEPS, 'output_parameters': 129, 'base_step': 800,
                                        'schedule': '20-step warm-up to 0.0008, cosine to zero at 350',
                                        'architecture': 'frozen c128, separately supervised rigid angle, local refiner',
                                        'loss': 'S200 with fold barrier, rigid angle supervision and local stretch penalty',
                                        'angle_limit_degrees': 45, 'rigid_weight': RIGID_ANGLE_WEIGHT,
                                        'strain_weight': STRAIN_WEIGHT, 'strain_target': [MIN_STRETCH, MAX_STRETCH]})


if __name__ == '__main__':
    main()
