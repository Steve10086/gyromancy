#!/usr/bin/env python3
"""Batched dual-angle post-training, matching supervision only."""
from __future__ import annotations

import argparse
import csv
import json
import math
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_dual_posttrain as base
import topo_bq_angle360_joint as joint
from p4_common import seed_everything
from p4_train import BQ_CLIP

OUT=base.ROOT/'build/topo_vector_calibration_round9/bq_angle360_dual_posttrain_batched'
SEED=base.SEED
MAX_STEPS=1000
EVAL_EVERY=40
PATIENCE=10
QUERY_BATCH=64
MICROBATCH=16
EVAL_QUERY_BATCH=16
TEMPLATE_CHUNK=8
LR=base.LR
WD=base.WD


class BatchedDual(base.dual.BQDualAngle):
    def score_for_angles(self,query_maps,template_maps,angle):
        angles=torch.cat((angle,angle+math.pi),dim=0)
        doubled=[level if level.shape[0]==1 else torch.cat((level,level),dim=0) for level in query_maps]
        aligned=[joint.align_query_map(level,angles) for level in doubled]
        target=[torch.cat((level,level),dim=0) for level in template_maps]
        return self.bq.score_maps(aligned,None,target,None).reshape(2,-1)


def load_model(device):
    previous=base.load_model('cpu')
    model=BatchedDual().to(device);model.load_state_dict(previous.state_dict(),strict=True)
    return model


def take_encoded(encoded, indices):
    maps, angle=encoded
    return [m.index_select(0,indices) for m in maps],tuple(a.index_select(0,indices) for a in angle)


