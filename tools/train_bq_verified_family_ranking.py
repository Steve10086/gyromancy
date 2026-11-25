#!/usr/bin/env python3
"""Compare a family ranking loss with a matched continuation on verified kept views."""

import csv
import json
import math
import time
from collections import Counter, defaultdict
from functools import lru_cache

import numpy as np
from PIL import Image
import torch
from torch.nn import functional as F

import eval_bq_kept_bank as evaluation
import train_bq_kept_families as kept
import train_bq_kept_rewarm as rewarm
from s200_family_topology_filter import topology


edited, trial, original = kept.edited, kept.trial, kept.original
OUT = edited.OUT.parent / 'bq_verified_family_ranking_120'
SOURCE = rewarm.OUTS['kept16'] / 'PROGRESS.pt'
STEPS, WARMUP, PEAK = 120, 10, .20
LOSS_WEIGHT, SCORE_MARGIN = .75, .50


@lru_cache(maxsize=None)
def canonical_counts(path):
    with Image.open(kept.CORPUS / path) as image:
        return '/'.join(map(str, topology(image.convert('L'), 32)))


def verified(row):
    return row['status'] == 'kept' and row['case_topology'] == canonical_counts(row['template_path'])


def family_objective(data, start):
    roster = data['name_index']
    negatives = {i: {roster[name] for name in kept.names(row['visible_family_negatives'])}
                 for i, row in enumerate(data['rows'][start:], start)}

    def loss(items, logits):
        included = logits.new_tensor([[candidate in negatives.get(i, ()) for candidate in ids[1:]]
                                      for i, ids in items], dtype=torch.bool)
        scores = logits.float()
        gaps = F.softplus(scores[:, 1:] - scores[:, :1] + SCORE_MARGIN)
        by_case = (gaps * included).sum(-1) / included.sum(-1).clamp(min=1)
        return LOSS_WEIGHT * by_case.mean()

    return loss


def train(arm, model, optimizer, labels, data, sampler, device, source_step, ranking_auxiliary, *,
          output=OUT, geometry_auxiliary=None):
    path = output / f'{arm.upper()}.pt'
    exposure, used, history = Counter(), set(), []
    begin = time.monotonic()
    for k in range(STEPS):
        index = source_step + k
        torch.manual_seed(original.SEED + index)
        if k < WARMUP:
            factor = (k + 1) / WARMUP
        else:
            factor = .5 * (1 + math.cos(math.pi * (k - WARMUP) / (STEPS - WARMUP)))
        rate = PEAK * factor * trial.base.previous.BQ_LR
        optimizer.param_groups[0]['lr'], optimizer.param_groups[1]['lr'] = .15 * rate, rate
        items, info = sampler.next(index)
        scores = original.train_step(model, labels, data, optimizer, index, device, items=items,
                                     ranking_auxiliary=ranking_auxiliary, geometry_auxiliary=geometry_auxiliary)
        exposure.update(info)
        used.update(i for i, _ in items)
        if (k + 1) % 20 == 0:
            record = {'step': index + 1, 'lr': rate, 'loss': scores, 'seconds': round(time.monotonic() - begin, 1)}
            history.append(record)
            original.save_checkpoint(path, model, optimizer, index + 1, history)
            print(json.dumps({'arm': arm, **record}), flush=True)
    return {'steps': history, 'exposure': dict(exposure), 'distinct_queries': len(used)}, used


def probes(base, device):
    with (kept.LABELS / 'CASES.tsv').open(encoding='utf8', newline='') as file:
        cases = list(csv.DictReader(file, delimiter='\t'))
    pool = {row['image_path'] for row in cases}
    groups = {row['source_case'] for row in cases}
    definitions = {
        'validation': ('val', 0, None),
        'train_pool': ('train', 80, lambda row: row['image_path'] in pool),
        'other_train_groups': ('train', 80, lambda row: row['source_case'] not in groups),
    }
    result = {}
    for name, (split, families, select) in definitions.items():
        data, indices = evaluation.bank_data(base, device, split, families, select)
        result[name] = (data, [i for i in indices if verified(data['rows'][i])])
    if len(result['validation'][1]) != 544:
        raise ValueError('The verified validation cohort differs from the prior analysis')
    return result


