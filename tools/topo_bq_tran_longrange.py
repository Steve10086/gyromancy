#!/usr/bin/env python3
"""Single-field BQ_TRAN with pretrained angle and long-range mask guidance.

Pretraining only. The dedicated angle encoder uses the previously verified
32px aspect-preserving input; native-resolution BQ features are warped once.
The positive-pair symmetric distance loss supplies spatial gradients beyond
the immediate sampling location, without claiming stroke correspondences.
"""
from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import json
import math
import time

import numpy as np
from scipy.ndimage import distance_transform_edt
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_tran as base
import topo_bq_tran_rank_batch256 as batching
from topo_angle360_spatial_moments import SpatialMomentAngle
from topo_pm45_aspect_preserved import resize32_aspect

OUT=base.ROOT/'build/topo_vector_calibration_round10/bq_tran_longrange'
ANGLE_CHECKPOINT=base.ROOT/'build/topo_vector_calibration_round8/bq_angle360_dual/BQ_ANGLE360_DUAL.pt'
LOCAL_LOG_SCALE=0.70
LOCAL_SHIFT=1.0
FIELD_WEIGHT=1e-4
DISTANCE_WEIGHT=0.5
ANGLE_WEIGHT=1.0
ANGLE_LR=1e-4


def field_points(params,points,inverse=False):
    """Globally invertible rotation + two affine-coupling transformations."""
    params,points=params.float(),points.float()
    raw=params[:,:2]
    rotation=F.normalize(raw,dim=-1,eps=1e-8)
    rotation=torch.where((raw.square().sum(-1,keepdim=True)<1e-12),
                         torch.tensor([1.,0.],device=params.device),rotation)
    c,s=rotation[:,0,None,None],rotation[:,1,None,None]
    controls=torch.tanh(params[:,2:].reshape(-1,base.COUPLINGS,4,base.CONTROL_POINTS))
    x,y=points[...,0],points[...,1]
    if not inverse:
        x,y=c*x-s*y,s*x+c*y
        for k in range(base.COUPLINGS):
            ax,bx,ay,by=controls[:,k].unbind(1)
            x=x*torch.exp(LOCAL_LOG_SCALE*base.sample_curve(ax,y))+LOCAL_SHIFT*base.sample_curve(bx,y)
            y=y*torch.exp(LOCAL_LOG_SCALE*base.sample_curve(ay,x))+LOCAL_SHIFT*base.sample_curve(by,x)
    else:
        for k in reversed(range(base.COUPLINGS)):
            ax,bx,ay,by=controls[:,k].unbind(1)
            y=(y-LOCAL_SHIFT*base.sample_curve(by,x))*torch.exp(-LOCAL_LOG_SCALE*base.sample_curve(ay,x))
            x=(x-LOCAL_SHIFT*base.sample_curve(bx,y))*torch.exp(-LOCAL_LOG_SCALE*base.sample_curve(ax,y))
        x,y=c*x+s*y,-s*x+c*y
    return torch.stack((x,y),dim=-1)


@lru_cache(maxsize=8192)
def view32(path):
    return (resize32_aspect(base.load_frame(path))>0).astype(np.uint8)


@lru_cache(maxsize=8192)
def distance(path):
    mask=base.load_frame(path)
    return (distance_transform_edt(mask==0)*(2.0/mask.shape[0])).astype(np.float32)


def prepare(data,device):
    """Build cacheable template angle views and template distance maps."""
    templates=data['templates'].cpu().numpy()[:,0]
    views=np.stack([resize32_aspect(mask) for mask in templates]).astype(np.uint8)
    distances=np.stack([distance_transform_edt(mask==0)*(2.0/mask.shape[0]) for mask in templates]).astype(np.float32)
    data['angle_views']=torch.from_numpy(views[:,None]).to(device)
    data['template_distances']=torch.from_numpy(distances[:,None]).to(device)
    return data


