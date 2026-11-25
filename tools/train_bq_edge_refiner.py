"""Fine-tune the local pullback field on S200's replayed stroke correspondence."""

import argparse
from functools import partial
import json

import numpy as np
import torch
import torch.nn.functional as F

import bq_s200_edge_labels as labels
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
import train_bq_fp_refiner as fp
import train_bq_rigid_local_refiner as rigid


OUT = labels.OUT
WEIGHTS = {'edges': .4, 'edges_light': .1}


class EdgeLabels:
    def __init__(self, data, audit, device):
        with np.load(labels.CACHE, allow_pickle=False) as saved:
            if saved['source_sha256'].item() != audit['manifest_sha256'] or saved['names'].tolist() != data['names']:
                raise ValueError('edge label cache belongs to a different manifest or structure order')
            self.target = torch.from_numpy(saved['target']).to(device)
            self.query = torch.from_numpy(saved['query']).to(device)
            self.count = torch.from_numpy(saved['edges']).to(device)
        if len(self.query) != len(data['rows']):
            raise ValueError('edge label cache is incomplete')
        self.edge_ids = torch.arange(self.target.shape[1], device=device)

    def batch(self, items):
        device = self.target.device
        cases = torch.tensor([i for i, _ in items], device=device)
        templates = torch.tensor([ids[0] for _, ids in items], device=device)
        target, query = self.target[templates], self.query[cases]
        mask = self.edge_ids[None] < self.count[templates, None]
        return target, query, mask

    def penalty(self, grid, items, side, *, weight):
        target, query, edges = self.batch(items)
        cost = F.smooth_l1_loss(sample(grid, target) * (side / 2), query * (side / 2),
                                beta=1., reduction='none').sum(-1).mean(-1)
        return weight * ((cost * edges).sum(-1) / edges.sum(-1)).mean()


def sample(grid, points):
    # grid_sample's backward map is from a template point to an input point.
    with torch.autocast(device_type=grid.device.type, enabled=False):
        return F.grid_sample(grid.float().movedim(-1, 1), points, padding_mode='border',
                             align_corners=False).movedim(1, -1)


def step(model, data, items, optimizer, scaler, device, *, edge_labels, weight):
    return quad.do_step(model, data, items, optimizer, scaler, device,
                        loss_fn=partial(rigid.losses, field_penalty=partial(edge_labels.penalty, weight=weight)))


def preflight(data, edge_labels, device, weight):
    points = rec.base.unit_grid(32, 32, 1, device).requires_grad_()
    coords = torch.tensor([[[[-.25, -.25], [.25, .25]]]], device=device)
    torch.testing.assert_close(sample(points, coords), coords, atol=1e-6, rtol=0)
    moved = coords + coords.new_tensor([.1, -.15])
    loss = F.smooth_l1_loss(sample(points, coords), moved)
    loss.backward()
    assert points.grad.abs().sum().item() > 0
    items = quad.sample_queries(data, quad.build_buckets(data), 1150)
    model = fp.build(128).to(device)
    model.eval()
    with torch.inference_mode():
        errors = []
        for side, batch in rigid.prior.sweep.cap.batching.split_batches(data, items):
            query, _, template, _ = rec.make_batch(data, batch, device)
            params = model.coarse.field_parameters(query, template)
            grid = rec.field.field_points(params, rec.base.unit_grid(32, 32, len(batch), device))
            coarse = F.grid_sample(query, grid, align_corners=False)
            detail = model.details(query, template, params, coarse)
            errors.append(float(edge_labels.penalty(detail['forward'], batch, side, weight=weight)))
    optimizer = torch.optim.AdamW((p for p in model.parameters() if p.requires_grad), lr=fp.rate(0))
    scaler = torch.amp.GradScaler('cuda')
    before = model.readout[-1].weight.detach().clone()
    stats = step(model, data, items, optimizer, scaler, device, edge_labels=edge_labels, weight=weight)
    assert not torch.equal(before, model.readout[-1].weight.detach())
    assert all(p.grad is None for p in model.coarse.parameters())
    assert all(p.grad is None for p in model.angle_head.parameters())
    print(json.dumps({'preflight': 'passed', 'batch': stats['cases'], 'initial_weighted_edge_loss_range':
                      [min(errors), max(errors)], 'gradient_norm': stats['gradient_norm']}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--arm', choices=WEIGHTS, default='edges')
    args = parser.parse_args()
    torch.set_num_threads(1)
    rigid.shared.configure()
    sweep = rigid.prior.sweep
    sweep.install_cache()
    device = torch.device('cuda')
    data, audit = sweep.cap.load_s200(device)
    edge_labels = EdgeLabels(data, audit, device)
    weight = WEIGHTS[args.arm]
    if args.preflight:
        preflight(data, edge_labels, device, weight)
        return
    sweep.train(128, data, audit, device, directory=OUT / args.arm, model_factory=fp.build,
                step_fn=partial(step, edge_labels=edge_labels, weight=weight), evaluate_fn=rigid.prior.evaluate,
                steps=fp.STEPS, step_offset=1150, lr_fn=fp.rate,
                config_overrides={'steps': fp.STEPS, 'name': args.arm, 'source_checkpoint': str(fp.START),
                                  'output_parameters': 129, 'frozen': ['coarse', 'angle_head'],
                                  'schedule': '12-step warmup to 0.0003, cosine to 150',
                                  'loss': 'rigid-local loss + matched edge landmarks on the pullback grid',
                                  'points_per_edge': labels.POINTS, 'edge_loss_weight': weight})


if __name__ == '__main__':
    main()