def sample(data, labels, seed, step):
    rng=np.random.default_rng([int(seed),int(step)])
    labels=sorted(labels);index={s:i for i,s in enumerate(data['names'])}
    structures=rng.choice(np.asarray(labels,dtype=object),size=QUERY_BATCH//4,replace=False)
    items=[]
    for name in structures:
        for ix in rng.choice(data['groups'][str(name)],size=4,replace=False):
            negatives=[s for s in labels if s!=name]
            chosen=rng.choice(np.asarray(negatives,dtype=object),size=7,replace=False)
            items.append((int(ix),[index[str(name)]]+[index[str(s)] for s in chosen]))
    assert len(items)==QUERY_BATCH
    return items


def pair_logits(model, qframes, tframes):
    """Each of B query frames scores its own eight positive-first templates."""
    count=qframes.shape[0]
    assert tframes.shape[:2]==(count,8)
    q=model.encode(qframes)
    t=model.encode(tframes.flatten(0,1))
    qindices=torch.arange(count,device=qframes.device).repeat_interleave(8)
    logits,_=model.score_encoded(take_encoded(q,qindices),t)
    return logits.reshape(count,8)


def batch_loss(logits):
    logits=logits.float()
    targets=torch.zeros_like(logits);targets[:,0]=1
    return -F.log_softmax(logits,dim=1)[:,0].mean()+0.5*F.binary_cross_entropy_with_logits(logits,targets)


def train_step(model,data,labels,optimizer,scaler,step,seed,device,events,microbatch):
    items=sample(data,labels,seed,step);model.train()
    for retry in range(16):
        optimizer.zero_grad(set_to_none=True)
        for start in range(0,len(items),microbatch):
            part=items[start:start+microbatch]
            qi=torch.tensor([x[0] for x in part],device=device,dtype=torch.long)
            ti=torch.tensor([x[1] for x in part],device=device,dtype=torch.long)
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                logits=pair_logits(model,data['frames'][qi].float(),data['templates'][ti].float())
                loss=batch_loss(logits)
            if not torch.isfinite(loss):raise ValueError(f'nonfinite loss at step {step}')
            scaler.scale(loss*(len(part)/len(items))).backward()
        scaler.unscale_(optimizer)
        norm=torch.nn.utils.clip_grad_norm_(model.parameters(),BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError(f'nonfinite gradient at step {step}')
            old=scaler.get_scale();scaler.update(new_scale=old/2);events.append({'step':step,'retry':retry+1})
            print(json.dumps({'amp_overflow_step':step,'retry':retry+1,'old_scale':old,'new_scale':scaler.get_scale()}),flush=True)
            continue
        scaler.step(optimizer);scaler.update();return float(loss.detach())
    raise RuntimeError(f'AMP failed to stabilize at step {step}')


def evaluate(model,data,indices,device,query_batch=EVAL_QUERY_BATCH,chunk=TEMPLATE_CHUNK,save_path=None,progress=500):
    model.eval();names=data['names'];name_index={n:i for i,n in enumerate(names)};rows=[]
    with torch.inference_mode():
        templates=model.encode(data['templates'].float())
        for start in range(0,len(indices),query_batch):
            ids=np.asarray(indices[start:start+query_batch],dtype=np.int64)
            query=model.encode(data['frames'][torch.as_tensor(ids,device=device)].float())
            parts=[]
            for j in range(0,len(names),chunk):
                k=min(chunk,len(names)-j);qidx=torch.arange(len(ids),device=device).repeat_interleave(k)
                tidx=torch.arange(j,j+k,device=device).repeat(len(ids))
                values,_=model.score_encoded(take_encoded(query,qidx),take_encoded(templates,tidx))
                if not torch.isfinite(values).all():raise ValueError('nonfinite evaluation score')
                parts.append(values.float().reshape(len(ids),k).cpu().numpy())
            scores=np.concatenate(parts,axis=1)
            for row_id,values in zip(ids,scores):
                row=data['rows'][int(row_id)];order=np.argsort(-values);true=name_index[row['symbol']]
                rows.append({'symbol':row['symbol'],'source_case':row['source_case'],'variant':int(row['variant']),
                    'resolution':int(row['resolution']),'angle':float(row['angle'])%360,
                    'rank':int(np.flatnonzero(order==true)[0])+1,'predicted_symbol':names[int(order[0])]})
            if progress and ((start//progress)!=((start+len(ids))//progress) or start+len(ids)==len(indices)):
                print(json.dumps({'evaluation':start+len(ids),'total':len(indices)}),flush=True)
    def block(items):return {'cases':len(items),'top1':sum(r['rank']==1 for r in items),'top3':sum(r['rank']<=3 for r in items)}
    result=block(rows);result['original']=block([r for r in rows if r['variant']==0]);result['random360']=block([r for r in rows if r['variant']>0])
    result['by_resolution']={str(k):block([r for r in rows if r['resolution']==k]) for k in (16,24,32,48)}
    result['random_near_angles']={str(k):block([r for r in rows if r['variant']>0 and abs((r['angle']-k+180)%360-180)<=5]) for k in (0,45,90,135,180,225,270,315)}
    if save_path:
        with save_path.open('w',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    return result


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--device',default='cuda')
    parser.add_argument('--microbatch',type=int,default=MICROBATCH);parser.add_argument('--eval-query-batch',type=int,default=EVAL_QUERY_BATCH)
    parser.add_argument('--template-chunk',type=int,default=TEMPLATE_CHUNK);args=parser.parse_args()
    device=torch.device(args.device);torch.set_num_threads(1);seed_everything(SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/name).exists() for name in ('SELECTION_BEST.pt','BQ_ANGLE360_DUAL_POST.pt','METRICS_POST.json')):raise FileExistsError('refusing to overwrite prior run')
    data=base.load_train(device);val=np.flatnonzero(np.isin(data['labels'],list(data['val_labels'])))
    fit=[n for n in data['names'] if n not in data['val_labels']];assert len(fit)==60 and len(val)==1480
    model=load_model(device);optim=torch.optim.AdamW(model.parameters(),lr=LR,weight_decay=WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda');events=[];history=[];best_key=None;best_step=0;stale=0;start=time.time()
    for step in range(MAX_STEPS+1):
        if step%EVAL_EVERY==0:
            metrics=evaluate(model,data,val,device,args.eval_query_batch,args.template_chunk)
            record={'phase':'selection','step':step,'metrics':metrics};history.append(record);print(json.dumps(record),flush=True)
            key=(metrics['top1'],metrics['top3'],-step)
            if best_key is None or key>best_key:
                best_key=key;best_step=step;stale=0
                torch.save({'model':base.snapshot(model),'step':step,'val':metrics,'init_sha256':base.sha(base.CHECKPOINT)},OUT/'SELECTION_BEST.pt')
            else:
                stale+=1
                if stale>=PATIENCE:
                    print(json.dumps({'phase':'selection','early_stop_step':step,'patience':PATIENCE}),flush=True);break
        if step==MAX_STEPS:break
        loss=train_step(model,data,fit,optim,scaler,step,SEED,device,events,args.microbatch)
        if (step+1)%20==0:print(json.dumps({'phase':'selection_train','step':step+1,'last_microbatch_loss':loss}),flush=True)
    seed_everything(SEED+100);model=load_model(device);optim=torch.optim.AdamW(model.parameters(),lr=LR,weight_decay=WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda');final_events=[]
    for step in range(best_step):
        train_step(model,data,data['names'],optim,scaler,step,SEED+100,device,final_events,args.microbatch)
        if (step+1)%20==0:print(json.dumps({'phase':'final','step':step+1,'total':best_step}),flush=True)
    model.eval();checkpoint=OUT/'BQ_ANGLE360_DUAL_POST.pt'
    torch.save({'model':base.snapshot(model),'architecture':'BQ32 dual theta/theta+180',
        'fusion':'equal-prior logsumexp of matching logits','angle_hypotheses':2,'image_size':32,
        'init_checkpoint':str(base.CHECKPOINT),'init_sha256':base.sha(base.CHECKPOINT),
        'best_selection_step':best_step,'final_steps':best_step,'angle_supervision':False,
        'training_loss':'positive/negative matching only','query_batch':QUERY_BATCH,
        'train_manifest_sha256':base.sha(base.CORPUS/'manifest.tsv')},checkpoint)
    train=evaluate(model,data,np.arange(len(data['rows'])),device,args.eval_query_batch,args.template_chunk,OUT/'TRAIN_FIT_PREDICTIONS.csv')
    test_data=base.load_test(data,device)
    test=evaluate(model,test_data,np.arange(len(test_data['rows'])),device,args.eval_query_batch,args.template_chunk,OUT/'REUSED_SYNTHETIC_TEST_PREDICTIONS.csv')
    result={'initial_checkpoint_sha256':base.sha(base.CHECKPOINT),'checkpoint_sha256':base.sha(checkpoint),
        'angle_supervision':False,'training_loss':'matching CE + 0.5 * BCE','query_batch':QUERY_BATCH,
        'microbatch':args.microbatch,'eval_query_batch':args.eval_query_batch,'template_chunk':args.template_chunk,
        'max_steps':MAX_STEPS,'eval_every':EVAL_EVERY,'patience':PATIENCE,'best_selection_step':best_step,'final_steps':best_step,
        'selection_history':history,'selection_amp_overflows':events,'final_amp_overflows':final_events,
        'final_train_fit':train,'reused_synthetic_test':test,'test_is_clean':False,
        'train_manifest_sha256':base.sha(base.CORPUS/'manifest.tsv'),'elapsed_seconds':time.time()-start}
    (OUT/'METRICS_POST.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print('BQ_DUAL_BATCHED_POSTTRAIN_COMPLETE',flush=True)


if __name__=='__main__':main()