def paired(reference, treatment, data):
    previous = {r['index']: r['rank'] for r in reference}
    if previous.keys() != {r['index'] for r in treatment}:
        raise ValueError('Paired evaluation inputs differ')
    by_family = defaultdict(list)
    for r in treatment:
        change = int(r['rank'] == 1) - int(previous[r['index']] == 1)
        by_family[data['parents'][r['structure']]].append(change)
    sums = np.array([sum(values) for values in by_family.values()])
    sizes = np.array([len(values) for values in by_family.values()])
    rng = np.random.default_rng(2026)
    sample = rng.integers(len(sums), size=(10000, len(sums)))
    diffs = sums[sample].sum(1) / sizes[sample].sum(1)
    return {'newly_correct': sum(v == 1 for values in by_family.values() for v in values),
            'newly_wrong': sum(v == -1 for values in by_family.values() for v in values),
            'family_bootstrap_95': np.quantile(diffs, [.025, .975]).tolist()}


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    begin = time.monotonic()
    device, base, audit, model, _ = trial.prepare()
    combined, labels, _, _ = edited.catalogue(base, audit, device)
    data, start = kept.extend(combined, labels, device, verified)
    sampler = kept.KeptSampler(base, data, start)
    print(json.dumps({'labelled_verified': len(data['rows']) - start,
                      'eligible_verified': sum(map(len, sampler.options.values()))}), flush=True)
    if len(data['rows']) - start != 7056 or sum(map(len, sampler.options.values())) != 6567:
        raise ValueError('Training data differs from the verified cohort')
    source = torch.load(SOURCE, map_location='cpu', weights_only=True)
    if source['step'] != 700:
        raise ValueError('Expected the kept16 checkpoint at step 700')

    histories, seen = {}, {}
    for arm, objective in [('control', None), ('family', family_objective(data, start))]:
        model.load_state_dict(source['model'])
        optimizer = edited.baseline.new_optimizer(model)
        optimizer.load_state_dict(torch.load(SOURCE, map_location='cpu', weights_only=True)['optimizer'])
        histories[arm], seen[arm] = train(arm, model, optimizer, labels, data, sampler, device, source['step'], objective)
    if seen['control'] != seen['family'] or histories['control']['exposure'] != histories['family']['exposure']:
        raise ValueError('Continuation arms had different exposure')

    reports = {}
    cohorts = probes(base, device)
    for group, (bank, indices) in cohorts.items():
        ranks = {}
        for name, path in [('initial', SOURCE), ('control', OUT / 'CONTROL.pt'), ('family', OUT / 'FAMILY.pt')]:
            model.load_state_dict(torch.load(path, map_location='cpu', weights_only=True)['model'])
            ranks[name] = evaluation.chooser(model, bank, indices, device)
            edited.audit.save_csv(OUT / f'{group.upper()}_{name.upper()}.csv', ranks[name])
        report = {name: edited.expanded_report(rows, bank) for name, rows in ranks.items()}
        report['family_vs_control'] = paired(ranks['control'], ranks['family'], bank)
        report['family_vs_initial'] = paired(ranks['initial'], ranks['family'], bank)
        reports[group] = report
        print(json.dumps({'group': group, **{name: report[name]['all'] for name in ranks}}), flush=True)
    result = {'protocol': {'source': str(SOURCE), 'steps': STEPS, 'batch': original.protocol.BATCH,
                           'warmup': WARMUP, 'peak_lr_fraction': PEAK, 'family_loss_weight': LOSS_WEIGHT,
                           'family_score_margin': SCORE_MARGIN},
              'training': histories, 'evaluation': reports, 'seconds': round(time.monotonic() - begin, 1)}
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf8')


if __name__ == '__main__':
    run()
