#!/usr/bin/env python3
"""Time-budgeted RSESF author-encoder reconstruction pretraining.

Uses the original 4x4 reconstruction data, sampling, loss, effective batch,
learning-rate schedule and validation. A wall-clock limit replaces the normal
fixed 400-step endpoint; no patience-based early stopping or angle supervision.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time

import numpy as np
import torch

import topo_bq_tran_reconstruct as original
import topo_bq_rsesf_author_adapter as author

base = original.base
OUT = base.ROOT/'build/topo_vector_calibration_round10/bq_tran_rsesf_author_timed'


def parallel_cap(side):
    if side <= 32:
        return 128
    if side <= 45:
        return 64
    if side <= 64:
        return 48
    return 24


def snapshot(model):
    return {key: value.detach().cpu().clone() for key, value in model.state_dict().items()}


def train(args):
    wall_start = time.monotonic()
    device = torch.device(args.device)
    torch.set_num_threads(1)
    base.previous.seed_everything(base.SEED)
    OUT.mkdir(parents=True, exist_ok=True)
    if any((OUT/name).exists() for name in ('RUNNING.json', 'BEST.pt', 'METRICS.json')):
        raise FileExistsError('refusing to overwrite experiment')
    original.batching.parallel_cap = parallel_cap
    data = original.prepare(base.load_metadata(device), device)
    model = author.RSESFAuthorEncoderGroupField().to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=base.previous.BQ_LR, weight_decay=base.previous.BQ_WD)
    scaler = torch.amp.GradScaler('cuda', init_scale=1024., enabled=device.type == 'cuda')
    rng = np.random.default_rng(base.SEED)
    subset = [int(i) for name in sorted(data['split']['val'])
              for i in rng.choice(data['groups'][name], size=4, replace=False)]
    train_rng = np.random.default_rng(base.SEED+1)
    train_subset = [int(i) for name in sorted(data['split']['train'])
                    for i in train_rng.choice(data['groups'][name], size=4, replace=False)]
    config = {
        'architecture': model.architecture_name,
        'source': 'https://github.com/ynulonger/RSESF',
        'source_commit': 'ba8b699f02555ee4b00e8c067f4a9cfcdd916970',
        'encoder': 'author UNet first four encoder levels, base width 24, four scales and eight orientation channels',
        'adapter': '32 group tokens per 4x4 spatial position, relative-group cross-attention, group mean, original field head',
        'from_scratch': True, 'standalone_field_only': True, 'pretraining_only': True,
        'seed': base.SEED, 'early_stopping': False, 'max_steps': args.max_steps,
        'time_budget_seconds': args.time_budget, 'evaluation_reserve_seconds': args.eval_reserve,
        'effective_case_batch': original.batching.BATCH,
        'sampling': 'online; 64 training structures x4 cases, positive template only',
        'parallel_caps': {'32': 128, '33_to_45': 64, '46_to_64': 48, 'larger': 24},
        'input': 'native foreground crop, square pad minimum 32, no resize before field prediction',
        'target': 'corresponding template, aspect-preserving resize and center pad to 32x32',
        'output': 'native input resampled directly to 32x32 using one learned invertible coordinate field',
        'angle_supervision': False, 'extra_angle_head': False,
        'loss': '1 - soft Dice + symmetric foreground distance + small local-field penalty',
        'geometry_weight': original.GEOMETRY_WEIGHT, 'field_regularizer_weight': original.FIELD_WEIGHT,
        'local_shift_limit': original.field.LOCAL_SHIFT, 'local_log_scale_limit': original.field.LOCAL_LOG_SCALE,
        'model_selection': 'mean soft Dice on fixed 320 held-out-structure cases; every 50 steps and final',
        'lr_schedule_steps': original.batching.SCHEDULE_STEPS,
        'lr_warmup_steps': original.batching.WARMUP,
        'grad_scaler_initial_scale': 1024.,
        'manifest_sha256': hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest(),
        'note': 'time-bounded experiment; compare actual updates and sample count to 400-step baseline',
    }
    (OUT/'RUNNING.json').write_text(json.dumps(config, indent=2)+'\n', encoding='utf8')
    history, overflows = [], []
    bestkey, beststep, step = None, None, 0
    stop_reason = 'step_limit'
    last_step_seconds = None

    def select():
        nonlocal bestkey, beststep
        stats = original.evaluate(model, data, subset, device)
        record = {'step': step, **stats}
        history.append(record)
        print(json.dumps({'selection': record}), flush=True)
        key = (stats['all']['soft_dice_mean'], stats['all']['hard_iou_mean'], -step)
        if bestkey is None or key > bestkey:
            bestkey, beststep = key, step
            torch.save({'model': snapshot(model), 'step': step, 'architecture': config['architecture'],
                        'selection': record, 'config': config}, OUT/'BEST.pt')

    select()
    while step < args.max_steps:
        elapsed = time.monotonic()-wall_start
        estimated_next = last_step_seconds if last_step_seconds is not None else 0.
        if elapsed + estimated_next + args.eval_reserve >= args.time_budget:
            stop_reason = 'time_budget'
            break
        for group in opt.param_groups:
            group['lr'] = base.previous.lr_at(step, original.batching.SCHEDULE_STEPS,
                                              base.previous.BQ_LR, original.batching.WARMUP)
        begin = time.monotonic()
        result = original.do_step(model, data, original.sample_queries(data, step), opt, scaler, device)
        last_step_seconds = time.monotonic()-begin
        step += 1
        if result['overflow_retries']:
            overflows.append({'step': step, 'retries': result['overflow_retries']})
        if step % 10 == 0:
            print(json.dumps({'train_step': step, **result, 'step_seconds': round(last_step_seconds, 2),
                              'elapsed_seconds': round(time.monotonic()-wall_start, 1)}), flush=True)
        if step % base.previous.EVAL_EVERY == 0:
            select()
    if not history or history[-1]['step'] != step:
        select()
    torch.save({'model': snapshot(model), 'step': step, 'architecture': config['architecture'],
                'config': config}, OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt', map_location=device, weights_only=False)['model'])
    val = original.evaluate(model, data, base.previous.select_indices(data, 'val'), device,
                            csv_path=OUT/'VAL_RECONSTRUCTION.csv', preview_path=OUT/'VAL_EXAMPLES.png')
    train_sample = original.evaluate(model, data, train_subset, device,
                                     csv_path=OUT/'TRAIN_SAMPLE_RECONSTRUCTION.csv')
    elapsed = time.monotonic()-wall_start
    metrics = {**config, 'stop_reason': stop_reason, 'steps_completed': step,
               'training_case_presentations': step*original.batching.BATCH,
               'baseline_400_step_case_presentations': 400*original.batching.BATCH,
               'best_step': beststep, 'selection_history': history, 'validation': val,
               'train_sample': train_sample, 'amp_overflows': overflows,
               'elapsed_seconds': elapsed,
               'interpretation': 'correct template supplied; measures reconstruction, not recognition ranking'}
    (OUT/'METRICS.json').write_text(json.dumps(metrics, indent=2)+'\n', encoding='utf8')
    (OUT/'RUNNING.json').unlink()
    print(json.dumps({'complete': True, 'stop_reason': stop_reason, 'steps_completed': step,
                      'case_presentations': metrics['training_case_presentations'],
                      'best_step': beststep, 'elapsed_seconds': round(elapsed, 1)}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--device', default='cuda')
    parser.add_argument('--max-steps', type=int, default=400)
    parser.add_argument('--time-budget', type=float, default=1590.)
    parser.add_argument('--eval-reserve', type=float, default=360.)
    args = parser.parse_args()
    if args.time_budget <= args.eval_reserve or args.max_steps <= 0:
        raise ValueError('time budget must exceed the evaluation reserve; max steps must be positive')
    train(args)


if __name__ == '__main__':
    main()
