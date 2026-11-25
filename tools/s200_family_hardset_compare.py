#!/usr/bin/env python3
"""Paired comparison of the hard-set arms (structure-cluster bootstrap, 2000 draws).

Contrasts with matched steps: H - S200 (both random init, 400 steps), F - C (both from
S200 BEST + 400 steps; hard set vs S200 data). Writes bq_hardset_COMPARISON.json.
"""
import csv
import json
from collections import defaultdict

import numpy as np

from s200_family_hardset_train import OUTS, R11

ARMS = {'S200': OUTS['baseline'], 'H': OUTS['H'], 'F': OUTS['F'], 'C': OUTS['C']}
METRICS = ('soft_dice', 'hard_iou', 'angle_abs')


def load(path):
    out = {}
    with open(path, encoding='utf8', newline='') as f:
        for r in csv.DictReader(f):
            key = (r['structure'], r['source_case'], r['variant'], r['resolution'], r['group'])
            out[key] = {'structure': r['structure'], 'resolution': r['resolution'],
                        'sector': str(min(int(float(r['true_angle']) // 15), 5)),
                        'soft_dice': float(r['soft_dice']), 'hard_iou': float(r['hard_iou']),
                        'angle_abs': abs(float(r['field_rotation_error_deg']))}
    return out


def contrast(a, b, select, rng):
    keys = [k for k in a if select(a[k])]
    by = defaultdict(list)
    for i, k in enumerate(keys):
        by[a[k]['structure']].append(i)
    groups = list(by.values())
    res = {}
    for m in METRICS:
        d = np.array([a[k][m] - b[k][m] for k in keys])
        sums = np.array([d[g].sum() for g in groups]); counts = np.array([len(g) for g in groups])
        draws = rng.integers(0, len(groups), (2000, len(groups)))
        boot = sums[draws].sum(1) / counts[draws].sum(1)
        res[m] = [round(float(d.mean()), 4), round(float(np.percentile(boot, 2.5)), 4), round(float(np.percentile(boot, 97.5)), 4)]
    return {'n': len(keys), **res}


def main():
    rng = np.random.default_rng(0)
    report = {}
    for val, fname in (('s200_val', 'VAL_CASES.csv'), ('hard_val', 'HARD_VAL_CASES.csv')):
        data = {k: load(v / fname) for k, v in ARMS.items()}
        report[val] = {'means': {arm: {m: round(float(np.mean([x[m] for x in d.values()])), 4) for m in METRICS}
                                 for arm, d in data.items()}}
        for name, (a, b) in {'H-S200': ('H', 'S200'), 'F-C': ('F', 'C'), 'C-S200': ('C', 'S200')}.items():
            block = {'all': contrast(data[a], data[b], lambda x: True, rng)}
            for z in ('16', '24', '32', '48'):
                block['res_' + z] = contrast(data[a], data[b], lambda x, z=z: x['resolution'] == z, rng)
            for s in range(6):
                block[f'sector_{15 * s}_{15 * s + 15}'] = contrast(data[a], data[b], lambda x, s=s: x['sector'] == str(s), rng)
            report[val][name] = block
    (R11 / 'bq_hardset_COMPARISON.json').write_text(json.dumps(report, indent=1) + '\n', encoding='utf8')
    for val in report:
        print(val, json.dumps(report[val]['means']))
        for name in ('H-S200', 'F-C', 'C-S200'):
            print(' ', name)
            for k, v in report[val][name].items():
                print('   %-16s n=%5d  dice %s  hIoU %s  angle %s' % (k, v['n'], v['soft_dice'], v['hard_iou'], v['angle_abs']))


if __name__ == '__main__':
    main()
