#!/usr/bin/env python3
"""BQ_TRAN pretraining: 4x case batch and positive-pair angle supervision."""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import hashlib
import json
import math
import time

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_tran as base

OUT = base.ROOT/'build/topo_vector_calibration_round10/bq_tran_supervised_batch4'
SEED = base.SEED
CASES_PER_STEP = 64
CASES_PER_STRUCTURE = 4
CASES_PER_MICROBATCH = 4
ANGLE_WEIGHT = 1.0
FIELD_WEIGHT = 1e-3


def sample_queries(data, step):
    """16 structures x 4 cases; independently draw seven negatives each step."""
    rng = np.random.default_rng([SEED, step])
    names = data['split']['train']
    structures = rng.choice(np.asarray(names, dtype=object), CASES_PER_STEP//CASES_PER_STRUCTURE,
                            replace=False)
    items = []
    for raw in structures:
        name = str(raw)
        negatives = [n for n in names if n != name]
        for case in rng.choice(data['groups'][name], CASES_PER_STRUCTURE, replace=False):
            selected = [name] + [str(n) for n in rng.choice(negatives,base.N_CANDIDATES-1,replace=False)]
            items.append((int(case), [data['name_index'][n] for n in selected]))
    if len(items) != CASES_PER_STEP: raise AssertionError('incorrect effective case batch')
    return items


def bucket_cases(data, items):
    """Only batch identical native canvases; no new padding or resize."""
    groups = defaultdict(list)
    for item in items:
        path = data['corpus']/data['rows'][item[0]]['image_path']
        shape = base.load_frame(str(path)).shape
        groups[shape].append(item)
    chunks=[]
    for shape in sorted(groups):
        group=groups[shape]
        chunks.extend(group[i:i+CASES_PER_MICROBATCH] for i in range(0,len(group),CASES_PER_MICROBATCH))
    return chunks


def batch_forward(model, data, items, device):
    queries = torch.cat([base.get_query(data,case,device) for case,_ in items], dim=0)
    ids = torch.tensor([ids for _,ids in items],device=device,dtype=torch.long).flatten()
    templates = data['templates'][ids].float()
    qmaps = [q.repeat_interleave(base.N_CANDIDATES,dim=0) for q in model.encode(queries)]
    tmaps = model.encode(templates)
    return model.score_encoded(qmaps,tmaps,return_field=True)


def losses(model, data, items, device):
    logits, params = batch_forward(model,data,items,device)
    labels=torch.zeros_like(logits,dtype=torch.float32)
    labels[::base.N_CANDIDATES]=1.
    bce=F.binary_cross_entropy_with_logits(logits.float(),labels)
    angles=torch.tensor([float(data['rows'][case]['angle']) for case,_ in items],
                        device=device,dtype=torch.float32)*math.pi/180.
    angle_target=torch.stack((angles.cos(),angles.sin()),dim=1)
    # The first two field parameters parameterize the rigid part of the same
    # single field. Only positive pairs have a meaningful relative angle label.
    angle=F.mse_loss(params[::base.N_CANDIDATES,:2].float(),angle_target)
    field=params[:,2:].float().square().mean()
    return bce,angle,field


