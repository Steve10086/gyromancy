#!/usr/bin/env python3
"""Train one continuous relative-angle prediction from supervised pairs."""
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
P4 = ROOT / 'build/topo_research/p4'
sys.path.insert(0, str(P4)); sys.path.insert(0, str(ROOT/'tools'))
from p4_common import seed_everything
from p4_train import BQ_LR, BQ_WD, BQ_CLIP, BQ_WARMUP, lr_at
from topo_pm45_aspect_preserved import resize32_aspect
from topo_pm45_local_steerable import LocalSteerableBranch
from topo_raster_data import read_mask

CORPUS = ROOT/'build/topo_synthetic_vector_expanded_cavity32_angle360'
OUT = ROOT/'build/topo_vector_calibration_round8/angle360_supervised'
SEED=4401; EVAL_EVERY=50; PATIENCE=10


class SupervisedAngle(nn.Module):
    """Image-only cached encoding, spatial descriptor + orientation correlation."""
    def __init__(self):
        super().__init__()
        self.local=LocalSteerableBranch()
        self.spatial=nn.Sequential(nn.Conv2d(64,64,3,padding=1,bias=False),
            nn.GroupNorm(8,64),nn.SiLU(),nn.AvgPool2d(2),
            nn.Flatten(),nn.Linear(64*4*4,128),nn.LayerNorm(128),nn.SiLU())
        self.readout=nn.Sequential(nn.Linear(128*4+8,256),nn.SiLU(),
            nn.Dropout(0.1),nn.Linear(256,64),nn.SiLU(),nn.Linear(64,2))

    def encode(self, frames):
        maps=self.local.feature_map(frames)
        hist=maps.mean(dim=(-2,-1)); hist=hist-hist.mean(dim=-1,keepdim=True)
        hist=F.normalize(hist.flatten(1),dim=1,eps=1e-8).reshape(-1,8,8)
        return self.spatial(maps.flatten(1,2)),hist

    def from_encoded(self, q, t):
        qv,qh=q; tv,th=t
        if qv.shape[0] == 1 and tv.shape[0] != 1:
            qv=qv.expand(tv.shape[0],-1); qh=qh.expand(tv.shape[0],-1,-1)
        if qv.shape[0] != tv.shape[0]:
            raise ValueError('Expected one query or equal query/template batch sizes')
        correlations=torch.stack([(th*torch.roll(qh,k,dims=2)).sum(dim=(1,2))
                                  for k in range(8)],dim=1)
        pair=torch.cat((qv,tv,qv-tv,qv*tv,correlations),dim=1)
        return self.readout(pair)

    def forward(self,q,t):
        return self.from_encoded(self.encode(q),self.encode(t))


def load_data(device):
    if not (CORPUS/'AUDIT.json').exists(): raise FileNotFoundError('Corpus has not completed/audited')
    with (CORPUS/'manifest.tsv').open(encoding='utf-8',newline='') as f:
        rows=list(csv.DictReader(f,delimiter='\t'))
    split=json.loads((CORPUS/'split.json').read_text(encoding='utf-8'))
    names=sorted(split['train']+split['val']); index={name:i for i,name in enumerate(names)}
    assert len(rows)==57600 and len(split['train'])==320 and len(split['val'])==80
    frames=np.empty((len(rows),32,32),dtype=np.uint8)
    angles=np.empty(len(rows),dtype=np.float32); template_index=np.empty(len(rows),dtype=np.int64)
    groups={s:[] for s in names}
    for i,row in enumerate(rows):
        image_path=CORPUS/row['image_path']
        frames[i]=(resize32_aspect(read_mask(image_path))>0).astype(np.uint8)
        angles[i]=float(row['angle'])%360
        template_index[i]=index[row['structure']];groups[row['structure']].append(i)
        expected='train' if row['structure'] in split['train'] else 'val'
        if row['split']!=expected: raise ValueError('split mismatch')
        if (i+1)%10000==0: print(f'loaded {i+1}/{len(rows)} frames',flush=True)
    template_rows={r['structure']:r for r in rows}
    template_frames=np.stack([(resize32_aspect(read_mask(CORPUS/template_rows[n]['template_path']))>0).astype(np.uint8) for n in names])
    return {'rows':rows,'split':split,'groups':groups,'names':names,
            'frames':torch.from_numpy(frames[:,None]).to(device),
            'templates':torch.from_numpy(template_frames[:,None]).to(device),
            'template_index':torch.from_numpy(template_index).to(device),
            'angle':angles,'angle_tensor':torch.from_numpy(angles).to(device)}


