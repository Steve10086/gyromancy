#!/usr/bin/env python3
"""From-scratch BQ pretraining with one supervised relative-angle alignment."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
sys.path.insert(0, str(ROOT/'build/topo_research/p4'))
import topo_angle360_supervised as data_module
from topo_angle360_spatial_moments import SpatialMomentAngle
from p4_models import BQModel
from p4_train import match_loss

OUT = ROOT/'build/topo_vector_calibration_round8/bq_angle360_joint'
ANGLE_WEIGHT = 1.0
SAFE_VECTOR_EPS = 1e-6


def vector_angle(values):
    """Clockwise image angle, radians; safe fallback only for near-zero vectors."""
    values=values.float()
    magnitude2=values.square().sum(dim=-1,keepdim=True)
    fallback=torch.zeros_like(values);fallback[...,0]=1.0
    safe=torch.where(magnitude2 < SAFE_VECTOR_EPS**2, fallback, values)
    return torch.atan2(safe[...,1],safe[...,0])


def align_query_map(query_map, angles):
    """Sample clockwise-rotated query coordinates onto template positions.

    The label angle is clockwise in screen coordinates (y increases down).
    Input has that rotation relative to the template, so each output template
    coordinate samples its clockwise-rotated location in the input feature map.
    """
    n=angles.shape[0]
    if query_map.shape[0] == 1 and n != 1:
        query_map=query_map.expand(n,-1,-1,-1)
    if query_map.shape[0] != n:
        raise ValueError('query map and angle batch mismatch')
    c,s=torch.cos(angles),torch.sin(angles)
    zero=torch.zeros_like(c)
    matrices=torch.stack((c,-s,zero,s,c,zero),dim=-1).reshape(n,2,3)
    with torch.autocast(device_type=query_map.device.type, enabled=False):
        grid=F.affine_grid(matrices.float(),query_map.shape,align_corners=False)
        return F.grid_sample(query_map.float(),grid,mode='bilinear',
                             padding_mode='zeros',align_corners=False)


class BQSingleAngle(nn.Module):
    """S1 BQ and moment-angle branch, one shared angle per query/template pair."""
    def __init__(self):
        super().__init__()
        self.bq=BQModel(use_q=False,strides=(1,2,2,2))
        # Acceptance is not used by the pretraining ranking objective.
        self.bq.acceptance=nn.Identity()
        self.angle=SpatialMomentAngle()

    def encode(self, frames):
        return self.bq.encode(frames,None),self.angle.encode(frames)

    def score_encoded(self, query, template):
        qmaps,qangle=query;tmaps,tangle=template
        angle_vector=self.angle.from_encoded(qangle,tangle)
        angle=vector_angle(angle_vector)
        aligned=[align_query_map(level,angle) for level in qmaps]
        scores=self.bq.score_maps(aligned,None,tmaps,None)
        return scores,angle_vector

    def forward(self, query_frame, template_frames):
        return self.score_encoded(self.encode(query_frame),self.encode(template_frames))


def train_queries(data, step):
    """Replicate PM45's 4 structures, 4 cases, positive + 7 negatives."""
    rng=np.random.default_rng([data_module.SEED,step])
    names=data['split']['train']
    selected=rng.choice(np.asarray(names,dtype=object),size=4,replace=False)
    name_index={s:i for i,s in enumerate(data['names'])}
    result=[]
    for raw in selected:
        structure=str(raw)
        for case_index in rng.choice(data['groups'][structure],size=4,replace=False):
            negatives=[s for s in names if s != structure]
            chosen=rng.choice(np.asarray(negatives,dtype=object),size=7,replace=False)
            template_ids=[name_index[structure]]+[name_index[str(s)] for s in chosen]
            result.append((int(case_index),template_ids))
    if len(result)!=16:raise RuntimeError('expected 16 queries')
    return result


def slice_encoded(encoded, start, end):
    maps, angle=encoded
    return [x[start:end] for x in maps], tuple(x[start:end] for x in angle)


def ranking_stats(rows):
    def block(items):
        if not items:return {'count':0}
        error=np.asarray([abs(r['angle_error']) for r in items],dtype=np.float64)
        return {'count':len(items),'top1':sum(r['rank']==1 for r in items),
                'top3':sum(r['rank']<=3 for r in items),
                'angle_mae_deg':float(error.mean()),'angle_median_deg':float(np.median(error)),
                'angle_within10':int((error<=10).sum()),'angle_over90':int((error>90).sum())}
    random=[r for r in rows if r['variant']>0]
    result={'all':block(rows),'original':block([r for r in rows if r['variant']==0]),
            'random360':block(random)}
    result['resolution']={str(k):block([r for r in rows if r['resolution']==k])
                          for k in (16,24,32,48,64,128)}
    result['random_angle_bins']={f'{k*45}-{(k+1)*45}':block(
        [r for r in random if k*45<=r['true_angle']<(k+1)*45]) for k in range(8)}
    result['random_near_angles']={str(k):block([r for r in random
        if abs((r['true_angle']-k+180)%360-180)<=5]) for k in (0,45,90,135,180,225,270,315)}
    result['original_nominal_45']=block([r for r in rows if r['variant']==0 and r['group']==5])
    result['original_exact_45']=block([r for r in rows if r['variant']==0 and r['group']==5 and abs(r['true_angle']-45.0)<1e-6])
    return result


