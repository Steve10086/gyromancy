#!/usr/bin/env python3
"""Cross-level matching probe on the isolated fixed-canvas scale corpus."""
from __future__ import annotations
import argparse
import csv
import json
import math
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
import topo_bq_dual_posttrain as base
import topo_bq_dual_posttrain_batched as batched
import topo_bq_angle360_joint as joint
from p4_common import seed_everything
from p4_train import BQ_CLIP

ROOT=base.ROOT
CORPUS=ROOT/'build/topo_vector_calibration_round10/relative_scale_corpus'
OUT=ROOT/'build/topo_vector_calibration_round10/cross_scale_probe'
# This checkpoint has never optimized on the 10 selection structures.
INITIAL=batched.OUT/'SELECTION_BEST.pt'
SEED=4101;MAX_STEPS=1200;EVAL_EVERY=80;PATIENCE=10;MICROBATCH=16


class CrossLevel(nn.Module):
    """Cross-attend all pooled spatial tokens from four backbone scales."""
    def __init__(self):
        super().__init__()
        self.project=nn.ModuleList(nn.Conv2d(c,32,1) for c in (32,64,96,128))
        self.position=nn.Parameter(torch.zeros(1,1,16,32))
        self.level=nn.Parameter(torch.zeros(1,4,1,32))
        self.norm=nn.LayerNorm(32)
        self.q=nn.Linear(32,32);self.k=nn.Linear(32,32);self.v=nn.Linear(32,32)
        self.readout=nn.Sequential(nn.Linear(128,64),nn.SiLU(),nn.Linear(64,1))
        nn.init.zeros_(self.readout[-1].weight);nn.init.zeros_(self.readout[-1].bias)

    def tokens(self,maps):
        values=[F.adaptive_avg_pool2d(proj(m),(4,4)).flatten(2).transpose(1,2)
                for proj,m in zip(self.project,maps)]
        return self.norm((torch.stack(values,dim=1)+self.position+self.level).flatten(1,2))

    def forward(self,q,t):
        qa=self.q(q);tk=self.k(t);tv=self.v(t)
        weights=torch.softmax(torch.matmul(qa,tk.transpose(1,2))/math.sqrt(32),dim=-1)
        aligned=torch.matmul(weights,tv)
        features=torch.cat((q.mean(dim=1),aligned.mean(dim=1),
                            (q-aligned).abs().mean(dim=1),(q*aligned).mean(dim=1)),dim=1)
        return self.readout(features).squeeze(1)


class CrossScaleDual(batched.BatchedDual):
    def __init__(self):
        super().__init__();self.cross_level=CrossLevel()
        for p in self.angle.parameters():p.requires_grad_(False)

    def train(self,mode=True):
        super().train(mode);self.angle.eval();return self

    def encode(self,frames):
        maps,angle=super().encode(frames)
        return [*maps,self.cross_level.tokens(maps)],angle

    def score_for_angles(self,qmaps,tmaps,angle):
        angles=torch.cat((angle,angle+math.pi),dim=0)
        query=[m if m.shape[0]==1 else torch.cat((m,m),dim=0) for m in qmaps[:4]]
        aligned=[joint.align_query_map(level,angles) for level in query]
        target=[torch.cat((m,m),dim=0) for m in tmaps[:4]]
        original=self.bq.score_maps(aligned,None,target,None)
        scale_query=self.cross_level.tokens(aligned)
        scale_template=torch.cat((tmaps[4],tmaps[4]),dim=0)
        return (original+self.cross_level(scale_query,scale_template)).reshape(2,-1)


def load_model(device):
    payload=torch.load(INITIAL,map_location='cpu',weights_only=False)
    model=CrossScaleDual();missing,unexpected=model.load_state_dict(payload['model'],strict=False)
    if unexpected or not missing or any(not key.startswith('cross_level.') for key in missing):
        raise ValueError(f'unexpected checkpoint keys {missing=} {unexpected=}')
    model.to(device);return model


