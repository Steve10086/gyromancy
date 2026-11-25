#!/usr/bin/env python3
"""Compare 0..90 and extended-angle training on unchanged 0..90 test cases."""
import csv
import json

import numpy as np
import torch

import topo_bq_liquid_postfit_diagnostic as diagnostic
import topo_bq_quadrant_posttrain as post
import topo_bq_s200_capacity as cap
import topo_bq_s200_continue600 as control
import topo_bq_s200_extended_angles_train as trial


def stats(rows):
    if not rows:return None
    return {'cases':len(rows),'dice':float(np.mean([r['dice'] for r in rows])),
        'angle_mae_deg':float(np.mean([r['angle_error'] for r in rows])),
        'angle_within15_fraction':float(np.mean([r['angle_error']<=15 for r in rows]))}


def main():
    torch.set_num_threads(1);device=torch.device('cuda')
    data=post.load_data(post.FIELD_DATA,device)
    selection=set(post.subset(data,data['split']['val'],16,post.SEED+9))
    indices=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selection]
    paths={'control_600':cap.OUT/'residual4'/'LAST.pt',
        'control_1600':control.OUT/'residual4'/'LAST.pt',
        'extended_1600':trial.OUT/'LAST.pt','extended_best':trial.OUT/'BEST.pt'}
    report={};allrows=[]
    for label,path in paths.items():
        checkpoint=torch.load(path,map_location='cpu',weights_only=False)
        model=control.create_model('residual4',device)
        model.load_state_dict(checkpoint['model'],strict=True)
        rows=diagnostic.evaluate(model,data,indices,device,label);allrows.extend(rows)
        report[label]={'step':checkpoint['step'],'all':stats(rows),
            'angle':{f'{i*15}-{(i+1)*15}':stats([r for r in rows if r['sector']==i]) for i in range(6)},
            'resolution':{str(i):stats([r for r in rows if r['resolution']==i]) for i in (16,24,32,48)}}
        print(json.dumps({'model':label,**report[label]}),flush=True)
    (trial.OUT/'POST_HELDOUT_COMPARISON.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    with (trial.OUT/'POST_HELDOUT_CASES.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(allrows[0]));w.writeheader();w.writerows(allrows)


if __name__=='__main__':main()
