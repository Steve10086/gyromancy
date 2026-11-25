#!/usr/bin/env python3
"""Continue three complete step-600 checkpoints to 1600 under one schedule."""
import argparse
import hashlib
import json
import math
import shutil
import time

import numpy as np
import torch

import topo_bq_s200_capacity as cap
import topo_bq_s200_residual_readout as residual
import topo_bq_tran_quadrant_equal_data as quad

OUT=cap.ROOT/'bq_s200_capacity_continue600_to1600'
ARMS=('base4','wide4','spatial8','residual4')
TOTAL=1600
START=600
WARMUP_END=650
PEAK_LR=0.0003


def create_model(arm,device):
    return residual.make_model(arm,device) if arm=='residual4' else cap.create_model(arm,device)


def lr(step):
    if step<START or step>=TOTAL:raise ValueError('step outside continuation')
    if step<WARMUP_END:
        initial=cap.learning_rate(START-1)
        return initial+(PEAK_LR-initial)*(step-START)/(WARMUP_END-START)
    return PEAK_LR*.5*(1.+math.cos(math.pi*(step-WARMUP_END)/(TOTAL-WARMUP_END)))


def config(arm,audit,source):
    return {'arm':arm,'s200_manifest_sha256':audit['manifest_sha256'],'initial_step':START,'total_steps':TOTAL,
        'initial_checkpoint_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
        'seed':cap.SEED,'effective_batch':256,
        'schedule':'0-600 original; warm up 600-650 from original final learning rate to 0.0003; cosine to zero at 1600',
        'optimizer':'AdamW with original optimizer state and AMP scaler','selection':'original S200 selection every 50 steps',
        'loss':'unchanged S200 Dice, symmetric distance, field regularization and composed-field angle'}


def run(arm,device):
    data,audit=cap.load_s200(device);source=cap.OUT/arm/'CHECKPOINT.pt'
    directory=OUT/arm;directory.mkdir(parents=True,exist_ok=True)
    if (directory/'METRICS.json').exists():raise FileExistsError('run already complete')
    meta=config(arm,audit,source);cap.base.previous.seed_everything(cap.SEED)
    model=create_model(arm,device)
    opt=torch.optim.AdamW(model.parameters(),lr=cap.base.previous.BQ_LR,weight_decay=cap.base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda');path=directory/'CHECKPOINT.pt';bestpath=directory/'BEST.pt'
    if path.exists():
        state=torch.load(path,map_location='cpu',weights_only=False)
        if state['config']!=meta:raise ValueError('resume config mismatch')
    else:
        state=torch.load(source,map_location='cpu',weights_only=False)
        if state['step']!=START or state['config']['s200_manifest_sha256']!=audit['manifest_sha256']:
            raise ValueError('original step-600 checkpoint does not match S200')
        original_best=torch.load(cap.OUT/arm/'BEST.pt',map_location='cpu',weights_only=False)
        if original_best['step']!=state['beststep']:raise ValueError('original best checkpoint mismatch')
        shutil.copy2(cap.OUT/arm/'BEST.pt',bestpath)
    cap.restore(state,model,opt,scaler)
    step=state['step'];history=state['history'];bestkey=state['bestkey'];beststep=state['beststep']
    if not bestpath.exists():raise FileNotFoundError('best checkpoint missing on resume')
    rng=np.random.default_rng(cap.SEED)
    selection=[int(i) for n in sorted(data['split']['val']) for i in rng.choice(data['groups'][n],4,replace=False)]
    buckets=quad.build_buckets(data);start=time.monotonic()
    while step<=TOTAL:
        if step%50==0 and (not history or history[-1]['step']!=step):
            result=quad.evaluate(model,data,selection,device,directory/'SELECTION.csv')
            record={'step':step,'all':result['all'],'angle':result['final_field_angle']['all']};history.append(record)
            key=(result['all']['soft_dice_mean'],result['all']['hard_iou_mean'],-step)
            if bestkey is None or key>tuple(bestkey):
                bestkey=key;beststep=step
                torch.save({'model':cap.snapshot(model),'step':step,'metrics':record,'config':meta},bestpath)
            cap.save(path,model,opt,scaler,step,history,bestkey,beststep,meta)
            print(json.dumps({'arm':arm,'step':step,'phase':'validation','dice':record['all']['soft_dice_mean'],
                'angle':record['angle']['mae_deg'],'elapsed_seconds':round(time.monotonic()-start,1)}),flush=True)
        if step==TOTAL:break
        for group in opt.param_groups:group['lr']=lr(step)
        stats=quad.do_step(model,data,quad.sample_queries(data,buckets,step),opt,scaler,device)
        step+=1
        if step%25==0:
            cap.save(path,model,opt,scaler,step,history,bestkey,beststep,meta)
            print(json.dumps({'arm':arm,'step':step,'phase':'train','lr':lr(step-1),
                'elapsed_seconds':round(time.monotonic()-start,1),'overflow_retries':stats['overflow_retries']}),flush=True)
    torch.save({'model':cap.snapshot(model),'step':TOTAL,'config':meta},directory/'LAST.pt')
    selected=set(selection)
    val=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selected]
    rng=np.random.default_rng(cap.SEED+1)
    train=[int(i) for n in sorted(data['split']['train']) for i in rng.choice(data['groups'][n],4,replace=False)]
    model.load_state_dict(torch.load(bestpath,map_location='cpu',weights_only=False)['model'])
    v=quad.evaluate(model,data,val,device,directory/'VAL_CASES.csv')
    t=quad.evaluate(model,data,train,device,directory/'TRAIN_CASES.csv')
    report={**meta,'best_step':beststep,'history':history,'validation_excluding_selection':v,'train_sample':t,
        'parameters':sum(p.numel() for p in model.parameters())}
    (directory/'METRICS.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps({'arm':arm,'complete':True,'best_step':beststep,'val_dice':v['all']['soft_dice_mean'],
        'val_angle':v['final_field_angle']['all']['mae_deg']}),flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--arm',choices=ARMS,required=True);args=p.parse_args()
    torch.set_num_threads(1);run(args.arm,torch.device('cuda'))


if __name__=='__main__':main()