class BQTranLongRange(nn.Module):
    def __init__(self):
        super().__init__()
        self.matcher=base.BQTran()
        self.angle=SpatialMomentAngle()

    def init_angle(self):
        payload=torch.load(ANGLE_CHECKPOINT,map_location='cpu',weights_only=False)
        weights={k[len('angle.'):]:v for k,v in payload['model'].items() if k.startswith('angle.')}
        self.angle.load_state_dict(weights,strict=True)
        return int(payload['best_step'])

    def encode(self,image,angle_image):
        return self.matcher.encode(image),self.angle.encode(angle_image)

    def score_encoded(self,query,template):
        qmaps,qangle=query;tmaps,tangle=template
        angle=self.angle.from_encoded(qangle,tangle)
        predicted=self.matcher.field_parameters(qmaps,tmaps)
        # Match and distance losses train the fluid field, but do not drive
        # the dedicated angle branch. Its own supervision still has gradients.
        params=torch.cat((angle.detach(),predicted[:,2:]),dim=1)
        summaries=[]
        for qm,tm,attention,pool,position in zip(qmaps,tmaps,self.matcher.bq.cross,
                                                 self.matcher.bq.pools,self.matcher.match_positions):
            grid=field_points(params,base.unit_grid(qm.shape[-2],qm.shape[-1],len(params),qm.device))
            src=qm.expand(len(params),-1,-1,-1) if qm.shape[0]==1 else qm
            aligned=F.grid_sample(src.float(),grid,mode='bilinear',padding_mode='zeros',align_corners=False)
            q=aligned.flatten(2).transpose(1,2)
            if max(tm.shape[-2:])>16:tm=F.adaptive_avg_pool2d(tm,(16,16))
            t=tm.flatten(2).transpose(1,2)
            qc=base.unit_grid(aligned.shape[-2],aligned.shape[-1],1,aligned.device).flatten(1,2)
            tc=base.unit_grid(tm.shape[-2],tm.shape[-1],1,tm.device).flatten(1,2)
            summaries.append(pool(attention(q+position(qc),t+position(tc))))
        logits=self.matcher.readout(torch.cat(summaries,dim=1)).squeeze(-1)
        return logits,angle,params


def take(encoded,indices):
    return ([v[indices] for v in encoded[0]],tuple(v[indices] for v in encoded[1]))


def long_range_loss(params,qmask,qdist,tmask,tdist):
    """Symmetric positive-foreground distance; gradients guide distant points.

    G maps output/template coordinates to source/input coordinates. Distances
    are normalized in coordinate units so images keep their native resolution.
    The reverse term also penalizes foreground displaced beyond the output.
    """
    n=len(params);hq,wq=qmask.shape[-2:];ht,wt=tmask.shape[-2:]
    tgrid=base.unit_grid(ht,wt,n,params.device)
    qgrid=base.unit_grid(hq,wq,n,params.device)
    gt=field_points(params,tgrid)
    gq=field_points(params,qgrid,inverse=True)
    def sample_with_outside_penalty(dt,grid):
        sampled=F.grid_sample(dt.float(),grid.float(),mode='bilinear',padding_mode='border',align_corners=False)[:,0]
        return sampled+F.relu(grid.abs()-1).sum(dim=-1)
    td=sample_with_outside_penalty(qdist,gt)
    qd=sample_with_outside_penalty(tdist,gq)
    tw=tmask[:,0].float();qw=qmask[:,0].float()
    tmean=(td*tw).sum((-2,-1))/tw.sum((-2,-1)).clamp_min(1)
    qmean=(qd*qw).sum((-2,-1))/qw.sum((-2,-1)).clamp_min(1)
    return ((tmean+qmean)*.5).mean()


def make_batch(data,items,device):
    paths=[str(data['corpus']/data['rows'][case]['image_path']) for case,_ in items]
    q=torch.stack([torch.from_numpy(base.load_frame(p).copy()) for p in paths],dim=0).to(device).float()[:,None]
    qa=torch.stack([torch.from_numpy(view32(p).copy()) for p in paths],dim=0).to(device).float()[:,None]
    qd=torch.stack([torch.from_numpy(distance(p).copy()) for p in paths],dim=0).to(device)[:,None]
    ids=torch.tensor([ids for _,ids in items],device=device,dtype=torch.long).flatten()
    unique,inv=torch.unique(ids,return_inverse=True)
    return q,qa,qd,ids,unique,inv


