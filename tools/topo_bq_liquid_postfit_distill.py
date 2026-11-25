#!/usr/bin/env python3
"""Train a field predictor using per-training-pair optimized field targets.

Target refinement is available only for the training pairs, because it uses
their ground-truth templates and angles. The original objective remains intact.
"""
import argparse
import json
import math
import time

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_liquid_postfit_angle as exp
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec

OUT=post.ROOT/'build/topo_vector_calibration_round11/bq_liquid_postfit_field_distill'
SEED=9421
REFINE_STEPS=100
DISTILL_WEIGHT=0.5


def refine(model,data,part,device):
    q,qd,t,td=rec.make_batch(data,part,device)
    angle=torch.tensor([float(data['rows'][i]['angle']) for i,_ in part],device=device)*math.pi/180
    with torch.no_grad(): initial=model.field_parameters(q,t).float()
    params=torch.nn.Parameter(initial.clone()); opt=torch.optim.Adam([params],lr=0.03)
    points=rec.base.unit_grid(32,32,len(part),device)
    def measure(p):
        grid=rec.field.field_points(p,points)
        out=F.grid_sample(q,grid,align_corners=False)
        dice=rec.reconstruction_scores(out,t)[0]
        vec,_=quad.field_orientation(grid)
        target=torch.stack((angle.cos(),angle.sin()),-1)
        err=1-(F.normalize(vec,dim=-1)*target).sum(-1)
        return dice,err,grid
    with torch.no_grad():
        base,baseerr,_=measure(initial);best=base.clone();bestp=initial.clone()
        # Keep the refined field's composed angle at least approximately as
        # plausible as the predictor's field, allowing a few degrees slack.
        errlimit=torch.maximum(baseerr,torch.tensor(1-math.cos(math.radians(10)),device=device))+0.01
    for _ in range(REFINE_STEPS):
        opt.zero_grad();dice,err,grid=measure(params)
        geom=rec.field.long_range_loss(params,q,qd,t,td)
        reg=params[:,2:].square().mean()
        loss=(1-dice).mean()+rec.GEOMETRY_WEIGHT*geom+quad.ANGLE_WEIGHT*err.mean()+rec.FIELD_WEIGHT*reg
        loss.backward();opt.step()
        with torch.no_grad():
            d,e,_=measure(params);take=(d>best)&(e<=errlimit)
            best=torch.where(take,d,best);bestp=torch.where(take[:,None],params,bestp)
    return bestp.detach().cpu(),base.detach().cpu(),best.detach().cpu()


def distill_step(model,data,items,targets,opt,scaler,device):
    chunks=post.batching.split_batches(data,items)
    for retry in range(16):
        model.train();opt.zero_grad(set_to_none=True); totals=np.zeros(3)
        for _,chunk in chunks:
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=True):
                q,qd,t,td=rec.make_batch(data,chunk,device);out,params=model(q,t)
                dice=1-rec.reconstruction_scores(out,t)[0].mean()
                geom=rec.field.long_range_loss(params,q,qd,t,td)
                reg=params[:,2:].float().square().mean()
                angle=torch.tensor([float(data['rows'][i]['angle']) for i,_ in chunk],device=device)*math.pi/180
                angular,_=quad.rotation_loss(params,angle)
                points=rec.base.unit_grid(32,32,len(chunk),device)
                predicted=rec.field.field_points(params,points)
                teacher=rec.field.field_points(targets[[i for i,_ in chunk]].to(device),points)
                distill=F.smooth_l1_loss(predicted,teacher)
                total=dice+rec.GEOMETRY_WEIGHT*geom+rec.FIELD_WEIGHT*reg+quad.ANGLE_WEIGHT*angular+DISTILL_WEIGHT*distill
            if not torch.isfinite(total):raise ValueError('non-finite training loss')
            scaler.scale(total*(len(chunk)/len(items))).backward()
            totals+=np.array([float(dice.detach()),float(geom.detach()),float(distill.detach())])*(len(chunk)/len(items))
        scaler.unscale_(opt);norm=torch.nn.utils.clip_grad_norm_(model.parameters(),rec.base.previous.BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):scaler.update(new_scale=scaler.get_scale()/2);continue
        scaler.step(opt);scaler.update()
        return {'dice_loss':totals[0],'distance':totals[1],'grid_distill':totals[2],
            'gradient_norm':float(norm),'chunks':[len(c) for _,c in chunks]}
    raise RuntimeError('AMP did not stabilize')


