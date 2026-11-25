#!/usr/bin/env python3
"""Ink coverage per (template, resolution), plus a review sheet for choosing a 16 px cutoff.

coverage = ink pixels / bounding-box pixels of the canonical render (negatives applied with the
corpus gap floor), averaged over 6 sector-centre angles at stroke width 2 (32 px units, the
middle of the official U(1,3)). Complex glyphs squeezed into few pixels fill their box.

Writes s200_family_corpus_v1/COVERAGE.tsv, COVERAGE_SUMMARY.json (retention of templates and
kept cases per resolution for candidate cutoffs) and viz/coverage_16px.png (16 px renders at
widths 1/2/3 next to the 32 px template, 6 coverage bins x 6 random templates).

    python tools/s200_family_coverage.py
"""
import csv
import json
import random
from collections import defaultdict

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image

import s200_family_corpus as corpus
from topo_vector_template import template_to_structure

RESOLUTIONS = (16, 24, 32, 48)
ANGLES = tuple(15 * s + 7.5 for s in range(6))
CUTOFFS = (.35, .40, .45, .50, .55)
BINS = (0., .30, .35, .40, .45, .50, 1.01)


def coverage(image):
    ink = np.asarray(image) < 128
    return float(ink.mean())


def main():
    templates = json.loads((corpus.TEMPLATES / 'templates.json').read_text(encoding='utf8'))
    failed = set(json.loads((corpus.TEMPLATES / 'ROUNDTRIP.json').read_text(encoding='utf8'))['summary']['failed'])
    names = sorted(n for n in templates if n not in failed)
    cov = {}
    for n in names:
        t = templates[n]
        paths = template_to_structure(t).paths
        for res in RESOLUTIONS:
            cov[n, res] = float(np.mean([coverage(corpus.draw(paths, t, a, res, 2.)[0]) for a in ANGLES]))
    with open(corpus.OUT / 'COVERAGE.tsv', 'w', encoding='utf8', newline='') as f:
        w = csv.writer(f, delimiter='\t')
        w.writerow(['template', 'parent', 'is_parent', 'resolution', 'coverage'])
        for n in names:
            for res in RESOLUTIONS:
                w.writerow([n, templates[n]['family_parent'], int(templates[n]['family_parent'] == n), res, round(cov[n, res], 4)])
    with open(corpus.OUT / 'FILTER.tsv', encoding='utf8', newline='') as f:
        kept = [r for r in csv.DictReader(f, delimiter='\t') if r['status'] == 'kept']
    summary = {'quantiles': {res: [round(float(q), 3) for q in np.quantile([cov[n, res] for n in names], [.1, .25, .5, .75, .9])]
                             for res in RESOLUTIONS}, 'cutoffs': defaultdict(dict)}
    for c in CUTOFFS:
        for res in RESOLUTIONS:
            ok = lambda n: cov[n, res] <= c
            children = [n for n in names if templates[n]['family_parent'] != n]
            cases = [r for r in kept if int(r['resolution']) == res]
            summary['cutoffs'][f'coverage<={c}'][res] = {
                'templates': f'{sum(map(ok, names))}/{len(names)}',
                'children_with_parent': f"{sum(ok(n) and (templates[n]['family_parent'], res) in cov and ok(templates[n]['family_parent']) for n in children)}/{len(children)}",
                'kept_cases': f"{sum(ok(r['structure']) for r in cases)}/{len(cases)}"}
    (corpus.OUT / 'COVERAGE_SUMMARY.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf8')
    print(json.dumps(summary, indent=1))

    rng = random.Random(3)
    rows = []
    for lo, hi in zip(BINS[:-1], BINS[1:]):
        pool = [n for n in names if lo <= cov[n, 16] < hi]
        rows.append((lo, hi, len(pool), rng.sample(pool, min(6, len(pool)))))
    fig, axes = plt.subplots(len(rows), 6 * 4, figsize=(24, 1.25 * len(rows) + .6))
    for i, (lo, hi, count, picks) in enumerate(rows):
        for ax in axes[i]:
            ax.axis('off')
        for j, n in enumerate(picks):
            t = templates[n]
            paths = template_to_structure(t).paths
            with Image.open(corpus.OUT / f'templates/{n}_template.png') as f:
                cells = [np.asarray(f.convert('L'))]
            cells += [corpus.draw(paths, t, 30., 16, w)[0] for w in (1., 2., 3.)]
            for k, img in enumerate(cells):
                ax = axes[i, 4 * j + k]
                ax.axis('on')
                ax.imshow(img, cmap='gray', vmin=0, vmax=255 if np.asarray(img).max() > 1 else 1, interpolation='nearest')
                ax.set_xticks([]); ax.set_yticks([])
                if k == 0:
                    ax.set_title(f'{n}\ncov16 {cov[n, 16]:.2f}', fontsize=6)
        axes[i, 0].text(-.9, .5, f'{lo:.2f}-{min(hi, 1):.2f}\n({count})', transform=axes[i, 0].transAxes, fontsize=9, ha='right', va='center')
    fig.suptitle('16 px coverage bins: each group = 32 px template | 16 px at width 1, 2, 3 (30 deg)', fontsize=11)
    fig.tight_layout(rect=(0.03, 0, 1, 1))
    (corpus.OUT / 'viz').mkdir(exist_ok=True)
    fig.savefig(corpus.OUT / 'viz/coverage_16px.png', dpi=100)


if __name__ == '__main__':
    main()
