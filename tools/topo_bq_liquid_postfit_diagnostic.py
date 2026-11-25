#!/usr/bin/env python3
"""Matched-pair field diagnostics on a fixed stratified post-training sample."""
import csv
import json
from collections import defaultdict

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec
import topo_bq_tran_quadrant_equal_data as quad

OUT = post.ROOT / 'build/topo_vector_calibration_round11/bq_liquid_postfit_diagnostic'


def indices(data):
    rng = np.random.default_rng(7930)
    groups = defaultdict(list)
    for i, row in enumerate(data['rows']):
        groups[(row['symbol'], int(row['resolution']), int(float(row['angle']) // 15))].append(i)
    return [int(rng.choice(groups[key])) for key in sorted(groups)]


def evaluate(model, data, chosen, device, name):
    items = [(i, [data['field_target_index'][data['rows'][i]['template_id']]]) for i in chosen]
    results = []
    model.eval()
    with torch.inference_mode():
        for _, part in post.batching.split_batches(data, items):
            q, _, t, _ = rec.make_batch(data, part, device)
            out, params = model(q, t)
            grid = rec.field.field_points(params, rec.base.unit_grid(32, 32, len(part), device))
            vec, _ = quad.field_orientation(grid)
            angle = torch.rad2deg(torch.atan2(vec[:, 1], vec[:, 0])).cpu().numpy()
            raw = torch.rad2deg(torch.atan2(params[:, 1], params[:, 0])).cpu().numpy()
            ident = F.interpolate(q, size=(32, 32), mode='bilinear', align_corners=False)
            dice = rec.reconstruction_scores(out, t)[0].cpu().numpy()
            initial = rec.reconstruction_scores(ident, t)[0].cpu().numpy()
            for j, (i, _) in enumerate(part):
                r = data['rows'][i]
                truth = float(r['angle'])
                results.append({'model': name, 'symbol': r['symbol'], 'split': r['split'],
                    'resolution': int(r['resolution']), 'angle': truth, 'sector': int(truth // 15),
                    'dice': float(dice[j]), 'identity_dice': float(initial[j]),
                    'angle_error': abs((float(angle[j])-truth+180) % 360-180),
                    'raw_angle_error': abs((float(raw[j])-truth+180) % 360-180)})
    return results


def summarize(rows):
    result = {}
    for split in ('train', 'val'):
        selected = [r for r in rows if r['split'] == split]
        def stats(items):
            if not items:
                return None
            return {'n': len(items), **{k: round(float(np.mean([r[k] for r in items])), 4)
                for k in ('dice', 'identity_dice', 'angle_error', 'raw_angle_error')}}
        result[split] = {'all': stats(selected),
            'angle': {str(i*15): stats([r for r in selected if r['sector'] == i]) for i in range(6)},
            'resolution': {str(i): stats([r for r in selected if r['resolution'] == i]) for i in (16, 24, 32, 48)}}
    return result


def main():
    torch.set_num_threads(1)
    device = torch.device('cuda')
    data = post.load_data(post.FIELD_DATA, device)
    chosen = indices(data)
    checkpoints = {'pretrained': post.FIELD_INIT,
        'selection60': post.OUT/'FIELD_SELECTION_BEST.pt', 'final70': post.OUT/'FIELD_FINAL.pt'}
    rows = []
    for name, path in checkpoints.items():
        model = rec.ReconstructionField().to(device)
        model.load_state_dict(torch.load(path, map_location='cpu', weights_only=False)['model'], strict=True)
        measured = evaluate(model, data, chosen, device, name)
        rows.extend(measured)
        print(json.dumps({name: summarize(measured)}), flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT/'cases.csv').open('w', encoding='utf8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys()); writer.writeheader(); writer.writerows(rows)
    (OUT/'summary.json').write_text(json.dumps({name: summarize([r for r in rows if r['model']==name])
        for name in checkpoints}, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
