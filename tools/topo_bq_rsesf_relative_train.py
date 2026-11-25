#!/usr/bin/env python3
"""RSESF author encoder, 400-step batch-256 reconstruction pretraining.

The author convolution construction is reused. Differentiable kernels are
generated once per optimizer update; their gradients are accumulated across
native-size chunks before one backward through the kernels. Evaluation caches
fixed kernels and template tokens. Neither optimization changes the objective,
sample sequence, effective batch, number of updates or LR schedule.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import time

import numpy as np
import torch

import topo_bq_tran_reconstruct as original
import topo_bq_rsesf_shared_kernels as optimized
import topo_bq_rsesf_relative_readout as relative
import topo_bq_rsesf_cached_step as cached_step
import topo_bq_rsesf_cached_eval as cached_eval

base = original.base
OUT = base.ROOT/'build/topo_vector_calibration_round10/bq_tran_rsesf_relative_400'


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


def write_checkpoint(path, model, opt, scaler, *, step, selection_done, history,
                     bestkey, beststep, config, elapsed_seconds, overflows):
    checkpoint = {'model': snapshot(model), 'optimizer': opt.state_dict(), 'scaler': scaler.state_dict(),
                  'step': step, 'selection_done': selection_done, 'history': history,
                  'bestkey': bestkey, 'beststep': beststep, 'config': config,
                  'elapsed_seconds': elapsed_seconds, 'torch_rng': torch.get_rng_state(),
                  'cuda_rng': torch.cuda.get_rng_state_all() if torch.cuda.is_available() else None,
                  'numpy_rng': np.random.get_state(), 'python_rng': random.getstate(), 'overflows': overflows}
    temporary = path.with_suffix('.tmp')
    torch.save(checkpoint, temporary)
    temporary.replace(path)


def restore_checkpoint(path, model, opt, scaler, config):
    saved = torch.load(path, map_location='cpu', weights_only=False)
    for key in ('architecture', 'source_commit', 'seed', 'max_steps', 'effective_case_batch', 'manifest_sha256'):
        if saved['config'][key] != config[key]:
            raise ValueError(f'checkpoint configuration mismatch: {key}')
    model.load_state_dict(saved['model'], strict=True)
    opt.load_state_dict(saved['optimizer'])
    scaler.load_state_dict(saved['scaler'])
    torch.set_rng_state(saved['torch_rng'])
    if saved['cuda_rng'] is not None:
        torch.cuda.set_rng_state_all(saved['cuda_rng'])
    np.random.set_state(saved['numpy_rng'])
    random.setstate(saved['python_rng'])
    return saved


def train(args):
    start = time.monotonic()
    device = torch.device(args.device)
    torch.set_num_threads(1)
    base.previous.seed_everything(base.SEED)
    OUT.mkdir(parents=True, exist_ok=True)
    if not args.resume and any((OUT/name).exists() for name in ('RUNNING.json', 'BEST.pt', 'METRICS.json', 'CHECKPOINT.pt')):
        raise FileExistsError('refusing to overwrite experiment')
    if args.resume and not (OUT/'CHECKPOINT.pt').exists():
        raise FileNotFoundError('resume requested but no complete checkpoint exists')
    if args.resume and (OUT/'METRICS.json').exists():
        raise FileExistsError('the experiment has already completed')
    original.batching.parallel_cap = parallel_cap
    data = original.prepare(base.load_metadata(device), device)
    model = relative.RelativeReadoutRSESF().to(device)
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
        'encoder': 'author UNet first four encoder levels, base width 24, four scales and eight orientations',
        'adapter': 'relative rotation/scale attention histograms at each spatial position and head, concatenated to content before original 66-value field output',
        'parameters': sum(p.numel() for p in model.parameters()),
        'from_scratch': True, 'standalone_field_only': True, 'pretraining_only': True,
        'seed': base.SEED, 'early_stopping': False, 'max_steps': args.max_steps,
        'effective_case_batch': original.batching.BATCH,
        'sampling': 'online; 64 training structures x4 cases, positive template only',
        'parallel_caps': {'32': 128, '33_to_45': 64, '46_to_64': 48, 'larger': 24},
        'optimization': 'author differentiable filters generated once per optimizer update; filter gradients accumulated over chunks; broadcast attention bias',
        'optimization_numerics': 'floating-point accumulation order differs; same-data first-three-step loss checked against author implementation',
        'evaluation_optimization': 'fixed author kernels and template tokens cached; 320-case score checked against uncached evaluation',
        'input': 'native foreground crop, square pad minimum 32, no resize before field prediction',
        'target': 'corresponding template, aspect-preserving resize and center pad to 32x32',
        'output': 'native input resampled directly to 32x32 using one learned invertible coordinate field',
        'angle_supervision': False, 'extra_angle_head': False,
        'loss': '1 - soft Dice + symmetric foreground distance + small local-field penalty',
        'geometry_weight': original.GEOMETRY_WEIGHT, 'field_regularizer_weight': original.FIELD_WEIGHT,
        'local_shift_limit': original.field.LOCAL_SHIFT, 'local_log_scale_limit': original.field.LOCAL_LOG_SCALE,
        'model_selection': 'mean soft Dice on fixed 320 held-out-structure cases; every 50 steps',
        'lr_schedule_steps': original.batching.SCHEDULE_STEPS,
        'lr_warmup_steps': original.batching.WARMUP,
        'grad_scaler_initial_scale': 1024.,
        'checkpoint_every_steps': 10,
        'memory_management': 'release unused CUDA cached blocks after each optimizer step starting after resume at step 300; batch and normalization unchanged',
        'manifest_sha256': hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest(),
    }
    history, overflows = [], []
    bestkey, beststep, first_step, selection_done, prior_elapsed = None, None, 0, False, 0.
    if args.resume:
        saved = restore_checkpoint(OUT/'CHECKPOINT.pt', model, opt, scaler, config)
        first_step, selection_done = int(saved['step']), bool(saved['selection_done'])
        history, bestkey, beststep = saved['history'], saved['bestkey'], saved['beststep']
        overflows = saved.get('overflows', [])
        if bestkey is not None and not (OUT/'BEST.pt').exists():
            raise FileNotFoundError('checkpoint references a missing BEST.pt')
        prior_elapsed = float(saved['elapsed_seconds'])
        print(json.dumps({'resume_step': first_step, 'selection_done': selection_done,
                          'previous_elapsed_seconds': round(prior_elapsed, 1)}), flush=True)
    (OUT/'RUNNING.json').write_text(json.dumps(config, indent=2)+'\n', encoding='utf8')
    selection_ids = [data['name_index'][data['rows'][i]['structure']] for i in subset]
    full_val = base.previous.select_indices(data, 'val')

    def checkpoint(step, already_selected):
        write_checkpoint(OUT/'CHECKPOINT.pt', model, opt, scaler, step=step,
                         selection_done=already_selected, history=history,
                         bestkey=bestkey, beststep=beststep, config=config,
                         elapsed_seconds=prior_elapsed+time.monotonic()-start, overflows=overflows)

    def select(step):
        nonlocal bestkey, beststep
        evaluator = cached_eval.CachedEvaluation(model, data, selection_ids, device)
        stats = evaluator.evaluate(data, subset, device)
        record = {'step': step, **stats}
        history.append(record)
        print(json.dumps({'selection': record}), flush=True)
        key = (stats['all']['soft_dice_mean'], stats['all']['hard_iou_mean'], -step)
        if bestkey is None or key > bestkey:
            bestkey, beststep = key, step
            torch.save({'model': snapshot(model), 'step': step, 'architecture': config['architecture'],
                        'selection': record, 'config': config}, OUT/'BEST.pt')
        del evaluator
        if device.type == 'cuda':
            torch.cuda.empty_cache()

    for step in range(first_step, args.max_steps+1):
        if step % base.previous.EVAL_EVERY == 0 and not (step == first_step and selection_done):
            checkpoint(step, False)
            select(step)
            checkpoint(step, True)
        if step == args.max_steps:
            break
        for group in opt.param_groups:
            group['lr'] = base.previous.lr_at(step, original.batching.SCHEDULE_STEPS,
                                              base.previous.BQ_LR, original.batching.WARMUP)
        begin = time.monotonic()
        result = cached_step.delayed_step(model, data, original.sample_queries(data, step), opt, scaler, device)
        if device.type == 'cuda':
            result['cuda_allocated_bytes'] = torch.cuda.memory_allocated(device)
            result['cuda_reserved_bytes_before_release'] = torch.cuda.memory_reserved(device)
            torch.cuda.empty_cache()
            result['cuda_reserved_bytes_after_release'] = torch.cuda.memory_reserved(device)
        if result['overflow_retries']:
            overflows.append({'step': step+1, 'retries': result['overflow_retries']})
        if (step+1) % 10 == 0:
            checkpoint(step+1, False)
        if step == 0 or (step+1) % 10 == 0:
            print(json.dumps({'train_step': step+1, **result, 'step_seconds': round(time.monotonic()-begin, 2),
                              'elapsed_seconds': round(prior_elapsed+time.monotonic()-start, 1)}), flush=True)
    if history[-1]['step'] != args.max_steps:
        select(args.max_steps)
    torch.save({'model': snapshot(model), 'step': args.max_steps, 'architecture': config['architecture'],
                'config': config}, OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt', map_location=device, weights_only=False)['model'])
    all_ids = [data['name_index'][data['rows'][i]['structure']] for i in [*full_val, *train_subset]]
    evaluator = cached_eval.CachedEvaluation(model, data, all_ids, device)
    val = evaluator.evaluate(data, full_val, device, csv_path=OUT/'VAL_RECONSTRUCTION.csv',
                             preview_path=OUT/'VAL_EXAMPLES.png')
    train_sample = evaluator.evaluate(data, train_subset, device, csv_path=OUT/'TRAIN_SAMPLE_RECONSTRUCTION.csv')
    elapsed = prior_elapsed+time.monotonic()-start
    metrics = {**config, 'steps_completed': args.max_steps,
               'training_case_presentations': args.max_steps*original.batching.BATCH,
               'best_step': beststep, 'selection_history': history, 'validation': val,
               'train_sample': train_sample, 'amp_overflows': overflows, 'elapsed_seconds': elapsed,
               'interpretation': 'correct template supplied; measures reconstruction, not recognition ranking'}
    (OUT/'METRICS.json').write_text(json.dumps(metrics, indent=2)+'\n', encoding='utf8')
    (OUT/'RUNNING.json').unlink()
    print(json.dumps({'complete': True, 'steps_completed': args.max_steps,
                      'case_presentations': metrics['training_case_presentations'],
                      'best_step': beststep, 'elapsed_seconds': round(elapsed, 1)}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--device', default='cuda')
    parser.add_argument('--max-steps', type=int, default=400)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    if args.max_steps <= 0:
        raise ValueError('max steps must be positive')
    train(args)


if __name__ == '__main__':
    main()
