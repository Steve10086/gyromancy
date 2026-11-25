#!/usr/bin/env python3
"""Controlled S200 4x4 baseline, wider 4x4, and genuine 8x8 field pretraining.

All three use the same samples, loss, effective batch and 600-step schedule.
For steps 0..399 the schedule exactly matches the completed S200 run; the
remaining learning rate is smoothly decayed from step 400 through step 600.
The unchanged baseline resumes the complete verified step-400 checkpoint.
"""
import argparse
import hashlib
import json
import math
import random
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_quadrant_posttrain as post
import topo_bq_sync_pretrain as sync
import topo_bq_sync_pretrain_corpus_symbolic as symbolic
import topo_bq_tran as base
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_rank_batch256 as batching
import topo_bq_tran_reconstruct as rec
from p4_models import BQStage

ROOT=post.ROOT/'build/topo_vector_calibration_round11'
OUT=ROOT/'bq_s200_capacity_600'
SOURCE=ROOT/'bq_sync_pretrain_4x4_symbolic_S200'
ARMS=('base4','wide4','spatial8')
STEPS=600
BRIDGE=400
SEED=base.SEED


class Spatial8Field(rec.ReconstructionField):
    """Same encoder channels, attention and head width; last stride 1."""
    def __init__(self):
        super().__init__()
        self.stages[-1].conv1.stride=(1,1)
        self.stages[-1].skip[0].stride=(1,1)
        self.field_head=nn.Sequential(nn.Linear(64*256,192),nn.SiLU(),
            nn.Linear(192,2+base.COUPLINGS*4*base.CONTROL_POINTS))
        init_field_head(self.field_head)

    def tokens(self,feature):
        pooled=F.adaptive_avg_pool2d(feature,(8,8))
        coords=base.unit_grid(8,8,pooled.shape[0],pooled.device).flatten(1,2)
        return pooled.flatten(2).transpose(1,2)+self.field_position(coords)


class Wide4Field(rec.ReconstructionField):
    """Only widen the last feature stage and corresponding attention to 256."""
    def __init__(self):
        super().__init__()
        self.stages[-1]=BQStage(96,256,None,stride=2)
        self.field_position=nn.Linear(2,256,bias=False)
        self.field_cross=nn.MultiheadAttention(256,4,batch_first=True)
        self.field_head=nn.Sequential(nn.Linear(16*512,192),nn.SiLU(),
            nn.Linear(192,2+base.COUPLINGS*4*base.CONTROL_POINTS))
        init_field_head(self.field_head)


def init_field_head(head):
    nn.init.zeros_(head[-1].weight);nn.init.zeros_(head[-1].bias)
    with torch.no_grad():head[-1].bias[0]=1.


def create_model(arm,device):
    cls={'base4':rec.ReconstructionField,'wide4':Wide4Field,'spatial8':Spatial8Field}[arm]
    return cls().to(device)


def learning_rate(step):
    # Retain the exact first 400 updates and their original warmup/cosine.
    if step<BRIDGE:
        return base.previous.lr_at(step,batching.SCHEDULE_STEPS,base.previous.BQ_LR,batching.WARMUP)
    initial=base.previous.lr_at(BRIDGE,batching.SCHEDULE_STEPS,base.previous.BQ_LR,batching.WARMUP)
    progress=min(1.,max(0.,(step-BRIDGE)/(STEPS-BRIDGE)))
    return initial*.5*(1.+math.cos(math.pi*progress))


def snapshot(model):return {k:v.detach().cpu().clone() for k,v in model.state_dict().items()}


def config_for(arm,audit):
    return {'arm':arm,'architecture':{'base4':'4x4, 128 channels',
        'wide4':'4x4, 256 channels in final encoder stage and cross-attention',
        'spatial8':'8x8, 128 channels, final encoder stride 1'}[arm],
        'attention_heads':4,'field_head_hidden':192,'steps':STEPS,'effective_batch':256,
        'seed':SEED,'training_structures':320,'validation_structures':80,
        'loss':'same S200: 1-soft Dice + symmetric distance + field penalty + 0.1 composed-field angle',
        'schedule':'S200 original through update 400, then continuous cosine to 0 at update 600',
        's200_manifest_sha256':audit['manifest_sha256'],
        's200_400_checkpoint_sha256':hashlib.sha256((SOURCE/'CHECKPOINT.pt').read_bytes()).hexdigest()}


