#!/usr/bin/env python3
"""BQ_TRAN ranking-loss pretraining: batch 256, 400 optimizer updates.

The effective batch is 256 cases per optimizer update. Different native input
sizes cannot be stacked without changing the input; identical sizes are batched
in parallel and their mean losses weighted by case count before one update.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import time

import numpy as np
import torch

import topo_bq_tran as base
import topo_bq_tran_rank_batch16 as rank
import topo_bq_tran_supervised as previous

OUT=base.ROOT/'build/topo_vector_calibration_round10/bq_tran_rank_batch256'
BATCH=256
STRUCTURES=64
CASES_PER_STRUCTURE=4
WARMUP=25  # 25*256 cases = previous 100*64 cases.
SCHEDULE_STEPS=500  # 500*256 cases = previous 2000*64 cases.


def parallel_cap(side):
    # Reserve GPU headroom for other processes. The 125px input is expensive;
    # smaller inputs can process substantially more cases simultaneously.
    if side<=32:return 128
    if side<=45:return 64
    if side<=64:return 48
    return 32


def sample_queries(data,step):
    rng=np.random.default_rng([base.SEED,step])
    train=data['split']['train'];choices=rng.choice(train,size=STRUCTURES,replace=False)
    items=[]
    for raw in choices:
        name=str(raw);negative=[n for n in train if n!=name]
        for case in rng.choice(data['groups'][name],size=CASES_PER_STRUCTURE,replace=False):
            selected=[name]+[str(n) for n in rng.choice(negative,base.N_CANDIDATES-1,replace=False)]
            items.append((int(case),[data['name_index'][n] for n in selected]))
    if len(items)!=BATCH:raise AssertionError('wrong batch size')
    return items


def split_batches(data,items):
    grouped=defaultdict(list)
    for item in items:
        path=data['corpus']/data['rows'][item[0]]['image_path']
        side=base.load_frame(str(path)).shape[0]
        grouped[side].append(item)
    batches=[]
    for side in sorted(grouped):
        block=grouped[side];cap=parallel_cap(side)
        for i in range(0,len(block),cap):batches.append((side,block[i:i+cap]))
    return batches


def do_step(model,data,items,opt,scaler,device):
    chunks=split_batches(data,items)
    for retry in range(16):
        model.train();opt.zero_grad(set_to_none=True)
        totals=np.zeros(4,dtype=np.float64)
        for side,chunk in chunks:
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                ce,bce,angle,field=rank.objectives(model,data,chunk,device)
                total=ce+.5*bce+rank.ANGLE_WEIGHT*angle+rank.FIELD_WEIGHT*field
            if not torch.isfinite(total):raise ValueError('non-finite loss')
            scaler.scale(total*(len(chunk)/len(items))).backward()
            totals+=np.array([float(x.detach()) for x in (ce,bce,angle,field)])*len(chunk)/len(items)
        scaler.unscale_(opt)
        norm=torch.nn.utils.clip_grad_norm_(model.parameters(),base.previous.BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError('non-finite gradient')
            old=scaler.get_scale();scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry':retry+1,'old_scale':old}),flush=True);continue
        scaler.step(opt);scaler.update()
        return {'ranking_ce':float(totals[0]),'bce':float(totals[1]),'angle_loss':float(totals[2]),
                'field_unweighted':float(totals[3]),'grad_norm':float(norm),'effective_cases':len(items),
                'parallel_cases_max':max(len(block) for _,block in chunks),
                'chunks':[{'side':side,'cases':len(block)} for side,block in chunks],
                'overflow_retries':retry}
    raise RuntimeError('AMP failed to stabilize')


def preflight(device):
    torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    data=base.load_metadata(device);items=sample_queries(data,0);chunks=split_batches(data,items)
    if len(items)!=256 or len({data['rows'][i]['structure'] for i,_ in items})!=64:
        raise AssertionError('preflight batch sampling mismatch')
    if sum(len(part) for _,part in chunks)!=256 or max(len(part) for _,part in chunks)<=16:
        raise AssertionError('batch packing did not increase actual parallelism')
    for side,part in chunks:
        if any(base.load_frame(str(data['corpus']/data['rows'][i]['image_path'])).shape!=(side,side) for i,_ in part):
            raise AssertionError('mixed input sizes in parallel batch')
    model=base.BQTran().to(device);opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,
                                                        weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    start=time.time();stats=do_step(model,data,items,opt,scaler,device)
    if device.type=='cuda':torch.cuda.synchronize()
    grad=model.field_head[-1].weight.grad
    if grad is None or not torch.isfinite(grad).all() or grad[:2].norm()<=0:
        raise AssertionError('angle supervision did not reach transform')
    print(json.dumps({'effective_cases':len(items),'structures':64,'stats':stats,
       'angle_head_gradient_norm':float(grad[:2].norm()),'seconds':round(time.time()-start,2),
       'peak_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None}),flush=True)


def train(args):
    device=torch.device(args.device);torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('RUNNING.json','BEST.pt','METRICS.json')):
        raise FileExistsError('refusing to overwrite experiment')
    data=base.load_metadata(device);model=base.BQTran().to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    rng=np.random.default_rng(base.SEED)
    subset=[int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name],size=4,replace=False)]
    config={'architecture':'BQ_TRAN','seed':base.SEED,'from_scratch':True,'pretraining_only':True,
            'early_stopping':False,'max_steps':args.max_steps,'effective_case_batch':BATCH,
            'structures_per_step':STRUCTURES,'cases_per_structure':CASES_PER_STRUCTURE,
            'parallel_case_caps':{'32':128,'33_to_45':64,'46_to_64':48,'over_64':32},
            'gradient_accumulation':'native-size groups, weighted by case count; one optimizer update per 256 cases',
            'sampling':'online; 64 train structures, 4 cases each, 7 independently sampled negative templates per case',
            'candidates_per_case':base.N_CANDIDATES,
            'loss':'original candidate ranking CE + 0.5 BCE + positive angle cos/sin MSE + local field penalty',
            'angle_loss_weight':rank.ANGLE_WEIGHT,'local_field_regularizer_weight':rank.FIELD_WEIGHT,
            'warmup_steps':WARMUP,'warmup_case_count':WARMUP*BATCH,
            'lr_schedule_steps':SCHEDULE_STEPS,
            'lr_schedule_note':'sample-count equivalent to the 2000-step batch-64 run; stop after requested 400 steps',
            'input':'foreground crop, square pad >=32, no resize','template_kv_limit':'16x16 per level',
            'angle_targets':'positive templates only; no oracle angle at inference',
            'validation':'320 case selection every 50 steps; score all 80 held-out templates',
            'manifest_sha256':hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest()}
    (OUT/'RUNNING.json').write_text(json.dumps(config,indent=2)+'\n',encoding='utf8')
    history=[];bestkey=None;beststep=0;start=time.time();amp_events=[];parallel=Counter()
    for step in range(args.max_steps+1):
        if step%base.previous.EVAL_EVERY==0:
            stats=previous.evaluate(model,data,subset,device,chunk=args.eval_chunk)
            record={'step':step,**stats};history.append(record)
            print(json.dumps({'selection':record}),flush=True)
            key=(stats['all']['top1'],stats['all']['top3'],-step)
            if bestkey is None or key>bestkey:
                bestkey,beststep=key,step
                snapshot={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
                torch.save({'model':snapshot,'step':step,'architecture':'BQ_TRAN','selection':record,'config':config},OUT/'BEST.pt')
        if step==args.max_steps:break
        for group in opt.param_groups:
            group['lr']=base.previous.lr_at(step,SCHEDULE_STEPS,base.previous.BQ_LR,WARMUP)
        result=do_step(model,data,sample_queries(data,step),opt,scaler,device)
        if result['overflow_retries']:amp_events.append({'step':step,'retries':result['overflow_retries']})
        for chunk in result['chunks']:parallel[f"{chunk['side']}x{chunk['cases']}"]+=1
        if (step+1)%10==0:print(json.dumps({'train_step':step+1,**result,'lr':opt.param_groups[0]['lr'],
                                           'seconds':round(time.time()-start,1)}),flush=True)
    final={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
    torch.save({'model':final,'step':step,'architecture':'BQ_TRAN','config':config},OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location=device,weights_only=False)['model'])
    val=previous.evaluate(model,data,base.previous.select_indices(data,'val'),device,chunk=args.eval_chunk,
                          csv_path=OUT/'VAL_PREDICTIONS.csv')
    report={**config,'steps_completed':step,'best_step':beststep,'selection_history':history,'val':val,
            'parallel_chunk_counts':dict(parallel),'amp_overflows':amp_events,'elapsed_seconds':time.time()-start}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink();print('BQ_TRAN_RANK_BATCH256_COMPLETE',flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--device',default='cuda')
    parser.add_argument('--max-steps',type=int,default=400);parser.add_argument('--eval-chunk',type=int,default=8)
    parser.add_argument('--preflight',action='store_true');args=parser.parse_args()
    if args.preflight:preflight(torch.device(args.device))
    else:train(args)


if __name__=='__main__':main()
