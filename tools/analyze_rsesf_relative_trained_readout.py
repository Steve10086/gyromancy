#!/usr/bin/env python3
"""Inspect trained relative group reader on the previous 128 held-out cases."""
from __future__ import annotations

import csv
import json

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_rsesf_cached_eval as cached
import topo_bq_rsesf_relative_readout as relative
import topo_bq_rsesf_relative_train as training
import topo_bq_tran_reconstruct as base


def main():
    torch.set_num_threads(1)
    device = torch.device('cuda')
    root = base.base.ROOT/'build/topo_vector_calibration_round10'
    source = root/'bq_tran_rsesf_author_400_v2/field_diagnostic/RSESF_TEMPLATE_PROBE.csv'
    out = root/'bq_tran_rsesf_relative_400/RELATIVE_READOUT_AUDIT.json'
    base.batching.parallel_cap = training.parallel_cap
    data = base.prepare(base.base.load_metadata(device),device)
    with source.open(newline='',encoding='utf8') as f:
        rows = list(csv.DictReader(f))
    items = [(int(row['index']),[data['name_index'][row['structure']]]) for row in rows]
    model = relative.RelativeReadoutRSESF().to(device).eval()
    model.load_state_dict(torch.load(out.parent/'BEST.pt',map_location=device,weights_only=False)['model'])
    evaluator = cached.CachedEvaluation(model,data,[ids[0] for _,ids in items],device)
    encoder = evaluator.encoder
    chunks = []
    with torch.inference_mode():
        for _, whole in base.batching.split_batches(data,items):
            for start in range(0,len(whole),8):
                chunk = whole[start:start+8]
                q, _, target, _ = base.make_batch(data,chunk,device)
                qt = encoder.tokens(encoder.encode(q))
                ids = torch.tensor([evaluator.lookup[pair[0]] for _,pair in chunk],device=device)
                tt = evaluator.template_tokens[ids]
                content,hist = encoder.cross_with_relative(qt,tt)
                chunks.append((q,target,qt,tt,content,hist))
        mean_hist = torch.cat([x[5] for x in chunks]).mean(dim=0,keepdim=True)
        results = {k:[] for k in ('angle_slot_grid_change_px32','scale_slot_grid_change_px32',
                    'mean_histogram_grid_change_px32','dice_original','dice_mean_histogram',
                    'relative_histogram_deviation')}
        for q,target,qt,tt,content,hist in chunks:
            def params(query, output, histogram):
                signal = encoder.relative_projection(histogram*encoder.groups)
                return encoder.field_head(torch.cat((query.mean(2),output,signal),dim=-1).flatten(1))
            count = len(q)
            angle_t = tt.reshape(count,16,8,4,128).roll(1,2).reshape_as(tt)
            scale_t = tt.reshape(count,16,8,4,128).roll(1,3).reshape_as(tt)
            angle_content,angle_hist = encoder.cross_with_relative(qt,angle_t)
            scale_content,scale_hist = encoder.cross_with_relative(qt,scale_t)
            p = params(qt,content,hist)
            pa = params(qt,angle_content,angle_hist)
            ps = params(qt,scale_content,scale_hist)
            pm = params(qt,content,mean_hist.expand_as(hist))
            unit = base.base.unit_grid(32,32,count,device)
            grids = [base.field.field_points(x,unit) for x in (p,pa,ps,pm)]
            images = [F.grid_sample(q,g,mode='bilinear',padding_mode='zeros',align_corners=False)
                      for g in (grids[0],grids[3])]
            dice = [base.reconstruction_scores(image,target)[0] for image in images]
            for key, val in (
                ('angle_slot_grid_change_px32',(grids[1]-grids[0]).norm(dim=-1).mean((1,2))*16),
                ('scale_slot_grid_change_px32',(grids[2]-grids[0]).norm(dim=-1).mean((1,2))*16),
                ('mean_histogram_grid_change_px32',(grids[3]-grids[0]).norm(dim=-1).mean((1,2))*16),
                ('dice_original',dice[0]),('dice_mean_histogram',dice[1]),
                ('relative_histogram_deviation',(hist-mean_hist).flatten(1).norm(dim=1))):
                results[key].extend(val.cpu().tolist())
    stats = {k:{'mean':float(np.mean(v)), 'median':float(np.median(v)),
                'p90':float(np.quantile(v,.9))} for k,v in results.items()}
    report = {'count':len(items),'scope':'same 128 held-out cases as previous reader probe',
              'tests':'template direction/scale group-slot relabeling, and replacing the relative histogram by its dataset mean; no physical image transformation or retraining',
              'metrics':stats}
    out.write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps(report),flush=True)


if __name__ == '__main__':
    main()
