#!/usr/bin/env python3
"""Original cos/sin angle head with a soft unit-length loss penalty."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import topo_angle360_supervised as base

OUT = ROOT / 'build/topo_vector_calibration_round8/angle360_norm_penalty'
NORM_WEIGHT = 0.1
NORM_EPS = 1e-8


def objective(output, target):
    """Original component MSE plus a soft penalty on vector length."""
    values = output.float()
    mse = F.mse_loss(values, target)
    length = torch.sqrt(values.square().sum(dim=1) + NORM_EPS)
    penalty = (length - 1.0).square().mean()
    return mse + NORM_WEIGHT * penalty, mse, penalty


def self_test(device):
    # A unit vector has essentially no penalty; a short one is penalized.
    values = torch.tensor([[1.0, 0.0], [0.2, 0.0], [0.0, 0.0]], device=device, requires_grad=True)
    targets = torch.tensor([[1.0, 0.0], [1.0, 0.0], [1.0, 0.0]], device=device)
    length = torch.sqrt(values.square().sum(dim=1) + NORM_EPS)
    if (length[0] - 1).square().item() > 1e-12 or (length[1] - 1).square().item() < 0.63:
        raise AssertionError('unit length penalty incorrect')
    loss, mse, penalty = objective(values, targets)
    loss.backward()
    if not torch.isfinite(values.grad).all():
        raise AssertionError('nonfinite gradient near zero')
    base.seed_everything(base.SEED)
    reference = base.SupervisedAngle()
    base.seed_everything(base.SEED)
    model = base.SupervisedAngle()
    if any(not torch.equal(reference.state_dict()[k], v) for k,v in model.state_dict().items()):
        raise AssertionError('model differs from baseline initialization')
    model = model.to(device)
    q = (torch.rand(16, 1, 32, 32, device=device) > 0.8).float()
    t = (torch.rand(16, 1, 32, 32, device=device) > 0.8).float()
    angles = torch.deg2rad(torch.arange(16, device=device) * 22.5)
    targets = torch.stack((angles.cos(), angles.sin()), dim=1)
    with torch.autocast(device_type='cuda', dtype=torch.float16, enabled=device.type == 'cuda'):
        loss, mse, penalty = objective(model(q,t), targets)
    loss.backward()
    if not all(torch.isfinite(p.grad).all() for p in model.parameters() if p.grad is not None):
        raise AssertionError('nonfinite model gradient')
    model.eval()
    with torch.inference_mode():
        difference = (model(q,t) - model.from_encoded(model.encode(q),model.encode(t))).abs().max().item()
    if difference != 0:
        raise AssertionError(f'cache mismatch: {difference}')
    print(json.dumps({'unit_vector_penalty':float((length[0]-1).square()),
        'short_vector_penalty':float((length[1]-1).square()),
        'finite_gradients':True, 'same_baseline_initialization':True,
        'cache_difference':difference, 'parameters':sum(p.numel() for p in model.parameters())}), flush=True)


def predict_with_norms(model, data, indices, device, batch_size=256):
    angles, norms = [], []
    model.eval()
    with torch.inference_mode():
        template_enc = model.encode(data['templates'].float())
        for start in range(0, len(indices), batch_size):
            ix = torch.as_tensor(indices[start:start+batch_size], device=device, dtype=torch.long)
            ti = data['template_index'][ix]
            q = model.encode(data['frames'][ix].float())
            t = (template_enc[0][ti], template_enc[1][ti])
            output = model.from_encoded(q,t).float()
            if not torch.isfinite(output).all():
                raise ValueError('nonfinite model output')
            angles.append(torch.remainder(torch.rad2deg(torch.atan2(output[:,1],output[:,0])), 360).cpu().numpy())
            norms.append(torch.linalg.vector_norm(output, dim=1).cpu().numpy())
    return np.concatenate(angles), np.concatenate(norms)


def evaluate_detailed(model, data, indices, device, csv_path):
    saved_predict = base.predict
    captured = {}
    def capture_predict(model_arg, data_arg, indices_arg, device_arg, batch_size=256):
        values, captured['norm'] = predict_with_norms(model_arg, data_arg, indices_arg, device_arg, batch_size)
        return values
    try:
        base.predict = capture_predict
        result = base.detailed(model, data, indices, device, csv_path)
    finally:
        base.predict = saved_predict
    norms = captured['norm']
    with csv_path.open(encoding='utf-8', newline='') as f:
        rows = list(csv.DictReader(f))
    if len(rows) != len(norms):
        raise RuntimeError('prediction and norm counts differ')
    with csv_path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]) + ['output_norm'])
        writer.writeheader()
        for row, norm in zip(rows, norms):
            writer.writerow({**row, 'output_norm':float(norm)})
    err = np.abs(np.array([float(r['signed_error']) for r in rows]))
    norm_stats = {'mean':float(norms.mean()), 'median':float(np.median(norms)),
        'below_0_4':int((norms<0.4).sum()), 'at_least_0_8':int((norms>=0.8).sum()),
        'over_90_degrees':int((err>90).sum())}
    for name, mask in [('below_0_4', norms<0.4), ('at_least_0_8', norms>=0.8)]:
        norm_stats[name+'_group'] = {'count':int(mask.sum()),
            'mae_deg':float(err[mask].mean()) if mask.any() else None,
            'over_90_degrees':int((err[mask]>90).sum())}
    result['output_norm'] = norm_stats
    return result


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
    if any((OUT / name).exists() for name in ('ANGLE360_NORM.pt','METRICS_NORM.json')):
        raise FileExistsError('refusing to overwrite finished artifacts')
    data = base.load_data(device)
    model = base.SupervisedAngle().to(device)
    optim = torch.optim.AdamW(model.parameters(), lr=base.BQ_LR, weight_decay=base.BQ_WD)
    scaler = torch.amp.GradScaler('cuda', enabled=device.type == 'cuda')
    subset = base.selection_subset(data)
    best = None; best_mae = float('inf'); best_step = 0; stale = 0; history = []; started = time.time()
    amp_overflow_retries = []
    for step in range(args.max_steps + 1):
        if step % base.EVAL_EVERY == 0:
            prediction = base.predict(model,data,subset,device)
            metrics = base.metric(base.angle_error(prediction,data['angle'][subset]))
            history.append({'step':step,**metrics}); print(json.dumps(history[-1]),flush=True)
            if metrics['mae_deg'] < best_mae:
                best_mae = metrics['mae_deg']; best_step = step
                best = {k:v.detach().cpu().clone() for k,v in model.state_dict().items()}; stale = 0
            else:
                stale += 1
                if stale >= base.PATIENCE and step >= 100:
                    break
        if step == args.max_steps:
            break
        for group in optim.param_groups:
            group['lr'] = base.lr_at(step,args.max_steps,base.BQ_LR,base.BQ_WARMUP)
        model.train()
        ix = torch.as_tensor(base.train_sample(data,step),device=device,dtype=torch.long)
        query = data['frames'][ix].float(); template = data['templates'][data['template_index'][ix]].float()
        angle = torch.deg2rad(data['angle_tensor'][ix]); target = torch.stack((angle.cos(),angle.sin()),dim=1)
        for retry in range(16):
            optim.zero_grad(set_to_none=True)
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                loss, mse, penalty = objective(model(query,template),target)
            if not torch.isfinite(loss):
                raise ValueError(f'nonfinite loss at step {step}')
            scaler.scale(loss).backward(); scaler.unscale_(optim)
            grad_norm = torch.nn.utils.clip_grad_norm_(model.parameters(),base.BQ_CLIP,error_if_nonfinite=False)
            if not torch.isfinite(grad_norm):
                if not scaler.is_enabled():
                    raise ValueError(f'nonfinite unscaled gradient at step {step}')
                previous_scale = scaler.get_scale(); scaler.update(new_scale=previous_scale/2.0)
                if scaler.get_scale() >= previous_scale:
                    raise RuntimeError(f'AMP did not reduce scale at step {step}')
                amp_overflow_retries.append(step)
                print(json.dumps({'amp_overflow_step':step,'retry':retry+1,
                    'old_scale':previous_scale,'new_scale':scaler.get_scale()}),flush=True)
                continue
            scaler.step(optim); scaler.update()
            break
        else:
            raise RuntimeError(f'AMP did not stabilize after 16 retries at step {step}')
    model.load_state_dict(best)
    checkpoint = OUT/'ANGLE360_NORM.pt'
    torch.save({'model':best,'seed':base.SEED,'best_step':best_step,
        'angle_convention':'clockwise positive',
        'architecture':'unchanged steerable spatial descriptors + orientation correlation + cos/sin head',
        'loss':'cos/sin MSE + soft output-length penalty','norm_weight':NORM_WEIGHT,'norm_eps':NORM_EPS},checkpoint)
    train = evaluate_detailed(model,data,base.select_indices(data,'train'),device,OUT/'TRAIN_ANGLE_PREDICTIONS.csv')
    val = evaluate_detailed(model,data,base.select_indices(data,'val'),device,OUT/'VAL_ANGLE_PREDICTIONS.csv')
    result = {'seed':base.SEED,'best_step':best_step,'steps_completed':step,'pretraining_only':True,
        'no_angle_canonicalization':True,'loss':'cos/sin MSE + soft output-length penalty',
        'norm_weight':NORM_WEIGHT,'norm_eps':NORM_EPS,'train':train,'val':val,'history':history,
        'parameters':sum(p.numel() for p in model.parameters()),'amp_overflow_retries':amp_overflow_retries,
        'source_manifest_sha256':hashlib.sha256((base.CORPUS/'manifest.tsv').read_bytes()).hexdigest(),
        'checkpoint_sha256':hashlib.sha256(checkpoint.read_bytes()).hexdigest(),'elapsed_seconds':time.time()-started}
    (OUT/'METRICS_NORM.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print('ANGLE360_NORM_COMPLETE',flush=True)
    print(json.dumps({'best_step':best_step,'train':train['all'],'val':val['all'],
        'val_norm':val['output_norm']},indent=2),flush=True)


if __name__=='__main__':
    main()
