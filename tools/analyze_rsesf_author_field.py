#!/usr/bin/env python3
"""Compare fitted fields on the same trained-model reconstruction samples.

The affine rotation and isotropic scale are least-squares summaries of the
complete nonlinear sampling grid, not independent angle/scale head outputs.
The foreground second-moment ratio is a scale proxy, not a ground-truth field.
No training or optimizer update is performed.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import torch

import topo_bq_tran_reconstruct as base
import topo_bq_rsesf_shared_kernels as rsesf
import topo_bq_rsesf_cached_eval as cache
import topo_bq_rsesf_author_full as run

ROOT = base.base.ROOT/'build/topo_vector_calibration_round10'
OUT = ROOT/'bq_tran_rsesf_author_400_v2/field_diagnostic'


def image_spread(image):
    batch, _, height, width = image.shape
    coords = base.base.unit_grid(height, width, batch, image.device)
    weight = image[:, 0].float().clamp_min(0.)
    mass = weight.sum((-2, -1)).clamp_min(1e-8)
    center = (coords*weight[..., None]).sum((1, 2))/mass[:, None]
    variance = ((coords-center[:, None, None, :]).square().sum(-1)*weight).sum((-2, -1))/mass
    return variance.clamp_min(1e-12).sqrt()


def sample_indices(data):
    val = base.base.previous.select_indices(data, 'val')
    random = np.random.default_rng(88214)
    selected = []
    for angle in (0., 30., 45.):
        selected.extend((int(i), f'original_{int(angle)}') for i in val
                        if int(data['rows'][i]['variant']) == 0
                        and abs(float(data['rows'][i]['angle'])-angle) < 1e-6)
    for k in range(8):
        indices = [int(i) for i in val if int(data['rows'][i]['variant']) != 0
                   and 45*k <= float(data['rows'][i]['angle']) % 360 < 45*(k+1)]
        selected.extend((int(i), f'random_{k*45}_{(k+1)*45}')
                        for i in random.choice(indices, size=64, replace=False))
    train_rng = np.random.default_rng(base.base.SEED+1)
    train = [int(i) for name in sorted(data['split']['train'])
             for i in train_rng.choice(data['groups'][name], size=4, replace=False)]
    selected.extend((i, 'train_sample') for i in train)
    return selected


def infer(model, data, selected, device, template_cache=None):
    # All selected indices are unique; chunk by native spatial size.
    groups = {index: label for index, label in selected}
    items = [(index, [data['name_index'][data['rows'][index]['structure']]]) for index, _ in selected]
    chunks = base.batching.split_batches(data, items)
    grid = base.base.unit_grid(32, 32, 1, device)
    X = torch.cat((grid.flatten(0, 2), torch.ones(1024, 1, device=device)), dim=1)
    pinv = torch.linalg.pinv(X)
    rows = []
    with torch.inference_mode():
        for part, (side, chunk) in enumerate(chunks):
            q, _, t, _ = base.make_batch(data, chunk, device)
            if template_cache is None:
                output, p = model(q, t)
            else:
                template_cache.ids = torch.tensor([template_cache.lookup[ids[0]] for _, ids in chunk],
                                                  device=device, dtype=torch.long)
                output, p = template_cache(q, t)
            points = base.field.field_points(p, base.base.unit_grid(32, 32, len(chunk), device))
            Y = points.flatten(1, 2)
            coef = torch.einsum('ij,bjk->bik', pinv, Y)
            fitted = torch.einsum('ij,bjk->bik', X, coef)
            residual = (Y-fitted).norm(dim=-1).mean(dim=1)*16
            a, b = coef[:, 0, 0], coef[:, 1, 0]
            c, d = coef[:, 0, 1], coef[:, 1, 1]
            angle = torch.remainder(torch.rad2deg(torch.atan2(c-b, a+d)), 360)
            scale = (a*d-b*c).abs().sqrt()
            spread_ratio = image_spread(q)/image_spread(t)
            dice, _, hard = base.reconstruction_scores(output, t)
            values = torch.stack((angle, scale, spread_ratio, residual, dice, hard), dim=1).cpu().numpy()
            for j, (index, _) in enumerate(chunk):
                meta = data['rows'][index]
                truth = float(meta['angle']) % 360
                pred, pred_scale, scale_proxy, err_px, score, hard_score = map(float, values[j])
                rows.append({'index': index, 'group': groups[index], 'structure': meta['structure'],
                             'resolution': int(meta['resolution']), 'true_angle': truth,
                             'fitted_rotation': pred, 'rotation_error': (pred-truth+180)%360-180,
                             'fitted_scale': pred_scale, 'spread_ratio_proxy': scale_proxy,
                             'scale_log_error_proxy': float(np.log(max(pred_scale,1e-8)/max(scale_proxy,1e-8))),
                             'affine_residual_px32': err_px, 'soft_dice': score, 'hard_iou': hard_score})
            if (part+1) % 20 == 0 or part+1 == len(chunks):
                print(json.dumps({'chunks_done': part+1, 'chunks_total': len(chunks)}), flush=True)
    return rows


def summarize(rows):
    def stats(block):
        if not block:
            return {'count': 0}
        arr = lambda key: np.asarray([r[key] for r in block], dtype=np.float64)
        err = arr('rotation_error')
        return {'count': len(block), 'soft_dice': float(arr('soft_dice').mean()),
                'rotation_mae_deg': float(np.abs(err).mean()),
                'rotation_median_abs_error_deg': float(np.median(np.abs(err))),
                'within_15_deg': float((np.abs(err) <= 15).mean()),
                'fitted_signed_angle_median': float(np.median((arr('fitted_rotation')+180)%360-180)),
                'fitted_scale_median': float(np.median(arr('fitted_scale'))),
                'spread_ratio_proxy_median': float(np.median(arr('spread_ratio_proxy'))),
                'scale_abs_log_error_proxy_mean': float(np.abs(arr('scale_log_error_proxy')).mean()),
                'affine_residual_px32_mean': float(arr('affine_residual_px32').mean())}
    return {'groups': {group: stats([r for r in rows if r['group'] == group])
                       for group in sorted({r['group'] for r in rows})},
            'zero_by_resolution': {str(res): stats([r for r in rows if r['group']=='original_0' and r['resolution']==res])
                                   for res in (16,24,32,48,64,128)},
            'train_original_45': stats([r for r in rows if r['group']=='train_sample' and abs(r['true_angle']-45)<1e-6])}


def main():
    torch.set_num_threads(4)
    device = torch.device('cuda')
    OUT.mkdir(parents=True, exist_ok=True)
    base.batching.parallel_cap = run.parallel_cap
    data = base.prepare(base.base.load_metadata(device), device)
    selected = sample_indices(data)
    results = {}
    for name, cls, folder in [('baseline', base.ReconstructionField, 'bq_tran_reconstruct'),
                              ('rsesf', rsesf.DelayedKernelRSESF, 'bq_tran_rsesf_author_400_v2')]:
        model = cls().to(device).eval()
        model.load_state_dict(torch.load(ROOT/folder/'BEST.pt', map_location=device, weights_only=False)['model'])
        cached = None
        if name == 'rsesf':
            ids = [data['name_index'][data['rows'][index]['structure']] for index, _ in selected]
            cached = cache.CachedEvaluation(model, data, ids, device)
        rows = infer(model, data, selected, device, template_cache=cached)
        with (OUT/f'{name.upper()}_FIELD.csv').open('w', newline='', encoding='utf8') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        results[name] = summarize(rows)
        print(json.dumps({'model': name, 'count': len(rows), 'complete': True}), flush=True)
        del model, cached
        torch.cuda.empty_cache()
    report = {'scope': 'held-out original 0/30/45 samples, 64 random samples per angle bin, and same 1280 train samples',
              'scale_proxy': 'foreground RMS spread ratio in normalized input/template coordinates; only an approximation',
              'rotation_proxy': 'least-squares affine rotation of the complete nonlinear sampling field',
              'results': results}
    (OUT/'FIELD_AUDIT.json').write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