def compute(model,data,items,device):
    q,qa,qd,ids,unique,inv=make_batch(data,items,device)
    qm,qangle=model.encode(q,qa)
    tm=model.matcher.encode(data['templates'][ids].float())
    tangle_unique=model.angle.encode(data['angle_views'][unique].float())
    tangle=tuple(v[inv] for v in tangle_unique)
    query=([v.repeat_interleave(base.N_CANDIDATES,dim=0) for v in qm],
           tuple(v.repeat_interleave(base.N_CANDIDATES,dim=0) for v in qangle))
    logits,angle,params=model.score_encoded(query,(tm,tangle))
    logits=logits.float().reshape(len(items),base.N_CANDIDATES)
    targets=torch.zeros_like(logits);targets[:,0]=1.
    ce=F.cross_entropy(logits,torch.zeros(len(items),device=device,dtype=torch.long))
    bce=F.binary_cross_entropy_with_logits(logits,targets)
    radians=torch.tensor([float(data['rows'][i]['angle']) for i,_ in items],device=device)*math.pi/180
    target_angle=torch.stack((radians.cos(),radians.sin()),dim=1)
    angle_loss=F.mse_loss(angle[::base.N_CANDIDATES].float(),target_angle)
    pos=ids[::base.N_CANDIDATES]
    geom=long_range_loss(params[::base.N_CANDIDATES],q,qd,data['templates'][pos].float(),data['template_distances'][pos])
    reg=params[:,2:].float().square().mean()
    return ce,bce,angle_loss,geom,reg


