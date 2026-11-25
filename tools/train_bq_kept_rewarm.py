#!/usr/bin/env python3
"""Re-warmed continuation of the integrated S200 model: kept hard set vs S200-only control.

Both arms start from integrated step 400 with its optimizer state (as train_bq_audited_families)
and use a fresh schedule: linear warmup over WARMUP steps to PEAK x BQ_LR, then cosine to 0 over
STEPS (backbone at .15x, as before). Step indices continue from 400 so train_step's ramps match.
  kept     128 S200 (audited candidate bans) + 128 kept hard cases (train_bq_kept_families sampler)
  kept16   as kept, but 16 px training cases must keep the template's ink/background region counts
  control  256 S200 cases from protocol.sample_queries (the original integrated training batches)

    python tools/train_bq_kept_rewarm.py {kept|kept16|control}
"""
import json
import math
import sys
import time
from collections import Counter

import torch

import train_bq_kept_families as kept

edited, audited = kept.edited, kept.audited
trial, original = kept.trial, kept.original
STEPS, WARMUP, PEAK = 300, 15, .3
OUTS = {arm: edited.OUT.parent / f'bq_s200_rewarm_{arm}_300' for arm in ('kept', 'kept16', 'control')}


def rate(i):
    base = trial.base.previous.BQ_LR * PEAK
    if i < WARMUP:
        return base * (i + 1) / WARMUP
    return base * .5 * (1 + math.cos(math.pi * (i - WARMUP) / (STEPS - WARMUP)))


class ControlSampler:
    def __init__(self, base):
        self.base = base

    def next(self, step):
        items = original.protocol.sample_queries(self.base, step)
        return items, Counter({'original_s200': len(items)})


def run():
    arm = sys.argv[1] if len(sys.argv) > 1 else ''
    if arm not in OUTS:
        raise SystemExit(__doc__)
    out = OUTS[arm]
    out.mkdir(parents=True, exist_ok=False)
    begin = time.monotonic()
    device, base, source_audit, model, source_step = trial.prepare()
    if arm in ('kept', 'kept16'):
        combined, labels, _, _ = edited.catalogue(base, source_audit, device)
        data, start = kept.extend(combined, labels, device, kept.consistent_16px if arm == 'kept16' else None)
        print(json.dumps({'training_cases': len(data['rows']) - start,
                          'by_resolution': dict(Counter(data['rows'][i]['resolution'] for i in range(start, len(data['rows']))))}), flush=True)
        sampler = kept.KeptSampler(base, data, start)
    else:
        data, labels, sampler = base, original.Labels(base, source_audit, device), ControlSampler(base)
    optimizer = edited.baseline.new_optimizer(model)
    optimizer.load_state_dict(torch.load(original.OUT / 'BEST.pt', map_location=device, weights_only=True)['optimizer'])
    history, exposure = [], Counter()
    config = {'arm': arm, 'from_step': source_step, 'steps': STEPS, 'warmup': WARMUP, 'peak_fraction_of_bq_lr': PEAK}
    print(json.dumps(config), flush=True)
    for i in range(STEPS):
        index = source_step + i
        torch.manual_seed(original.SEED + index)
        lr = rate(i)
        optimizer.param_groups[0]['lr'], optimizer.param_groups[1]['lr'] = .15 * lr, lr
        items, info = sampler.next(index)
        loss = original.train_step(model, labels, data, optimizer, index, device, items=items)
        exposure.update(info)
        if (i + 1) % 10 == 0:
            record = {'step': index + 1, 'lr': lr, 'loss': loss, 'seconds': round(time.monotonic() - begin, 1)}
            history.append(record)
            original.save_checkpoint(out / 'PROGRESS.pt', model, optimizer, index + 1, history)
            print(json.dumps(record), flush=True)
    (out / 'TRAIN.json').write_text(json.dumps({**config, 'exposure': dict(exposure), 'history': history,
                                                'seconds': round(time.monotonic() - begin, 1)}, indent=1), encoding='utf8')


if __name__ == '__main__':
    run()
