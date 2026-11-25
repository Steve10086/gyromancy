#!/usr/bin/env python3
"""Train the 4x4 liquid field on the filtered edited-family hard set (kept cases).

Protocol = topo_bq_sync_pretrain (S200 run): ReconstructionField, seed, 400 steps, batch 256
(64 templates x 4 distinct sectors), AdamW + same LR warmup/schedule, AMP, evaluation every
EVAL_EVERY steps, BEST = max (soft Dice, hard IoU) on the selection set.
Validation is aligned with S200: the selection set is the same 4 cases per S200 validation
structure (same RNG draw), and the final report evaluates BEST on the S200 validation cases
excluding the selection (11,200), with the same evaluator (by resolution, angle bins,
final-field angle). Extra: the hard-set validation (kept cases of validation families).

Only the training pool differs: kept cases (s200_family_corpus_v1/FILTER.tsv) of
training-split templates that have kept cases in all 6 sectors (the sampler needs them).
Hard-set names carry an 'H:' prefix (parents share names with S200 structures).

Arms:
  H         random init (same seed as S200)            -> bq_hardset_pretrain_H
  F         init from S200 BEST                         -> bq_hardset_pretrain_F
  C         control: init from S200 BEST, trained on the S200 training cases instead -> bq_hardset_control_C
  baseline  no training; S200 BEST evaluated on both validation sets -> bq_hardset_baseline_S200

    python tools/s200_family_hardset_train.py {H|F|baseline}
"""
import csv
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import torch

import topo_bq_sync_pretrain as sync
import topo_bq_sync_pretrain_corpus_symbolic as symbolic
import topo_bq_tran as base
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_rank_batch256 as batching
import topo_bq_tran_reconstruct as rec

R11 = sync.post.ROOT / 'build/topo_vector_calibration_round11'
S200 = symbolic.ARMS['S200']
S200_BEST = R11 / 'bq_sync_pretrain_4x4_symbolic_S200/BEST.pt'
HARD = R11 / 's200_family_corpus_v1'
OUTS = {'H': R11 / 'bq_hardset_pretrain_H', 'F': R11 / 'bq_hardset_pretrain_F', 'C': R11 / 'bq_hardset_control_C', 'baseline': R11 / 'bq_hardset_baseline_S200'}


def load_data(device, pool='hard'):
    rows, groups, template_of = [], defaultdict(list), {}
    with open(HARD / 'FILTER.tsv', encoding='utf8', newline='') as f:
        kept = [r for r in csv.DictReader(f, delimiter='\t') if r['status'] == 'kept']
    hard_split = defaultdict(set)
    for r in kept:
        name = 'H:' + r['structure']
        groups[name].append(len(rows))
        template_of[name] = HARD / r['template_path']
        hard_split[r['split']].add(name)
        rows.append({**r, 'structure': name, 'image_path': str(HARD / r['image_path'])})
    split = json.loads((S200 / 'split.json').read_text(encoding='utf8'))
    with open(S200 / 'manifest.tsv', encoding='utf8', newline='') as f:
        for r in csv.DictReader(f, delimiter='\t'):
            if r['split'] != 'val' and pool != 's200':
                continue
            groups[r['structure']].append(len(rows))
            template_of[r['structure']] = S200 / r['template_path']
            rows.append({**r, 'image_path': str(S200 / r['image_path'])})
    sectors = defaultdict(set)
    for name in hard_split['train']:
        for i in groups[name]:
            sectors[name].add(quad.angle_bin(rows[i]['angle']))
    train = sorted(n for n in hard_split['train'] if len(sectors[n]) == 6)
    if pool == 's200':
        train = sorted(split['train'])
    names = sorted(groups)
    data = {'rows': rows, 'split': {'train': train, 'val': sorted(split['val'])}, 'names': names, 'groups': groups,
            'name_index': {n: i for i, n in enumerate(names)}, 'hard_val': sorted(hard_split['val']),
            'templates': torch.from_numpy(np.stack([base.load_frame(str(template_of[n])) for n in names])[:, None]).to(device),
            'corpus': Path('/')}  # every image_path is absolute
    if data['templates'].shape[-2:] != (32, 32):
        raise ValueError('unexpected template shape')
    return rec.prepare(data, device)


