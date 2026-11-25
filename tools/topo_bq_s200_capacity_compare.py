#!/usr/bin/env python3
"""Compare S200 capacity arms on the same held-out post-training cases."""
import csv
import json

import numpy as np
import torch

import topo_bq_liquid_postfit_diagnostic as diagnostic
import topo_bq_quadrant_posttrain as post
import topo_bq_s200_capacity as experiment


def metrics(rows):
    if not rows:
        return None
    return {'cases':len(rows),
        'soft_dice':float(np.mean([r['dice'] for r in rows])),
        'angle_mae_deg':float(np.mean([r['angle_error'] for r in rows])),
        'angle_within_15_fraction':float(np.mean([r['angle_error']<=15 for r in rows]))}


def main():
    torch.set_num_threads(1);device=torch.device('cuda')
    data=post.load_data(post.FIELD_DATA,device)
    selection=set(post.subset(data,data['split']['val'],16,post.SEED+9))
    indices=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selection]
    results={};allrows=[]
    for arm in experiment.ARMS:
        directory=experiment.OUT/arm
        for ck in ('STEP400','LAST','BEST'):
            checkpoint=torch.load(directory/(ck+'.pt'),map_location='cpu',weights_only=False)
            model=experiment.create_model(arm,device)
            model.load_state_dict(checkpoint['model'],strict=True)
            name=arm+'_'+ck
            rows=diagnostic.evaluate(model,data,indices,device,name)
            allrows.extend(rows)
            entry={'checkpoint_step':checkpoint['step'],'all':metrics(rows),
                'angle':{f'{i*15}-{(i+1)*15}':metrics([r for r in rows if r['sector']==i]) for i in range(6)},
                'resolution':{str(i):metrics([r for r in rows if r['resolution']==i]) for i in (16,24,32,48)}}
            results[name]=entry
            print(json.dumps({'model':name,**entry}),flush=True)
            del model
    with (experiment.OUT/'POST_HELDOUT_CASES.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(allrows[0]));w.writeheader();w.writerows(allrows)
    (experiment.OUT/'POST_HELDOUT_COMPARISON.json').write_text(json.dumps(results,indent=2),encoding='utf8')


if __name__=='__main__':main()
