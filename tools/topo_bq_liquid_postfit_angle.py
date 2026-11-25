#!/usr/bin/env python3
"""Continue the existing post-trained field with an explicit rotation loss.

The original composed-field angle loss, reconstruction loss, data, and network
are retained. Selection starts from the 60-symbol checkpoint; the ten held-out
symbols never enter its updates. An all-symbol refit is optional and separate.
"""
import argparse
import json
import math
import time

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec
import topo_bq_tran_quadrant_equal_data as quad

OUT = post.ROOT/'build/topo_vector_calibration_round11/bq_liquid_postfit_explicit_rotation'
RAW_WEIGHT = 0.1
SEED = 8139


def train_step(model, data, items, opt, scaler, device):
    chunks = post.batching.split_batches(data, items)
    for retry in range(16):
        model.train(); opt.zero_grad(set_to_none=True)
        values = np.zeros(5)
        for _, chunk in chunks:
            with torch.autocast(device_type='cuda', dtype=torch.float16, enabled=device.type=='cuda'):
                q, qd, t, td = rec.make_batch(data, chunk, device)
                out, params = model(q, t)
                dice = 1-rec.reconstruction_scores(out, t)[0].mean()
                geom = rec.field.long_range_loss(params, q, qd, t, td)
                reg = params[:, 2:].float().square().mean()
                angle = torch.tensor([float(data['rows'][i]['angle']) for i, _ in chunk],
                    device=device, dtype=torch.float32)*(math.pi/180)
                composed, _ = quad.rotation_loss(params, angle)
                target = torch.stack((angle.cos(), angle.sin()), dim=-1)
                direct = (1-(F.normalize(params[:, :2].float(), dim=-1, eps=1e-8)*target).sum(-1)).mean()
                total = dice+rec.GEOMETRY_WEIGHT*geom+rec.FIELD_WEIGHT*reg+quad.ANGLE_WEIGHT*composed+RAW_WEIGHT*direct
            if not torch.isfinite(total): raise ValueError('non-finite loss')
            scaler.scale(total*(len(chunk)/len(items))).backward()
            values += np.array([float(x.detach()) for x in (dice, geom, reg, composed, direct)])*(len(chunk)/len(items))
        scaler.unscale_(opt)
        norm = torch.nn.utils.clip_grad_norm_(model.parameters(), rec.base.previous.BQ_CLIP, error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled(): raise ValueError('non-finite gradient')
            scaler.update(new_scale=scaler.get_scale()/2); continue
        scaler.step(opt); scaler.update()
        return {'dice_loss': values[0], 'distance': values[1], 'composed_angle_loss': values[3],
            'direct_angle_loss': values[4], 'gradient_norm': float(norm),
            'chunks': [len(c) for _, c in chunks], 'retries': retry}
    raise RuntimeError('AMP failed to stabilize')


def new_model(path, device):
    model=rec.ReconstructionField().to(device)
    model.load_state_dict(torch.load(path,map_location='cpu',weights_only=False)['model'],strict=True)
    return model


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--preflight',action='store_true')
    p.add_argument('--refit',action='store_true')
    p.add_argument('--max-steps',type=int,default=400)
    args=p.parse_args()
    torch.set_num_threads(1); device=torch.device('cuda'); OUT.mkdir(parents=True,exist_ok=True)
    rec.base.previous.seed_everything(SEED)
    data=post.load_data(post.FIELD_DATA,device)
    labels=data['names'] if args.refit else data['split']['train']
    initial=post.OUT/('FIELD_FINAL.pt' if args.refit else 'FIELD_SELECTION_BEST.pt')
    model=new_model(initial,device)
    buckets=post.field_buckets(data,labels)
    opt=torch.optim.AdamW(model.parameters(),lr=post.LR,weight_decay=post.WD)
    scaler=torch.amp.GradScaler('cuda',enabled=True)
    if args.preflight:
        before=post.frozen.snapshot(model); start=time.monotonic()
        stats=train_step(model,data,post.field_sample(data,buckets,labels,0,SEED),opt,scaler,device)
        changed=any(not torch.equal(v,model.state_dict()[k].cpu()) for k,v in before.items())
        if not changed: raise AssertionError('field weights did not change')
        print(json.dumps({'preflight':'passed','seconds':time.monotonic()-start,'stats':stats,
            'peak_gib':torch.cuda.max_memory_allocated()/2**30}),flush=True); return
    stage='refit' if args.refit else 'selection'
    path=OUT/(stage.upper()+'_CHECKPOINT.pt')
    step,history,bestkey,beststep,stale=post.load_progress(path,model,opt,scaler,SEED)
    val=post.subset(data,data['split']['val'],16,post.SEED+9)
    train=post.subset(data,data['split']['train'],4,post.SEED+10)
    started=time.monotonic()
    while step<=args.max_steps:
        if not args.refit and step%post.EVAL_EVERY==0 and (not history or history[-1]['step']!=step):
            vm=post.field_evaluate(model,data,val,device)
            tm=post.field_evaluate(model,data,train,device)
            key=(vm['soft_dice_mean'],-vm['angle_mae_deg'],-step)
            history.append({'step':step,'validation':vm,'training':tm})
            print(json.dumps({'phase':stage,'step':step,'validation':vm,'training':tm}),flush=True)
            if bestkey is None or key>tuple(bestkey):
                bestkey=key;beststep=step;stale=0
                torch.save({'model':post.frozen.snapshot(model),'step':step,'metrics':vm},OUT/'SELECTION_BEST.pt')
            else:stale+=1
            post.save(path,model,opt,scaler,step,history,bestkey,beststep,stale,SEED)
        if step==args.max_steps or (not args.refit and stale>=post.PATIENCE): break
        stats=train_step(model,data,post.field_sample(data,buckets,labels,step,SEED+(100 if args.refit else 0)),opt,scaler,device)
        step+=1
        if step%10==0 or step==args.max_steps:
            post.save(path,model,opt,scaler,step,history,bestkey,beststep,stale,SEED)
            print(json.dumps({'phase':stage+'_train','step':step,'seconds':round(time.monotonic()-started,1),'stats':stats}),flush=True)
    if args.refit:
        torch.save({'model':post.frozen.snapshot(model),'step':step},OUT/'FINAL.pt')
    else:
        (OUT/'SELECTION.json').write_text(json.dumps({'best_step':beststep,'steps_run':step,
            'history':history,'initial':str(initial),'raw_weight':RAW_WEIGHT},indent=2),encoding='utf8')
        print(json.dumps({'best_step':beststep,'steps_run':step,'best_key':bestkey}),flush=True)


if __name__=='__main__': main()
