#!/usr/bin/env python3
"""Probe a trained attention reader by relabeling template group tokens.

The input/template images and spatial token values stay fixed; only the
orientation or scale slot of each template token is permuted. This is not a
physical image rotation or rescaling and cannot measure pose accuracy.
"""
from __future__ import annotations

import csv
import json
import math

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_tran_reconstruct as base
import topo_bq_rsesf_shared_kernels as rsesf
import topo_bq_rsesf_cached_eval as cache
import topo_bq_rsesf_author_full as run

ROOT = base.base.ROOT/'build/topo_vector_calibration_round10'
OUT = ROOT/'bq_tran_rsesf_author_400_v2/field_diagnostic'


def main():
    torch.set_num_threads(4)
    device = torch.device('cuda')
    base.batching.parallel_cap = run.parallel_cap
    data = base.prepare(base.base.load_metadata(device), device)
    with (OUT/'RSESF_TEMPLATE_PROBE.csv').open(newline='', encoding='utf8') as stream:
        selected = list(csv.DictReader(stream))
    items = [(int(row['index']), [data['name_index'][row['structure']]]) for row in selected]
    chunked = base.batching.split_batches(data, items)
    model = rsesf.DelayedKernelRSESF().to(device).eval()
    model.load_state_dict(torch.load(ROOT/'bq_tran_rsesf_author_400_v2/BEST.pt',
                                     map_location=device, weights_only=False)['model'])
    cached = cache.CachedEvaluation(model, data, [ids[0] for _, ids in items], device)
    encoder = cached.encoder
    rows = []
    with torch.inference_mode():
        for side, chunk in chunked:
            q, _, t, _ = base.make_batch(data, chunk, device)
            qt = encoder.tokens(encoder.encode(q))
            idx = torch.tensor([cached.lookup[ids[0]] for _, ids in chunk], device=device)
            tt = cached.template_tokens[idx]
            group = tt.reshape(len(chunk), 16, 8, 4, 128)
            query_group = qt.reshape(len(chunk), 16, 8, 4, 128)
            queries = (qt, qt, qt, query_group.roll(1, 2).reshape_as(qt), query_group.roll(1, 3).reshape_as(qt))
            templates = (tt, group.roll(1, 2).reshape_as(tt), group.roll(1, 3).reshape_as(tt), tt, tt)
            attention = [encoder.cross_group_tokens(query, candidate).mean(2) for query, candidate in zip(queries,templates)]
            params = [encoder.field_head(torch.cat((query.mean(2), item), dim=-1).flatten(1))
                      for query, item in zip(queries, attention)]
            attention_norm = attention[0].flatten(1).norm(dim=-1).clamp_min(1e-8)
            angle_feature_delta = (attention[1]-attention[0]).flatten(1).norm(dim=-1)/attention_norm
            scale_feature_delta = (attention[2]-attention[0]).flatten(1).norm(dim=-1)/attention_norm
            projection = encoder.field_cross
            weights, bias = projection.in_proj_weight, projection.in_proj_bias
            query = F.linear(qt.reshape(len(chunk),512,128),weights[:128],bias[:128])
            key = F.linear(tt.reshape(len(chunk),512,128),weights[128:256],bias[128:256])
            query = query.reshape(len(chunk),512,4,32).transpose(1,2)
            key = key.reshape(len(chunk),512,4,32).transpose(1,2)
            logits = torch.matmul(query,key.transpose(-2,-1))/math.sqrt(32.)
            content_logit_std = logits.std(dim=-1).mean((1,2))
            basegrid = base.base.unit_grid(32, 32, len(chunk), device)
            grids = [base.field.field_points(p, basegrid) for p in params]
            dices = [base.reconstruction_scores(F.grid_sample(q, g, mode='bilinear',
                     padding_mode='zeros', align_corners=False), t)[0] for g in grids]
            angle_delta = (grids[1]-grids[0]).norm(dim=-1).mean((1,2))*16
            scale_delta = (grids[2]-grids[0]).norm(dim=-1).mean((1,2))*16
            query_angle_delta = (grids[3]-grids[0]).norm(dim=-1).mean((1,2))*16
            query_scale_delta = (grids[4]-grids[0]).norm(dim=-1).mean((1,2))*16
            vals = torch.stack((angle_delta,scale_delta,query_angle_delta,query_scale_delta,
                                dices[0],dices[1],dices[2],angle_feature_delta,scale_feature_delta,content_logit_std),dim=1).cpu().numpy()
            for j,(index,_) in enumerate(chunk):
                rows.append({'index':index, 'angle_slot_grid_difference_px32':float(vals[j,0]),
                             'scale_slot_grid_difference_px32':float(vals[j,1]),
                             'query_angle_slot_grid_difference_px32':float(vals[j,2]),
                             'query_scale_slot_grid_difference_px32':float(vals[j,3]),
                             'correct_dice':float(vals[j,4]), 'angle_slot_dice':float(vals[j,5]),
                             'scale_slot_dice':float(vals[j,6]), 'angle_slot_attention_relative_change':float(vals[j,7]),
                             'scale_slot_attention_relative_change':float(vals[j,8]), 'content_logit_std':float(vals[j,9])})
    def stats(key):
        arr=np.asarray([row[key] for row in rows],dtype=np.float64)
        return {'mean':float(arr.mean()),'median':float(np.median(arr)),
                'p90':float(np.quantile(arr,.9)),'max':float(arr.max())}
    report={'scope':'128 held-out samples; query or template token group indices relabeled without changing images or spatial positions',
            'count':len(rows),
            'group_bias_std':float(encoder.group_bias.detach().std()),
            'group_bias_max_abs':float(encoder.group_bias.detach().abs().max()),
            'metrics':{key:stats(key) for key in rows[0] if key!='index'},
            'interpretation':'Measures sensitivity to group slot labels only, not rotation/scale recovery accuracy.'}
    (OUT/'GROUP_READOUT_AUDIT.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps(report),flush=True)


if __name__ == '__main__':
    main()
