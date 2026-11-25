#!/usr/bin/env python3
"""S200 parameter sweep with the same 4x4 field and training budget.

Only the last encoder width and its paired attention/readout dimensions vary.
Each run begins from scratch, trains on the original 0..90 corpus, and uses
the same 800-update 1.5e-3 early learning-rate schedule.
"""
import argparse
import functools
import json
import math
import time

import numpy as np
import torch
import torch.nn as nn

import topo_bq_s200_capacity as cap
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
from p4_models import BQStage

OUT=cap.ROOT/'bq_s200_width_pareto_800'
WIDTHS=(64,96,128,160,192,256)
STEPS=800
PEAK=0.0015
WARMUP=25
DECAY_START=350


class WidthField(rec.ReconstructionField):
    def __init__(self,width):
        super().__init__()
        if width not in WIDTHS:raise ValueError('unsupported width')
        if width!=128:
            self.stages[-1]=BQStage(96,width,None,stride=2)
            self.field_position=nn.Linear(2,width,bias=False)
            self.field_cross=nn.MultiheadAttention(width,4,batch_first=True)
            self.field_head=nn.Sequential(nn.Linear(16*width*2,192),nn.SiLU(),
                nn.Linear(192,2+cap.base.COUPLINGS*4*cap.base.CONTROL_POINTS))
            cap.init_field_head(self.field_head)


def lr(step):
    if step<WARMUP:return PEAK*(step+1)/WARMUP
    if step<DECAY_START:return PEAK
    return PEAK*.5*(1+math.cos(math.pi*min(1.,(step-DECAY_START)/(STEPS-DECAY_START))))


def install_cache():
    # All original training + validation masks fit comfortably in host memory.
    # This avoids repeatedly decoding the same small files and distance maps
    # across several candidate architectures within this one process.
    for obj,name in ((cap.base,'load_frame'),(rec.field,'distance')):
        fn=getattr(obj,name)
        if hasattr(fn,'__wrapped__'):
            setattr(obj,name,functools.lru_cache(maxsize=65536)(fn.__wrapped__))


def config(width,audit):
    return {'width':width,'spatial_tokens':16,'attention_heads':4,'head_hidden':192,
        'output_parameters':2+cap.base.COUPLINGS*4*cap.base.CONTROL_POINTS,
        'seed':cap.SEED,'effective_batch':256,'steps':STEPS,
        'training_angles':'original S200 0-90; no extended-angle data',
        's200_manifest_sha256':audit['manifest_sha256'],
        'schedule':'25-update warmup to 0.0015, hold to 350, cosine decay to 0 at 800',
        'loss':'unchanged S200 dice + symmetric distance + field penalty + 0.1 composed-angle',
        'optimizer':'AdamW unchanged weight decay; mixed precision; size-grouped microbatches up to 256',
        'selection':'same fixed 320 S200 validation examples every 50 steps'}


def preflight(data,device):
    items=quad.sample_queries(data,quad.build_buckets(data),0)
    if len(items)!=256:raise AssertionError('wrong batch')
    # Compare the old and larger physical microbatch on identical initialized
    # models and examples; allow ordinary floating-point accumulation variance.
    outputs=[]
    old_cap=cap.batching.parallel_cap
    try:
        for limit in (128,256):
            cap.batching.parallel_cap=lambda side,limit=limit: min(limit,64 if limit==128 and side>32 else limit)
            cap.base.previous.seed_everything(cap.SEED)
            model=WidthField(128).to(device)
            opt=torch.optim.AdamW(model.parameters(),lr=lr(0),weight_decay=cap.base.previous.BQ_WD)
            scaler=torch.amp.GradScaler('cuda');torch.cuda.reset_peak_memory_stats();start=time.monotonic()
            result=quad.do_step(model,data,items,opt,scaler,device)
            outputs.append({'limit':limit,'stats':result,'seconds':round(time.monotonic()-start,3),
                'peak_gib':torch.cuda.max_memory_allocated()/2**30,'state':cap.snapshot(model)})
        delta=abs(outputs[0]['stats']['dice_loss']-outputs[1]['stats']['dice_loss'])
        if delta>1e-5:raise AssertionError(f'microbatch loss changed: {delta}')
        worst=max(float((outputs[0]['state'][k]-outputs[1]['state'][k]).abs().max())
            for k in outputs[0]['state'] if outputs[0]['state'][k].is_floating_point())
        summary={'loss_difference':delta,'largest_parameter_difference_after_one_update':worst,
            'old_parallel':outputs[0]['stats']['parallel_cases_max'],'new_parallel':outputs[1]['stats']['parallel_cases_max'],
            'old_seconds_first_batch':outputs[0]['seconds'],'new_seconds_cached_batch':outputs[1]['seconds'],
            'old_peak_gib':outputs[0]['peak_gib'],'new_peak_gib':outputs[1]['peak_gib'],'widths':{}}
        cap.batching.parallel_cap=lambda side:256
        for width in WIDTHS:
            cap.base.previous.seed_everything(cap.SEED);model=WidthField(width).to(device)
            opt=torch.optim.AdamW(model.parameters(),lr=lr(0),weight_decay=cap.base.previous.BQ_WD)
            scaler=torch.amp.GradScaler('cuda')
            first=quad.do_step(model,data,items,opt,scaler,device)
            before=model.stages[-1].conv1.weight.detach().clone()
            before_att=model.field_cross.in_proj_weight.detach().clone()
            second=quad.do_step(model,data,items,opt,scaler,device)
            if torch.equal(before,model.stages[-1].conv1.weight) or torch.equal(before_att,model.field_cross.in_proj_weight):
                raise AssertionError(f'{width} encoder/attention did not update')
            summary['widths'][str(width)]={'params':sum(p.numel() for p in model.parameters()),
                'parallel':second['parallel_cases_max'],'overflow_retries':first['overflow_retries']+second['overflow_retries']}
            del model,opt,scaler
        OUT.mkdir(parents=True,exist_ok=True)
        (OUT/'PREFLIGHT.json').write_text(json.dumps(summary,indent=2),encoding='utf8')
        print(json.dumps({'preflight':summary}),flush=True)
    finally:
        cap.batching.parallel_cap=old_cap


