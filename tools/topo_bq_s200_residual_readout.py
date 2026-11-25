#!/usr/bin/env python3
"""Controlled extra residual depth in the S200 4x4 field readout."""
import argparse
import csv
import json

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_liquid_postfit_diagnostic as diagnostic
import topo_bq_quadrant_posttrain as post
import topo_bq_s200_capacity as capacity
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec

ARM='residual4'


class ResidualReadout(nn.Module):
    def __init__(self):
        super().__init__()
        self.linear=nn.Linear(192,192)
        # The extra path begins as an exact identity, with a nonzero derivative.
        nn.init.zeros_(self.linear.weight)
        nn.init.zeros_(self.linear.bias)

    def forward(self,x):
        return x+F.silu(self.linear(x))


class ResidualField(rec.ReconstructionField):
    def __init__(self):
        super().__init__()
        old=self.field_head
        self.field_head=nn.Sequential(old[0],old[1],ResidualReadout(),old[2])


def make_model(arm,device):
    if arm!=ARM:raise ValueError(arm)
    return ResidualField().to(device)


def install_arm():
    prior_config=capacity.config_for
    def config(arm,audit):
        if arm!=ARM:raise ValueError(arm)
        result=prior_config('base4',audit)
        result.update({'arm':ARM,'architecture':'4x4, 128 channels; one residual Linear(192,192)+SiLU after the existing hidden activation',
            'residual_initialization':'zero weights and bias; identity residual',
            'initialization':'from scratch with the original seed, not from the step-400 baseline',
            'comparison_baseline':'bq_s200_capacity_600/base4'})
        return result
    capacity.config_for=config
    capacity.create_model=make_model


def check(data,device):
    capacity.base.previous.seed_everything(capacity.SEED)
    baseline=rec.ReconstructionField().to(device)
    capacity.base.previous.seed_everything(capacity.SEED)
    model=make_model(ARM,device)
    original=baseline.state_dict();modified=model.state_dict()
    for name,value in original.items():
        new_name=name.replace('field_head.2.','field_head.3.')
        if not torch.equal(value,modified[new_name]):raise AssertionError('initial baseline changed: '+name)
    old=torch.load(capacity.OUT/'base4'/'STEP400.pt',map_location='cpu',weights_only=False)['model']
    baseline.load_state_dict(old,strict=True)
    mapped={k.replace('field_head.2.','field_head.3.'):v for k,v in old.items()}
    mapped.update({k:v for k,v in model.state_dict().items() if k.startswith('field_head.2.')})
    model.load_state_dict(mapped,strict=True)
    items=quad.sample_queries(data,quad.build_buckets(data),0)
    part=next(c[:2] for _,c in capacity.batching.split_batches(data,items) if len(c)>=2)
    q,_,t,_=rec.make_batch(data,part,device);baseline.eval();model.eval()
    with torch.no_grad():
        before=baseline.field_parameters(q,t);after=model.field_parameters(q,t)
    maxdiff=(before-after).abs().max().item()
    if maxdiff>1e-7:raise AssertionError(f'residual is not identity: {maxdiff}')
    # Test actual optimizer propagation from the standard fresh initialization.
    capacity.base.previous.seed_everything(capacity.SEED);model=make_model(ARM,device)
    opt=torch.optim.AdamW(model.parameters(),lr=capacity.base.previous.BQ_LR,weight_decay=capacity.base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda')
    initial=model.field_head[2].linear.weight.detach().clone()
    first=quad.do_step(model,data,items,opt,scaler,device)
    second=quad.do_step(model,data,items,opt,scaler,device)
    delta=(model.field_head[2].linear.weight.detach()-initial).abs().max().item()
    if not delta>0:raise AssertionError('residual path did not update')
    result={'baseline_parameters':sum(p.numel() for p in baseline.parameters()),
        'residual_parameters':sum(p.numel() for p in model.parameters()),'matched_initial_parameters':True,
        'identity_max_error':maxdiff,'residual_weight_update_max':delta,
        'effective_batch':len(items),'max_parallel':first['parallel_cases_max'],
        'overflow_retries':first['overflow_retries']+second['overflow_retries']}
    directory=capacity.OUT/ARM;directory.mkdir(parents=True,exist_ok=True)
    (directory/'PREFLIGHT.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    print(json.dumps({'preflight':result}),flush=True)


def stats(rows):
    if not rows:return None
    return {'cases':len(rows),'dice':float(np.mean([r['dice'] for r in rows])),
        'angle_mae':float(np.mean([r['angle_error'] for r in rows])),
        'angle_within15':float(np.mean([r['angle_error']<=15 for r in rows]))}


def compare(device):
    data=post.load_data(post.FIELD_DATA,device)
    selection=set(post.subset(data,data['split']['val'],16,post.SEED+9))
    indices=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selection]
    previous=json.loads((capacity.OUT/'POST_HELDOUT_COMPARISON.json').read_text(encoding='utf8'))
    report={'baseline':{key:previous['base4_'+key] for key in ('STEP400','LAST','BEST')},'residual':{}}
    rows=[]
    for key in ('STEP400','LAST','BEST'):
        checkpoint=torch.load(capacity.OUT/ARM/(key+'.pt'),map_location='cpu',weights_only=False)
        model=make_model(ARM,device);model.load_state_dict(checkpoint['model'],strict=True)
        cases=diagnostic.evaluate(model,data,indices,device,ARM+'_'+key);rows.extend(cases)
        result={'checkpoint_step':checkpoint['step'],'all':stats(cases),
            'angle':{f'{i*15}-{(i+1)*15}':stats([r for r in cases if r['sector']==i]) for i in range(6)},
            'resolution':{str(i):stats([r for r in cases if r['resolution']==i]) for i in (16,24,32,48)}}
        report['residual'][key]=result
        print(json.dumps({'checkpoint':key,**result}),flush=True)
    (capacity.OUT/ARM/'POST_HELDOUT_COMPARISON.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    with (capacity.OUT/ARM/'POST_HELDOUT_CASES.csv').open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)


def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=('check','train','compare'))
    p.add_argument('--resume',action='store_true');args=p.parse_args()
    torch.set_num_threads(1);device=torch.device('cuda')
    if args.action=='compare':compare(device);return
    data,audit=capacity.load_s200(device)
    if args.action=='check':check(data,device);return
    install_arm();capacity.train_arm(ARM,data,audit,device,args.resume)


if __name__=='__main__':main()
