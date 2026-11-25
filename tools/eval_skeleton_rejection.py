"""Audit rejection on paired valid and structurally edited synthetic drawings."""
import argparse
from collections import defaultdict
import json
from pathlib import Path

import numpy as np

import eval_skeleton_edge_ranking as ranking


SOURCE = ranking.OUTPUT
OUTPUT = SOURCE / 'rejection_probe'


def prepare(output):
    data = ranking.load_json(SOURCE / 'DATA.json')
    bank = data['banks']['s200']
    positives = defaultdict(list)
    wrong = defaultdict(list)
    for row in data['cases']:
        key = row['parent'], row['resolution']
        if row['bank'] == 's200':
            positives[key].append(row)
        elif row['truth'] not in bank and row['parent'] in bank:
            wrong[key].append(row)
    clean_images = {ranking.image_key(r['path'], rotations=True)
                    for r in data['cases'] if r['bank'] == 's200'}
    clean_images.update(ranking.image_key(r['path'], rotations=True) for r in bank.values())
    rng = np.random.default_rng(ranking.edge.SEED + 4)
    cases = []
    excluded = 0
    controls = set()
    for key, group in sorted(wrong.items()):
        for i in rng.permutation(len(group)):
            edited = group[i]
            signature = ranking.image_key(edited['path'], rotations=True)
            if signature in clean_images:
                excluded += 1
                continue
            available = [r for r in positives[key] if r['id'] not in controls]
            if not available:
                break
            clean = min(available, key=lambda r: (r['length_applied'] != edited['length_applied'],
                                                 abs(r['angle'] - edited['angle'])))
            controls.add(clean['id'])
            clean_images.add(signature)
            pair = len(cases) // 2
            cases.append(dict(clean, id=len(cases), pair=pair, status='valid', original_id=clean['id']))
            cases.append(dict(edited, id=len(cases), pair=pair, status='edited', bank='s200',
                              drawing=edited['truth'], truth=None, original_id=edited['id']))
            break
    output.mkdir(parents=True, exist_ok=True)
    (output / 'BANKS.tsv').write_text('\n'.join(f's200\t{k}\t{v["path"]}' for k, v in sorted(bank.items())) + '\n',
                                     encoding='utf8')
    (output / 'CASES.tsv').write_text('\n'.join(f'{r["id"]}\ts200\t{r["path"]}' for r in cases) + '\n', encoding='utf8')
    (output / 'DATA.json').write_text(json.dumps({'banks': {'s200': bank}, 'cases': cases, 'excluded': excluded,
                                                 'edited_definition': 'kept topology-verified sibling absent from the closed 80-template bank'},
                                                indent=2), encoding='utf8')
    print(json.dumps({'controlled_pairs': len(cases) // 2, 'excluded_raster_collisions': excluded}), flush=True)


def analyze(output):
    meta = ranking.load_json(output / 'DATA.json')
    primary = {r['id']: r['candidates'] for r in ranking.read_lines(output / 'RANKINGS.jsonl')}
    variant = {r['id']: r['candidates'] for r in ranking.read_lines(output / 'endpoint_variant/RANKINGS.jsonl')}
    if set(primary) != set(variant) or set(primary) != {r['id'] for r in meta['cases']}:
        raise ValueError('paired rejection results do not cover the prepared data')
    rows = []
    for r in meta['cases']:
        sel = primary[r['id']]
        alt = variant[r['id']]
        result = dict(r)
        for arm, candidates in (('primary', sel), ('with_variant', sel + alt)):
            best = ranking.order(candidates, 'learned', accepted_only=True)
            before = ranking.order(candidates, 'learned', accepted_only=False)
            result[arm] = {'winner': best[0]['name'] if best else None,
                           'rejection': None if best else ('threshold' if candidates else 'topology'),
                           'top_before_threshold': before[0] if before else None,
                           'hard_candidates': len(candidates)}
        rows.append(result)
    metrics = {}
    for key in ('primary', 'with_variant'):
        valid = [r for r in rows if r['status'] == 'valid']
        invalid = [r for r in rows if r['status'] == 'edited']
        metrics[key] = {'valid_cases': len(valid), 'valid_top1': sum(r[key]['winner'] == r['truth'] for r in valid),
                        'edited_cases': len(invalid),
                        'edited_rejected_in_topology': sum(r[key]['rejection'] == 'topology' for r in invalid),
                        'edited_rejected_by_threshold': sum(r[key]['rejection'] == 'threshold' for r in invalid),
                        'edited_false_accepts': sum(r[key]['winner'] is not None for r in invalid),
                        'edited_accepted_as_parent': sum(r[key]['winner'] == r['parent'] for r in invalid)}
    (output / 'RESULTS.json').write_text(json.dumps({'metrics': metrics, 'rows': rows}, indent=2), encoding='utf8')
    print(json.dumps(metrics), flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('phase', choices=('prepare', 'analyze'))
    p.add_argument('--out', type=Path, default=OUTPUT)
    args = p.parse_args()
    {'prepare': prepare, 'analyze': analyze}[args.phase](args.out)
