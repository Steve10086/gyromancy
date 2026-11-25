#!/usr/bin/env python3
"""Probe how the trained sampling field responds to a different template.

Correct and random wrong templates are compared against the same query and
correct target. This is an internal field-sensitivity diagnostic, not a
recognition accuracy or a claim that wrong templates occur in gameplay.
"""
from __future__ import annotations

import csv
import json

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_tran_reconstruct as base
import topo_bq_rsesf_shared_kernels as rsesf
import topo_bq_rsesf_cached_eval as cache
import topo_bq_rsesf_author_full as run

ROOT = base.base.ROOT/'build/topo_vector_calibration_round10'
OUT = ROOT/'bq_tran_rsesf_author_400_v2/field_diagnostic'


def choose():
    with (OUT/'BASELINE_FIELD.csv').open(newline='', encoding='utf8') as stream:
        rows = list(csv.DictReader(stream))
    rng = np.random.default_rng(78303)
    labels = ('original_0', 'original_30', 'original_45', 'random_315_360')
    selected = []
    for label in labels:
        indices = [int(row['index']) for row in rows if row['group'] == label]
        selected.extend((int(i), label) for i in rng.choice(indices, size=32, replace=False))
    return selected


def main():
    torch.set_num_threads(4)
    device = torch.device('cuda')
    base.batching.parallel_cap = run.parallel_cap
    data = base.prepare(base.base.load_metadata(device), device)
    selected = choose()
    rng = np.random.default_rng(33908)
    valnames = sorted(data['split']['val'])
    wrong = {}
    for index, _ in selected:
        name = data['rows'][index]['structure']
        wrong[index] = data['name_index'][str(rng.choice([x for x in valnames if x != name]))]
    groups = dict(selected)
    items = [(index, [data['name_index'][data['rows'][index]['structure']]]) for index, _ in selected]
    chunks = base.batching.split_batches(data, items)
    results = {}
    for name, cls, folder in [('baseline', base.ReconstructionField, 'bq_tran_reconstruct'),
                              ('rsesf', rsesf.DelayedKernelRSESF, 'bq_tran_rsesf_author_400_v2')]:
        model = cls().to(device).eval()
        model.load_state_dict(torch.load(ROOT/folder/'BEST.pt', map_location=device, weights_only=False)['model'])
        if name == 'rsesf':
            ids = [data['name_index'][n] for n in valnames]
            cached = cache.CachedEvaluation(model, data, ids, device)
            encoder = cached.encoder
            token_table = cached.template_tokens
            lookup = cached.lookup
        else:
            cached = None
            encoder = model
            ids = [data['name_index'][n] for n in valnames]
            lookup = {identity: index for index, identity in enumerate(ids)}
            with torch.inference_mode():
                token_table = encoder.tokens(encoder.encode(data['target_masks'][torch.tensor(ids, device=device)].float()))
        rows = []
        with torch.inference_mode():
            for side, chunk in chunks:
                q, _, target, _ = base.make_batch(data, chunk, device)
                qt = encoder.tokens(encoder.encode(q))
                correct_ids = torch.tensor([lookup[ids[0]] for _, ids in chunk], device=device)
                wrong_ids = torch.tensor([lookup[wrong[index]] for index, _ in chunk], device=device)
                ct, wt = token_table[correct_ids], token_table[wrong_ids]
                if name == 'rsesf':
                    cp, wp = encoder.field_parameters_from_tokens(qt, ct), encoder.field_parameters_from_tokens(qt, wt)
                else:
                    co, _ = encoder.field_cross(qt, ct, ct, need_weights=False)
                    wo, _ = encoder.field_cross(qt, wt, wt, need_weights=False)
                    cp = encoder.field_head(torch.cat((qt, co), dim=-1).flatten(1))
                    wp = encoder.field_head(torch.cat((qt, wo), dim=-1).flatten(1))
                grid = base.base.unit_grid(32, 32, len(chunk), device)
                cg, wg = base.field.field_points(cp, grid), base.field.field_points(wp, grid)
                cwarp = F.grid_sample(q, cg, mode='bilinear', padding_mode='zeros', align_corners=False)
                wwarp = F.grid_sample(q, wg, mode='bilinear', padding_mode='zeros', align_corners=False)
                cdice, _, _ = base.reconstruction_scores(cwarp, target)
                wdice, _, _ = base.reconstruction_scores(wwarp, target)
                difference = (cg-wg).norm(dim=-1).mean((1,2))*16
                values = torch.stack((difference, cdice, wdice), dim=1).cpu().numpy()
                for i, (index, _) in enumerate(chunk):
                    rows.append({'group':groups[index], 'index':index, 'structure':data['rows'][index]['structure'],
                                 'wrong_structure':data['names'][wrong[index]],
                                 'grid_difference_px32':float(values[i,0]), 'correct_dice':float(values[i,1]),
                                 'wrong_dice_against_correct':float(values[i,2])})
        with (OUT/f'{name.upper()}_TEMPLATE_PROBE.csv').open('w', newline='', encoding='utf8') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader();writer.writerows(rows)
        def stats(sub):
            v = lambda key: np.asarray([r[key] for r in sub])
            return {'count':len(sub), 'mean_grid_difference_px32':float(v('grid_difference_px32').mean()),
                    'correct_dice':float(v('correct_dice').mean()),
                    'wrong_dice_against_correct':float(v('wrong_dice_against_correct').mean())}
        results[name] = {'all':stats(rows), 'groups':{label:stats([r for r in rows if r['group']==label])
                                                     for label in sorted(set(groups.values()))}}
        print(json.dumps({'model':name, **results[name]['all']}), flush=True)
        del model, encoder, cached
        torch.cuda.empty_cache()
    (OUT/'TEMPLATE_CONDITION_AUDIT.json').write_text(json.dumps({
        'scope':'128 held-out samples, same inputs and deterministic randomly selected different templates; no recognition scoring',
        'results':results}, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