def main():
    p=argparse.ArgumentParser();p.add_argument('--preflight',action='store_true');p.add_argument('--max-steps',type=int,default=400)
    args=p.parse_args();torch.set_num_threads(1);device=torch.device('cuda');OUT.mkdir(parents=True,exist_ok=True)
    rec.base.previous.seed_everything(SEED);data=post.load_data(post.FIELD_DATA,device)
    labels=data['split']['train'];buckets=post.field_buckets(data,labels)
    model=exp.new_model(post.OUT/'FIELD_SELECTION_BEST.pt',device).eval()
    all_items=[(i,[data['field_target_index'][data['rows'][i]['template_id']]]) for n in labels for i in data['groups'][n]]
    if args.preflight:
        part=post.batching.split_batches(data,post.field_sample(data,buckets,labels,0,SEED))[0][1]
        start=time.monotonic();target,before,after=refine(model,data,part,device)
        cache=torch.zeros((len(data['rows']),target.shape[1]))
        for j,(i,_) in enumerate(part):cache[i]=target[j]
        opt=torch.optim.AdamW(model.parameters(),lr=post.LR,weight_decay=post.WD)
        stats=distill_step(model,data,part,cache,opt,torch.amp.GradScaler('cuda'),device)
        print(json.dumps({'preflight':'passed','cases':len(part),'seconds':round(time.monotonic()-start,2),
            'baseline':float(before.mean()),'refined':float(after.mean()),'stats':stats}),flush=True);return
    cache_path=OUT/'TRAIN_TARGETS.pt'
    if cache_path.exists():targets=torch.load(cache_path,map_location='cpu',weights_only=False)['params']
    else:
        batches=[]
        for _,group in post.batching.split_batches(data,all_items):
            batches.extend(group[i:i+64] for i in range(0,len(group),64))
        nparams=model.field_head[-1].out_features
        targets=torch.zeros((len(data['rows']),nparams));before=[];after=[];start=time.monotonic()
        for k,part in enumerate(batches):
            p0,b,a=refine(model,data,part,device)
            targets[[i for i,_ in part]]=p0;before.extend(b.tolist());after.extend(a.tolist())
            if (k+1)%20==0:print(json.dumps({'phase':'target_generation','batches':k+1,'total':len(batches),
                'seconds':round(time.monotonic()-start,1),'baseline':float(np.mean(before)),
                'refined':float(np.mean(after))}),flush=True)
        torch.save({'params':targets,'count':len(all_items),'baseline':float(np.mean(before)),
            'refined':float(np.mean(after)),'refine_steps':REFINE_STEPS},cache_path)
    opt=torch.optim.AdamW(model.parameters(),lr=post.LR,weight_decay=post.WD)
    scaler=torch.amp.GradScaler('cuda');path=OUT/'CHECKPOINT.pt'
    step,history,bestkey,beststep,stale=post.load_progress(path,model,opt,scaler,SEED)
    val=post.subset(data,data['split']['val'],16,post.SEED+9)
    train=post.subset(data,labels,4,post.SEED+10);start=time.monotonic()
    while step<=args.max_steps:
        if step%post.EVAL_EVERY==0 and (not history or history[-1]['step']!=step):
            vm=post.field_evaluate(model,data,val,device);tm=post.field_evaluate(model,data,train,device)
            key=(vm['soft_dice_mean'],-vm['angle_mae_deg'],-step)
            history.append({'step':step,'validation':vm,'training':tm})
            print(json.dumps({'phase':'selection','step':step,'validation':vm,'training':tm}),flush=True)
            if bestkey is None or key>tuple(bestkey):
                bestkey=key;beststep=step;stale=0
                torch.save({'model':post.frozen.snapshot(model),'step':step,'metrics':vm},OUT/'BEST.pt')
            else:stale+=1
            post.save(path,model,opt,scaler,step,history,bestkey,beststep,stale,SEED)
        if step==args.max_steps or stale>=post.PATIENCE:break
        stats=distill_step(model,data,post.field_sample(data,buckets,labels,step,SEED),targets,opt,scaler,device)
        step+=1
        if step%20==0:
            post.save(path,model,opt,scaler,step,history,bestkey,beststep,stale,SEED)
            print(json.dumps({'phase':'train','step':step,'seconds':round(time.monotonic()-start,1),'stats':stats}),flush=True)
    (OUT/'SELECTION.json').write_text(json.dumps({'best_step':beststep,'steps_run':step,'history':history,
        'distill_weight':DISTILL_WEIGHT,'teacher_refine_steps':REFINE_STEPS},indent=2),encoding='utf8')
    print(json.dumps({'best_step':beststep,'steps_run':step,'best_key':bestkey}),flush=True)


if __name__=='__main__':main()
