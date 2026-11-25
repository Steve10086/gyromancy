#!/usr/bin/env python3
"""Rejection rates of the official S200 case perturbation on converted family templates.

For every template (s200_family_templates_v2, round-trip failures excluded) draw G official
geometries (length perturbation .35/.6/1.6, then jitter .018/.12/.12) and render each at the
6 sector angles of all 4 resolutions, with the probe's legality checks (border, component
count equal to the canonical render, official 32 px cavity counts; 24 jitter retries, then
canonical fallback). Templates whose cuts use negative elements are also run in the old
loose-piece form (s200_family_templates_v1) for a paired comparison.

Rates are reported per edit operation over the templates containing it (templates carry
2-3 edits, so operations are confounded) and for the untouched parents.

    python tools/s200_family_rejection_audit.py [--g 2] [--workers 16]
"""
import argparse
import csv
import json
import random
import time
from collections import Counter, defaultdict
from multiprocessing import Pool
from pathlib import Path

import s200_family_calibrated_probe as probe

R11 = probe.R11
OUT = R11 / 's200_family_rejection_audit_v1'
EDITS = R11 / 's200_local_template_variants_v1/structures.json'
KEYS = ('geometries', 'length_applied', 'length_attempts', 'views', 'renders', 'canonical_fallback',
        'reject_border', 'reject_components', 'reject_cavity')


def job(task):
    name, template, form, g = task
    vr = random.Random(f'{probe.SEED}|{name}|audit')
    stats = Counter()
    for resolution in probe.RESOLUTIONS:
        width = round(vr.uniform(1., 3.), 4)
        angles = [15 * s + vr.uniform(0., 15.) for s in range(probe.SECTORS)]
        _, st = probe.official_inputs(name, template, resolution, width, angles, g)
        stats.update(st)
    return name, form, dict(stats)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--g', type=int, default=2)
    p.add_argument('--workers', type=int, default=16)
    args = p.parse_args()
    OUT.mkdir(parents=True, exist_ok=False)
    begin = time.monotonic()
    v2 = json.loads((R11 / 's200_family_templates_v2/templates.json').read_text(encoding='utf8'))
    v1 = json.loads((R11 / 's200_family_templates_v1/templates.json').read_text(encoding='utf8'))
    failed = set(json.loads((R11 / 's200_family_templates_v2/ROUNDTRIP.json').read_text(encoding='utf8'))['summary']['failed'])
    failed |= set(json.loads((R11 / 's200_family_templates_v1/ROUNDTRIP.json').read_text(encoding='utf8'))['summary']['failed'])
    ops = {r['id']: sorted({e['operation'] + ('/' + e['loop_type'] if 'loop_type' in e else '') for e in r['edits']})
           for r in json.loads(EDITS.read_text(encoding='utf8'))}
    tasks = [(n, t, 'v2', args.g) for n, t in sorted(v2.items()) if n not in failed]
    tasks += [(n, v1[n], 'v1_pieces', args.g) for n, t in sorted(v2.items())
              if n not in failed and t['cut_representation'] == 'negative']
    rows = []
    with Pool(args.workers) as pool:
        for i, (name, form, st) in enumerate(pool.imap_unordered(job, tasks, chunksize=2), 1):
            rows.append({'template': name, 'form': form, 'cut_representation': v2[name]['cut_representation'],
                         'operations': ','.join(ops.get(name, ['parent'])), **{k: st.get(k, 0) for k in KEYS}})
            if i % 200 == 0 or i == len(tasks):
                print(json.dumps({'done': i, 'of': len(tasks), 'seconds': round(time.monotonic() - begin, 1)}), flush=True)
    with open(OUT / 'TEMPLATES.tsv', 'w', newline='', encoding='utf8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter='\t'); w.writeheader(); w.writerows(rows)

    def rates(sel):
        t = Counter()
        for r in sel:
            t.update({k: r[k] for k in KEYS})
        return {'templates': len(sel),
                'length_applied': round(t['length_applied'] / max(t['geometries'], 1), 4),
                'length_attempts_per_geometry': round(t['length_attempts'] / max(t['geometries'], 1), 2),
                'jitter_reject_per_render': round((t['renders'] - t['views'] + t['canonical_fallback']) / max(t['renders'], 1), 4),
                'views_falling_back': round(t['canonical_fallback'] / max(t['views'], 1), 4),
                'reject_border': t['reject_border'], 'reject_components': t['reject_components'],
                'reject_cavity': t['reject_cavity']}

    v2rows = [r for r in rows if r['form'] == 'v2']
    groups = defaultdict(list)
    for r in v2rows:
        for op in r['operations'].split(','):
            groups[op].append(r)
    paired = {form: rates([r for r in rows if r['form'] == form and r['cut_representation'] == 'negative'])
              for form in ('v1_pieces', 'v2')}
    summary = {'g': args.g, 'excluded_roundtrip_failures': sorted(failed), 'by_operation': {k: rates(v) for k, v in sorted(groups.items())},
               'all_v2': rates(v2rows), 'cut_templates_pieces_vs_negative': paired,
               'seconds': round(time.monotonic() - begin, 1)}
    (OUT / 'SUMMARY.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf8')
    print(json.dumps(summary, indent=1))


if __name__ == '__main__':
    main()
