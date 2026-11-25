#!/usr/bin/env python3
"""8x8 shared-stem invertible field, reconstruction plus angle supervision.

This isolates the field with the same positive-pair protocol as
topo_bq_tran_reconstruct.py. It does not train a recognition/confidence head.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_shared_field_cpu as shared
import topo_bq_tran as base
import topo_bq_tran_longrange as field
import topo_bq_tran_rank_batch256 as batching
import topo_bq_tran_reconstruct as reconstruction

OUT = base.ROOT / 'build/topo_vector_calibration_round10/bq_shared_field8_angle_reconstruct'
ANGLE_WEIGHT = 1.0


class SharedFieldReconstruction(nn.Module):
    """Exactly the 8x8 field-prediction path of the CPU prototype."""
    def __init__(self):
        super().__init__()
        prototype = shared.SharedFieldModel(8)
        self.stem = prototype.stem
        self.stage0 = prototype.stages[0]
        self.field_project = prototype.field_project
        self.field_position = prototype.field_position
        self.field_attention = prototype.field_attention
        self.field_head = prototype.field_head

    def tokens(self, image):
        feature = self.stage0(self.stem(image), None)
        side = feature.shape[-1]
        if feature.shape[-2] != side:
            raise ValueError('expected square input')
        k = (side + 7) // 8
        pad = 8*k - side
        if pad:
            feature = F.pad(feature, (0, pad, 0, pad))
        feature = F.avg_pool2d(feature, kernel_size=k, stride=k)
        xy = base.unit_grid(8, 8, 1, feature.device).flatten(1, 2)
        return self.field_project(feature.flatten(2).transpose(1, 2)) + self.field_position(xy)

    def field_parameters(self, query, template):
        q, t = self.tokens(query), self.tokens(template)
        k, v = self.field_attention.kv(t)
        out = self.field_attention.attend(q, self.field_attention.qh(q), k, v)
        q = q.expand(out.shape[0], -1, -1)
        return self.field_head(torch.cat((q, out), dim=-1).flatten(1))

    def forward(self, query, template):
        params = self.field_parameters(query, template)
        grid = field.field_points(params, base.unit_grid(32, 32, len(params), query.device))
        aligned = F.grid_sample(query.float(), grid, mode='bilinear', padding_mode='zeros', align_corners=False)
        return aligned, params


def losses(model, data, items, device):
    query, query_distance, template, template_distance = reconstruction.make_batch(data, items, device)
    output, params = model(query, template)
    dice, _, _ = reconstruction.reconstruction_scores(output, template)
    geometry = field.long_range_loss(params, query, query_distance, template, template_distance)
    regularizer = params[:, 2:].float().square().mean()
    radians = torch.tensor([float(data['rows'][i]['angle']) for i, _ in items],
                           dtype=torch.float32, device=device) * (math.pi / 180)
    target = torch.stack((radians.cos(), radians.sin()), dim=1)
    angle = F.mse_loss(params[:, :2].float(), target)
    return 1-dice.mean(), geometry, regularizer, angle


def do_step(model, data, items, opt, scaler, device):
    chunks = batching.split_batches(data, items)
    for retry in range(16):
        model.train()
        opt.zero_grad(set_to_none=True)
        totals = np.zeros(4)
        for side, chunk in chunks:
            with torch.autocast(device_type='cuda', dtype=torch.float16, enabled=device.type == 'cuda'):
                dice, geometry, regularizer, angle = losses(model, data, chunk, device)
                total = (dice + reconstruction.GEOMETRY_WEIGHT*geometry
                         + reconstruction.FIELD_WEIGHT*regularizer + ANGLE_WEIGHT*angle)
            if not torch.isfinite(total):
                raise ValueError('non-finite loss')
            scaler.scale(total*(len(chunk)/len(items))).backward()
            totals += np.array([float(v.detach()) for v in (dice, geometry, regularizer, angle)])*len(chunk)/len(items)
        scaler.unscale_(opt)
        norm = torch.nn.utils.clip_grad_norm_(model.parameters(), base.previous.BQ_CLIP, error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():
                raise ValueError('non-finite gradient')
            old = scaler.get_scale()
            scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry':retry+1, 'old_scale':old}), flush=True)
            continue
        scaler.step(opt)
        scaler.update()
        return {'dice_loss':float(totals[0]), 'symmetric_distance':float(totals[1]),
                'field_unweighted':float(totals[2]), 'angle_mse':float(totals[3]),
                'gradient_norm':float(norm), 'cases':len(items),
                'parallel_cases_max':max(len(c) for _, c in chunks),
                'chunks':[{'side':s, 'cases':len(c)} for s,c in chunks], 'overflow_retries':retry}
    raise RuntimeError('AMP failed to stabilize')


def angle_stats(path):
    with path.open(encoding='utf8', newline='') as stream:
        rows = list(csv.DictReader(stream))
    def stats(block):
        if not block:
            return {'count':0}
        error = np.array([abs((float(r['internal_rotation_deg'])-float(r['true_angle'])+180)%360-180) for r in block])
        return {'count':len(block), 'mae_deg':float(error.mean()), 'median_deg':float(np.median(error)),
                'within_10_deg':int((error <= 10).sum()), 'within_30_deg':int((error <= 30).sum()),
                'opposite_over_150_deg':int((error >= 150).sum())}
    return {'all':stats(rows),
            'original_exact_45':stats([r for r in rows if int(r['variant']) == 0 and abs(float(r['true_angle'])-45)<1e-6]),
            'by_resolution':{str(z):stats([r for r in rows if int(r['resolution']) == z]) for z in (16,24,32,48,64,128)},
            'random_angle_bins':{f'{45*i}-{45*(i+1)}':stats([r for r in rows if int(r['variant']) != 0 and 45*i <= float(r['true_angle']) < 45*(i+1)]) for i in range(8)}}


def evaluate(model, data, indices, device, path, preview=None):
    result = reconstruction.evaluate(model, data, indices, device, csv_path=path, preview_path=preview)
    result['angle'] = angle_stats(path)
    return result


def preflight(device):
    torch.set_num_threads(1)
    base.previous.seed_everything(base.SEED)
    data = reconstruction.prepare(base.load_metadata(device), device)
    model = SharedFieldReconstruction().to(device)
    items = reconstruction.sample_queries(data, 0)
    chunks = batching.split_batches(data, items)
    if len(items) != 256 or max(len(c) for _, c in chunks) <= 16:
        raise AssertionError('batch size / parallelism mismatch')
    small = next(c[:2] for _, c in chunks if len(c) >= 2)
    model.eval()
    dice, geometry, regularizer, angle = losses(model, data, small, device)
    grad = torch.autograd.grad(angle, (model.field_head[-1].weight, model.stem.coefficients), retain_graph=False)
    if any(not torch.isfinite(g).all() or g.norm() <= 0 for g in grad):
        raise AssertionError('angle supervision does not reach field head and shared stem')
    prototype = shared.SharedFieldModel(8).to(device).eval()
    prototype.stem.load_state_dict(model.stem.state_dict())
    prototype.stages[0].load_state_dict(model.stage0.state_dict())
    for name in ('field_project', 'field_position', 'field_attention', 'field_head'):
        getattr(prototype, name).load_state_dict(getattr(model, name).state_dict())
    q, _, t, _ = reconstruction.make_batch(data, small, device)
    with torch.inference_mode():
        qt = prototype.field_tokens(prototype.shallow(q), q.shape[-1])
        tt = prototype.field_tokens(prototype.shallow(t), t.shape[-1])
        k, v = prototype.field_attention.kv(tt)
        fused = prototype.field_attention.attend(qt, prototype.field_attention.qh(qt), k, v)
        reference = prototype.field_head(torch.cat((qt, fused), dim=-1).flatten(1))
        implementation_error = float((model.field_parameters(q, t)-reference).abs().max())
    if implementation_error > 1e-5:
        raise AssertionError(f'CPU benchmark field path differs: {implementation_error}')
    del prototype, q, t, qt, tt, k, v, fused, reference
    # Check the raw (cos,sin) label convention against the prior alignment pipeline.
    import topo_bq_angle360_joint as prior
    p = torch.zeros(1, 2+base.COUPLINGS*4*base.CONTROL_POINTS, device=device)
    p[0, 1] = 1
    sample = torch.arange(1024, device=device, dtype=torch.float32).reshape(1,1,32,32)
    ours = F.grid_sample(sample, field.field_points(p, base.unit_grid(32,32,1,device)), align_corners=False)
    expected = prior.align_query_map(sample, torch.tensor([math.pi/2], device=device))
    convention_error = float((ours-expected).abs().max())
    if convention_error > 1e-3:
        raise AssertionError(f'angle convention mismatch: {convention_error}')
    opt = torch.optim.AdamW(model.parameters(), lr=base.previous.BQ_LR, weight_decay=base.previous.BQ_WD)
    scaler = torch.amp.GradScaler('cuda', enabled=device.type == 'cuda')
    if device.type == 'cuda':
        torch.cuda.reset_peak_memory_stats()
    start = time.time()
    metrics = do_step(model, data, items, opt, scaler, device)
    if device.type == 'cuda':
        torch.cuda.synchronize()
    print(json.dumps({'angle_convention_error':convention_error, 'cpu_prototype_field_error':implementation_error,
        'angle_gradient_to_head':float(grad[0].norm()), 'angle_gradient_to_shared_stem':float(grad[1].norm()),
        'step':metrics, 'peak_gib':torch.cuda.max_memory_allocated()/2**30 if device.type == 'cuda' else None,
        'seconds':round(time.time()-start,2)}), flush=True)


def train(args):
    device = torch.device(args.device)
    torch.set_num_threads(1)
    base.previous.seed_everything(base.SEED)
    OUT.mkdir(parents=True, exist_ok=True)
    if any((OUT/n).exists() for n in ('RUNNING.json','BEST.pt','METRICS.json')):
        raise FileExistsError('refusing overwrite')
    data = reconstruction.prepare(base.load_metadata(device), device)
    model = SharedFieldReconstruction().to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=base.previous.BQ_LR, weight_decay=base.previous.BQ_WD)
    scaler = torch.amp.GradScaler('cuda', enabled=device.type == 'cuda')
    rng = np.random.default_rng(base.SEED)
    subset = [int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name], size=4, replace=False)]
    rng_train = np.random.default_rng(base.SEED+1)
    train_subset = [int(i) for name in sorted(data['split']['train']) for i in rng_train.choice(data['groups'][name], size=4, replace=False)]
    config = {'architecture':getattr(model, 'architecture_name', 'shared_direction_stem_field_8x8'), 'seed':base.SEED, 'from_scratch':True,
        'standalone_field_only':True, 'pretraining_only':True, 'early_stopping':False, 'max_steps':args.max_steps,
        'effective_case_batch':batching.BATCH, 'sampling':'online; 64 training structures x4 cases, positive template only',
        'input':'native foreground crop, square pad minimum 32, no resize before field prediction',
        'target':'corresponding template, aspect-preserving resize and center pad to 32x32',
        'output':'native input resampled to 32x32 using one learned invertible coordinate field',
        'extra_angle_head':False, 'confidence_head':False, 'angle_supervision':True,
        'angle_targets':'raw field rotation cos/sin, clockwise labels; positive pair only; no inference labels',
        'angle_loss_weight':ANGLE_WEIGHT, 'geometry_weight':reconstruction.GEOMETRY_WEIGHT,
        'field_regularizer_weight':reconstruction.FIELD_WEIGHT,
        'loss':'1 - soft Dice + symmetric foreground distance + small local-field penalty + cos/sin MSE',
        'model_selection':'mean soft Dice on fixed 320 held-out-structure cases',
        'lr_schedule_steps':batching.SCHEDULE_STEPS, 'lr_warmup_steps':batching.WARMUP,
        'manifest_sha256':hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest(),
        'parameters':sum(p.numel() for p in model.parameters())}
    config.update(getattr(model, 'experiment_config', {}))
    (OUT/'RUNNING.json').write_text(json.dumps(config, indent=2)+'\n', encoding='utf8')
    history=[]; bestkey=None; beststep=0; start=time.time(); overflows=[]
    for step in range(args.max_steps+1):
        if step % base.previous.EVAL_EVERY == 0:
            stats = evaluate(model, data, subset, device, OUT/'SELECTION.csv')
            record = {'step':step, **stats}
            history.append(record)
            print(json.dumps({'selection':record}), flush=True)
            key=(stats['all']['soft_dice_mean'], stats['all']['hard_iou_mean'], -step)
            if bestkey is None or key>bestkey:
                bestkey, beststep = key, step
                snapshot = {k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
                torch.save({'model':snapshot, 'step':step, 'architecture':config['architecture'],
                            'selection':record, 'config':config}, OUT/'BEST.pt')
        if step == args.max_steps:
            break
        for group in opt.param_groups:
            group['lr'] = base.previous.lr_at(step, batching.SCHEDULE_STEPS, base.previous.BQ_LR, batching.WARMUP)
        result = do_step(model, data, reconstruction.sample_queries(data, step), opt, scaler, device)
        if result['overflow_retries']:
            overflows.append({'step':step, 'retries':result['overflow_retries']})
        if (step+1)%10 == 0:
            print(json.dumps({'train_step':step+1, **result, 'seconds':round(time.time()-start,1)}), flush=True)
    final = {k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
    torch.save({'model':final, 'step':step, 'architecture':config['architecture'], 'config':config}, OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt', map_location=device, weights_only=False)['model'])
    val = evaluate(model,data,base.previous.select_indices(data,'val'),device,OUT/'VAL_RECONSTRUCTION.csv',OUT/'VAL_EXAMPLES.png')
    training = evaluate(model,data,train_subset,device,OUT/'TRAIN_SAMPLE_RECONSTRUCTION.csv')
    report = {**config, 'steps_completed':step, 'best_step':beststep, 'selection_history':history,
              'validation':val, 'train_sample':training, 'amp_overflows':overflows,
              'elapsed_seconds':time.time()-start,
              'interpretation':'correct template supplied; evaluate field reconstruction and angle, not recognition accuracy'}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink()
    print('BQ_SHARED_FIELD8_ANGLE_RECONSTRUCTION_COMPLETE', flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--device', default='cuda')
    parser.add_argument('--max-steps', type=int, default=400)
    parser.add_argument('--preflight', action='store_true')
    args=parser.parse_args()
    if args.preflight:
        preflight(torch.device(args.device))
    else:
        train(args)


if __name__ == '__main__':
    main()
