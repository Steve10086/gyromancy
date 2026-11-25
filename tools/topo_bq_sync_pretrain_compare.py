#!/usr/bin/env python3
"""Replay both pretrained fields on identical synthetic and posttrain cases."""
import json
from collections import defaultdict

import numpy as np
import torch

import topo_bq_quadrant_posttrain as post
import topo_bq_sync_pretrain as sync
import topo_bq_tran as base
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec


def main():
    torch.set_num_threads(1);device=torch.device('cuda')
    synced=sync.load_data(device);rng=np.random.default_rng(sync.SEED)
    selection={int(i) for n in sorted(synced['split']['val']) for i in rng.choice(synced['groups'][n],4,replace=False)}
    synced_idx=[i for n in synced['split']['val'] for i in synced['groups'][n] if i not in selection]
    # The previous validation corpus retains its original full-angle cases.
    # Compare only matching 0-90 degrees and 16/24/32/48 resolutions.
    old=rec.prepare(base.load_metadata(device),device);groups=defaultdict(list)
    for i,r in enumerate(old['rows']):
        a=float(r['angle']);z=int(r['resolution'])
        if r['structure'] in old['split']['val'] and z in (16,24,32,48) and 0<=a<90:
            groups[(r['structure'],z,int(a//15))].append(i)
    rng=np.random.default_rng(6551);old_idx=[int(rng.choice(groups[k])) for k in sorted(groups)]
    postdata=post.load_data(post.FIELD_DATA,device)
    postselection=set(post.subset(postdata,postdata['split']['val'],16,post.SEED+9))
    postidx=[i for n in postdata['split']['val'] for i in postdata['groups'][n] if i not in postselection]
    checkpoints={'original_pretrain':post.FIELD_INIT,'synchronized_pretrain':sync.OUT/'BEST.pt'}
    report={}
    for name,path in checkpoints.items():
        model=rec.ReconstructionField().to(device)
        model.load_state_dict(torch.load(path,map_location='cpu',weights_only=False)['model'],strict=True)
        report[name]={}
        for label,data,indices in [('sync_holdout',synced,synced_idx),('original_holdout',old,old_idx)]:
            out=quad.evaluate(model,data,indices,device,sync.OUT/f'{name}_{label}.csv')
            report[name][label]={'all':out['all'],'by_resolution':out['by_resolution'],
                'angle':out['final_field_angle']['all']}
            print(json.dumps({'model':name,'data':label,'cases':out['all']['count'],
                'dice':out['all']['soft_dice_mean'],'angle_mae':out['final_field_angle']['all']['mae_deg']}),flush=True)
        out=post.field_evaluate(model,postdata,postidx,device)
        report[name]['posttrain_heldout']=out
        print(json.dumps({'model':name,'data':'posttrain_heldout',**out}),flush=True)
    (sync.OUT/'COMPARISON.json').write_text(json.dumps(report,indent=2),encoding='utf8')


if __name__=='__main__':main()