def select_indices(data,split):
    return np.array([i for s in data['split'][split] for i in data['groups'][s]],dtype=np.int64)


def selection_subset(data):
    rng=np.random.default_rng(SEED)
    return np.array([int(i) for s in sorted(data['split']['val'])
                     for i in rng.choice(data['groups'][s],size=4,replace=False)],dtype=np.int64)


def train_sample(data,step):
    rng=np.random.default_rng([SEED,step])
    selected=rng.choice(data['split']['train'],size=4,replace=False)
    return np.array([int(i) for s in selected for i in rng.choice(data['groups'][str(s)],size=4,replace=False)],dtype=np.int64)


def predict(model,data,indices,device,batch_size=256):
    result=[]; model.eval()
    with torch.inference_mode():
        template_enc=model.encode(data['templates'].float())
        for start in range(0,len(indices),batch_size):
            ix=torch.as_tensor(indices[start:start+batch_size],device=device,dtype=torch.long)
            ti=data['template_index'][ix]
            q=model.encode(data['frames'][ix].float())
            t=(template_enc[0][ti],template_enc[1][ti])
            pred=model.from_encoded(q,t).float()
            if not torch.isfinite(pred).all():raise ValueError('Non-finite angle prediction')
            result.append(torch.rad2deg(torch.atan2(pred[:,1],pred[:,0])).cpu().numpy()%360)
    return np.concatenate(result)


def angle_error(pred,target):
    return (pred-target+180)%360-180


def metric(error):
    absolute=np.abs(error)
    return {'count':int(len(error)), 'mae_deg':float(absolute.mean()),
        'median_deg':float(np.median(absolute)), 'p90_deg':float(np.percentile(absolute,90)),
        'signed_bias_deg':float(error.mean()),
        **{f'within_{k}_deg':int((absolute<=k).sum()) for k in (5,10,15,30)}}


