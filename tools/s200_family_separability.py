#!/usr/bin/env python3
"""Retention of S200 family hard negatives under the ink-geodesic topology probe.

Unit: an unordered pair of family members (parent + 3 edited) observed under the same
source_case (same angle, stroke width, perturbation, resolution). The pair counts as
distinguishable when the probe sees a change larger than same-template noise. Thresholds
come from the 192 same-template affine controls in s200_ink_geodesic_probe_v1, fixed
per resolution before this run:

  R_reach : reachable_changed > max over controls          (connectivity changed)
  R_dist  : distance_changed  > p95 over controls          (path lengths changed)
  R_any   : R_reach or R_dist

Reports pair-, row- (input keeps >=1 family negative) and parent-level retention per
split and resolution, and agreement with the skeleton audit allowlist.

    python tools/s200_family_separability.py [--workers 12]
"""
import argparse
import csv
import itertools
import json
from collections import defaultdict
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from PIL import Image

import s200_ink_geodesic as probe

R11 = Path(__file__).resolve().parents[1] / 'build/topo_vector_calibration_round11'
INPUTS = R11 / 's200_edited_pretrain_inputs_v1'
AUDIT = R11 / 's200_edited_hard_negative_audit_v1/APPROVED_HARD_NEGATIVES.tsv'
CONTROLS = R11 / 's200_ink_geodesic_probe_v1/RESULTS.json'
OUT = R11 / 's200_family_separability_v1'
RULES = ('R_reach', 'R_dist', 'R_any')


def thresholds():
    by_res = defaultdict(list)
    for c in json.loads(CONTROLS.read_text(encoding='utf8'))['same_template_affine_controls']:
        by_res[int(c['resolution'])].append(c['metrics'])
    return {r: {'reach_max': max(m['reachable_changed'] for m in ms),
                'dist_p95': float(np.quantile([m['distance_changed'] for m in ms], .95)),
                'controls': len(ms)} for r, ms in sorted(by_res.items())}


def mask(path):
    with Image.open(INPUTS / path) as im:
        return np.asarray(im.convert('L')) < 128


def work(job):
    a, b = job
    return probe.compare(mask(a), mask(b))


def main():
    p = argparse.ArgumentParser(); p.add_argument('--workers', type=int, default=12); args = p.parse_args()
    OUT.mkdir(parents=True, exist_ok=False)
    th = thresholds()
    rows = list(csv.DictReader(open(INPUTS / 'manifest.tsv', encoding='utf8'), delimiter='\t'))
    groups = defaultdict(list)
    for r in rows: groups[r['source_case']].append(r)
    pairs = [(x, y) for g in groups.values() for x, y in itertools.combinations(sorted(g, key=lambda r: r['structure']), 2)]
    with Pool(args.workers) as pool:
        metrics = pool.map(work, [(x['image_path'], y['image_path']) for x, y in pairs], chunksize=64)

    audit = {}
    for r in csv.DictReader(open(AUDIT, encoding='utf8'), delimiter='\t'):
        audit[r['image_path']] = set(filter(None, r['family_negatives'].split(',')))

    def verdict(m, res):
        t = th[res]
        reach = m['reachable_changed'] is not None and m['reachable_changed'] > t['reach_max']
        dist = m['distance_changed'] is not None and m['distance_changed'] > t['dist_p95']
        return {'R_reach': reach, 'R_dist': dist, 'R_any': reach or dist}

    out_rows = []
    pair_stats = defaultdict(lambda: defaultdict(int))
    keep = {rule: defaultdict(set) for rule in RULES}  # rule -> image_path -> negatives kept
    for (x, y), m in zip(pairs, metrics):
        res, split = int(x['resolution']), x['split']
        v = verdict(m, res)
        audit_ok = y['structure'] in audit.get(x['image_path'], ()) or x['structure'] in audit.get(y['image_path'], ())
        key = (split, res)
        pair_stats[key]['pairs'] += 1
        pair_stats[key]['audit'] += audit_ok
        for rule in RULES:
            pair_stats[key][rule] += v[rule]
            pair_stats[key][rule + '_and_audit'] += v[rule] and audit_ok
            if v[rule]:
                keep[rule][x['image_path']].add(y['structure']); keep[rule][y['image_path']].add(x['structure'])
        out_rows.append({'source_case': x['source_case'], 'split': split, 'resolution': res, 'a': x['structure'],
                         'b': y['structure'], 'audit_allowed': int(audit_ok), **{k: m[k] for k in m},
                         **{rule: int(v[rule]) for rule in RULES}})

    row_stats = defaultdict(lambda: defaultdict(int))
    parents = {rule: defaultdict(set) for rule in RULES + ('audit',)}
    all_parents = defaultdict(set)
    for r in rows:
        key = (r['split'], int(r['resolution']))
        row_stats[key]['rows'] += 1
        all_parents[key].add(r['parent'])
        if audit.get(r['image_path']):
            row_stats[key]['audit'] += 1; parents['audit'][key].add(r['parent'])
        for rule in RULES:
            if keep[rule].get(r['image_path']):
                row_stats[key][rule] += 1; parents[rule][key].add(r['parent'])

    def fmt(key): return f'{key[0]}_{key[1]}'
    summary = {'thresholds': th, 'pairs': {fmt(k): dict(v) for k, v in sorted(pair_stats.items())},
               'rows_with_family_negative': {fmt(k): dict(v) for k, v in sorted(row_stats.items())},
               'parents_with_any_family_negative': {fmt(k): {'parents': len(all_parents[k]),
                   **{rule: len(parents[rule][k]) for rule in parents}} for k in sorted(all_parents)}}
    with open(OUT / 'PAIRS.tsv', 'w', encoding='utf8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0]), delimiter='\t'); w.writeheader(); w.writerows(out_rows)
    (OUT / 'SUMMARY.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf8')
    print(json.dumps(summary, indent=1))


if __name__ == '__main__':
    main()