def evaluate(model,data,indices,device,chunk=8,save_csv=None,progress=0):
    model.eval(); support=sorted(data['split']['val'])
    name_index={s:i for i,s in enumerate(data['names'])};candidate_index={s:i for i,s in enumerate(support)}
    tids=torch.tensor([name_index[s] for s in support],device=device,dtype=torch.long)
    rows=[]
    with torch.inference_mode():
        templates=model.encode(data['templates'][tids].float())
        for counter,i in enumerate(indices,1):
            item=data['rows'][int(i)]; q=model.encode(data['frames'][int(i):int(i)+1].float())
            scores=[];angles=[]
            for start in range(0,len(support),chunk):
                values,vec=model.score_encoded(q,slice_encoded(templates,start,start+chunk))
                if not torch.isfinite(values).all() or not torch.isfinite(vec).all():
                    raise ValueError(f'nonfinite evaluation output for {item["source_case"]}')
                scores.append(values.float().cpu().numpy());angles.append(vector_angle(vec).cpu().numpy())
            scores=np.concatenate(scores);angles=np.rad2deg(np.concatenate(angles))%360
            correct=candidate_index[item['structure']]
            order=np.argsort(-scores);rank=int(np.flatnonzero(order==correct)[0])+1
            true_angle=float(data['angle'][int(i)]);predicted=float(angles[correct]);error=(predicted-true_angle+180)%360-180
            rows.append({'structure':item['structure'],'source_case':item['source_case'],
                'variant':int(item['variant']),'group':int(item['group']),'resolution':int(item['resolution']),
                'true_angle':true_angle,'predicted_angle':predicted,'angle_error':float(error),
                'rank':rank,'predicted_structure':support[int(order[0])]})
            if progress and counter%progress==0:print(json.dumps({'eval_cases':counter,'total':len(indices)}),flush=True)
    if save_csv is not None:
        with save_csv.open('w',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    return ranking_stats(rows)


def self_test(device):
    torch.set_num_threads(1);data_module.seed_everything(data_module.SEED)
    sample=torch.arange(64,device=device,dtype=torch.float32).reshape(1,1,8,8)
    identity=align_query_map(sample,torch.zeros(1,device=device))
    query=torch.rot90(sample,-1,(-2,-1))
    recovered=align_query_map(query,torch.tensor([math.pi/2],device=device))
    identity_error=(identity-sample).abs().max().item()
    rotate90_error=(recovered-sample).abs().max().item()
    if identity_error>1e-4 or rotate90_error>1e-4:
        raise AssertionError(f'warp convention identity={identity_error}, 90={rotate90_error}')
    # Tiny feature-map test ensures matching loss itself can train angle head.
    model=BQSingleAngle().to(device).train()
    q=(torch.rand(1,1,32,32,device=device)>.8).float()
    t=(torch.rand(8,1,32,32,device=device)>.8).float()
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
        scores,vec=model(q,t); rank_loss,_,_=match_loss(scores)
    rank_loss.backward()
    angle_grad=model.angle.readout[-1].weight.grad
    grad_norm=angle_grad.norm().item() if angle_grad is not None else 0
    if grad_norm<=0 or not all(torch.isfinite(p.grad).all() for p in model.parameters() if p.grad is not None):
        raise AssertionError(f'bad matching gradient into angle head: {grad_norm}')
    train_peak=torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None
    model.eval()
    with torch.inference_mode():
        direct,dv=model(q,t)
        qcache=model.encode(q);tcache=model.encode(t)
        cached,cv=model.score_encoded(qcache,tcache)
        parity=max((direct-cached).abs().max().item(),(dv-cv).abs().max().item())
        parts=[model.score_encoded(qcache,slice_encoded(tcache,i,i+2))[0] for i in range(0,8,2)]
        chunk_error=(cached-torch.cat(parts)).abs().max().item()
    if parity>1e-5 or chunk_error>1e-4:
        raise AssertionError(f'cache parity={parity}, chunk={chunk_error}')
    print(json.dumps({'warp_identity_error':identity_error,'warp_90_error':rotate90_error,
        'ranking_gradient_to_angle_head':grad_norm,'cache_maxdiff':parity,
        'chunk_maxdiff':chunk_error,'train8_peak_gib':train_peak,
        'parameters':sum(p.numel() for p in model.parameters())}),flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--device',default='cuda');parser.add_argument('--max-steps',type=int,default=2000)
    parser.add_argument('--self-test',action='store_true');parser.add_argument('--eval-chunk',type=int,default=8)
    args=parser.parse_args();device=torch.device(args.device);torch.set_num_threads(1)
    if args.self_test:self_test(device);return
    data_module.seed_everything(data_module.SEED);OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('BQ_ANGLE360_JOINT.pt','METRICS_JOINT.json','BEST_INTERMEDIATE.pt')):
        raise FileExistsError('refusing to overwrite existing run artifacts')
    data=data_module.load_data(device);model=BQSingleAngle().to(device)
    optimizer=torch.optim.AdamW(model.parameters(),lr=data_module.BQ_LR,weight_decay=data_module.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    subset=data_module.selection_subset(data);history=[];best=None;best_key=None;best_step=0;stale=0;start=time.time();amp_retries=[]
    for step in range(args.max_steps+1):
        if step%data_module.EVAL_EVERY==0:
            selected=evaluate(model,data,subset,device,chunk=args.eval_chunk)['all']
            key=(selected['top1'],selected['top3'],-step)
            record={'step':step,**selected};history.append(record);print(json.dumps(record),flush=True)
            if best_key is None or key>best_key:
                best_key=key;best_step=step;stale=0
                best={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
                torch.save({'model':best,'step':best_step,'selection':record},OUT/'BEST_INTERMEDIATE.pt')
            else:
                stale+=1
                if stale>=data_module.PATIENCE and step>=100:break
        if step==args.max_steps:break
        for group in optimizer.param_groups:
            group['lr']=data_module.lr_at(step,args.max_steps,data_module.BQ_LR,data_module.BQ_WARMUP)
        queries=train_queries(data,step);model.train()
        for retry in range(16):
            optimizer.zero_grad(set_to_none=True)
            totals=[]
            for ix,template_ids in queries:
                q=data['frames'][ix:ix+1].float()
                tids=torch.as_tensor(template_ids,device=device,dtype=torch.long)
                t=data['templates'][tids].float()
                angle=torch.deg2rad(data['angle_tensor'][ix]);target=torch.stack((angle.cos(),angle.sin())).reshape(1,2)
                with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                    scores,vec=model(q,t)
                    match,_,_=match_loss(scores)
                    angle_loss=F.mse_loss(vec[:1].float(),target)
                    loss=match+ANGLE_WEIGHT*angle_loss
                if not torch.isfinite(loss):raise ValueError(f'nonfinite loss at step {step}')
                scaler.scale(loss/len(queries)).backward()
                totals.append((match.detach(),angle_loss.detach()))
            scaler.unscale_(optimizer)
            norm=torch.nn.utils.clip_grad_norm_(model.parameters(),data_module.BQ_CLIP,error_if_nonfinite=False)
            if not torch.isfinite(norm):
                if not scaler.is_enabled():raise ValueError(f'nonfinite gradient at step {step}')
                previous=scaler.get_scale();scaler.update(new_scale=previous/2)
                amp_retries.append(step);print(json.dumps({'amp_overflow_step':step,'retry':retry+1,
                    'old_scale':previous,'new_scale':scaler.get_scale()}),flush=True)
                continue
            scaler.step(optimizer);scaler.update();break
        else:raise RuntimeError(f'AMP did not stabilize at step {step}')
    model.load_state_dict(best)
    checkpoint=OUT/'BQ_ANGLE360_JOINT.pt'
    torch.save({'model':best,'seed':data_module.SEED,'best_step':best_step,
        'architecture':'BQ32 S1 + spatial-moment angle branch + one pairwise feature-space rotation',
        'angle_convention':'clockwise positive','angle_loss_weight':ANGLE_WEIGHT,
        'image_size':32,'canonicalize_high':False},checkpoint)
    val_indices=data_module.select_indices(data,'val')
    val=evaluate(model,data,val_indices,device,chunk=args.eval_chunk,save_csv=OUT/'VAL_PREDICTIONS.csv',progress=500)
    summary={'seed':data_module.SEED,'best_step':best_step,'steps_completed':step,
        'pretraining_only':True,'trained_from_scratch':True,'no_angle_canonicalization':True,
        'angle_loss_weight':ANGLE_WEIGHT,'evaluation_chunk':args.eval_chunk,'val':val,'history':history,
        'parameters':sum(p.numel() for p in model.parameters()),'amp_overflow_retries':amp_retries,
        'manifest_sha256':hashlib.sha256((data_module.CORPUS/'manifest.tsv').read_bytes()).hexdigest(),
        'checkpoint_sha256':hashlib.sha256(checkpoint.read_bytes()).hexdigest(),'elapsed_seconds':time.time()-start}
    (OUT/'METRICS_JOINT.json').write_text(json.dumps(summary,indent=2)+'\n',encoding='utf8')
    print('BQ_ANGLE360_JOINT_COMPLETE',flush=True)
    print(json.dumps({'best_step':best_step,'val':val['all'],'original_exact_45':val['original_exact_45']},indent=2),flush=True)


if __name__=='__main__':main()
