#!/usr/bin/env python3
"""Pretrain BQ matcher on one frozen template-conditioned image warp.

The 4x4 reconstruction field and the four-rotation confidence selector are
loaded from their completed pretraining checkpoints and stay frozen. A case is
warped once per candidate template, before the trainable BQ feature pyramid.
Training uses the existing 320/80 structure split and online eight-template
CE + 0.5 BCE ranking protocol; no angle or field supervision is introduced.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_tran_reconstruct as reconstruction
import topo_bq_tran_rank_batch256 as protocol
import topo_bq_tran_four_rotations as rotation
from p4_models import BQModel
from p4_train import match_loss


base = reconstruction.base
OUT = base.ROOT/'build/topo_vector_calibration_round10/bq_fourwarp_frozen_pretrain'
FIELD_CHECKPOINT = rotation.WEIGHTS
CONFIDENCE_CHECKPOINT = rotation.OUT/'CONFIDENCE.pt'
SEED = base.SEED
CASES = protocol.BATCH
K = base.N_CANDIDATES


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(model):
    return {name:value.detach().cpu().clone() for name,value in model.state_dict().items()}


class FrozenFourWarp(nn.Module):
    def __init__(self):
        super().__init__()
        self.field = reconstruction.ReconstructionField()
        self.field.load_state_dict(torch.load(FIELD_CHECKPOINT,map_location='cpu',weights_only=False)['model'],strict=True)
        self.confidence = rotation.Confidence()
        self.confidence.load_state_dict(torch.load(CONFIDENCE_CHECKPOINT,map_location='cpu',weights_only=False)['model'],strict=True)
        self.requires_grad_(False)
        self.eval()
        self.register_buffer('template_tokens',torch.empty(0),persistent=False)

    def train(self,mode=True):
        # No parent model.train() call may unfreeze/change the field behavior.
        super().train(False)
        return self

    @torch.no_grad()
    def cache_templates(self,templates):
        self.eval()
        all_tokens=[]
        for k in range(4):
            view=torch.rot90(templates.float(),k,(-2,-1))
            all_tokens.append(torch.cat([self.field.tokens(self.field.encode(view[i:i+64]))
                                         for i in range(0,len(view),64)]))
        self.template_tokens=torch.stack(all_tokens,dim=1)

    @torch.no_grad()
    def query_tokens(self,q):
        with torch.autocast(device_type=q.device.type,enabled=False):
            return self.field.tokens(self.field.encode(q.float()))

    @torch.no_grad()
    def align(self,q,qtokens,ids):
        # ids is [case,candidate]. Its 4 views are evaluated together, and
        # the selected field is applied once to the native input for each pair.
        b,k=ids.shape
        if len(q)!=b or len(qtokens)!=b or self.template_tokens.numel()==0:
            raise ValueError('query/template cache shape mismatch')
        with torch.autocast(device_type=q.device.type,enabled=False):
            tokens=self.template_tokens[ids].reshape(b*k*4,16,128)
            expanded=qtokens[:,None,None].expand(b,k,4,16,128).reshape(b*k*4,16,128)
            attention,_=self.field.field_cross(expanded,tokens,tokens,need_weights=False)
            hidden=self.field.field_head[1](self.field.field_head[0](torch.cat((expanded,attention),dim=-1).flatten(1)))
            selected=self.confidence(hidden).reshape(b*k,4).argmax(dim=1)
            hidden=hidden.reshape(b*k,4,-1)[torch.arange(b*k,device=q.device),selected]
            params=self.field.field_head[2](hidden)
            unit=base.unit_grid(32,32,1,q.device)
            rotations=torch.stack([torch.rot90(unit,-n,(1,2))[0] for n in range(4)])
            grid=reconstruction.field.field_points(params,rotations[selected])
            image=F.grid_sample(q.float().repeat_interleave(k,dim=0),grid,mode='bilinear',
                                padding_mode='zeros',align_corners=False)
        return image,selected.reshape(b,k)


class FrozenWarpMatcher(nn.Module):
    def __init__(self):
        super().__init__()
        self.aligner=FrozenFourWarp()
        # The same BQ shared feature pyramid, four bidirectional cross-attention
        # levels and relation head used by the preceding BQ angle model.
        self.bq=BQModel(use_q=False,strides=(1,2,2,2))
        self.bq.acceptance=nn.Identity()

    def train(self,mode=True):
        super().train(mode)
        self.aligner.eval()
        return self

    def score_pairs(self,q,ids,targets,template_maps=None):
        qtokens=self.aligner.query_tokens(q)
        aligned,selected=self.aligner.align(q,qtokens,ids)
        qmaps=self.bq.encode(aligned,None)
        flat=ids.flatten()
        if template_maps is None:
            unique,inverse=torch.unique(flat,sorted=True,return_inverse=True)
            unique_maps=self.bq.encode(targets[unique].float(),None)
            tmaps=[m[inverse] for m in unique_maps]
        else:
            tmaps=[m[flat] for m in template_maps]
        logits=self.bq.score_maps(qmaps,None,tmaps,None)
        return logits.reshape_as(ids),selected


def get_batch(data,items,device):
    q=torch.cat([base.get_query(data,index,device) for index,_ in items],dim=0)
    ids=torch.tensor([pair for _,pair in items],device=device,dtype=torch.long)
    return q,ids


def grouped_batches(data,items,microbatch):
    # Keep exactly the original native crops; only group equal sizes.
    chunks=protocol.split_batches(data,items)
    return [part[i:i+microbatch] for _,part in chunks for i in range(0,len(part),microbatch)]


def train_step(model,data,items,opt,scaler,device,microbatch):
    batches=grouped_batches(data,items,microbatch)
    for retry in range(16):
        model.train();opt.zero_grad(set_to_none=True)
        ce_total=bce_total=0.
        for batch in batches:
            q,ids=get_batch(data,batch,device)
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                logits,_=model.score_pairs(q,ids,data['target_masks'])
                labels=torch.zeros_like(logits,dtype=torch.float32);labels[:,0]=1.
                ce=F.cross_entropy(logits.float(),torch.zeros(len(q),device=device,dtype=torch.long))
                bce=F.binary_cross_entropy_with_logits(logits.float(),labels)
                loss=ce+.5*bce
            if not torch.isfinite(loss):raise ValueError('nonfinite ranking loss')
            scaler.scale(loss*(len(batch)/len(items))).backward()
            ce_total+=float(ce.detach())*len(batch)/len(items)
            bce_total+=float(bce.detach())*len(batch)/len(items)
        scaler.unscale_(opt)
        norm=torch.nn.utils.clip_grad_norm_(model.bq.parameters(),base.previous.BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError('nonfinite gradient')
            old=scaler.get_scale();scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry':retry+1,'old_scale':old}),flush=True)
            continue
        scaler.step(opt);scaler.update()
        return {'ce':ce_total,'bce':bce_total,'gradient_norm':float(norm),'cases':len(items),
                'microbatches':len(batches),'parallel_cases_max':max(map(len,batches)),'overflow_retries':retry}
    raise RuntimeError('AMP failed to stabilize')


def evaluate(model,data,indices,device,chunk=16,csv_path=None):
    model.eval()
    names=sorted(data['split']['val']);lookup={name:i for i,name in enumerate(names)}
    candidate_ids=torch.tensor([data['name_index'][name] for name in names],device=device)
    results=[]
    with torch.inference_mode():
        templates=model.bq.encode(data['target_masks'].float(),None)
        for n,index in enumerate(indices,1):
            row=data['rows'][int(index)];q=base.get_query(data,int(index),device)
            qt=model.aligner.query_tokens(q);scores=[]
            for start in range(0,len(candidate_ids),chunk):
                ids=candidate_ids[start:start+chunk].view(1,-1)
                aligned,_=model.aligner.align(q,qt,ids)
                qm=model.bq.encode(aligned,None)
                tm=[m[ids.flatten()] for m in templates]
                scores.append(model.bq.score_maps(qm,None,tm,None).float().cpu())
            scores=torch.cat(scores).numpy();order=np.argsort(-scores)
            rank=int(np.flatnonzero(order==lookup[row['structure']])[0])+1
            results.append({'structure':row['structure'],'source_case':row['source_case'],
                'variant':int(row['variant']),'resolution':int(row['resolution']),
                'true_angle':float(row['angle'])%360,'rank':rank,'predicted_structure':names[int(order[0])]})
            if n%160==0 or n==len(indices):
                print(json.dumps({'eval_cases':n,'total':len(indices)}),flush=True)
    def stat(block):
        if not block:return {'count':0,'top1':0,'top3':0}
        return {'count':len(block),'top1':sum(x['rank']==1 for x in block),
                'top3':sum(x['rank']<=3 for x in block)}
    randoms=[r for r in results if r['variant']!=0]
    summary={'all':stat(results),'original_exact_45':stat([r for r in results if r['variant']==0 and abs(r['true_angle']-45)<1e-6]),
             'by_resolution':{str(s):stat([r for r in results if r['resolution']==s]) for s in (16,24,32,48,64,128)},
             'random_angle_bins':{f'{a}-{a+45}':stat([r for r in randoms if a<=r['true_angle']<a+45]) for a in range(0,360,45)}}
    if csv_path and results:
        with csv_path.open('w',encoding='utf8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(results[0]));w.writeheader();w.writerows(results)
    return summary


def preflight(device,microbatch):
    torch.set_num_threads(1);base.previous.seed_everything(SEED)
    data=reconstruction.prepare(base.load_metadata(device),device)
    model=FrozenWarpMatcher().to(device)
    model.aligner.cache_templates(data['target_masks'])
    # Check mathematical equivalence to original per-case ranking objective.
    probe=torch.randn(4,K,device=device)
    old=torch.stack([match_loss(row)[0] for row in probe]).mean()
    labels=torch.zeros_like(probe);labels[:,0]=1
    new=F.cross_entropy(probe,torch.zeros(4,device=device,dtype=torch.long))+.5*F.binary_cross_entropy_with_logits(probe,labels)
    if abs(float(old-new))>1e-6:raise AssertionError('ranking objective mismatch')
    items=protocol.sample_queries(data,0)
    batches=grouped_batches(data,items,microbatch)
    part=next(x for x in batches if len(x)>=2)
    q,ids=get_batch(data,part,device)
    model.eval()
    with torch.inference_mode():
        joint,chosen=model.score_pairs(q,ids,data['target_masks'])
        separate=torch.cat([model.score_pairs(q[i:i+1],ids[i:i+1],data['target_masks'])[0] for i in range(len(q))])
        error=float((joint-separate).abs().max())
        # Compare exactly the same selected single-warp behavior against the
        # previously validated candidate extraction, on positive templates.
        positive=ids[:,:1]
        qt=model.aligner.query_tokens(q)
        warped,selection=model.aligner.align(q,qt,positive)
        target=data['target_masks'][positive.flatten()].float()
        h,d,_,_=rotation.candidates(model.aligner.field,q,target,model.aligner.template_tokens[positive.flatten()])
        predicted=model.aligner.confidence(h).argmax(1)
        actual=reconstruction.reconstruction_scores(warped,target)[0]
        expected=d[torch.arange(len(q),device=device),predicted]
        dice_error=float((actual-expected).abs().max())
    if error>5e-4 or dice_error>1e-5 or not torch.equal(selection.flatten(),predicted):
        raise AssertionError(f'batched/cache parity failure {error=} {dice_error=}')
    model.train();opt=torch.optim.AdamW(model.bq.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    frozen_before=snapshot(model.aligner)
    torch.cuda.reset_peak_memory_stats() if device.type=='cuda' else None
    begin=time.monotonic();stats=train_step(model,data,items,opt,scaler,device,microbatch)
    frozen_after=model.aligner.state_dict()
    if any(not torch.equal(v,frozen_after[k].cpu()) for k,v in frozen_before.items()):raise AssertionError('frozen parameters changed')
    if any(p.grad is not None for p in model.aligner.parameters()):raise AssertionError('frozen module received gradient')
    grad=model.bq.stem[0].weight.grad
    if grad is None or not torch.isfinite(grad).all() or grad.norm()<=0:raise AssertionError('main encoder received no gradient')
    print(json.dumps({'preflight':'passed','batch_cases':len(items),'microbatch':microbatch,
        'batch_score_max_error':error,'single_warp_dice_max_error':dice_error,
        'confidence_choices_match':True,'frozen_unchanged':True,'main_stem_gradient_norm':float(grad.norm()),
        'peak_gpu_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None,
        'step_seconds':round(time.monotonic()-begin,2),'stats':stats}),flush=True)


def checkpoint(model,opt,scaler,step,config,history,bestkey,beststep,overflows,start):
    path=OUT/'CHECKPOINT.pt';tmp=path.with_suffix('.tmp')
    torch.save({'model':snapshot(model),'optimizer':opt.state_dict(),'scaler':scaler.state_dict(),
                'step':step,'config':config,'history':history,'bestkey':bestkey,'beststep':beststep,
                'overflows':overflows,'elapsed_seconds':time.monotonic()-start,
                'torch_rng':torch.get_rng_state(),'cuda_rng':torch.cuda.get_rng_state_all() if torch.cuda.is_available() else None,
                'numpy_rng':np.random.get_state(),'python_rng':random.getstate()},tmp)
    tmp.replace(path)


def train(args):
    device=torch.device(args.device);torch.set_num_threads(1);base.previous.seed_everything(SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if not args.resume and any((OUT/n).exists() for n in ('RUNNING.json','CHECKPOINT.pt','BEST.pt','METRICS.json')):
        raise FileExistsError('refusing to overwrite existing experiment')
    if args.resume and not (OUT/'CHECKPOINT.pt').exists():raise FileNotFoundError('no checkpoint to resume')
    if args.resume and (OUT/'METRICS.json').exists():raise FileExistsError('experiment already completed')
    data=reconstruction.prepare(base.load_metadata(device),device)
    model=FrozenWarpMatcher().to(device);model.aligner.cache_templates(data['target_masks'])
    opt=torch.optim.AdamW(model.bq.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    rng=np.random.default_rng(SEED)
    subset=[int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name],size=4,replace=False)]
    config={'architecture':'BQ_4ROTATION_FROZEN_WARP_THEN_BQ','seed':SEED,'pretraining_only':True,
            'main_from_scratch':True,'field_frozen':True,'confidence_frozen':True,
            'field_checkpoint':str(FIELD_CHECKPOINT),'field_checkpoint_sha256':sha(FIELD_CHECKPOINT),
            'confidence_checkpoint':str(CONFIDENCE_CHECKPOINT),'confidence_checkpoint_sha256':sha(CONFIDENCE_CHECKPOINT),
            'max_steps':args.max_steps,'effective_batch_cases':CASES,'candidates_per_case':K,
            'microbatch_cases':args.microbatch,'early_stopping':False,
            'sampling':'online; 64 training structures x4 cases; correct plus 7 randomly sampled other training templates',
            'loss':'8-candidate CE + 0.5 BCE; no angle or warp loss',
            'main':'BQ shared CNN, four bidirectional cross-attention levels and relation head',
            'alignment':'four cached right-angle template views; confidence selects one field; one native-image sample per pair, then BQ feature extraction',
            'field_amp':'disabled to preserve frozen confidence behavior',
            'schedule_steps':protocol.SCHEDULE_STEPS,'warmup_steps':protocol.WARMUP,
            'selection':'320 held-out-structure cases, all 80 templates, every 50 steps',
            'manifest_sha256':sha(data['corpus']/'manifest.tsv')}
    history=[];bestkey=None;beststep=0;overflows=[];first=0;prior=0.;selected_at_resume=False
    if args.resume:
        saved=torch.load(OUT/'CHECKPOINT.pt',map_location='cpu',weights_only=False)
        for k in ('architecture','field_checkpoint_sha256','confidence_checkpoint_sha256','max_steps','microbatch_cases','manifest_sha256'):
            if saved['config'][k]!=config[k]:raise ValueError(f'checkpoint config differs: {k}')
        model.load_state_dict(saved['model'],strict=True);opt.load_state_dict(saved['optimizer']);scaler.load_state_dict(saved['scaler'])
        torch.set_rng_state(saved['torch_rng'])
        if saved['cuda_rng'] is not None:torch.cuda.set_rng_state_all(saved['cuda_rng'])
        np.random.set_state(saved['numpy_rng']);random.setstate(saved['python_rng'])
        history=saved['history'];bestkey=saved['bestkey'];beststep=saved['beststep'];overflows=saved['overflows']
        first=int(saved['step']);prior=float(saved['elapsed_seconds']);selected_at_resume=bool(history and history[-1]['step']==first)
        print(json.dumps({'resume_step':first,'selection_already_done':selected_at_resume}),flush=True)
    (OUT/'RUNNING.json').write_text(json.dumps(config,indent=2)+'\n',encoding='utf8')
    start=time.monotonic()-prior
    for step in range(first,args.max_steps+1):
        if step%base.previous.EVAL_EVERY==0 and not (step==first and selected_at_resume):
            selected=evaluate(model,data,subset,device,chunk=args.eval_chunk)
            record={'step':step,**selected};history.append(record)
            print(json.dumps({'selection_step':step,'all':record['all'],'original_exact_45':record['original_exact_45']}),flush=True)
            key=(record['all']['top1'],record['all']['top3'],-step)
            if bestkey is None or key>bestkey:
                bestkey=key;beststep=step
                torch.save({'model':snapshot(model),'step':step,'config':config,'selection':record},OUT/'BEST.pt')
            checkpoint(model,opt,scaler,step,config,history,bestkey,beststep,overflows,start)
        if step==args.max_steps:break
        for group in opt.param_groups:
            group['lr']=base.previous.lr_at(step,protocol.SCHEDULE_STEPS,base.previous.BQ_LR,protocol.WARMUP)
        begin=time.monotonic()
        result=train_step(model,data,protocol.sample_queries(data,step),opt,scaler,device,args.microbatch)
        if result['overflow_retries']:overflows.append({'step':step+1,'retries':result['overflow_retries']})
        if (step+1)%10==0:
            checkpoint(model,opt,scaler,step+1,config,history,bestkey,beststep,overflows,start)
        if step==first or (step+1)%10==0:
            print(json.dumps({'train_step':step+1,**result,'step_seconds':round(time.monotonic()-begin,2),
                              'elapsed_seconds':round(time.monotonic()-start,1)}),flush=True)
    torch.save({'model':snapshot(model),'step':args.max_steps,'config':config},OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location=device,weights_only=False)['model'],strict=True)
    val=evaluate(model,data,base.previous.select_indices(data,'val'),device,chunk=args.eval_chunk,csv_path=OUT/'VAL_PREDICTIONS.csv')
    report={**config,'steps_completed':args.max_steps,'best_step':beststep,'selection_history':history,
            'validation':val,'amp_overflows':overflows,'elapsed_seconds':time.monotonic()-start}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink()
    print(json.dumps({'complete':True,'steps':args.max_steps,'best_step':beststep,'validation':val['all']}),flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--device',default='cuda');parser.add_argument('--max-steps',type=int,default=400)
    parser.add_argument('--microbatch',type=int,default=4);parser.add_argument('--eval-chunk',type=int,default=16)
    parser.add_argument('--resume',action='store_true');parser.add_argument('--preflight',action='store_true')
    args=parser.parse_args()
    if args.microbatch<1 or args.max_steps<1:raise ValueError('invalid batch or step count')
    if args.preflight:preflight(torch.device(args.device),args.microbatch)
    else:train(args)


if __name__=='__main__':main()