def main():
    arm = sys.argv[1] if len(sys.argv) > 1 else ''
    if arm not in OUTS:
        raise SystemExit(__doc__)
    out = OUTS[arm]
    out.mkdir(parents=True, exist_ok=False)
    torch.set_num_threads(1)
    device = torch.device('cuda')
    base.previous.seed_everything(sync.SEED)
    data = load_data(device, 's200' if arm == 'C' else 'hard')
    model = rec.ReconstructionField().to(device)
    if arm in ('F', 'C', 'baseline'):
        model.load_state_dict(torch.load(S200_BEST, map_location='cpu', weights_only=False)['model'])
    # selection: identical draw to topo_bq_sync_pretrain (same seed, same sorted val names, same group order)
    rng = np.random.default_rng(sync.SEED)
    selection = [int(i) for n in sorted(data['split']['val']) for i in rng.choice(data['groups'][n], 4, replace=False)]
    selected = set(selection)
    s200_val = [i for n in data['split']['val'] for i in data['groups'][n] if i not in selected]
    hard_val = [i for n in data['hard_val'] for i in data['groups'][n]]
    config = {'arm': arm, 'steps': sync.STEPS, 'effective_batch': 256, 'seed': sync.SEED,
              'train_templates': len(data['split']['train']),
              'train_cases': sum(len(data['groups'][n]) for n in data['split']['train']),
              'init': 'random, same seed as S200' if arm == 'H' else str(S200_BEST),
              'selection': 'S200 val, 4 per structure, same draw as S200 run', 'hard_val_cases': len(hard_val)}
    print(json.dumps(config), flush=True)
    start, history, bestkey, beststep = time.monotonic(), [], None, 0
    if arm != 'baseline':
        buckets = quad.build_buckets(data)
        opt = torch.optim.AdamW(model.parameters(), lr=base.previous.BQ_LR, weight_decay=base.previous.BQ_WD)
        scaler = torch.amp.GradScaler('cuda')
        for step in range(sync.STEPS + 1):
            if step % base.previous.EVAL_EVERY == 0:
                stat = quad.evaluate(model, data, selection, device, out / 'SELECTION.csv')
                record = {'step': step, 'all': stat['all'], 'angle': stat['final_field_angle']['all']}
                history.append(record)
                key = (stat['all']['soft_dice_mean'], stat['all']['hard_iou_mean'], -step)
                if bestkey is None or key > bestkey:
                    bestkey, beststep = key, step
                    torch.save({'model': sync.snapshot(model), 'step': step, 'metrics': record, 'config': config}, out / 'BEST.pt')
                print(json.dumps({'phase': 'selection', 'step': step, 'soft_dice': record['all']['soft_dice_mean'],
                                  'hard_iou': record['all']['hard_iou_mean'], 'angle_mae': record['angle']['mae_deg']}), flush=True)
            if step == sync.STEPS:
                break
            for group in opt.param_groups:
                group['lr'] = base.previous.lr_at(step, batching.SCHEDULE_STEPS, base.previous.BQ_LR, batching.WARMUP)
            quad.do_step(model, data, quad.sample_queries(data, buckets, step), opt, scaler, device)
        torch.save({'model': sync.snapshot(model), 'step': sync.STEPS, 'config': config}, out / 'LAST.pt')
        model.load_state_dict(torch.load(out / 'BEST.pt', map_location='cpu', weights_only=False)['model'])
    report = {**config, 'best_step': beststep, 'history': history,
              'validation_excluding_selection': quad.evaluate(model, data, s200_val, device, out / 'VAL_CASES.csv'),
              'hard_validation': quad.evaluate(model, data, hard_val, device, out / 'HARD_VAL_CASES.csv'),
              'seconds': round(time.monotonic() - start, 1)}
    (out / 'METRICS.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'phase': 'complete', 'best_step': beststep,
                      's200_val': report['validation_excluding_selection']['all']['soft_dice_mean'],
                      'hard_val': report['hard_validation']['all']['soft_dice_mean']}), flush=True)


if __name__ == '__main__':
    main()
