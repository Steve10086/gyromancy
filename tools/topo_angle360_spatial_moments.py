#!/usr/bin/env python3
"""Train a single-angle predictor with spatial directional moment features."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import topo_angle360_supervised as base

OUT = ROOT / 'build/topo_vector_calibration_round8/angle360_spatial_moments'
PHASE_EPS = 1e-4
EXTRA_FEATURES = 8 * 3 * 2 * 4


def make_moment_basis():
    """[radius, order, real/imag, y, x], grid centered as in local features."""
    coords = (torch.arange(8, dtype=torch.float32) + 0.5) * (2.0 / 8) - 1
    y, x = torch.meshgrid(coords, coords, indexing='ij')
    radius = torch.sqrt(x.square() + y.square())
    rings = torch.stack([torch.exp(-0.5 * ((radius-center)/0.28).square())
                         for center in (0.25, 0.60, 0.95)])
    orders = torch.stack((torch.stack((x,y)),
                          torch.stack((x.square()-y.square(),2*x*y))))
    return rings[:,None,None,:,:] * orders[None,:,:,:,:]


class SpatialMomentAngle(base.SupervisedAngle):
    """Baseline branch plus cacheable first/second spatial complex moments."""
    def __init__(self):
        super().__init__()
        self.register_buffer('moment_basis', make_moment_basis())
        old = self.readout[0]
        # Preserve baseline initialization and the subsequent CPU RNG state.
        # Newly introduced moment weights start at zero and learn normally.
        with torch.random.fork_rng(devices=[]):
            extended = nn.Linear(old.in_features + EXTRA_FEATURES, old.out_features)
        with torch.no_grad():
            extended.weight.zero_()
            extended.weight[:, :old.in_features].copy_(old.weight)
            extended.bias.copy_(old.bias)
        self.readout[0] = extended

    def spatial_moments(self, maps):
        # Average direction channels, not spatial coordinates. This scalar
        # field is approximately C4-equivariant under the branch's rotations.
        with torch.autocast(device_type=maps.device.type, enabled=False):
            field = maps.float().mean(dim=2)
            field = field - field.mean(dim=(-2,-1),keepdim=True)
            return torch.einsum('bcyx,rmkyx->bcrmk',field,self.moment_basis.float()) / 64.0

    def encode(self, frames):
        maps = self.local.feature_map(frames)
        hist = maps.mean(dim=(-2,-1)); hist = hist - hist.mean(dim=-1,keepdim=True)
        hist = F.normalize(hist.flatten(1),dim=1,eps=1e-8).reshape(-1,8,8)
        return self.spatial(maps.flatten(1,2)), hist, self.spatial_moments(maps)

    def from_encoded(self, q, t):
        qv,qh,qm=q; tv,th,tm=t
        if qv.shape[0] == 1 and tv.shape[0] != 1:
            qv=qv.expand(tv.shape[0],-1);qh=qh.expand(tv.shape[0],-1,-1)
            qm=qm.expand(tv.shape[0],-1,-1,-1,-1)
        if qv.shape[0] != tv.shape[0]:
            raise ValueError('Expected one query or equal query/template batch sizes')
        correlations = torch.stack([(th*torch.roll(qh,k,dims=2)).sum(dim=(1,2))
                                    for k in range(8)],dim=1)
        qr,qi=qm.unbind(dim=-1);tr,ti=tm.unbind(dim=-1)
        qmag=torch.sqrt(qr.square()+qi.square()+PHASE_EPS**2)
        tmag=torch.sqrt(tr.square()+ti.square()+PHASE_EPS**2)
        # Product of query moment and conjugated template moment. The two
        # magnitudes allow the learned head to discount weak phase features.
        relative_real=(qr*tr+qi*ti)/(qmag*tmag)
        relative_imag=(qi*tr-qr*ti)/(qmag*tmag)
        extra=torch.stack((relative_real,relative_imag,qmag,tmag),dim=-1).flatten(1)
        pair=torch.cat((qv,tv,qv-tv,qv*tv,correlations,extra),dim=1)
        return self.readout(pair)


def predict(model,data,indices,device,batch_size=256):
    result=[];model.eval()
    with torch.inference_mode():
        template_enc=model.encode(data['templates'].float())
        for start in range(0,len(indices),batch_size):
            ix=torch.as_tensor(indices[start:start+batch_size],device=device,dtype=torch.long)
            ti=data['template_index'][ix]
            q=model.encode(data['frames'][ix].float())
            t=tuple(part[ti] for part in template_enc)
            pred=model.from_encoded(q,t).float()
            if not torch.isfinite(pred).all():raise ValueError('nonfinite angle prediction')
            result.append(torch.remainder(torch.rad2deg(torch.atan2(pred[:,1],pred[:,0])),360).cpu().numpy())
    return np.concatenate(result)


def self_test(device):
    base.seed_everything(base.SEED); old=base.SupervisedAngle().to(device).eval()
    base.seed_everything(base.SEED); model=SpatialMomentAngle().to(device).eval()
    q=(torch.rand(4,1,32,32,device=device)>.8).float()
    t=(torch.rand(4,1,32,32,device=device)>.8).float()
    with torch.inference_mode():
        initial_difference=(old(q,t)-model(q,t)).abs().max().item()
        maps=model.local.feature_map(q)
        m0=model.spatial_moments(maps)
        m90=model.spatial_moments(model.local.feature_map(torch.rot90(q,1,(-2,-1))))
        error=max((m90[:,:,:,0,0]-m0[:,:,:,0,1]).abs().max().item(),
                  (m90[:,:,:,0,1]+m0[:,:,:,0,0]).abs().max().item(),
                  (m90[:,:,:,1,:]+m0[:,:,:,1,:]).abs().max().item())
        cached=(model(q,t)-model.from_encoded(model.encode(q),model.encode(t))).abs().max().item()
        single=model.from_encoded(model.encode(q[:1]),model.encode(t))
        batch_error=(single-model(q[:1].expand(4,-1,-1,-1),t)).abs().max().item()
    if initial_difference>1e-6 or error>1e-5 or cached!=0 or batch_error>1e-6:
        raise AssertionError((initial_difference,error,cached,batch_error))
    model.train(); angles=torch.deg2rad(torch.tensor([0.,45.,180.,315.],device=device))
    target=torch.stack((angles.cos(),angles.sin()),dim=1)
    with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
        loss=F.mse_loss(model(q,t).float(),target)
    loss.backward()
    extra_grad=model.readout[0].weight.grad[:,520:].norm().item()
    if not all(torch.isfinite(p.grad).all() for p in model.parameters() if p.grad is not None) or extra_grad<=0:
        raise AssertionError(f'bad moment gradients: {extra_grad}')
    print(json.dumps({'baseline_initial_output_maxdiff':initial_difference,
        'c4_moment_max_error':error,'cache_maxdiff':cached,'broadcast_maxdiff':batch_error,
        'moment_weight_gradient_norm':extra_grad,'parameters':sum(p.numel() for p in model.parameters()),
        'extra_pair_features':EXTRA_FEATURES}),flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--device',default='cuda')
    parser.add_argument('--max-steps',type=int,default=2000);parser.add_argument('--self-test',action='store_true')
    args=parser.parse_args();device=torch.device(args.device);torch.set_num_threads(1)
    if args.self_test:self_test(device);return
    base.seed_everything(base.SEED);OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('ANGLE360_MOMENTS.pt','METRICS_MOMENTS.json')):
        raise FileExistsError('refusing to overwrite completed artifacts')
    data=base.load_data(device);model=SpatialMomentAngle().to(device)
    optim=torch.optim.AdamW(model.parameters(),lr=base.BQ_LR,weight_decay=base.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    subset=base.selection_subset(data);best=None;best_mae=float('inf');best_step=0;stale=0;history=[];start=time.time();amp_retries=[]
    for step in range(args.max_steps+1):
        if step%base.EVAL_EVERY==0:
            prediction=predict(model,data,subset,device)
            m=base.metric(base.angle_error(prediction,data['angle'][subset]))
            history.append({'step':step,**m});print(json.dumps(history[-1]),flush=True)
            if m['mae_deg']<best_mae:
                best_mae=m['mae_deg'];best_step=step
                best={k:v.detach().cpu().clone() for k,v in model.state_dict().items()};stale=0
            else:
                stale+=1
                if stale>=base.PATIENCE and step>=100:break
        if step==args.max_steps:break
        for group in optim.param_groups:group['lr']=base.lr_at(step,args.max_steps,base.BQ_LR,base.BQ_WARMUP)
        model.train();ix=torch.as_tensor(base.train_sample(data,step),device=device,dtype=torch.long)
        query=data['frames'][ix].float();template=data['templates'][data['template_index'][ix]].float()
        angle=torch.deg2rad(data['angle_tensor'][ix]);target=torch.stack((angle.cos(),angle.sin()),dim=1)
        for retry in range(16):
            optim.zero_grad(set_to_none=True)
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                loss=F.mse_loss(model(query,template).float(),target)
            if not torch.isfinite(loss):raise ValueError(f'nonfinite loss at step {step}')
            scaler.scale(loss).backward();scaler.unscale_(optim)
            norm=torch.nn.utils.clip_grad_norm_(model.parameters(),base.BQ_CLIP,error_if_nonfinite=False)
            if not torch.isfinite(norm):
                if not scaler.is_enabled():raise ValueError(f'nonfinite gradient at step {step}')
                old_scale=scaler.get_scale();scaler.update(new_scale=old_scale/2)
                amp_retries.append(step);print(json.dumps({'amp_overflow_step':step,'retry':retry+1,'old_scale':old_scale,'new_scale':scaler.get_scale()}),flush=True)
                continue
            scaler.step(optim);scaler.update();break
        else:raise RuntimeError(f'AMP did not stabilize at step {step}')
    model.load_state_dict(best);checkpoint=OUT/'ANGLE360_MOMENTS.pt'
    torch.save({'model':best,'seed':base.SEED,'best_step':best_step,
        'angle_convention':'clockwise positive','architecture':'baseline angle encoder + first/second spatial moments, one cos/sin head',
        'phase_eps':PHASE_EPS},checkpoint)
    old_predict=base.predict
    try:
        base.predict=predict
        train=base.detailed(model,data,base.select_indices(data,'train'),device,OUT/'TRAIN_ANGLE_PREDICTIONS.csv')
        val=base.detailed(model,data,base.select_indices(data,'val'),device,OUT/'VAL_ANGLE_PREDICTIONS.csv')
    finally:base.predict=old_predict
    result={'seed':base.SEED,'best_step':best_step,'steps_completed':step,'pretraining_only':True,
        'no_angle_canonicalization':True,'loss':'original cos/sin MSE',
        'moment_orders':[1,2],'rings':[0.25,0.60,0.95],'phase_eps':PHASE_EPS,
        'train':train,'val':val,'history':history,'parameters':sum(p.numel() for p in model.parameters()),
        'amp_overflow_retries':amp_retries,'source_manifest_sha256':hashlib.sha256((base.CORPUS/'manifest.tsv').read_bytes()).hexdigest(),
        'checkpoint_sha256':hashlib.sha256(checkpoint.read_bytes()).hexdigest(),'elapsed_seconds':time.time()-start}
    (OUT/'METRICS_MOMENTS.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print('ANGLE360_MOMENTS_COMPLETE',flush=True)
    print(json.dumps({'best_step':best_step,'train':train['all'],'val':val['all']},indent=2),flush=True)


if __name__=='__main__':main()
