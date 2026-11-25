#!/usr/bin/env python3
"""Topology filter for s200_family_corpus_v1.

For every case: topology = official structural_counts (8-connected ink components,
4-connected enclosed cavities of at least 2 px at 32 px, area-scaled, floor 2).
Compared at the case's own resolution / angle / stroke width against
  own  = canonical render of the case's template (negatives applied, same gap floor),
  par  = canonical render of the family parent.
Status per case:
  kept                 topology == own and own != par (the edit's topology change is
                       present and survived perturbation); parents: topology == own
  lost                 topology != own (perturbation changed the topology)
  no_topology_change   topology == own == par: at this view the edit is not a topology
                       change; overlap with the parent can only be judged geometrically
Writes FILTER.tsv (manifest + status) and FILTER_SUMMARY.json next to the corpus.

    python tools/s200_family_topology_filter.py [--workers 10]
"""
import argparse
import csv
import json
import os
from collections import Counter, defaultdict
from multiprocessing import Pool

import numpy as np
from PIL import Image

import s200_family_corpus as corpus
import topo_round7_angle360_corpus as post
from topo_vector_template import template_to_structure

EDITS = corpus.R11 / 's200_local_template_variants_v1/structures.json'
STATE = {}


def topology(image, resolution):
    """Official structural_counts (8-connected ink, 4-connected cavities); the official
    32 px minimum cavity area of 2 is scaled by area to other resolutions, floor 2."""
    return post.structural_counts(np.asarray(image), max(2, round(2 * (resolution / 32) ** 2)))


def init(templates):
    STATE['templates'] = templates
    STATE['canonical'] = {}


def canonical(name):
    if name not in STATE['canonical']:
        STATE['canonical'][name] = template_to_structure(STATE['templates'][name]).paths
    return STATE['canonical'][name]


def job(row):
    t = STATE['templates']
    angle, res, width = float(row['angle']), int(row['resolution']), float(row['stroke_width_32'])
    with Image.open(corpus.OUT / row['image_path']) as f:
        case = topology(f.convert('L'), res)
    own = topology(corpus.draw(canonical(row['structure']), t[row['structure']], angle, res, width)[0], res)
    parent = row['parent']
    if parent == row['structure']:
        status = 'kept' if case == own else 'lost'
        par = own
    elif parent not in t:
        status, par = 'parent_missing', None
    else:
        par = topology(corpus.draw(canonical(parent), t[parent], angle, res, width)[0], res)
        status = 'lost' if case != own else ('no_topology_change' if own == par else 'kept')
    return {**row, 'case_topology': '%d/%d' % case, 'own_topology': '%d/%d' % own,
            'parent_topology': '%d/%d' % par if par else '', 'status': status}


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--workers', type=int, default=10)
    args = p.parse_args()
    if os.name == 'nt':
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
    templates = json.loads((corpus.TEMPLATES / 'templates.json').read_text(encoding='utf8'))
    failed = set(json.loads((corpus.TEMPLATES / 'ROUNDTRIP.json').read_text(encoding='utf8'))['summary']['failed'])
    templates = {n: v for n, v in templates.items() if n not in failed}
    with open(corpus.OUT / 'manifest.tsv', encoding='utf8', newline='') as f:
        rows = list(csv.DictReader(f, delimiter='\t'))
    with Pool(args.workers, initializer=init, initargs=(templates,)) as pool:
        out = pool.map(job, rows, chunksize=64)
    with open(corpus.OUT / 'FILTER.tsv', 'w', encoding='utf8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]), delimiter='\t')
        w.writeheader()
        w.writerows(out)
    ops = {r['id']: sorted({e['operation'] + ('/' + e['loop_type'] if 'loop_type' in e else '') for e in r['edits']})
           for r in json.loads(EDITS.read_text(encoding='utf8'))}
    table = defaultdict(Counter)
    for r in out:
        for op in ops.get(r['structure'], ['parent']):
            table[f"{op}|{r['resolution']}"][r['status']] += 1
            table[f"{op}|all"][r['status']] += 1
        table[f"ALL|{r['resolution']}"][r['status']] += 1
        table['ALL|all'][r['status']] += 1
        table[f"split_{r['split']}|all"][r['status']] += 1
    summary = {k: {**dict(v), 'cases': sum(v.values()), 'kept_share': round(v['kept'] / sum(v.values()), 4)}
               for k, v in sorted(table.items())}
    # templates with at least one kept case at every resolution
    per = defaultdict(set)
    for r in out:
        if r['status'] == 'kept':
            per[r['structure']].add(r['resolution'])
    summary['templates_kept_at_all_resolutions'] = sum(len(v) == 4 for v in per.values())
    summary['templates'] = len({r['structure'] for r in out})
    (corpus.OUT / 'FILTER_SUMMARY.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf8')
    print(json.dumps({k: v for k, v in summary.items() if k.endswith('|all') or k.startswith('ALL') or k.startswith('templates')},
                     indent=1))


if __name__ == '__main__':
    main()