def do_step(model,data,items,opt,scaler,device):
    batches=batching.split_batches(data,items)
    for retry in range(16):
        model.train();opt.zero_grad(set_to_none=True);sums=np.zeros(5)
        for side,chunk in batches:
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                ce,bce,ang,geom,reg=compute(model,data,chunk,device)
                total=ce+.5*bce+ANGLE_WEIGHT*ang+DISTANCE_WEIGHT*geom+FIELD_WEIGHT*reg
            if not torch.isfinite(total):raise ValueError('non-finite loss')
            scaler.scale(total*(len(chunk)/len(items))).backward()
            sums+=np.array([float(x.detach()) for x in (ce,bce,ang,geom,reg)])*len(chunk)/len(items)
        scaler.unscale_(opt)
        norm=torch.nn.utils.clip_grad_norm_(model.parameters(),base.previous.BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError('non-finite gradient')
            old=scaler.get_scale();scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry':retry+1,'old_scale':old}),flush=True);continue
        scaler.step(opt);scaler.update()
        return {'ranking_ce':float(sums[0]),'bce':float(sums[1]),'angle_loss':float(sums[2]),
                'distance_loss':float(sums[3]),'field_unweighted':float(sums[4]),'grad_norm':float(norm),
                'effective_cases':len(items),'parallel_cases_max':max(len(part) for _,part in batches),
                'chunks':[{'side':s,'cases':len(part)} for s,part in batches],'overflow_retries':retry}
    raise RuntimeError('AMP failed to stabilize')


def evaluate(model,data,indices,device,chunk=8,csv_path=None):
    import csv
    model.eval();names=sorted(data['split']['val']);lookup={n:i for i,n in enumerate(names)}
    ids=torch.tensor([data['name_index'][n] for n in names],device=device)
    rows=[]
    with torch.inference_mode():
        tmaps=model.matcher.encode(data['templates'][ids].float())
        tang=model.angle.encode(data['angle_views'][ids].float())
        for count,case in enumerate(indices,1):
            row=data['rows'][int(case)];correct=lookup[row['structure']]
            path=str(data['corpus']/row['image_path'])
            q=base.as_tensor(base.load_frame(path),device);qa=base.as_tensor(view32(path),device)
            query=model.encode(q,qa);scores=[];pos_angle=None;pos_params=None
            for start in range(0,len(names),chunk):
                ix=slice(start,start+chunk);template=([x[ix] for x in tmaps],tuple(x[ix] for x in tang))
                logits,angle,params=model.score_encoded(query,template);scores.append(logits.float().cpu())
                if start<=correct<start+len(logits):
                    pos_angle=angle[correct-start];pos_params=params[correct-start]
            order=np.argsort(-torch.cat(scores).numpy());actual=float(row['angle'])%360
            pred=float(torch.rad2deg(torch.atan2(pos_angle[1],pos_angle[0])))%360
            rows.append({'structure':row['structure'],'source_case':row['source_case'],
                'variant':int(row['variant']),'resolution':int(row['resolution']),'true_angle':actual,
                'positive_field_angle':pred,'angle_error':(pred-actual+180)%360-180,
                'local_control_mean_abs':float(pos_params[2:].tanh().abs().mean()),
                'rank':int(np.flatnonzero(order==correct)[0])+1,'predicted_structure':names[int(order[0])]})
            if count%80==0:print(json.dumps({'eval_cases':count,'total':len(indices)}),flush=True)
    def stat(block):
        if not block:return {'count':0,'top1':0,'top3':0}
        error=np.array([abs(x['angle_error']) for x in block])
        return {'count':len(block),'top1':sum(x['rank']==1 for x in block),'top3':sum(x['rank']<=3 for x in block),
                'positive_rotation_mae_deg':float(error.mean()),'positive_rotation_median_error_deg':float(np.median(error)),
                'positive_rotation_within_10_deg':int((error<=10).sum()),
                'positive_local_control_mean_abs':float(np.mean([x['local_control_mean_abs'] for x in block]))}
    result={'all':stat(rows),'original_exact_45':stat([r for r in rows if r['variant']==0 and abs(r['true_angle']-45)<1e-6]),
            'by_resolution':{str(z):stat([r for r in rows if r['resolution']==z]) for z in (16,24,32,48,64,128)}}
    if csv_path and rows:
        with csv_path.open('w',encoding='utf8',newline='') as stream:
            w=csv.DictWriter(stream,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    return result


def preflight(device):
    torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    # Analytic inverse even for large control coefficients, plus nonlocal
    # point-distance gradient direction and no matcher -> angle gradient.
    p=torch.randn(4,2+base.COUPLINGS*4*base.CONTROL_POINTS,device=device)*.7;p[:,0]+=1
    points=base.unit_grid(17,19,4,device);restored=field_points(p,field_points(p,points),inverse=True)
    err=float((restored-points).abs().max())
    if err>1e-4:raise AssertionError(f'inverse error {err}')
    # A displaced synthetic point must receive a useful long-range gradient.
    qmask=torch.zeros(1,1,32,32,device=device);qmask[0,0,16,24]=1
    tmask=torch.zeros_like(qmask);tmask[0,0,16,7]=1
    qd=torch.from_numpy((distance_transform_edt(qmask[0,0].cpu().numpy()==0)/16).astype(np.float32)).to(device)[None,None]
    td=torch.from_numpy((distance_transform_edt(tmask[0,0].cpu().numpy()==0)/16).astype(np.float32)).to(device)[None,None]
    field=torch.zeros(1,2+base.COUPLINGS*4*base.CONTROL_POINTS,device=device);field[:,0]=1;field.requires_grad_(True)
    distant=long_range_loss(field,qmask,qd,tmask,td)
    g=torch.autograd.grad(distant,field)[0]
    updated=field.detach().clone();updated[:,2:]-=.02*g[:,2:]
    improved=float(long_range_loss(updated,qmask,qd,tmask,td))
    if not improved<float(distant):raise AssertionError(f'long-distance gradient did not improve alignment {float(distant)}->{improved}')
    data=prepare(base.load_metadata(device),device);model=BQTranLongRange().to(device);angle_step=model.init_angle()
    items=batching.sample_queries(data,0);chunks=batching.split_batches(data,items)
    small=next(block[:2] for side,block in chunks if len(block)>=2)
    model.eval();ce,bce,ang,geom,reg=compute(model,data,small,device)
    branch=list(model.angle.parameters());fluid=model.matcher.field_head[-1].weight
    angle_from_match=torch.autograd.grad(ce+.5*bce+DISTANCE_WEIGHT*geom,branch,allow_unused=True,retain_graph=True)
    if any(g is not None and g.abs().max()>1e-10 for g in angle_from_match):raise AssertionError('match leaked into angle branch')
    angle_grads=torch.autograd.grad(ang,branch,allow_unused=True,retain_graph=True)
    if not any(g is not None and g.norm()>0 for g in angle_grads):raise AssertionError('no supervised angle gradient')
    liquid_grad=torch.autograd.grad(geom,fluid,retain_graph=False)[0]
    if not torch.isfinite(liquid_grad).all() or liquid_grad[2:].norm()<=0:
        raise AssertionError('distance did not train local field')
    del ce,bce,ang,geom,reg,angle_grads,angle_from_match,liquid_grad
    opt=torch.optim.AdamW([{'params':model.matcher.parameters(),'lr':base.previous.BQ_LR},
                           {'params':model.angle.parameters(),'lr':ANGLE_LR}],weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    start=time.time();stats=do_step(model,data,items,opt,scaler,device)
    if device.type=='cuda':torch.cuda.synchronize()
    print(json.dumps({'angle_checkpoint_step':angle_step,'inverse_error':err,
       'separated_points_distance_loss_before':float(distant),'separated_points_distance_loss_after':improved,'match_gradient_to_angle':0,
       'geometry_gradient_to_liquid':True,'stats':stats,'peak_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None,
       'seconds':round(time.time()-start,2)}),flush=True)


def train(args):
    device=torch.device(args.device);torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('RUNNING.json','BEST.pt','METRICS.json')):raise FileExistsError('refusing overwrite')
    data=prepare(base.load_metadata(device),device);model=BQTranLongRange().to(device);angle_step=model.init_angle()
    opt=torch.optim.AdamW([{'params':model.matcher.parameters(),'lr':base.previous.BQ_LR},
                           {'params':model.angle.parameters(),'lr':ANGLE_LR}],weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    rng=np.random.default_rng(base.SEED)
    subset=[int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name],size=4,replace=False)]
    config={'architecture':'BQ_TRAN_LONGRANGE','pretraining_only':True,'early_stopping':False,'max_steps':args.max_steps,
            'effective_case_batch':batching.BATCH,'angle_checkpoint':str(ANGLE_CHECKPOINT),'angle_checkpoint_step':angle_step,
            'angle_checkpoint_sha256':hashlib.sha256(ANGLE_CHECKPOINT.read_bytes()).hexdigest(),
            'matcher_from_scratch':True,'angle_trainable_with_supervision':True,'angle_match_gradient_detached':True,
            'angle_lr':ANGLE_LR,'angle_loss_weight':ANGLE_WEIGHT,'local_shift_limit':LOCAL_SHIFT,
            'local_log_scale_limit':LOCAL_LOG_SCALE,'field_regularizer':FIELD_WEIGHT,'distance_loss_weight':DISTANCE_WEIGHT,
            'distance_target':'positive template/input foreground symmetric distance transform with outside penalty',
            'loss':'candidate ranking CE + 0.5 BCE + supervised angle + positive foreground distance + local field regularizer',
            'sampling':'online; 64 structures x4 cases, 1 correct and 7 randomly selected train templates',
            'input':'native foreground square pad minimum 32; separate old aspect32 view for angle branch',
            'lr_schedule_steps':batching.SCHEDULE_STEPS,'lr_warmup_steps':batching.WARMUP,
            'validation':'320 selection cases every 50 steps, all 80 unseen templates',
            'manifest_sha256':hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest()}
    (OUT/'RUNNING.json').write_text(json.dumps(config,indent=2)+'\n',encoding='utf8')
    history=[];bestkey=None;beststep=0;start=time.time();overflows=[]
    for step in range(args.max_steps+1):
        if step%base.previous.EVAL_EVERY==0:
            stats=evaluate(model,data,subset,device,chunk=args.eval_chunk)
            record={'step':step,**stats};history.append(record);print(json.dumps({'selection':record}),flush=True)
            key=(stats['all']['top1'],stats['all']['top3'],-step)
            if bestkey is None or key>bestkey:
                bestkey,beststep=key,step;snapshot={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
                torch.save({'model':snapshot,'step':step,'architecture':'BQ_TRAN_LONGRANGE','selection':record,'config':config},OUT/'BEST.pt')
        if step==args.max_steps:break
        scale=base.previous.lr_at(step,batching.SCHEDULE_STEPS,1.,batching.WARMUP)
        opt.param_groups[0]['lr']=base.previous.BQ_LR*scale;opt.param_groups[1]['lr']=ANGLE_LR*scale
        result=do_step(model,data,batching.sample_queries(data,step),opt,scaler,device)
        if result['overflow_retries']:overflows.append({'step':step,'retries':result['overflow_retries']})
        if (step+1)%10==0:print(json.dumps({'train_step':step+1,**result,'seconds':round(time.time()-start,1)}),flush=True)
    snapshot={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
    torch.save({'model':snapshot,'step':step,'architecture':'BQ_TRAN_LONGRANGE','config':config},OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location=device,weights_only=False)['model'])
    val=evaluate(model,data,base.previous.select_indices(data,'val'),device,chunk=args.eval_chunk,csv_path=OUT/'VAL_PREDICTIONS.csv')
    report={**config,'steps_completed':step,'best_step':beststep,'selection_history':history,'val':val,
            'amp_overflows':overflows,'elapsed_seconds':time.time()-start}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink();print('BQ_TRAN_LONGRANGE_COMPLETE',flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--device',default='cuda');p.add_argument('--max-steps',type=int,default=400)
    p.add_argument('--eval-chunk',type=int,default=8);p.add_argument('--preflight',action='store_true');args=p.parse_args()
    if args.preflight:preflight(torch.device(args.device))
    else:train(args)


if __name__=='__main__':main()
