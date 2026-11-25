#!/usr/bin/env python3
"""Replay S200/S100 pretrain fields on the previous-version holdout (same 1768-case selection as topo_bq_sync_pretrain_compare.py)."""
import sys,json,pathlib
from collections import defaultdict
import numpy as np,torch
import topo_bq_tran as base, topo_bq_tran_quadrant_equal_data as quad, topo_bq_tran_reconstruct as rec, topo_bq_quadrant_posttrain as post
torch.set_num_threads(1);dev=torch.device('cuda')
old=rec.prepare(base.load_metadata(dev),dev);groups=defaultdict(list)
for i,r in enumerate(old['rows']):
    a=float(r['angle']);z=int(r['resolution'])
    if r['structure'] in old['split']['val'] and z in (16,24,32,48) and 0<=a<90: groups[(r['structure'],z,int(a//15))].append(i)
rng=np.random.default_rng(6551);idx=[int(rng.choice(groups[k])) for k in sorted(groups)]
R=post.ROOT/'build/topo_vector_calibration_round11'
for arm in ('S200','S100'):
    m=rec.ReconstructionField().to(dev);m.load_state_dict(torch.load(R/f'bq_sync_pretrain_4x4_symbolic_{arm}/BEST.pt',map_location='cpu',weights_only=False)['model'],strict=True)
    out=quad.evaluate(m,old,idx,dev,R/f'bq_sync_pretrain_symbolic_comparison/{arm}_original_holdout.csv')
    print(arm,out['all']['count'],out['all']['soft_dice_mean'])
