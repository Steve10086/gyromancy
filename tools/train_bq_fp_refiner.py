"""A/B tune a trained refiner toward the wind-derived false-positive budget."""

import argparse
from functools import partial
import json
import math

import torch
import torch.nn.functional as F

import topo_bq_tran_quadrant_equal_data as quad
import train_bq_rigid_local_refiner as rigid


BUDGET = 40
STEPS = 150
PEAK_LR = 0.0003
FP_WEIGHT = 1.15
DISTANT_FP_WEIGHT = 0.40
FN_WEIGHT = 0.40
OUT = rigid.prior.sweep.cap.ROOT / 'bq_s200_fp_refiner_150'
START = rigid.OUT / 'LAST.pt'
ARMS = ('control', 'fp_budget', 'fp_guarded')
GUARD_WEIGHT = 5.0
GUARD_COVERAGE_TOLERANCE = 0.015
GUARD_STRAIN_WEIGHT = 1.4


def build(width):
    model = rigid.build(width)
    weights = torch.load(START, map_location='cpu', weights_only=False)
    if weights['step'] != 350:
        raise ValueError('expected the common step-350 initialization')
    model.load_state_dict(weights['model'], strict=True)
    model.angle_head.requires_grad_(False)
    return model


def rate(index):
    if index < 12:
        return PEAK_LR * (index + 1) / 12
    return PEAK_LR * (1 + math.cos(math.pi * (index - 12) / (STEPS - 12))) * 0.5


def fp_loss(output, template):
    template = (template >= .5).float()
    background = 1 - template
    ink = output.float()
    kernel = template.new_tensor(((0, 1, 0), (1, 1, 1), (0, 1, 0)))[None, None]
    near = F.conv2d(template, kernel, padding=1) > 0
    size = template.sum((1, 2, 3)).clamp_min(1)
    soft_fp = (ink * background).sum((1, 2, 3))
    distant = (ink * ~near).sum((1, 2, 3))
    missed = ((1 - ink) * template).sum((1, 2, 3))
    cost = (FP_WEIGHT * F.relu(soft_fp - BUDGET) + DISTANT_FP_WEIGHT * distant + FN_WEIGHT * missed) / size
    return cost.mean()


def guarded_loss(output, template, reference):
    template = (template >= .5).float()
    size = template.sum((1, 2, 3)).clamp_min(1)
    lost = ((reference.float() - output.float()) * template).sum((1, 2, 3)) / size
    return fp_loss(output, template) + GUARD_WEIGHT * F.relu(lost - GUARD_COVERAGE_TOLERANCE).mean()


def step(model, data, items, optimizer, scaler, device, *, extra, reference=None, strain_weight=rigid.STRAIN_WEIGHT):
    return quad.do_step(model, data, items, optimizer, scaler, device,
                        loss_fn=partial(rigid.losses, output_penalty=extra, reference_model=reference,
                                        strain_weight=strain_weight))


def preflight(data, device):
    model = build(128).to(device)
    template = torch.zeros((2, 1, 32, 32), device=device)
    template[:, :, 14:18, 14:18] = 1
    assert fp_loss(template, template).item() == 0
    wide = template.clone()
    wide[:, :, 2:10, 2:10] = 1
    assert fp_loss(wide, template).item() > 0
    assert fp_loss(torch.zeros_like(template), template).item() > 0
    optimizer = torch.optim.AdamW((p for p in model.parameters() if p.requires_grad), lr=rate(0))
    scaler = torch.amp.GradScaler('cuda')
    items = quad.sample_queries(data, quad.build_buckets(data), 1150)
    before = model.readout[-1].weight.detach().clone()
    stats = step(model, data, items, optimizer, scaler, device, extra=fp_loss)
    assert not torch.equal(before, model.readout[-1].weight.detach())
    assert all(p.grad is None for p in model.coarse.parameters())
    assert all(p.grad is None for p in model.angle_head.parameters())
    print(json.dumps({'preflight': 'budget loss responds to extra and missing ink; finite update', 'batch': stats['cases']}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--arm', choices=ARMS)
    args = parser.parse_args()
    torch.set_num_threads(1)
    rigid.shared.configure()
    sweep = rigid.prior.sweep
    sweep.install_cache()
    device = torch.device('cuda')
    data, audit = sweep.cap.load_s200(device)
    if args.preflight:
        preflight(data, device)
        return
    for name in ((args.arm,) if args.arm else ARMS):
        extra = {'control': None, 'fp_budget': fp_loss, 'fp_guarded': guarded_loss}[name]
        guarded = name == 'fp_guarded'
        reference = build(128).to(device).requires_grad_(False).eval() if guarded else None
        tuning = {'coverage_guard_weight': GUARD_WEIGHT, 'coverage_tolerance': GUARD_COVERAGE_TOLERANCE,
                  'strain_weight': GUARD_STRAIN_WEIGHT} if guarded else {}
        sweep.train(128, data, audit, device, directory=OUT / name, model_factory=build,
                    step_fn=partial(step, extra=extra, reference=reference,
                                    strain_weight=GUARD_STRAIN_WEIGHT if guarded else rigid.STRAIN_WEIGHT),
                    evaluate_fn=rigid.prior.evaluate,
                    steps=STEPS, step_offset=1150, lr_fn=rate,
                    config_overrides={'steps': STEPS, 'name': name, 'source_checkpoint': str(START),
                                      'output_parameters': 129, 'frozen': ['coarse', 'angle_head'],
                                      'schedule': '12-step warmup to 0.0003, cosine to 150',
                                      'loss': 'Rigid-local loss' + (' + FP budget, distance and FN guard' if extra else ''),
                                      'fp_budget': BUDGET if extra else None,
                                      'extra_weights': [FP_WEIGHT, DISTANT_FP_WEIGHT, FN_WEIGHT] if extra else None, **tuning})


if __name__ == '__main__':
    main()
