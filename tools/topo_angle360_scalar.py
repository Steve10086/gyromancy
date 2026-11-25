#!/usr/bin/env python3
"""One scalar angle output trained with squared wrapped angular error."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import topo_angle360_supervised as base

OUT = ROOT / 'build/topo_vector_calibration_round8/angle360_scalar'


class ScalarAngle(base.SupervisedAngle):
    """Keep the existing angle feature extractor and hidden layers intact."""
    def __init__(self):
        super().__init__()
        self.readout[-1] = nn.Linear(64, 1)


def wrapped_error(prediction, target):
    """Signed shortest difference in radians, in [-pi, pi)."""
    return torch.remainder(prediction - target + math.pi, 2 * math.pi) - math.pi


def predict(model, data, indices, device, batch_size=256):
    result = []
    model.eval()
    with torch.inference_mode():
        template_enc = model.encode(data['templates'].float())
        for start in range(0, len(indices), batch_size):
            ix = torch.as_tensor(indices[start:start + batch_size], device=device, dtype=torch.long)
            ti = data['template_index'][ix]
            q = model.encode(data['frames'][ix].float())
            t = (template_enc[0][ti], template_enc[1][ti])
            raw_angle = model.from_encoded(q, t).float().squeeze(-1)
            if not torch.isfinite(raw_angle).all():
                raise ValueError('Non-finite scalar angle')
            result.append(torch.remainder(torch.rad2deg(raw_angle), 360).cpu().numpy())
    return np.concatenate(result)


def self_test(device):
    degrees = torch.tensor([359.0, 1.0, 90.0, 270.0], device=device)
    target = torch.tensor([1.0, 359.0, 270.0, 90.0], device=device)
    prediction = torch.deg2rad(degrees).requires_grad_()
    error = wrapped_error(prediction, torch.deg2rad(target))
    observed = torch.rad2deg(error)
    expected = torch.tensor([-2.0, 2.0], device=device)
    # Either sign is an equally short difference at the antipode; float32
    # roundoff can place exact 180° on either side of the branch cut.
    if (not torch.allclose(observed[:2], expected, atol=3e-5) or
            not torch.allclose(observed[2:].abs(), torch.full((2,), 180.0, device=device), atol=3e-5)):
        raise AssertionError(f'Incorrect circular wrap: {torch.rad2deg(error)}')
    error.square().mean().backward()
    if not torch.isfinite(prediction.grad).all():
        raise AssertionError('Nonfinite circular-loss gradient')
    base.seed_everything(base.SEED)
    reference = base.SupervisedAngle()
    base.seed_everything(base.SEED)
    model = ScalarAngle()
    r, n = reference.state_dict(), model.state_dict()
    if any(not torch.equal(r[k], n[k]) for k in n if not k.startswith('readout.5.')):
        raise AssertionError('Shared feature or hidden layers changed initial weights')
    model = model.to(device)
    q = (torch.rand(16, 1, 32, 32, device=device) > 0.8).float()
    t = (torch.rand(16, 1, 32, 32, device=device) > 0.8).float()
    with torch.autocast(device_type='cuda', dtype=torch.float16, enabled=device.type == 'cuda'):
        out = model(q, t).float().squeeze(-1)
        loss = wrapped_error(out, torch.deg2rad(torch.arange(16, device=device) * 22.5)).square().mean()
    loss.backward()
    if not all(torch.isfinite(p.grad).all() for p in model.parameters() if p.grad is not None):
        raise AssertionError('Nonfinite model gradient')
    model.eval()
    with torch.inference_mode():
        direct = model(q, t)
        cached = model.from_encoded(model.encode(q), model.encode(t))
        parity = (direct - cached).abs().max().item()
    if parity != 0:
        raise AssertionError(f'Cache parity {parity}')
    print(json.dumps({'wrap_degrees':torch.rad2deg(error).detach().cpu().tolist(),
        'finite_gradient':True, 'same_shared_initial_weights':True, 'cache_difference':parity,
        'parameters':sum(p.numel() for p in model.parameters())}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--device', default='cuda')
    parser.add_argument('--max-steps', type=int, default=2000)
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    device = torch.device(args.device)
    torch.set_num_threads(1)
    if args.self_test:
        self_test(device)
        return
    base.seed_everything(base.SEED)
    OUT.mkdir(parents=True, exist_ok=True)
    if any((OUT / name).exists() for name in ('ANGLE360_SCALAR.pt', 'METRICS_SCALAR.json')):
        raise FileExistsError('Refusing to overwrite finished artifacts')
    data = base.load_data(device)
    model = ScalarAngle().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=base.BQ_LR, weight_decay=base.BQ_WD)
    scaler = torch.amp.GradScaler('cuda', enabled=device.type == 'cuda')
    subset = base.selection_subset(data)
    best = None; best_mae = float('inf'); best_step = 0; stale = 0; history = []; started = time.time()
    amp_overflow_retries = []
    for step in range(args.max_steps + 1):
        if step % base.EVAL_EVERY == 0:
            predicted = predict(model, data, subset, device)
            m = base.metric(base.angle_error(predicted, data['angle'][subset]))
            history.append({'step':step, **m})
            print(json.dumps(history[-1]), flush=True)
            if m['mae_deg'] < best_mae:
                best_mae = m['mae_deg']; best_step = step
                best = {k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
                stale = 0
            else:
                stale += 1
                if stale >= base.PATIENCE and step >= 100:
                    break
        if step == args.max_steps:
            break
        for group in optimizer.param_groups:
            group['lr'] = base.lr_at(step, args.max_steps, base.BQ_LR, base.BQ_WARMUP)
        model.train()
        ix = torch.as_tensor(base.train_sample(data, step), device=device, dtype=torch.long)
        query = data['frames'][ix].float()
        template = data['templates'][data['template_index'][ix]].float()
        target = torch.deg2rad(data['angle_tensor'][ix])
        for retry in range(16):
            optimizer.zero_grad(set_to_none=True)
            with torch.autocast(device_type='cuda', dtype=torch.float16, enabled=device.type == 'cuda'):
                output = model(query, template).float().squeeze(-1)
                loss = wrapped_error(output, target).square().mean()
            if not torch.isfinite(loss):
                raise ValueError(f'Nonfinite loss at step {step}')
            scaler.scale(loss).backward(); scaler.unscale_(optimizer)
            grad_norm = torch.nn.utils.clip_grad_norm_(model.parameters(), base.BQ_CLIP, error_if_nonfinite=False)
            if not torch.isfinite(grad_norm):
                if not scaler.is_enabled():
                    raise ValueError(f'Nonfinite unscaled gradient at step {step}')
                # Skip the invalid update, lower AMP scale, and retry this same
                # batch so the planned optimizer-step schedule is preserved.
                previous_scale = scaler.get_scale()
                scaler.update(new_scale=previous_scale / 2.0)
                if scaler.get_scale() >= previous_scale:
                    raise RuntimeError(f'AMP did not reduce scale at step {step}')
                amp_overflow_retries.append(step)
                print(json.dumps({'amp_overflow_step':step, 'retry':retry + 1,
                                  'old_scale':previous_scale, 'new_scale':scaler.get_scale()}), flush=True)
                continue
            scaler.step(optimizer); scaler.update()
            break
        else:
            raise RuntimeError(f'AMP did not stabilize after 16 retries at step {step}')
    model.load_state_dict(best)
    checkpoint = OUT / 'ANGLE360_SCALAR.pt'
    torch.save({'model':best, 'seed':base.SEED, 'best_step':best_step,
        'angle_convention':'clockwise positive',
        'architecture':'existing steerable feature encoder and hidden layers + direct scalar radian output',
        'loss':'mean squared shortest circular error'}, checkpoint)
    # Reuse the existing per-case grouping/metrics unchanged with a scalar predictor.
    base.predict = predict
    train = base.detailed(model, data, base.select_indices(data,'train'), device, OUT/'TRAIN_ANGLE_PREDICTIONS.csv')
    val = base.detailed(model, data, base.select_indices(data,'val'), device, OUT/'VAL_ANGLE_PREDICTIONS.csv')
    result = {'seed':base.SEED, 'best_step':best_step, 'steps_completed':step,
        'pretraining_only':True, 'no_angle_canonicalization':True, 'loss':'squared wrapped radians',
        'train':train, 'val':val, 'history':history,
        'parameters':sum(p.numel() for p in model.parameters()), 'amp_overflow_retries':amp_overflow_retries,
        'source_manifest_sha256':hashlib.sha256((base.CORPUS/'manifest.tsv').read_bytes()).hexdigest(),
        'checkpoint_sha256':hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
        'elapsed_seconds':time.time()-started}
    (OUT/'METRICS_SCALAR.json').write_text(json.dumps(result, indent=2)+'\n', encoding='utf-8')
    print('ANGLE360_SCALAR_COMPLETE', flush=True)
    print(json.dumps({'best_step':best_step, 'train':train['all'], 'val':val['all']}, indent=2), flush=True)


if __name__ == '__main__':
    main()