def load_data(device):
    audit=json.loads((CORPUS/'AUDIT.json').read_text(encoding='utf8'))
    conflicts=json.loads((CORPUS/'LABEL_CONFLICTS.json').read_text(encoding='utf8'))
    with (CORPUS/'manifest.tsv').open(encoding='utf8',newline='') as f:rs=list(csv.DictReader(f,delimiter='\t'))
    frames=np.load(CORPUS/'frames.npy');assert frames.shape==(32520,32,32) and len(rs)==32520
    original=base.load_train(device);names=original['names'];labels=np.array([r['symbol'] for r in rs],dtype=object)
    split=original['val_labels'];groups={s:[] for s in names}
    active=np.ones(len(rs),dtype=bool);active[np.asarray(conflicts['excluded_indices'],dtype=np.int64)]=False
    for i,r in enumerate(rs):
        if active[i]:groups[r['symbol']].append(i)
        if r['split']!=('val' if r['symbol'] in split else 'train'):raise ValueError('split mismatch')
    data={'rows':rs,'names':names,'groups':groups,'val_labels':split,'labels':labels,
          'frames':torch.from_numpy(frames[:,None]).to(device),'templates':original['templates'],'active':active,
          'excluded_count':int((~active).sum())}
    return data


def eval_rows(model,data,indices,device,query_batch=16,chunk=8,save=None,progress=0):
    model.eval();names=data['names'];lookup={name:i for i,name in enumerate(names)};results=[]
    with torch.inference_mode():
        templates=model.encode(data['templates'].float())
        for start in range(0,len(indices),query_batch):
            ids=np.asarray(indices[start:start+query_batch],dtype=np.int64)
            q=model.encode(data['frames'][torch.as_tensor(ids,device=device)].float());scores=[]
            for j in range(0,len(names),chunk):
                k=min(chunk,len(names)-j);qi=torch.arange(len(ids),device=device).repeat_interleave(k)
                ti=torch.arange(j,j+k,device=device).repeat(len(ids))
                value,_=model.score_encoded(batched.take_encoded(q,qi),batched.take_encoded(templates,ti))
                if not torch.isfinite(value).all():raise ValueError('nonfinite validation scores')
                scores.append(value.float().reshape(len(ids),k).cpu().numpy())
            for i,values in zip(ids,np.concatenate(scores,axis=1)):
                r=data['rows'][int(i)];order=np.argsort(-values)
                results.append({'symbol':r['symbol'],'source_case':r['source_case'],'angle_variant':int(r['angle_variant']),
                    'angle':float(r['angle'])%360,'group':int(r['group']),'resolution':int(r['resolution']),
                    'scale':float(r['scale']),'extent':int(r['extent']),'components':int(r['components']),
                    'rank':int(np.flatnonzero(order==lookup[r['symbol']])[0])+1,'predicted_symbol':names[int(order[0])]})
            if progress and ((start//progress)!=((start+len(ids))//progress) or start+len(ids)==len(indices)):
                print(json.dumps({'eval':start+len(ids),'total':len(indices)}),flush=True)
    def block(rs):return {'n':len(rs),'top1':sum(r['rank']==1 for r in rs),'top3':sum(r['rank']<=3 for r in rs)}
    out=block(results)
    out['by_scale']={str(s):block([r for r in results if r['scale']==s]) for s in (1.0,0.8,0.6)}
    out['by_scale_original_45']={str(s):block([r for r in results if r['scale']==s and r['angle_variant']==0 and abs(r['angle']-45)<1e-6]) for s in (1.0,0.8,0.6)}
    out['by_scale_resolution']={str(s):{str(z):block([r for r in results if r['scale']==s and r['resolution']==z]) for z in (16,24,32,48)} for s in (1.0,0.8,0.6)}
    out['by_components']={'one':block([r for r in results if r['components']==1]),
                          'not_one':block([r for r in results if r['components']!=1])}
    if save:
        with save.open('w',encoding='utf8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(results[0]));w.writeheader();w.writerows(results)
    return out


def train_step(model,data,fit,opt,scaler,step,events,device):
    items=batched.sample(data,fit,SEED,step);model.train()
    for retry in range(16):
        opt.zero_grad(set_to_none=True)
        for start in range(0,len(items),MICROBATCH):
            part=items[start:start+MICROBATCH]
            q=torch.tensor([x[0] for x in part],device=device);t=torch.tensor([x[1] for x in part],device=device)
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                logits=batched.pair_logits(model,data['frames'][q].float(),data['templates'][t].float())
                loss=batched.batch_loss(logits)
            if not torch.isfinite(loss):raise ValueError(f'nonfinite loss at step {step}')
            scaler.scale(loss*len(part)/len(items)).backward()
        scaler.unscale_(opt);norm=torch.nn.utils.clip_grad_norm_(model.parameters(),BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError('nonfinite gradients')
            old=scaler.get_scale();scaler.update(new_scale=old/2);events.append({'step':step,'retry':retry+1})
            print(json.dumps({'amp_overflow_step':step,'retry':retry+1,'scale':scaler.get_scale()}),flush=True);continue
        scaler.step(opt);scaler.update();return float(loss.detach())
    raise RuntimeError(f'AMP failed at step {step}')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--device',default='cuda');args=parser.parse_args()
    device=torch.device(args.device);torch.set_num_threads(1);seed_everything(SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('SCALE_BEST.pt','METRICS_SCALE.json')):raise FileExistsError('refusing to overwrite')
    data=load_data(device);fit=[n for n in data['names'] if n not in data['val_labels']]
    all_val=np.flatnonzero(data['active'] & np.isin(data['labels'],list(data['val_labels'])))
    # Both original nominal 0 and 45 cases, every resolution and angle variant.
    subset=np.array([i for i in all_val if int(data['rows'][int(i)]['group']) in (1,7)],dtype=np.int64)
    assert len(fit)==60 and len(all_val)>0 and len(subset)>0
    model=load_model(device);opt=torch.optim.AdamW([p for p in model.parameters() if p.requires_grad],lr=3e-4,weight_decay=1e-4)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda');events=[];history=[];best=None;bestkey=None;beststep=0;stale=0;start=time.time()
    baseline=eval_rows(model,data,all_val,device,save=OUT/'BASELINE_VAL.csv',progress=1000)
    print(json.dumps({'phase':'baseline_full','metrics':baseline}),flush=True)
    for step in range(MAX_STEPS+1):
        if step%EVAL_EVERY==0:
            stats=eval_rows(model,data,subset,device);print(json.dumps({'step':step,'selection':stats}),flush=True)
            history.append({'step':step,'metrics':stats});key=(stats['top1'],stats['top3'],-step)
            if bestkey is None or key>bestkey:
                bestkey=key;beststep=step;stale=0;best=base.snapshot(model)
                torch.save({'model':best,'step':step,'initial_checkpoint':str(INITIAL),'angle_branch_frozen':True,
                            'training_loss':'positive/negative only','scale_architecture':'cross-level spatial token attention',
                            'train_manifest_sha256':base.sha(CORPUS/'manifest.tsv')},OUT/'SCALE_BEST.pt')
            else:
                stale+=1
                if stale>=PATIENCE:print(json.dumps({'early_stop_step':step}),flush=True);break
        if step==MAX_STEPS:break
        loss=train_step(model,data,fit,opt,scaler,step,events,device)
        if (step+1)%40==0:print(json.dumps({'train_step':step+1,'last_microbatch_loss':loss}),flush=True)
    model.load_state_dict(best,strict=True)
    final=eval_rows(model,data,all_val,device,save=OUT/'BEST_VAL.csv',progress=1000)
    report={'corpus':str(CORPUS),'corpus_manifest_sha256':base.sha(CORPUS/'manifest.tsv'),
        'initial_checkpoint':str(INITIAL),'initial_sha256':base.sha(INITIAL),'best_step':beststep,'selection_history':history,
        'angle_branch_frozen':True,'angle_supervision':False,'excluded_conflicting_frames':data['excluded_count'],
        'full_val_baseline':baseline,'full_val_best':final,
        'amp_overflows':events,'seconds':time.time()-start,
        'scope':'10 heldout gradient structures reused in earlier checkpoint selection; scale-canvas approximation, no real long branch or game test'}
    (OUT/'METRICS_SCALE.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print('RELATIVE_SCALE_PROBE_COMPLETE',flush=True)


if __name__=='__main__':main()
