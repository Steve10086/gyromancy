#!/usr/bin/env python3
"""Worst length-induced family errors of the kept re-warm model on the kept validation bank.

Uses the factor renders of diag_bq_kept_factors (true angle). A case is shown when the model is
right on the canonical geometry and wrong on the length-perturbed one with a same-family
prediction; severity = rank of the true template on the length-perturbed input.
Columns: true template | predicted template | canonical input | length-only input | full input.

    python tools/viz_bq_kept_worst.py [--count 12]
"""
import argparse
import csv
import json

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import torch
from PIL import Image

import diag_bq_kept_factors as diag

ev, edited, trial = diag.ev, diag.edited, diag.trial
OUT = diag.OUT / 'worst'


def run():
    p = argparse.ArgumentParser()
    p.add_argument('--count', type=int, default=12)
    args = p.parse_args()
    OUT.mkdir(exist_ok=True)
    device, base, _, model, _ = trial.prepare()
    data, probe = ev.bank_data(base, device)
    model.load_state_dict(torch.load(diag.OUTS_REWARM['kept'] / 'PROGRESS.pt', map_location='cpu', weights_only=True)['model'])
    rows = {}
    for g in ('canonical', 'length', 'full'):
        idx = []
        for i in probe:
            row = dict(data['rows'][i])
            row['image_path'] = str(diag.OUT / 'cases' / g / 'true' / f'{i}.png')
            row['source'] = i
            idx.append(len(data['rows']))
            data['rows'].append(row)
        result = ev.chooser(model, data, idx, device)
        rows[g] = {data['rows'][r['index']]['source']: r for r in result}
        edited.audit.save_csv(OUT / f'{g.upper()}.csv', result)
    templates = json.loads((ev.CORPUS.parent / 's200_family_templates_v2/templates.json').read_text(encoding='utf8'))
    edits = {r['id']: ' + '.join(e['operation'].replace('_', ' ') for e in r['edits'])
             for r in json.loads(edited.EDITS.read_text(encoding='utf8'))} if hasattr(edited, 'EDITS') else {}
    if not edits:
        edits = {r['id']: ' + '.join(e['operation'].replace('_', ' ') for e in r['edits'])
                 for r in json.loads((ev.CORPUS.parent / 's200_local_template_variants_v1/structures.json').read_text(encoding='utf8'))}
    parent = lambda n: templates[n[2:]]['family_parent']
    flips = [i for i in probe if rows['canonical'][i]['rank'] == 1 and rows['length'][i]['rank'] != 1
             and parent(rows['length'][i]['prediction']) == parent(data['rows'][i]['structure'])]
    flips.sort(key=lambda i: -rows['length'][i]['rank'])
    chosen = flips[:args.count]
    with open(OUT / 'FLIPS.tsv', 'w', encoding='utf8', newline='') as f:
        w = csv.writer(f, delimiter='\t')
        w.writerow(['index', 'structure', 'resolution', 'angle', 'length_ratios', 'pred_length', 'rank_length', 'pred_full', 'rank_full'])
        for i in flips:
            r = data['rows'][i]
            w.writerow([i, r['structure'], r['resolution'], r['angle'], r['length_ratios'], rows['length'][i]['prediction'],
                        rows['length'][i]['rank'], rows['full'][i]['prediction'], rows['full'][i]['rank']])
    load = lambda path: np.asarray(Image.open(path).convert('L'))
    template_img = lambda n: load(ev.CORPUS / f'templates/{n[2:]}_template.png')
    fig, axes = plt.subplots(len(chosen), 5, figsize=(11, 2.3 * len(chosen)))
    for k, i in enumerate(chosen):
        r = data['rows'][i]
        truth, pred = r['structure'], rows['length'][i]['prediction']
        ratios = [float(x) for x in r['length_ratios'].split(',') if x] or [1.]
        cells = [(template_img(truth), f"TRUE {truth[2:]}\n{edits.get(truth[2:], 'parent')[:34]}"),
                 (template_img(pred), f"PRED {pred[2:]}\n{edits.get(pred[2:], 'parent')[:34]}"),
                 (load(diag.OUT / 'cases/canonical/true' / f'{i}.png'), 'canonical input: correct'),
                 (load(diag.OUT / 'cases/length/true' / f'{i}.png'),
                  f"length only: true rank {rows['length'][i]['rank']}\nedge ratio {min(ratios):.2f}-{max(ratios):.2f}"),
                 (load(diag.OUT / 'cases/full/true' / f'{i}.png'),
                  f"full: rank {rows['full'][i]['rank']}, pred {rows['full'][i]['prediction'][2:]}")]
        for j, (img, title) in enumerate(cells):
            ax = axes[k, j]
            ax.imshow(img, cmap='gray', vmin=0, vmax=255 if img.max() > 1 else 1, interpolation='nearest')
            ax.set_title(title, fontsize=7, color='tab:red' if j == 1 else 'black')
            ax.set_xticks([]); ax.set_yticks([])
        axes[k, 0].set_ylabel(f"{r['resolution']} px, {float(r['angle']):.0f} deg", fontsize=8)
    fig.suptitle(f'kept re-warm model: correct on canonical, wrong (same family) on length-only; {len(flips)} such cases, worst {len(chosen)} by true rank',
                 fontsize=9)
    fig.tight_layout()
    fig.savefig(OUT / 'WORST_LENGTH_FLIPS.png', dpi=110)
    print(json.dumps({'flips': len(flips), 'shown': len(chosen),
                      'by_resolution': {z: sum(data['rows'][i]['resolution'] == z for i in flips) for z in ('16', '24', '32', '48')}}))


if __name__ == '__main__':
    run()
