#!/usr/bin/env python3
"""Sample sheets for judging s200_family_topology_filter.

status_<s>.png : 4 rows (16/24/32/48 px) x 4 samples of that status; each sample shows
                 input | own canonical | parent canonical at the same angle/width/resolution,
                 titled with structural_counts (components/cavities).
family_<p>_<res>.png : one family at one resolution; rows = parent + children,
                 columns = canonical, then 6 inputs with their status.

    python tools/s200_family_filter_viz.py [--seed 0]
"""
import argparse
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
import s200_family_topology_filter as filt
from topo_vector_template import template_to_structure

OUT = corpus.OUT / 'viz'
COLOR = {'kept': 'tab:green', 'lost': 'tab:red', 'no_topology_change': 'tab:orange', 'parent_missing': 'gray'}
EDITS = filt.EDITS


def pad(img, res):
    img = np.asarray(img)
    canvas = np.full((max(res, img.shape[0]), max(res, img.shape[1])), 255, np.uint8)
    y, x = (canvas.shape[0] - img.shape[0]) // 2, (canvas.shape[1] - img.shape[1]) // 2
    canvas[y:y + img.shape[0], x:x + img.shape[1]] = img
    return canvas


def canonical(templates, name, row):
    res = int(row['resolution'])
    return corpus.draw(template_to_structure(templates[name]).paths, templates[name],
                       float(row['angle']), res, float(row['stroke_width_32']))[0]


def show(ax, img, title, color='black'):
    ax.imshow(img, cmap='gray', vmin=0, vmax=255, interpolation='nearest')
    ax.set_title(title, fontsize=7, color=color)
    ax.set_xticks([]); ax.set_yticks([])
    for s in ax.spines.values():
        s.set_edgecolor(color); s.set_linewidth(1.5)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--seed', type=int, default=0)
    args = p.parse_args()
    OUT.mkdir(exist_ok=True)
    rng = random.Random(args.seed)
    templates = json.loads((corpus.TEMPLATES / 'templates.json').read_text(encoding='utf8'))
    ops = {r['id']: '+'.join(sorted({e['operation'].replace('_', ' ') for e in r['edits']}))
           for r in json.loads(EDITS.read_text(encoding='utf8'))}
    with open(corpus.OUT / 'FILTER.tsv', encoding='utf8', newline='') as f:
        rows = [r for r in csv.DictReader(f, delimiter='\t')]
    image = lambda r: Image.open(corpus.OUT / r['image_path']).convert('L')

    for status in ('kept', 'lost', 'no_topology_change'):
        fig, axes = plt.subplots(4, 12, figsize=(18, 7.2))
        for i, res in enumerate(('16', '24', '32', '48')):
            pool = [r for r in rows if r['status'] == status and r['resolution'] == res and r['structure'] != r['parent']]
            for ax in axes[i]:
                ax.axis('off')
            if not pool:
                axes[i, 0].text(0, .5, f'{res} px: no cases', fontsize=10)
            for j, r in enumerate(rng.sample(pool, min(4, len(pool)))):
                for ax in axes[i, 3 * j:3 * j + 3]:
                    ax.axis('on')
                resn = int(res)
                show(axes[i, 3 * j], pad(image(r), resn), f"input {r['case_topology']}\n{r['structure']}", COLOR[status])
                show(axes[i, 3 * j + 1], pad(canonical(templates, r['structure'], r), resn),
                     f"own {r['own_topology']}\n{ops.get(r['structure'], '')[:28]}")
                show(axes[i, 3 * j + 2], pad(canonical(templates, r['parent'], r), resn), f"parent {r['parent_topology']}")
            axes[i, 0].set_ylabel(f'{res} px', fontsize=10)
        fig.suptitle(f'status = {status}   (topology = components/cavities; input | own canonical | parent canonical, same angle & width)',
                     fontsize=10)
        fig.tight_layout()
        fig.savefig(OUT / f'status_{status}.png', dpi=110)
        plt.close(fig)

    by_family = defaultdict(list)
    for r in rows:
        by_family[r['parent']].append(r)
    families = [p for p, v in by_family.items() if len({r['structure'] for r in v}) == 4 and p in templates]
    for parent in rng.sample(families, 2):
        for res in ('16', '32'):
            members = sorted({r['structure'] for r in by_family[parent]}, key=lambda n: (n != parent, n))
            fig, axes = plt.subplots(len(members), 7, figsize=(11, 1.75 * len(members)))
            for i, m in enumerate(members):
                cases = [r for r in by_family[parent] if r['structure'] == m and r['resolution'] == res]
                picks = rng.sample(cases, 6)
                show(axes[i, 0], pad(canonical(templates, m, picks[0]), int(res)),
                     f"{'PARENT' if m == parent else m}\n{ops.get(m, '')[:30]}")
                for j, r in enumerate(picks, 1):
                    show(axes[i, j], pad(image(r), int(res)), f"{r['status']} {r['case_topology']}", COLOR[r['status']])
            fig.suptitle(f'family {parent} at {res} px: canonical, then 6 inputs (green kept, red lost, orange no topology change)',
                         fontsize=9)
            fig.tight_layout()
            fig.savefig(OUT / f'family_{parent}_{res}.png', dpi=110)
            plt.close(fig)
    print(sorted(x.name for x in OUT.iterdir()))


if __name__ == '__main__':
    main()
