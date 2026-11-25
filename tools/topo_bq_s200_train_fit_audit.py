#!/usr/bin/env python3
"""Audit matched training cases and field fitting on the S200 train split."""
import collections
import csv
import json
import math

import numpy as np
import torch

import topo_bq_s200_capacity as cap
import topo_bq_s200_continue600 as control
import topo_bq_s200_extended_angles_train as trial
import topo_bq_s200_field_oracle as oracle
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec


def field_probe(data,model,device):
    bins=collections.defaultdict(list)
    for name in data['split']['train']:
        for i in data['groups'][name]:
            row=data['rows'][i];bins[(int(row['resolution']),int(float(row['angle'])//15))].append(i)
    rng=np.random.default_rng(20261118)
    chosen=[int(i) for resolution in (16,24,32,48) for sector in range(6)
        for i in rng.choice(bins[(resolution,sector)],4,replace=False)]
    items=[(i,[data['name_index'][data['rows'][i]['structure']]]) for i in chosen]
    rows=[];model.eval()
    for _,part in cap.batching.split_batches(data,items):
        q,qd,t,td=rec.make_batch(data,part,device)
        target=torch.tensor([float(data['rows'][i]['angle']) for i,_ in part],device=device)*math.pi/180
        with torch.no_grad():
            initial=model.field_parameters(q,t).detach();dice,err=oracle.evaluate(initial,q,t,target)
        improved=oracle.refine(initial,q,qd,t,td,target,'training_loss')
        for j,(i,_) in enumerate(part):
            row=data['rows'][i]
            rows.append({'structure':row['structure'],'source_case':row['source_case'],
                'resolution':int(row['resolution']),'angle':float(row['angle']),
                'network_dice':float(dice[j]),'network_error':float(err[j]),
                'optimized_dice':float(improved[0][j]),'optimized_error':float(improved[1][j])})
        print(json.dumps({'probe_cases_done':len(rows),'total':len(items)}),flush=True)
    def stats(part):
        return {'cases':len(part),**{k:float(np.mean([r[k] for r in part])) for k in
            ('network_dice','network_error','optimized_dice','optimized_error')}}
    report={'all':stats(rows),'by_angle':{f'{i*15}-{(i+1)*15}':stats([r for r in rows if int(r['angle']//15)==i]) for i in range(6)},
        'by_resolution':{str(i):stats([r for r in rows if r['resolution']==i]) for i in (16,24,32,48)},
        'protocol':'96 S200 original training cases; stratified 4 per angle sector and resolution; direct 200-step per-case optimization with correct template and true angle; select highest Dice along trajectory; not a mathematical upper bound'}
    with (trial.OUT/'TRAIN_DIRECT_FIELD_CASES.csv').open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    return report


def main():
    torch.set_num_threads(1);device=torch.device('cuda');data,_=cap.load_s200(device)
    rng=np.random.default_rng(cap.SEED+1)
    chosen=[int(i) for n in sorted(data['split']['train']) for i in rng.choice(data['groups'][n],4,replace=False)]
    source=cap.OUT/'residual4'/'LAST.pt';final=trial.OUT/'LAST.pt';results={}
    for name,path in (('step600',source),('step1600_extended',final)):
        checkpoint=torch.load(path,map_location='cpu',weights_only=False)
        model=control.create_model('residual4',device);model.load_state_dict(checkpoint['model'],strict=True)
        result=quad.evaluate(model,data,chosen,device,trial.OUT/f'TRAIN_AUDIT_{name}.csv')
        results[name]={'step':checkpoint['step'],'all':result['all'],'angle':result['final_field_angle']['all']}
    results['direct_fit']=field_probe(data,model,device)
    (trial.OUT/'TRAIN_FIT_AUDIT.json').write_text(json.dumps(results,indent=2),encoding='utf8')
    print(json.dumps({'600':results['step600']['all']['soft_dice_mean'],
        '1600':results['step1600_extended']['all']['soft_dice_mean'],
        'direct':results['direct_fit']['all']}),flush=True)


if __name__=='__main__':main()