def evaluate(model,data,indices,device,chunk=8,csv_path=None):
    """Score all 80 unseen templates; positive field inspected only afterward."""
    model.eval(); candidates=sorted(data['split']['val'])
    lookup={name:i for i,name in enumerate(candidates)}
    tids=torch.tensor([data['name_index'][name] for name in candidates],device=device)
    output=[]
    with torch.inference_mode():
        tmaps=model.encode(data['templates'][tids].float())
        for n,case in enumerate(indices,1):
            row=data['rows'][int(case)]; correct=lookup[row['structure']]
            query=model.encode(base.get_query(data,int(case),device))
            scores=[]; positive_params=None
            for start in range(0,len(candidates),chunk):
                logits,params=model.score_encoded(query,base.take(tmaps,slice(start,start+chunk)),return_field=True)
                scores.append(logits.float().cpu())
                if start <= correct < start+len(logits): positive_params=params[correct-start].float()
            scores=torch.cat(scores).numpy(); order=np.argsort(-scores)
            predicted=float(torch.rad2deg(torch.atan2(positive_params[1],positive_params[0])))%360
            actual=float(row['angle'])%360
            error=(predicted-actual+180)%360-180
            output.append({'structure':row['structure'],'source_case':row['source_case'],
                'variant':int(row['variant']),'resolution':int(row['resolution']),
                'true_angle':actual,'positive_field_angle':predicted,'angle_error':error,
                'local_control_mean_abs':float(positive_params[2:].tanh().abs().mean()),
                'rank':int(np.flatnonzero(order==correct)[0])+1,'predicted_structure':candidates[int(order[0])]})
            if n%80==0: print(json.dumps({'eval_cases':n,'total':len(indices)}),flush=True)
    def stat(rows):
        n=len(rows)
        if not n:return {'count':0,'top1':0,'top3':0}
        error=np.asarray([abs(r['angle_error']) for r in rows])
        return {'count':n,'top1':sum(r['rank']==1 for r in rows),'top3':sum(r['rank']<=3 for r in rows),
                'positive_rotation_mae_deg':float(error.mean()),
                'positive_rotation_median_error_deg':float(np.median(error)),
                'positive_rotation_within_10_deg':int((error<=10).sum()),
                'positive_local_control_mean_abs':float(np.mean([r['local_control_mean_abs'] for r in rows]))}
    result={'all':stat(output),
            'original_exact_45':stat([r for r in output if r['variant']==0 and abs(r['true_angle']-45)<1e-6]),
            'by_resolution':{str(k):stat([r for r in output if r['resolution']==k]) for k in (16,24,32,48,64,128)}}
    if csv_path and output:
        with csv_path.open('w',encoding='utf8',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=list(output[0]));writer.writeheader();writer.writerows(output)
    return result


