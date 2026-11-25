#!/usr/bin/env python3
"""Reconstruct original step-500 state and fairly continue all S200 arms.

The prior run did not save its optimizer/RNG at step 500. Replay its exact
schedule and batches, check saved step-400 weights and step-500 selection,
then save a full checkpoint. Continue all arms on the same renewed schedule.
"""
import argparse
import json
import math
import time

import numpy as np
import torch

import topo_bq_s200_capacity as cap
import topo_bq_tran_quadrant_equal_data as quad

OUT=cap.ROOT/'bq_s200_capacity_resume1600'
ARMS=('base4','wide4','spatial8')
TOTAL=1600
REPLAY_END=500
WARMUP_END=550
PEAK_LR=0.0003


def lr(step):
    if step<REPLAY_END:return cap.learning_rate(step)
    if step<WARMUP_END:
        initial=cap.learning_rate(REPLAY_END-1)
        return initial+(PEAK_LR-initial)*(step-REPLAY_END)/(WARMUP_END-REPLAY_END)
    return PEAK_LR*.5*(1+math.cos(math.pi*min(1.,(step-WARMUP_END)/(TOTAL-WARMUP_END))))


def config(arm,audit):
    return {'arm':arm,'manifest_sha256':audit['manifest_sha256'],'batch':256,
        'seed':cap.SEED,'total_steps':TOTAL,'replayed_through_step':REPLAY_END,
        'schedule':'original through 500; continuous warm-up 500-550 to 0.0003, cosine decay 550-1600',
        'optimizer':'AdamW; unchanged weight decay; retained optimizer and AMP scaler across replay',
        'loss':'S200 unchanged: dice + symmetric distance + field regularization + 0.1 angle',
        'selection':'same 320 S200 validation cases every 50 steps'}


def compare_state(model,path):
    old=torch.load(path,map_location='cpu',weights_only=False)['model']
    now=model.state_dict()
    if old.keys()!=now.keys():raise ValueError('step-400 model keys differ')
    diffs=[(k,(v.detach().cpu().float()-old[k].float()).abs().max().item()) for k,v in now.items()]
    return {'max_abs':max(v for _,v in diffs),'worst_tensor':max(diffs,key=lambda x:x[1])[0],
        'exact_equal':all(torch.equal(now[k].detach().cpu(),v) for k,v in old.items())}


def selection_cases(data):
    rng=np.random.default_rng(cap.SEED)
    return [int(i) for n in sorted(data['split']['val']) for i in rng.choice(data['groups'][n],4,replace=False)]