def train(width,data,audit,device,*,directory=None,model_factory=WidthField,
          config_overrides=None,step_fn=quad.do_step,evaluate_fn=quad.evaluate,
          steps=STEPS,step_offset=0,lr_fn=lr):
    directory=directory if directory is not None else OUT/f'c{width}'
    directory.mkdir(parents=True,exist_ok=True)
    if (directory/'METRICS.json').exists():
        print(json.dumps({'width':width,'phase':'already_complete'}),flush=True);return
    meta=config(width,audit);meta.update(config_overrides or {})
    cap.base.previous.seed_everything(cap.SEED)
    model=model_factory(width).to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=PEAK,weight_decay=cap.base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda');path=directory/'CHECKPOINT.pt';best=directory/'BEST.pt'
    step=0;history=[];bestkey=None;beststep=0
    if path.exists():
        state=torch.load(path,map_location='cpu',weights_only=False)
        if state['config']!=meta:raise ValueError('checkpoint configuration mismatch')
        cap.restore(state,model,opt,scaler);step=state['step'];history=state['history'];bestkey=state['bestkey'];beststep=state['beststep']
    rng=np.random.default_rng(cap.SEED)
    selection=[int(i) for n in sorted(data['split']['val']) for i in rng.choice(data['groups'][n],4,replace=False)]
    rng=np.random.default_rng(cap.SEED+1)
    training=[int(i) for n in sorted(data['split']['train']) for i in rng.choice(data['groups'][n],4,replace=False)]
    buckets=quad.build_buckets(data);start=time.monotonic();retries=0
    while step<=steps:
        if step%50==0 and (not history or history[-1]['step']!=step):
            result=evaluate_fn(model,data,selection,device,directory/'SELECTION.csv')
            record={'step':step,'all':result['all'],'angle':result['final_field_angle']['all']};history.append(record)
            key=(result['all']['soft_dice_mean'],result['all']['hard_iou_mean'],-step)
            if bestkey is None or key>tuple(bestkey):
                bestkey=key;beststep=step
                torch.save({'model':cap.snapshot(model),'step':step,'metrics':record,'config':meta},best)
            cap.save(path,model,opt,scaler,step,history,bestkey,beststep,meta)
            print(json.dumps({'width':width,'step':step,'phase':'validation',
                'dice':record['all']['soft_dice_mean'],'angle':record['angle']['mae_deg'],
                'elapsed_seconds':round(time.monotonic()-start,1)}),flush=True)
        if step==steps:break
        for group in opt.param_groups:group['lr']=lr_fn(step)
        stats=step_fn(model,data,quad.sample_queries(data,buckets,step+step_offset),opt,scaler,device);step+=1
        retries+=stats['overflow_retries']
        if step%25==0:
            cap.save(path,model,opt,scaler,step,history,bestkey,beststep,meta)
            print(json.dumps({'width':width,'step':step,'phase':'train','lr':lr_fn(step-1),
                'overflow_retries_this_chunk':retries,'elapsed_seconds':round(time.monotonic()-start,1)}),flush=True)
            retries=0
    torch.save({'model':cap.snapshot(model),'step':step,'config':meta},directory/'LAST.pt')
    model.load_state_dict(torch.load(best,map_location='cpu',weights_only=False)['model'],strict=True)
    excluded=set(selection);val=[i for n in data['split']['val'] for i in data['groups'][n] if i not in excluded]
    v=evaluate_fn(model,data,val,device,directory/'VAL_CASES.csv')
    t=evaluate_fn(model,data,training,device,directory/'TRAIN_CASES.csv')
    report={**meta,'best_step':beststep,'history':history,'validation_excluding_selection':v,'train_sample':t,
        'params':sum(p.numel() for p in model.parameters()),'elapsed_seconds':round(time.monotonic()-start,1)}
    (directory/'METRICS.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps({'width':width,'phase':'complete','best_step':beststep,
        'val_dice':v['all']['soft_dice_mean'],'val_angle':v['final_field_angle']['all']['mae_deg']}),flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--preflight',action='store_true')
    p.add_argument('--width',type=int,choices=WIDTHS);p.add_argument('--all',action='store_true')
    args=p.parse_args();torch.set_num_threads(1);install_cache();device=torch.device('cuda')
    data,audit=cap.load_s200(device)
    if args.preflight:preflight(data,device);return
    if not (OUT/'PREFLIGHT.json').exists():raise FileNotFoundError('run preflight first')
    if args.all==bool(args.width):raise ValueError('choose one of --all or --width')
    cap.batching.parallel_cap=lambda side:256
    for width in ((128,64,96,160,192,256) if args.all else (args.width,)):train(width,data,audit,device)


if __name__=='__main__':main()