def detailed(model,data,indices,device,path):
    pred=predict(model,data,indices,device)
    actual=data['angle'][indices]; err=angle_error(pred,actual)
    rows=[data['rows'][i] for i in indices]
    result={'all':metric(err)}
    for label,mask in [('original',np.array([int(r['variant'])==0 for r in rows])),
                       ('random360',np.array([int(r['variant'])>0 for r in rows]))]:
        result[label]=metric(err[mask])
    result['by_resolution']={str(r):metric(err[np.array([int(x['resolution'])==r for x in rows])]) for r in (16,24,32,48,64,128)}
    result['random_by_angle_45deg']={}
    random_mask=np.array([int(r['variant'])>0 for r in rows])
    for b in range(8):
        mask=random_mask & (actual>=45*b) & (actual<45*(b+1))
        result['random_by_angle_45deg'][f'{45*b}-{45*(b+1)}']=metric(err[mask])
    result['random_near_angles']={}
    for deg in (0,45,90,135,180,225,270,315):
        mask=random_mask & (np.abs(angle_error(actual,deg))<=5)
        result['random_near_angles'][str(deg)]=metric(err[mask])
    with path.open('w',encoding='utf-8',newline='') as f:
        writer=csv.writer(f);writer.writerow(['structure','source_case','variant','resolution','actual_angle','predicted_angle','signed_error'])
        for row,a,p,e in zip(rows,actual,pred,err):writer.writerow([row['structure'],row['source_case'],row['variant'],row['resolution'],float(a),float(p),float(e)])
    return result


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--device',default='cuda');parser.add_argument('--max-steps',type=int,default=2000)
    parser.add_argument('--smoke',action='store_true'); args=parser.parse_args()
    device=torch.device(args.device);torch.set_num_threads(1);seed_everything(SEED)
    if not args.smoke:
        OUT.mkdir(parents=True,exist_ok=True)
        if any((OUT/p).exists() for p in ('ANGLE360.pt','METRICS.json')):raise FileExistsError('Refusing to overwrite finished artifacts')
    data=load_data(device); model=SupervisedAngle().to(device)
    if args.smoke:
        ix=torch.as_tensor(train_sample(data,0),device=device)
        q=data['frames'][ix].float();t=data['templates'][data['template_index'][ix]].float()
        y=torch.deg2rad(data['angle_tensor'][ix]);target=torch.stack((y.cos(),y.sin()),dim=1)
        with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
            result=model(q,t); loss=F.mse_loss(result.float(),target)
        loss.backward()
        assert torch.isfinite(loss) and all(torch.isfinite(p.grad).all() for p in model.parameters() if p.grad is not None)
        model.eval()
        with torch.no_grad(): parity=(model(q,t)-model.from_encoded(model.encode(q),model.encode(t))).abs().max().item()
        print(json.dumps({'loss':float(loss),'finite_gradients':True,'cache_parity':parity,'params':sum(p.numel() for p in model.parameters())}),flush=True)
        return
    optim=torch.optim.AdamW(model.parameters(),lr=BQ_LR,weight_decay=BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    subset=selection_subset(data);history=[];best=None;best_mae=float('inf');best_step=0;stale=0;start=time.time()
    for step in range(args.max_steps+1):
        if step%EVAL_EVERY==0:
            prediction=predict(model,data,subset,device)
            m=metric(angle_error(prediction,data['angle'][subset]))
            history.append({'step':step,**m}); print(json.dumps(history[-1]),flush=True)
            if m['mae_deg']<best_mae:
                best_mae=m['mae_deg'];best_step=step;best={k:v.detach().cpu().clone() for k,v in model.state_dict().items()};stale=0
            else:
                stale+=1
                if stale>=PATIENCE and step>=100:break
        if step==args.max_steps:break
        for g in optim.param_groups:g['lr']=lr_at(step,args.max_steps,BQ_LR,BQ_WARMUP)
        model.train();optim.zero_grad(set_to_none=True)
        ix=torch.as_tensor(train_sample(data,step),device=device,dtype=torch.long)
        q=data['frames'][ix].float(); t=data['templates'][data['template_index'][ix]].float()
        angle=torch.deg2rad(data['angle_tensor'][ix]);target=torch.stack((angle.cos(),angle.sin()),dim=1)
        with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
            output=model(q,t);loss=F.mse_loss(output.float(),target)
        if not torch.isfinite(loss):raise ValueError(f'nonfinite loss at step {step}')
        scaler.scale(loss).backward();scaler.unscale_(optim)
        torch.nn.utils.clip_grad_norm_(model.parameters(),BQ_CLIP,error_if_nonfinite=True)
        scaler.step(optim);scaler.update()
    model.load_state_dict(best)
    checkpoint=OUT/'ANGLE360.pt'
    torch.save({'model':best,'seed':SEED,'best_step':best_step,'angle_convention':'clockwise positive',
                'architecture':'steerable spatial descriptors + orientation correlation + single continuous cos/sin head'},checkpoint)
    train=detailed(model,data,select_indices(data,'train'),device,OUT/'TRAIN_ANGLE_PREDICTIONS.csv')
    val=detailed(model,data,select_indices(data,'val'),device,OUT/'VAL_ANGLE_PREDICTIONS.csv')
    summary={'seed':SEED,'best_step':best_step,'steps_completed':step,'pretraining_only':True,'no_angle_canonicalization':True,
             'train':train,'val':val,'history':history,'parameters':sum(p.numel() for p in model.parameters()),
             'source_manifest_sha256':hashlib.sha256((CORPUS/'manifest.tsv').read_bytes()).hexdigest(),
             'checkpoint_sha256':hashlib.sha256(checkpoint.read_bytes()).hexdigest(), 'elapsed_seconds':time.time()-start}
    (OUT/'METRICS.json').write_text(json.dumps(summary,indent=2)+'\n',encoding='utf-8')
    print('ANGLE360_SUPERVISED_COMPLETE',flush=True)
    print(json.dumps({'best_step':best_step,'train':train['all'],'val':val['all']},indent=2),flush=True)


if __name__=='__main__':main()