def do_step(model,data,items,opt,scaler,device):
    batches=bucket_cases(data,items)
    events=[]
    for retry in range(16):
        model.train();opt.zero_grad(set_to_none=True)
        sums=np.zeros(3,dtype=np.float64)
        for batch in batches:
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                bce,angle,field=losses(model,data,batch,device)
                loss=bce+ANGLE_WEIGHT*angle+FIELD_WEIGHT*field
            if not torch.isfinite(loss): raise ValueError('non-finite loss')
            scaler.scale(loss*(len(batch)/len(items))).backward()
            sums+=np.array([float(bce.detach()),float(angle.detach()),float(field.detach())])*len(batch)/len(items)
        scaler.unscale_(opt)
        norm=torch.nn.utils.clip_grad_norm_(model.parameters(),base.previous.BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError('non-finite gradient')
            old=scaler.get_scale();scaler.update(new_scale=old/2);events.append({'retry':retry+1,'old_scale':old})
            print(json.dumps({'amp_overflow_retry':retry+1,'old_scale':old}),flush=True);continue
        scaler.step(opt);scaler.update()
        return {'bce':float(sums[0]),'angle_loss':float(sums[1]),'field_regularizer_unweighted':float(sums[2]),
                'grad_norm':float(norm),'microbatches':len(batches),
                'parallel_case_max':max(map(len,batches)),'overflow_retries':events}
    raise RuntimeError('AMP failed to stabilize')


def preflight(device):
    torch.set_num_threads(1);base.previous.seed_everything(SEED)
    data=base.load_metadata(device);items=sample_queries(data,0)
    model=base.BQTran().to(device);opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,
                                                        weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    model.eval(); batches=bucket_cases(data,items)
    multi=next((p for p in batches if len(p)>1),None)
    if multi is None:raise AssertionError('preflight did not exercise batched cases')
    with torch.inference_mode():
        joint,pjoint=batch_forward(model,data,multi,device)
        singles=[batch_forward(model,data,[item],device) for item in multi]
        score_error=(joint-torch.cat([x[0] for x in singles])).abs().max().item()
        field_error=(pjoint-torch.cat([x[1] for x in singles])).abs().max().item()
    if max(score_error,field_error)>1e-4:raise AssertionError(f'batch parity {score_error=} {field_error=}')
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    start=time.time();stats=do_step(model,data,items,opt,scaler,device)
    if device.type=='cuda':torch.cuda.synchronize()
    grad=model.field_head[-1].weight.grad
    if grad is None or not torch.isfinite(grad).all() or grad[:2].norm()<=0:
        raise AssertionError('angle supervision did not reach field output')
    print(json.dumps({'effective_cases':len(items),'candidates_per_case':base.N_CANDIDATES,
        'structures':len({data['rows'][i]['structure'] for i,_ in items}),
        'batch_score_error':score_error,'batch_field_error':field_error,
        'angle_head_gradient_norm':float(grad[:2].norm()),'stats':stats,
        'seconds':round(time.time()-start,2),
        'peak_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None}),flush=True)


def train(args):
    device=torch.device(args.device);torch.set_num_threads(1);base.previous.seed_everything(SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('RUNNING.json','BEST.pt','METRICS.json')):
        raise FileExistsError('refusing to overwrite experiment')
    data=base.load_metadata(device);model=base.BQTran().to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    rng=np.random.default_rng(SEED)
    subset=[int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name],size=4,replace=False)]
    config={'architecture':'BQ_TRAN','seed':SEED,'from_scratch':True,'pretraining_only':True,
            'early_stopping':False,'max_steps':args.max_steps,'case_batch_size':CASES_PER_STEP,
            'structures_per_step':CASES_PER_STEP//CASES_PER_STRUCTURE,'cases_per_structure':CASES_PER_STRUCTURE,
            'microbatch_case_max':CASES_PER_MICROBATCH,'candidates_per_case':base.N_CANDIDATES,
            'loss':'BCEWithLogits (positive=1, negatives=0) + positive angle cos/sin MSE + local field penalty',
            'angle_loss_weight':ANGLE_WEIGHT,'local_field_regularizer_weight':FIELD_WEIGHT,
            'input':'foreground crop, square pad >=32, no resize','template_kv_limit':'16x16 per level',
            'angle_targets':'positive templates only; no oracle angle at inference',
            'validation':'320 case selection every 50 steps; score all 80 held-out templates',
            'manifest_sha256':hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest()}
    (OUT/'RUNNING.json').write_text(json.dumps(config,indent=2)+'\n',encoding='utf8')
    history=[];bestkey=None;beststep=0;start=time.time();amp_events=[]
    for step in range(args.max_steps+1):
        if step%base.previous.EVAL_EVERY==0:
            stats=evaluate(model,data,subset,device,chunk=args.eval_chunk)
            record={'step':step,**stats};history.append(record)
            print(json.dumps({'selection':record}),flush=True)
            key=(stats['all']['top1'],stats['all']['top3'],-step)
            if bestkey is None or key>bestkey:
                bestkey,beststep=key,step
                snapshot={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
                torch.save({'model':snapshot,'step':step,'architecture':'BQ_TRAN','selection':record,'config':config},OUT/'BEST.pt')
        if step==args.max_steps:break
        for group in opt.param_groups:
            group['lr']=base.previous.lr_at(step,args.max_steps,base.previous.BQ_LR,base.previous.BQ_WARMUP)
        result=do_step(model,data,sample_queries(data,step),opt,scaler,device)
        if result['overflow_retries']:amp_events.append({'step':step,'retries':result['overflow_retries']})
        if (step+1)%10==0: print(json.dumps({'train_step':step+1,**result,'seconds':round(time.time()-start,1)}),flush=True)
    # Preserve the final checkpoint even when an earlier one wins validation.
    final={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
    torch.save({'model':final,'step':step,'architecture':'BQ_TRAN','config':config},OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location=device,weights_only=False)['model'])
    val=evaluate(model,data,base.previous.select_indices(data,'val'),device,chunk=args.eval_chunk,
                 csv_path=OUT/'VAL_PREDICTIONS.csv')
    report={**config,'steps_completed':step,'best_step':beststep,'selection_history':history,
            'val':val,'amp_overflows':amp_events,'elapsed_seconds':time.time()-start}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink()
    print('BQ_TRAN_SUPERVISED_COMPLETE',flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--device',default='cuda')
    parser.add_argument('--max-steps',type=int,default=2000)
    parser.add_argument('--eval-chunk',type=int,default=8)
    parser.add_argument('--preflight',action='store_true')
    args=parser.parse_args()
    if args.preflight:preflight(torch.device(args.device))
    else:train(args)


if __name__=='__main__':main()
