#!/usr/bin/env python3
"""Standalone template-conditioned BQ_TRAN image reconstruction pretraining.

No classifier, matching score, pretrained angle branch, or angle labels.
Predict one invertible field and use it to resample the native input directly
onto the centered 32x32 template canvas. Compare positive input/template pairs.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import distance_transform_edt
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_tran as base
import topo_bq_tran_longrange as field
import topo_bq_tran_rank_batch256 as batching
from topo_pm45_aspect_preserved import resize32_aspect

OUT=base.ROOT/'build/topo_vector_calibration_round10/bq_tran_reconstruct'
GEOMETRY_WEIGHT=1.0
FIELD_WEIGHT=1e-5


class ReconstructionField(nn.Module):
    """Previous BQ_TRAN field predictor, isolated from its recognition head."""
    def __init__(self):
        super().__init__()
        source=base.BQTran()
        self.stem=source.bq.stem
        self.stages=source.bq.stages
        self.field_position=source.field_position
        self.field_cross=source.field_cross
        self.field_head=source.field_head

    def encode(self,image):
        x=self.stem(image)
        for stage in self.stages:x=stage(x,None)
        return x

    def tokens(self,feature):
        pooled=F.adaptive_avg_pool2d(feature,(4,4))
        coords=base.unit_grid(4,4,pooled.shape[0],pooled.device).flatten(1,2)
        return pooled.flatten(2).transpose(1,2)+self.field_position(coords)

    def field_parameters(self,query,template,*,return_attention=False):
        q=self.tokens(self.encode(query));t=self.tokens(self.encode(template))
        output,weights=self.field_cross(q,t,t,need_weights=return_attention)
        params=self.field_head(torch.cat((q,output),dim=-1).flatten(1))
        return (params,weights) if return_attention else params

    def forward(self,query,template):
        params=self.field_parameters(query,template)
        grid=field.field_points(params,base.unit_grid(32,32,len(params),query.device))
        output=F.grid_sample(query.float(),grid,mode='bilinear',padding_mode='zeros',align_corners=False)
        return output,params


def prepare(data,device):
    masks=data['templates'].cpu().numpy()[:,0]
    target=np.stack([resize32_aspect(mask) for mask in masks]).astype(np.uint8)
    dt=np.stack([distance_transform_edt(mask==0)/16. for mask in target]).astype(np.float32)
    data['target_masks']=torch.from_numpy(target[:,None]).to(device)
    data['target_distances']=torch.from_numpy(dt[:,None]).to(device)
    return data


def sample_queries(data,step):
    """Use the same 64-structure x 4-case sampling; only positive template."""
    rng=np.random.default_rng([base.SEED,step])
    names=data['split']['train'];chosen=rng.choice(names,size=64,replace=False)
    return [(int(i),[data['name_index'][str(name)]]) for name in chosen
            for i in rng.choice(data['groups'][str(name)],size=4,replace=False)]


def make_batch(data,items,device):
    paths=[str(data['corpus']/data['rows'][i]['image_path']) for i,_ in items]
    q=torch.stack([torch.from_numpy(base.load_frame(p).copy()) for p in paths]).to(device).float()[:,None]
    qd=torch.stack([torch.from_numpy(field.distance(p).copy()) for p in paths]).to(device)[:,None]
    tids=torch.tensor([ids[0] for _,ids in items],device=device,dtype=torch.long)
    return q,qd,data['target_masks'][tids].float(),data['target_distances'][tids].float()


def reconstruction_scores(output,target):
    pred=output.float().flatten(1);truth=target.float().flatten(1)
    intersection=(pred*truth).sum(1)
    dice=(2*intersection+1e-6)/(pred.sum(1)+truth.sum(1)+1e-6)
    soft_iou=(intersection+1e-6)/(pred.sum(1)+truth.sum(1)-intersection+1e-6)
    binary=pred>=.5; t=truth>=.5
    hard_iou=((binary&t).sum(1).float()+1e-6)/((binary|t).sum(1).float()+1e-6)
    return dice,soft_iou,hard_iou


def losses(model,data,items,device):
    q,qd,t,td=make_batch(data,items,device)
    output,params=model(q,t)
    dice,_,_=reconstruction_scores(output,t)
    geometry=field.long_range_loss(params,q,qd,t,td)
    reg=params[:,2:].float().square().mean()
    return 1-dice.mean(),geometry,reg


def do_step(model,data,items,opt,scaler,device):
    chunks=batching.split_batches(data,items)
    for retry in range(16):
        model.train();opt.zero_grad(set_to_none=True);values=np.zeros(3)
        for side,chunk in chunks:
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                pixel,geom,reg=losses(model,data,chunk,device)
                total=pixel+GEOMETRY_WEIGHT*geom+FIELD_WEIGHT*reg
            if not torch.isfinite(total):raise ValueError('non-finite reconstruction loss')
            scaler.scale(total*(len(chunk)/len(items))).backward()
            values+=np.array([float(x.detach()) for x in (pixel,geom,reg)])*len(chunk)/len(items)
        scaler.unscale_(opt)
        norm=torch.nn.utils.clip_grad_norm_(model.parameters(),base.previous.BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError('non-finite gradient')
            old=scaler.get_scale();scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry':retry+1,'old_scale':old}),flush=True);continue
        scaler.step(opt);scaler.update()
        return {'dice_loss':float(values[0]),'symmetric_distance':float(values[1]),'field_unweighted':float(values[2]),
                'gradient_norm':float(norm),'cases':len(items),'parallel_cases_max':max(len(z) for _,z in chunks),
                'chunks':[{'side':s,'cases':len(z)} for s,z in chunks],'overflow_retries':retry}
    raise RuntimeError('AMP failed to stabilize')


def geometry_per_case(params,q,qd,t,td):
    """Same symmetric distance as training, reported for individual cases."""
    n=len(params);gt=field.field_points(params,base.unit_grid(32,32,n,params.device))
    gq=field.field_points(params,base.unit_grid(q.shape[-2],q.shape[-1],n,params.device),inverse=True)
    def sample(dt,g):
        return F.grid_sample(dt.float(),g.float(),mode='bilinear',padding_mode='border',align_corners=False)[:,0]+F.relu(g.abs()-1).sum(-1)
    tw=t[:,0].float();qw=q[:,0].float()
    a=(sample(qd,gt)*tw).sum((-2,-1))/tw.sum((-2,-1)).clamp_min(1)
    b=(sample(td,gq)*qw).sum((-2,-1))/qw.sum((-2,-1)).clamp_min(1)
    outside=(((gq.abs()>1).any(-1)).float()*qw).sum((-2,-1))/qw.sum((-2,-1)).clamp_min(1)
    return .5*(a+b),outside


def evaluate(model,data,indices,device,csv_path=None,preview_path=None):
    """Correct template only: evaluate reconstruction, not identification."""
    model.eval();items=[(int(i),[data['name_index'][data['rows'][int(i)]['structure']]]) for i in indices]
    chunks=batching.split_batches(data,items);rows=[];previews=[];done=0
    preview_ids=set()
    if preview_path:
        for z in (16,24,32,48,64,128):
            for a in (0.,45.):
                choices=[int(i) for i in indices if int(data['rows'][int(i)]['resolution'])==z
                         and int(data['rows'][int(i)]['variant'])==0
                         and abs(float(data['rows'][int(i)]['angle'])-a)<1e-6]
                if choices:preview_ids.add(choices[0])
    with torch.inference_mode():
        for side,chunk in chunks:
            q,qd,t,td=make_batch(data,chunk,device)
            output,params=model(q,t)
            identity=F.grid_sample(q,base.unit_grid(32,32,len(chunk),device),mode='bilinear',padding_mode='zeros',align_corners=False)
            dice,soft,hard=reconstruction_scores(output,t)
            base_dice,base_soft,base_hard=reconstruction_scores(identity,t)
            geom,outside=geometry_per_case(params,q,qd,t,td)
            control=params[:,2:].tanh().abs().mean(1)
            for j,(case,_) in enumerate(chunk):
                meta=data['rows'][case];p=params[j]
                rows.append({'structure':meta['structure'],'source_case':meta['source_case'],
                    'variant':int(meta['variant']),'resolution':int(meta['resolution']),'group':int(meta['group']),
                    'true_angle':float(meta['angle'])%360,'soft_dice':float(dice[j]),'soft_iou':float(soft[j]),
                    'hard_iou':float(hard[j]),'identity_soft_dice':float(base_dice[j]),
                    'identity_soft_iou':float(base_soft[j]),'identity_hard_iou':float(base_hard[j]),
                    'symmetric_distance':float(geom[j]),'foreground_outside_fraction':float(outside[j]),
                    'internal_rotation_deg':float(torch.rad2deg(torch.atan2(p[1],p[0])))%360,
                    'local_control_mean_abs':float(control[j])})
                if preview_path and case in preview_ids:
                    previews.append((meta,identity[j,0].cpu().numpy(),output[j,0].cpu().numpy(),t[j,0].cpu().numpy(),float(hard[j])))
            done+=len(chunk)
            if done//1000 != (done-len(chunk))//1000 or done==len(indices):
                print(json.dumps({'reconstruction_eval_cases':done,'total':len(indices)}),flush=True)
    def stats(block):
        if not block:return {'count':0}
        keys=('soft_dice','soft_iou','hard_iou','identity_soft_dice','identity_soft_iou','identity_hard_iou',
              'symmetric_distance','foreground_outside_fraction','local_control_mean_abs')
        result={'count':len(block)}
        result.update({k+'_mean':float(np.mean([x[k] for x in block])) for k in keys})
        result['hard_iou_median']=float(np.median([x['hard_iou'] for x in block]))
        result['hard_iou_ge_05']=sum(x['hard_iou']>=.5 for x in block)
        result['improved_over_identity']=sum(x['hard_iou']>x['identity_hard_iou'] for x in block)
        result['worse_than_identity']=sum(x['hard_iou']<x['identity_hard_iou'] for x in block)
        return result
    result={'all':stats(rows),'by_resolution':{str(z):stats([r for r in rows if r['resolution']==z]) for z in (16,24,32,48,64,128)},
            'original_exact_0':stats([r for r in rows if r['variant']==0 and abs(r['true_angle'])<1e-6]),
            'original_exact_30':stats([r for r in rows if r['variant']==0 and abs(r['true_angle']-30)<1e-6]),
            'original_exact_45':stats([r for r in rows if r['variant']==0 and abs(r['true_angle']-45)<1e-6]),
            'random_angle_bins':{f'{45*i}-{45*(i+1)}':stats([r for r in rows if r['variant']!=0 and 45*i<=r['true_angle']<45*(i+1)]) for i in range(8)}}
    if csv_path and rows:
        with csv_path.open('w',encoding='utf8',newline='') as stream:
            w=csv.DictWriter(stream,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    if preview_path and previews:
        # One grid: raw square fit, reconstructed output, canonical target.
        chosen=sorted(previews,key=lambda x:(int(x[0]['resolution']),float(x[0]['angle'])));cell=96;hrow=cell+28
        canvas=Image.new('RGB',(cell*3,hrow*len(chosen)),(255,255,255));draw=ImageDraw.Draw(canvas)
        for i,(meta,src,out,tgt,iou) in enumerate(chosen):
            y=i*hrow;draw.text((0,y),f"{meta['structure']} {meta['resolution']}px {float(meta['angle']):.0f}deg IoU={iou:.2f}",fill=(0,0,0))
            for j,im in enumerate((src,out,tgt)):
                pic=Image.fromarray((255-(np.clip(im,0,1)*255).astype(np.uint8)),'L').resize((cell,cell),Image.Resampling.NEAREST)
                canvas.paste(pic.convert('RGB'),(j*cell,y+25))
        canvas.save(preview_path)
    return result


def preflight(device):
    torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    data=prepare(base.load_metadata(device),device);model=ReconstructionField().to(device)
    items=sample_queries(data,0);chunks=batching.split_batches(data,items)
    if len(items)!=256 or max(len(x) for _,x in chunks)<=16:raise AssertionError('bad batch')
    # A 90-degree field rotates an asymmetric input exactly; no oracle angles
    # are used by either training or inference.
    sample=torch.arange(1024,device=device,dtype=torch.float32).reshape(1,1,32,32)
    p=torch.zeros(1,2+base.COUPLINGS*4*base.CONTROL_POINTS,device=device);p[:,1]=1
    warped=F.grid_sample(sample,field.field_points(p,base.unit_grid(32,32,1,device)),align_corners=False)
    expected=torch.rot90(sample,1,(-2,-1));rot_error=float((warped-expected).abs().max())
    if rot_error>1e-4:raise AssertionError(f'90-degree sample mismatch {rot_error}')
    opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    start=time.time();metrics=do_step(model,data,items,opt,scaler,device)
    if device.type=='cuda':torch.cuda.synchronize()
    grad=model.field_head[-1].weight.grad
    if grad is None or not torch.isfinite(grad).all() or grad[:2].norm()<=0 or grad[2:].norm()<=0:
        raise AssertionError('reconstruction did not train both rotation and deformation parameters')
    print(json.dumps({'rotation_90_error':rot_error,'head_rotation_gradient_norm':float(grad[:2].norm()),
        'head_deformation_gradient_norm':float(grad[2:].norm()),'stats':metrics,
        'peak_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None,
        'seconds':round(time.time()-start,2)}),flush=True)


def train(args):
    device=torch.device(args.device);torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('RUNNING.json','BEST.pt','METRICS.json')):raise FileExistsError('refusing overwrite')
    data=prepare(base.load_metadata(device),device);model=ReconstructionField().to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    rng=np.random.default_rng(base.SEED)
    subset=[int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name],size=4,replace=False)]
    train_rng=np.random.default_rng(base.SEED+1)
    train_subset=[int(i) for name in sorted(data['split']['train']) for i in train_rng.choice(data['groups'][name],size=4,replace=False)]
    config={'architecture':getattr(model,'architecture_name','BQ_TRAN_RECONSTRUCTION_FIELD'),'seed':base.SEED,'from_scratch':True,
            'standalone_field_only':True,'pretraining_only':True,'early_stopping':False,
            'max_steps':args.max_steps,'effective_case_batch':batching.BATCH,
            'sampling':'online; 64 training structures x4 cases, positive template only',
            'input':'native foreground crop, square pad minimum 32, no resize before field prediction',
            'target':'corresponding template, aspect-preserving resize and center pad to 32x32',
            'output':'native input resampled directly to 32x32 using one learned invertible coordinate field',
            'extra_angle_head':False,'angle_supervision':False,'field_has_internal_global_rotation':True,
            'loss':'1 - soft Dice + symmetric foreground distance + small local-field penalty',
            'geometry_weight':GEOMETRY_WEIGHT,'field_regularizer_weight':FIELD_WEIGHT,
            'local_shift_limit':field.LOCAL_SHIFT,'local_log_scale_limit':field.LOCAL_LOG_SCALE,
            'model_selection':'mean soft Dice on fixed 320 held-out-structure cases',
            'lr_schedule_steps':batching.SCHEDULE_STEPS,'lr_warmup_steps':batching.WARMUP,
            'manifest_sha256':hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest()}
    config.update(getattr(model,'experiment_config',{}))
    (OUT/'RUNNING.json').write_text(json.dumps(config,indent=2)+'\n',encoding='utf8')
    history=[];bestkey=None;beststep=0;start=time.time();overflows=[]
    for step in range(args.max_steps+1):
        if step%base.previous.EVAL_EVERY==0:
            stats=evaluate(model,data,subset,device);record={'step':step,**stats};history.append(record)
            print(json.dumps({'selection':record}),flush=True)
            key=(stats['all']['soft_dice_mean'],stats['all']['hard_iou_mean'],-step)
            if bestkey is None or key>bestkey:
                bestkey,beststep=key,step;snapshot={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
                torch.save({'model':snapshot,'step':step,'architecture':config['architecture'],'selection':record,'config':config},OUT/'BEST.pt')
        if step==args.max_steps:break
        for group in opt.param_groups:
            group['lr']=base.previous.lr_at(step,batching.SCHEDULE_STEPS,base.previous.BQ_LR,batching.WARMUP)
        result=do_step(model,data,sample_queries(data,step),opt,scaler,device)
        if result['overflow_retries']:overflows.append({'step':step,'retries':result['overflow_retries']})
        if (step+1)%10==0:print(json.dumps({'train_step':step+1,**result,'seconds':round(time.time()-start,1)}),flush=True)
    final={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
    torch.save({'model':final,'step':step,'architecture':config['architecture'],'config':config},OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location=device,weights_only=False)['model'])
    val=evaluate(model,data,base.previous.select_indices(data,'val'),device,csv_path=OUT/'VAL_RECONSTRUCTION.csv',preview_path=OUT/'VAL_EXAMPLES.png')
    train=evaluate(model,data,train_subset,device,csv_path=OUT/'TRAIN_SAMPLE_RECONSTRUCTION.csv')
    result={**config,'steps_completed':step,'best_step':beststep,'selection_history':history,
            'validation':val,'train_sample':train,'amp_overflows':overflows,'elapsed_seconds':time.time()-start,
            'interpretation':'correct template supplied; overlap evaluates reconstruction only, not candidate ranking or a certified representational upper bound'}
    (OUT/'METRICS.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink();print('BQ_TRAN_RECONSTRUCTION_COMPLETE',flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--device',default='cuda');p.add_argument('--max-steps',type=int,default=400)
    p.add_argument('--preflight',action='store_true');args=p.parse_args()
    if args.preflight:preflight(torch.device(args.device))
    else:train(args)


if __name__=='__main__':main()