def save(path,model,opt,scaler,step,history,bestkey,beststep,config):
    temp=path.with_suffix('.tmp')
    torch.save({'model':snapshot(model),'optimizer':opt.state_dict(),'scaler':scaler.state_dict(),
        'step':step,'history':history,'bestkey':bestkey,'beststep':beststep,'config':config,
        'torch_rng':torch.get_rng_state(),'cuda_rng':torch.cuda.get_rng_state_all(),
        'numpy_rng':np.random.get_state(),'python_rng':random.getstate()},temp)
    temp.replace(path)


def restore(state,model,opt,scaler):
    model.load_state_dict(state['model'],strict=True);opt.load_state_dict(state['optimizer']);scaler.load_state_dict(state['scaler'])
    torch.set_rng_state(state['torch_rng']);torch.cuda.set_rng_state_all(state['cuda_rng'])
    np.random.set_state(state['numpy_rng']);random.setstate(state['python_rng'])


def load_s200(device):
    sync.corpus.OUT=symbolic.ARMS['S200']
    data=sync.load_data(device)
    audit=json.loads((sync.corpus.OUT/'AUDIT.json').read_text(encoding='utf8'))
    digest=hashlib.sha256((sync.corpus.OUT/'manifest.tsv').read_bytes()).hexdigest()
    if digest!=audit['manifest_sha256']:raise ValueError('S200 manifest hash mismatch')
    return data,audit


def preflight(data,device):
    base.previous.seed_everything(SEED);buckets=quad.build_buckets(data)
    items=quad.sample_queries(data,buckets,0)
    bins=np.bincount([quad.angle_bin(data['rows'][i]['angle']) for i,_ in items],minlength=6)
    if len(items)!=256 or sorted(bins.tolist())!=[42,42,43,43,43,43]:raise AssertionError('batch/angle mismatch')
    part=next(c[:2] for _,c in batching.split_batches(data,items) if len(c)>=2)
    results={}
    for arm in ARMS:
        base.previous.seed_everything(SEED);model=create_model(arm,device)
        model.eval();q,_,t,_=rec.make_batch(data,part,device)
        with torch.no_grad():
            feature=model.encode(q);tokens=model.tokens(feature);params=model.field_parameters(q,t)
        expected=(8,8) if arm=='spatial8' else (4,4)
        if tuple(feature.shape[-2:])!=expected:raise AssertionError(f'{arm}: wrong source feature size {feature.shape}')
        expected_channels=256 if arm=='wide4' else 128
        if tokens.shape!=(len(part),expected[0]**2,expected_channels):raise AssertionError('token size mismatch')
        wanted=torch.zeros_like(params);wanted[:,0]=1
        if not torch.allclose(params,wanted,atol=1e-6):raise AssertionError('non-identity initial field')
        opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
        scaler=torch.amp.GradScaler('cuda');torch.cuda.reset_peak_memory_stats();start=time.monotonic()
        stats=quad.do_step(model,data,items,opt,scaler,device)
        before=model.stages[-1].conv1.weight.detach().clone()
        att_before=model.field_cross.in_proj_weight.detach().clone()
        second=quad.do_step(model,data,items,opt,scaler,device)
        if torch.equal(before,model.stages[-1].conv1.weight):raise AssertionError(f'{arm}: encoder did not update')
        if torch.equal(att_before,model.field_cross.in_proj_weight):raise AssertionError(f'{arm}: attention did not update')
        results[arm]={'params':sum(p.numel() for p in model.parameters()),'source_shape':list(feature.shape),
            'tokens':list(tokens.shape),'effective_batch':len(items),'bins':bins.tolist(),
            'max_parallel':stats['parallel_cases_max'],'peak_gib':torch.cuda.max_memory_allocated()/2**30,
            'two_step_seconds':round(time.monotonic()-start,2),'overflow_retries':stats['overflow_retries']+second['overflow_retries']}
        print(json.dumps({'preflight':arm,**results[arm]}),flush=True)
        del model,opt,scaler
        torch.cuda.empty_cache()
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/'PREFLIGHT.json').write_text(json.dumps(results,indent=2),encoding='utf8')


