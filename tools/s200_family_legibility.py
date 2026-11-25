#!/usr/bin/env python3
"""Per (template, resolution) legibility: does the rendered glyph keep its stroke structure?

Reference = s200_glyph_topology.high_resolution: skeleton-graph signatures (components, cycles,
endpoints, junctions) of the canonical template at 160 px (widths 2 and 4, two prune levels).
At each corpus resolution the canonical template (negative elements applied with the corpus
gap floor) is rendered at 6 angles (sector centres) x stroke widths 1, 2, 3 (32 px units) and
measured with s200_glyph_topology.raster_measures (strict and pruned skeleton features).
A render matches when either measure equals a reference signature; the template's score at
that resolution is the fraction of matching renders. When nearby strokes fuse, loops close
or endpoints/junctions disappear, so the score drops.

Writes s200_family_corpus_v1/LEGIBILITY.tsv (template, resolution, score) and
LEGIBILITY_SUMMARY.json (template and kept-case retention at score thresholds).

    python tools/s200_family_legibility.py [--workers 10]
"""
import argparse
import csv
import json
import os
from collections import Counter, defaultdict
from multiprocessing import Pool

import numpy as np

import s200_family_corpus as corpus
import s200_glyph_topology as glyph
from s200_strokes_to_template import apply_negatives
from topo_vector_template import template_to_structure

RESOLUTIONS = (16, 24, 32, 48)
ANGLES = tuple(15 * s + 7.5 for s in range(6))
WIDTHS = (1., 2., 3.)
THRESHOLDS = (.5, .75, 1.)
STATE = {}


def init(templates):
    STATE['templates'] = templates


def job(name):
    t = STATE['templates'][name]
    paths = template_to_structure(t).paths
    # 160 px reference with the cut gap that a 4 px stroke needs to stay open
    high = apply_negatives(paths, t, corpus.gap_floor(paths, 0., 160, 4 * 32 / 160)) if t.get('negatives') else paths
    reference = {s.measures for s in glyph.high_resolution(high, glyph.StructuralClasses())}
    scores = {}
    for res in RESOLUTIONS:
        hits = 0
        for angle in ANGLES:
            for width in WIDTHS:
                image, _ = corpus.draw(paths, t, angle, res, width)
                strict, coarse = glyph.raster_measures(image < 128, res)
                hits += strict in reference or coarse in reference
        scores[res] = hits / (len(ANGLES) * len(WIDTHS))
    return name, scores


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--workers', type=int, default=10)
    args = p.parse_args()
    if os.name == 'nt':
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
    templates = json.loads((corpus.TEMPLATES / 'templates.json').read_text(encoding='utf8'))
    failed = set(json.loads((corpus.TEMPLATES / 'ROUNDTRIP.json').read_text(encoding='utf8'))['summary']['failed'])
    names = sorted(n for n in templates if n not in failed)
    with Pool(args.workers, initializer=init, initargs=(templates,)) as pool:
        scores = dict(pool.imap_unordered(job, names, chunksize=8))
    rows = [{'template': n, 'parent': templates[n]['family_parent'], 'split': templates[n]['family_split'],
             'is_parent': int(n == templates[n]['family_parent']), 'resolution': res, 'score': round(scores[n][res], 4)}
            for n in names for res in RESOLUTIONS]
    with open(corpus.OUT / 'LEGIBILITY.tsv', 'w', encoding='utf8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter='\t')
        w.writeheader()
        w.writerows(rows)
    with open(corpus.OUT / 'FILTER.tsv', encoding='utf8', newline='') as f:
        kept = [r for r in csv.DictReader(f, delimiter='\t') if r['status'] == 'kept']
    summary = defaultdict(dict)
    for th in THRESHOLDS:
        for res in RESOLUTIONS:
            ok = lambda n: scores[n][res] >= th - 1e-9
            parents = [n for n in names if templates[n]['family_parent'] == n]
            children = [n for n in names if templates[n]['family_parent'] != n]
            cases = [r for r in kept if int(r['resolution']) == res]
            summary[f'score>={th}'][res] = {
                'parents': f'{sum(map(ok, parents))}/{len(parents)}',
                'children': f'{sum(map(ok, children))}/{len(children)}',
                'children_with_parent': f"{sum(ok(n) and templates[n]['family_parent'] in scores and ok(templates[n]['family_parent']) for n in children)}/{len(children)}",
                'kept_cases': f"{sum(ok(r['structure']) for r in cases)}/{len(cases)}"}
    summary['score_quantiles'] = {res: [round(float(q), 3) for q in np.quantile([scores[n][res] for n in names], [.1, .25, .5, .75, .9])]
                                  for res in RESOLUTIONS}
    (corpus.OUT / 'LEGIBILITY_SUMMARY.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf8')
    print(json.dumps(summary, indent=1))


if __name__ == '__main__':
    main()
