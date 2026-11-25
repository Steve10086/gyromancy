#!/usr/bin/env python3
"""Directly refine individual S200 field predictions on the prior held-out pairs."""
import csv
import json
import math

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_liquid_postfit_diagnostic as diagnostic
import topo_bq_quadrant_posttrain as post
import topo_bq_s200_capacity as experiment
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec


def evaluate(params,q,t,angle):
    grid=rec.field.field_points(params,rec.base.unit_grid(32,32,len(params),q.device))
    out=F.grid_sample(q,grid,align_corners=False)
    dice=rec.reconstruction_scores(out,t)[0]
    vec,_=quad.field_orientation(grid)
    pred=torch.atan2(vec[:,1],vec[:,0])
    error=torch.rad2deg(torch.abs(torch.atan2(torch.sin(pred-angle),torch.cos(pred-angle))))
    return dice,error


def refine(initial,q,qd,t,td,angle,mode):
    params=torch.nn.Parameter(initial.clone());opt=torch.optim.Adam([params],lr=.03)
    with torch.no_grad():
        best,besterr=evaluate(params,q,t,angle);best=best.clone();besterr=besterr.clone()
        valid_best=torch.where(besterr<=15,best,torch.full_like(best,-1))
    # 200 steps and lr match the earlier per-pair overlap oracle. The additional
    # objective uses the unchanged training loss, including angle supervision.
    for _ in range(200):
        opt.zero_grad();dice,error=evaluate(params,q,t,angle)
        reg=params[:,2:].square().mean()
        loss=(1-dice).mean()+rec.FIELD_WEIGHT*reg
        if mode=='training_loss':
            geom,_=rec.geometry_per_case(params,q,qd,t,td)
            angular,_=quad.rotation_loss(params,angle)
            loss=loss+rec.GEOMETRY_WEIGHT*geom.mean()+quad.ANGLE_WEIGHT*angular
        loss.backward();opt.step()
        with torch.no_grad():
            dice,error=evaluate(params,q,t,angle)
            improve=dice>best
            best=torch.where(improve,dice,best);besterr=torch.where(improve,error,besterr)
            valid_best=torch.maximum(valid_best,torch.where(error<=15,dice,torch.full_like(dice,-1)))
    return best.cpu().numpy(),besterr.cpu().numpy(),valid_best.cpu().numpy()


def summary(rows):
    result={'cases':len(rows)}
    for mode in ('initial','overlap','training_loss'):
        result[mode]={'dice':float(np.mean([r[mode+'_dice'] for r in rows])),
            'angle_mae_deg':float(np.mean([r[mode+'_error'] for r in rows])),
            'angle_within15':int(sum(r[mode+'_error']<=15 for r in rows))}
    for mode in ('overlap','training_loss'):
        values=[r[mode+'_within15_dice'] for r in rows if r[mode+'_within15_dice']>=0]
        result[mode]['candidates_within15']=len(values)
        result[mode]['within15_dice_mean']=float(np.mean(values)) if values else None
    return result


def main():
    torch.set_num_threads(1);device=torch.device('cuda')
    data=post.load_data(post.FIELD_DATA,device)
    selection=set(post.subset(data,data['split']['val'],16,post.SEED+9))
    sample=[i for i in diagnostic.indices(data) if data['rows'][i]['split']=='val' and i not in selection]
    if len(sample)!=196:raise ValueError(f'Unexpected prior-oracle sample count: {len(sample)}')
    items=[(i,[data['field_target_index'][data['rows'][i]['template_id']]]) for i in sample]
    model=experiment.create_model('base4',device)
    payload=torch.load(experiment.OUT/'base4'/'LAST.pt',map_location='cpu',weights_only=False)
    model.load_state_dict(payload['model'],strict=True);model.eval();rows=[]
    for side,part in post.batching.split_batches(data,items):
        q,qd,t,td=rec.make_batch(data,part,device)
        angle=torch.tensor([float(data['rows'][i]['angle']) for i,_ in part],device=device)*math.pi/180
        with torch.no_grad():
            initial=model.field_parameters(q,t).detach()
            before,before_err=evaluate(initial,q,t,angle)
        overlap=refine(initial,q,qd,t,td,angle,'overlap')
        objective=refine(initial,q,qd,t,td,angle,'training_loss')
        for j,(i,_) in enumerate(part):
            row=data['rows'][i]
            rows.append({'symbol':row['symbol'],'resolution':int(row['resolution']),'angle':float(row['angle']),
                'initial_dice':float(before[j]),'initial_error':float(before_err[j]),
                'overlap_dice':float(overlap[0][j]),'overlap_error':float(overlap[1][j]),
                'overlap_within15_dice':float(overlap[2][j]),
                'training_loss_dice':float(objective[0][j]),'training_loss_error':float(objective[1][j]),
                'training_loss_within15_dice':float(objective[2][j])})
        print(json.dumps({'processed':len(rows),'total':len(sample),'side':side}),flush=True)
    report={'checkpoint_step':payload['step'],'note':'direct pair-specific parameter optimization; training_loss results select best Dice along optimization trajectory, not best total loss',
        'all':summary(rows),'by_angle':{},'by_resolution':{}}
    for i in range(6):
        block=[r for r in rows if i*15<=r['angle']<(i+1)*15]
        if block:report['by_angle'][f'{i*15}-{(i+1)*15}']=summary(block)
    for i in (16,24,32,48):
        block=[r for r in rows if r['resolution']==i]
        if block:report['by_resolution'][str(i)]=summary(block)
    out=experiment.OUT/'DIRECT_FIELD_ORACLE.json'
    out.write_text(json.dumps(report,indent=2),encoding='utf8')
    with (experiment.OUT/'DIRECT_FIELD_ORACLE_CASES.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    print(json.dumps(report['all']),flush=True)


if __name__=='__main__':main()