def train_arm(arm,data,audit,device,resume):
    directory=OUT/arm;directory.mkdir(parents=True,exist_ok=True)
    if (directory/'METRICS.json').exists():raise FileExistsError(f'{arm} already complete')
    config=config_for(arm,audit);base.previous.seed_everything(SEED)
    model=create_model(arm,device);opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda');path=directory/'CHECKPOINT.pt';bestpath=directory/'BEST.pt'
    step=0;history=[];bestkey=None;beststep=0
    if path.exists():
        if not resume:raise FileExistsError(f'{arm} checkpoint exists; use --resume')
        s=torch.load(path,map_location='cpu',weights_only=False)
        if s['config']!=config:raise ValueError('checkpoint config mismatch')
        restore(s,model,opt,scaler);step=s['step'];history=s['history'];bestkey=s['bestkey'];beststep=s['beststep']
    elif arm=='base4':
        original=torch.load(SOURCE/'CHECKPOINT.pt',map_location='cpu',weights_only=False)
        best=torch.load(SOURCE/'BEST.pt',map_location='cpu',weights_only=False)
        if (original['step']!=400 or original['beststep']!=400 or best['step']!=400
            or original['config']['data_manifest_sha256']!=audit['manifest_sha256']
            or any(not torch.equal(v,best['model'][k]) for k,v in original['model'].items())):
            raise ValueError('original S200 checkpoint is not the verified step-400 best')
        restore(original,model,opt,scaler)
        step=400;history=original['history'];bestkey=original['bestkey'];beststep=original['beststep']
        torch.save({'model':snapshot(model),'step':400,'config':config,'reused_s200_checkpoint':True},bestpath)
        save(path,model,opt,scaler,step,history,bestkey,beststep,config)
    elif resume:raise FileNotFoundError(f'no {arm} checkpoint to resume')
    buckets=quad.build_buckets(data)
    rng=np.random.default_rng(SEED)
    selection=[int(i) for n in sorted(data['split']['val']) for i in rng.choice(data['groups'][n],4,replace=False)]
    train_rng=np.random.default_rng(SEED+1)
    training=[int(i) for n in sorted(data['split']['train']) for i in train_rng.choice(data['groups'][n],4,replace=False)]
    start=time.monotonic()
    while step<=STEPS:
        if step==400 and not (directory/'STEP400.pt').exists():
            torch.save({'model':snapshot(model),'step':step,'config':config},directory/'STEP400.pt')
        if step%base.previous.EVAL_EVERY==0 and (not history or history[-1]['step']!=step):
            result=quad.evaluate(model,data,selection,device,directory/'SELECTION.csv')
            record={'step':step,'all':result['all'],'angle':result['final_field_angle']['all']};history.append(record)
            key=(result['all']['soft_dice_mean'],result['all']['hard_iou_mean'],-step)
            if bestkey is None or key>tuple(bestkey):
                bestkey=key;beststep=step
                torch.save({'model':snapshot(model),'step':step,'metrics':record,'config':config},bestpath)
            save(path,model,opt,scaler,step,history,bestkey,beststep,config)
            print(json.dumps({'arm':arm,'phase':'selection','step':step,'dice':result['all']['soft_dice_mean'],
                'angle_mae':result['final_field_angle']['all']['mae_deg']}),flush=True)
        if step==STEPS:break
        for group in opt.param_groups:group['lr']=learning_rate(step)
        stats=quad.do_step(model,data,quad.sample_queries(data,buckets,step),opt,scaler,device)
        step+=1
        if step%10==0:
            save(path,model,opt,scaler,step,history,bestkey,beststep,config)
            print(json.dumps({'arm':arm,'phase':'train','step':step,'seconds':round(time.monotonic()-start,1),
                'lr':learning_rate(step-1),'stats':stats}),flush=True)
    torch.save({'model':snapshot(model),'step':STEPS,'config':config},directory/'LAST.pt')
    model.load_state_dict(torch.load(bestpath,map_location='cpu',weights_only=False)['model'],strict=True)
    selected=set(selection);val=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selected]
    v=quad.evaluate(model,data,val,device,directory/'VAL_CASES.csv')
    t=quad.evaluate(model,data,training,device,directory/'TRAIN_CASES.csv')
    report={**config,'best_step':beststep,'history':history,'validation_excluding_selection':v,
        'train_sample':t,'params':sum(p.numel() for p in model.parameters()),
        'elapsed_seconds_this_process':round(time.monotonic()-start,1)}
    (directory/'METRICS.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps({'arm':arm,'phase':'complete','best_step':beststep,'val_dice':v['all']['soft_dice_mean'],
        'val_angle':v['final_field_angle']['all']['mae_deg']}),flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--preflight',action='store_true')
    p.add_argument('--arm',choices=ARMS,default='base4');p.add_argument('--resume',action='store_true')
    args=p.parse_args();torch.set_num_threads(1);device=torch.device('cuda')
    data,audit=load_s200(device)
    if args.preflight:preflight(data,device)
    else:train_arm(args.arm,data,audit,device,args.resume)


if __name__=='__main__':main()