def run(arm,phase,device):
    data,audit=cap.load_s200(device);directory=OUT/arm;directory.mkdir(parents=True,exist_ok=True)
    meta=config(arm,audit);cap.base.previous.seed_everything(cap.SEED)
    model=cap.create_model(arm,device)
    opt=torch.optim.AdamW(model.parameters(),lr=cap.base.previous.BQ_LR,weight_decay=cap.base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda');full=directory/'CHECKPOINT.pt';at500=directory/'STEP500_FULL.pt'
    source=cap.OUT/arm
    historical=json.loads((source/'METRICS.json').read_text(encoding='utf8'))
    if historical['s200_manifest_sha256']!=audit['manifest_sha256']:raise ValueError('S200 data changed')
    original_history={r['step']:r for r in historical['history']}
    history=[];bestkey=None;beststep=0;step=0
    if full.exists():
        state=torch.load(full,map_location='cpu',weights_only=False)
        if state['config']!=meta:raise ValueError('resume configuration changed')
        cap.restore(state,model,opt,scaler);step=state['step'];history=state['history']
        bestkey=state['bestkey'];beststep=state['beststep']
    elif arm=='base4':
        source_state=torch.load(cap.SOURCE/'CHECKPOINT.pt',map_location='cpu',weights_only=False)
        if source_state['step']!=400 or source_state['config']['data_manifest_sha256']!=audit['manifest_sha256']:
            raise ValueError('original baseline source checkpoint mismatch')
        cap.restore(source_state,model,opt,scaler);step=400
    if phase=='replay' and step>REPLAY_END:raise ValueError('already continued beyond replay')
    if phase=='continue' and (not at500.exists() or step<REPLAY_END):
        raise ValueError('verified replay to 500 must finish first')
    buckets=quad.build_buckets(data);selection=selection_cases(data);start=time.monotonic()
    while step<=TOTAL:
        if step==400 and not (directory/'REPLAY_400_CHECK.json').exists():
            result=compare_state(model,source/'STEP400.pt')
            (directory/'REPLAY_400_CHECK.json').write_text(json.dumps(result,indent=2),encoding='utf8')
            print(json.dumps({'arm':arm,'step400_replay_check':result}),flush=True)
            if result['max_abs']>1e-5:raise RuntimeError('step-400 replay differs from recorded model; stopping')
        if step%50==0 and (not history or history[-1]['step']!=step):
            result=quad.evaluate(model,data,selection,device,directory/'SELECTION.csv')
            record={'step':step,'all':result['all'],'angle':result['final_field_angle']['all']}
            history.append(record)
            if step<=REPLAY_END:
                old=original_history[step]
                delta=abs(record['all']['soft_dice_mean']-old['all']['soft_dice_mean'])
                if delta>1e-6:raise RuntimeError(f'original selection mismatch at {step}: {delta}')
            if step>=REPLAY_END:
                key=(result['all']['soft_dice_mean'],result['all']['hard_iou_mean'],-step)
                if bestkey is None or key>tuple(bestkey):
                    bestkey=key;beststep=step
                    torch.save({'model':cap.snapshot(model),'step':step,'metrics':record,'config':meta},directory/'BEST.pt')
            cap.save(full,model,opt,scaler,step,history,bestkey,beststep,meta)
            print(json.dumps({'arm':arm,'step':step,'phase':'validation','dice':record['all']['soft_dice_mean'],
                'angle':record['angle']['mae_deg'],'elapsed_seconds':round(time.monotonic()-start,1)}),flush=True)
        if step==REPLAY_END and not at500.exists():
            cap.save(at500,model,opt,scaler,step,history,bestkey,beststep,meta)
            print(json.dumps({'arm':arm,'replay_verified':True,'checkpoint':str(at500)}),flush=True)
        if step==TOTAL or (phase=='replay' and step==REPLAY_END):break
        for group in opt.param_groups:group['lr']=lr(step)
        stats=quad.do_step(model,data,quad.sample_queries(data,buckets,step),opt,scaler,device)
        step+=1
        if step%25==0:
            cap.save(full,model,opt,scaler,step,history,bestkey,beststep,meta)
            print(json.dumps({'arm':arm,'step':step,'phase':'train','lr':lr(step-1),
                'elapsed_seconds':round(time.monotonic()-start,1),'overflow_retries':stats['overflow_retries']}),flush=True)
    if step==TOTAL:
        torch.save({'model':cap.snapshot(model),'step':step,'config':meta},directory/'LAST.pt')
        selected=set(selection)
        val=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selected]
        rng=np.random.default_rng(cap.SEED+1)
        train=[int(i) for n in sorted(data['split']['train']) for i in rng.choice(data['groups'][n],4,replace=False)]
        model.load_state_dict(torch.load(directory/'BEST.pt',map_location='cpu',weights_only=False)['model'])
        v=quad.evaluate(model,data,val,device,directory/'VAL_CASES.csv')
        t=quad.evaluate(model,data,train,device,directory/'TRAIN_CASES.csv')
        report={**meta,'best_step':beststep,'history':history,'validation_excluding_selection':v,'train_sample':t,
            'parameters':sum(x.numel() for x in model.parameters())}
        (directory/'METRICS.json').write_text(json.dumps(report,indent=2),encoding='utf8')
        print(json.dumps({'arm':arm,'complete':True,'best_step':beststep,
            'val_dice':v['all']['soft_dice_mean'],'val_angle':v['final_field_angle']['all']['mae_deg']}),flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--arm',choices=ARMS,required=True)
    p.add_argument('--phase',choices=('replay','continue'),required=True);args=p.parse_args()
    torch.set_num_threads(1);run(args.arm,args.phase,torch.device('cuda'))


if __name__=='__main__':main()
