#!/usr/bin/env python3
"""Train a template-relevance gate on frozen 0-90 liquid-field features.

One query and each candidate template are compared in four cached orientations.
A shared head produces a relevance score per view; logsumexp combines the four
view scores into one score per template. Cross entropy trains the correct
template against seven online-sampled negatives. No image sampling, pixel Dice,
angle label, BQ matcher, or gradient into the liquid module is used by the gate.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_tran_reconstruct as reconstruction
import topo_bq_tran_rank_batch256 as protocol


base=reconstruction.base
ROOT=base.ROOT/'build/topo_vector_calibration_round10'
FIELD=ROOT/'bq_tran_reconstruct_quadrant_equal_data/BEST.pt'
PREVIOUS_PREDICTIONS=ROOT/'bq_quadrant_pixel_overlap/VAL_PREDICTIONS.csv'
OUT=ROOT/'bq_quadrant_template_gate'
SEED=base.SEED
KS=(1,2,4,8,16,32,64,80)


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(module):return {k:v.detach().cpu().clone() for k,v in module.state_dict().items()}


class FrozenTemplateGate(nn.Module):
    """The gate provides template ranking, independent of alignment selection."""
    def __init__(self):
        super().__init__()
        self.field=reconstruction.ReconstructionField()
        payload=torch.load(FIELD,map_location='cpu',weights_only=False)
        self.field.load_state_dict(payload['model'],strict=True)
        self.field.requires_grad_(False)
        self.head=nn.Sequential(nn.Linear(192,64),nn.SiLU(),nn.Linear(64,1))
        self.register_buffer('template_tokens',torch.empty(0),persistent=False)
        self.field.eval()

    def train(self,mode=True):
        super().train(mode);self.field.eval();return self

    @torch.no_grad()
    def cache_templates(self,templates):
        tokens=[];self.field.eval()
        for k in range(4):
            rotated=torch.rot90(templates.float(),k,(-2,-1))
            tokens.append(torch.cat([self.field.tokens(self.field.encode(rotated[i:i+64]))
                                     for i in range(0,len(rotated),64)]))
        self.template_tokens=torch.stack(tokens,dim=1)

    @torch.no_grad()
    def encode_query(self,q):
        with torch.autocast(device_type=q.device.type,enabled=False):
            return self.field.tokens(self.field.encode(q.float()))

    @torch.no_grad()
    def pair_hidden(self,qtokens,ids):
        b,k=ids.shape
        if len(qtokens)!=b or self.template_tokens.numel()==0:raise ValueError('cache or batch mismatch')
        with torch.autocast(device_type=qtokens.device.type,enabled=False):
            t=self.template_tokens[ids].reshape(b*k*4,16,128)
            q=qtokens[:,None,None].expand(b,k,4,16,128).reshape(b*k*4,16,128)
            attention,_=self.field.field_cross(q,t,t,need_weights=False)
            h=self.field.field_head[1](self.field.field_head[0](torch.cat((q,attention),dim=-1).flatten(1)))
        return h.reshape(b,k,4,192)

    def score_hidden(self,hidden):
        logits=self.head(hidden).squeeze(-1).float()
        return torch.logsumexp(logits,dim=-1)-math.log(4.)

    def score(self,q,ids):
        return self.score_hidden(self.pair_hidden(self.encode_query(q),ids))


def grouped(data,items,microbatch):
    return [part[i:i+microbatch] for _,part in protocol.split_batches(data,items)
            for i in range(0,len(part),microbatch)]


def get_batch(data,items,device):
    q=torch.cat([base.get_query(data,index,device) for index,_ in items],dim=0)
    ids=torch.tensor([pair for _,pair in items],device=device,dtype=torch.long)
    return q,ids


def train_step(model,data,items,opt,scaler,device,microbatch):
    chunks=grouped(data,items,microbatch)
    for retry in range(16):
        model.train();opt.zero_grad(set_to_none=True);ce_sum=0.;correct=0
        for part in chunks:
            q,ids=get_batch(data,part,device)
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                logits=model.score(q,ids)
                loss=F.cross_entropy(logits.float(),torch.zeros(len(q),device=device,dtype=torch.long))
            if not torch.isfinite(loss):raise ValueError('non-finite gate loss')
            scaler.scale(loss*(len(part)/len(items))).backward()
            ce_sum+=float(loss.detach())*len(part)/len(items)
            correct+=int((logits.argmax(1)==0).sum())
        scaler.unscale_(opt)
        norm=torch.nn.utils.clip_grad_norm_(model.head.parameters(),base.previous.BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError('non-finite gate gradient')
            old=scaler.get_scale();scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry':retry+1,'old_scale':old}),flush=True);continue
        scaler.step(opt);scaler.update()
        return {'cross_entropy':ce_sum,'train_top1_of_8':correct/len(items),'grad_norm':float(norm),
                'cases':len(items),'parallel_cases_max':max(map(len,chunks)),'overflow_retries':retry}
    raise RuntimeError('AMP failed to stabilize')


def row_key(r):return (r['structure'],r['source_case'],str(r['variant']),str(r['resolution']))


def prior_predictions():
    if not PREVIOUS_PREDICTIONS.exists():return {}
    with PREVIOUS_PREDICTIONS.open(encoding='utf8',newline='') as f:
        return {row_key(r):r for r in csv.DictReader(f)}


def stats(rows):
    def block(part):
        if not part:return {'count':0}
        n=len(part);ranks=np.array([r['rank'] for r in part]);valid=[r for r in part if r['previous_rank']>0]
        return {'count':n,'mean_reciprocal_rank':float(np.mean(1/ranks)),
                'recall_at_k':{str(k):int((ranks<=k).sum()) for k in KS},
                'old_correct':sum(r['previous_rank']==1 for r in valid),
                'old_correct_excluded_at_k':{str(k):sum(r['previous_rank']==1 and r['rank']>k for r in valid) for k in KS}}
    return {'all':block(rows),'original_exact_45':block([r for r in rows if r['variant']==0 and abs(r['true_angle']-45)<1e-6]),
            'random_angle_bins':{f'{a}-{a+45}':block([r for r in rows if r['variant']!=0 and a<=r['true_angle']<a+45]) for a in range(0,360,45)},
            'by_resolution':{str(s):block([r for r in rows if r['resolution']==s]) for s in (16,24,32,48,64,128)}}


def evaluate(model,data,indices,device,query_batch=16,template_chunk=20,csv_path=None):
    model.eval();names=sorted(data['split']['val']);lookup={name:i for i,name in enumerate(names)}
    candidate=torch.tensor([data['name_index'][name] for name in names],device=device)
    items=[(int(i),[data['name_index'][data['rows'][int(i)]['structure']]]) for i in indices]
    prior=prior_predictions();rows=[];started=time.monotonic()
    with torch.inference_mode():
        for _,whole in protocol.split_batches(data,items):
            for offset in range(0,len(whole),query_batch):
                part=whole[offset:offset+query_batch]
                q=torch.cat([base.get_query(data,index,device) for index,_ in part]);qt=model.encode_query(q);scores=[]
                for start in range(0,len(candidate),template_chunk):
                    ids=candidate[start:start+template_chunk].view(1,-1).expand(len(q),-1)
                    scores.append(model.score_hidden(model.pair_hidden(qt,ids)).float())
                scores=torch.cat(scores,1).cpu().numpy()
                for j,(index,_) in enumerate(part):
                    raw=data['rows'][index];order=np.argsort(-scores[j]);correct=lookup[raw['structure']]
                    old=prior.get(row_key(raw),{})
                    rows.append({'structure':raw['structure'],'source_case':raw['source_case'],
                        'variant':int(raw['variant']),'resolution':int(raw['resolution']),
                        'true_angle':float(raw['angle'])%360,'rank':int(np.flatnonzero(order==correct)[0])+1,
                        'predicted_structure':names[int(order[0])],'previous_rank':int(old.get('rank',0))})
                done=len(rows)
                if done//1000!=(done-len(part))//1000 or done==len(indices):
                    print(json.dumps({'eval_cases':done,'total':len(indices),'seconds':round(time.monotonic()-started,1)}),flush=True)
    if csv_path and rows:
        with csv_path.open('w',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    return stats(rows)


def preflight(device,microbatch):
    torch.set_num_threads(1);base.previous.seed_everything(SEED)
    data=reconstruction.prepare(base.load_metadata(device),device)
    model=FrozenTemplateGate().to(device);model.cache_templates(data['target_masks']);model.eval()
    items=protocol.sample_queries(data,0);part=next(c for c in grouped(data,items,microbatch) if len(c)>1)
    q,ids=get_batch(data,part,device)
    with torch.inference_mode():
        batched=model.score(q,ids)
        individual=torch.cat([model.score(q[i:i+1],ids[i:i+1]) for i in range(len(q))])
        batch_error=float((batched-individual).abs().max())
        hidden=model.pair_hidden(model.encode_query(q),ids)
        permutation=torch.tensor([2,0,3,1],device=device)
        permutation_error=float((model.score_hidden(hidden)-model.score_hidden(hidden[:,:,permutation])).abs().max())
        # Compare cached tokens for each of the four views to fresh encoding.
        sample=ids[0,:1];t=data['target_masks'][sample].float()
        token_error=max(float((model.template_tokens[sample,k]-model.field.tokens(model.field.encode(torch.rot90(t,k,(-2,-1))))).abs().max()) for k in range(4))
    if batch_error>1e-3 or permutation_error>1e-6 or token_error>1e-3:
        raise AssertionError(f'preflight parity failed: {batch_error=} {permutation_error=} {token_error=}')
    before=snapshot(model.field)
    opt=torch.optim.AdamW(model.head.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    started=time.monotonic();result=train_step(model,data,items,opt,scaler,device,microbatch)
    after=model.field.state_dict()
    if any(not torch.equal(v,after[k].cpu()) for k,v in before.items()):raise AssertionError('field weights changed')
    if any(p.grad is not None for p in model.field.parameters()):raise AssertionError('field received gradients')
    grad=model.head[0].weight.grad
    if grad is None or not torch.isfinite(grad).all() or float(grad.norm())<=0:raise AssertionError('head received no gradient')
    print(json.dumps({'preflight':'passed','field_unchanged':True,'head_gradient':float(grad.norm()),
        'batch_score_max_abs_error':batch_error,'view_permutation_error':permutation_error,'cache_token_max_abs_error':token_error,
        'score_shape':list(batched.shape),'step_seconds':round(time.monotonic()-started,2),
        'peak_gpu_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None,
        'train_step':result}),flush=True)


def checkpoint(model,opt,scaler,step,history,bestkey,beststep,overflows,config,start):
    dest=OUT/'CHECKPOINT.pt';tmp=dest.with_suffix('.tmp')
    torch.save({'model':snapshot(model),'optimizer':opt.state_dict(),'scaler':scaler.state_dict(),
        'step':step,'history':history,'bestkey':bestkey,'beststep':beststep,'overflows':overflows,
        'config':config,'elapsed_seconds':time.monotonic()-start,'torch_rng':torch.get_rng_state(),
        'cuda_rng':torch.cuda.get_rng_state_all() if torch.cuda.is_available() else None,
        'numpy_rng':np.random.get_state(),'python_rng':random.getstate()},tmp)
    tmp.replace(dest)


def train(args):
    device=torch.device(args.device);torch.set_num_threads(1);base.previous.seed_everything(SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if not args.resume and any((OUT/n).exists() for n in ('RUNNING.json','CHECKPOINT.pt','BEST.pt','METRICS.json')):raise FileExistsError('experiment exists')
    if args.resume and not (OUT/'CHECKPOINT.pt').exists():raise FileNotFoundError('checkpoint missing')
    if args.resume and (OUT/'METRICS.json').exists():raise FileExistsError('experiment already complete')
    data=reconstruction.prepare(base.load_metadata(device),device)
    model=FrozenTemplateGate().to(device);model.cache_templates(data['target_masks'])
    opt=torch.optim.AdamW(model.head.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    rng=np.random.default_rng(SEED)
    subset=[int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name],size=4,replace=False)]
    config={'architecture':'FROZEN_LIQUID_TEMPLATE_RELEVANCE_GATE','field_checkpoint':str(FIELD),'field_sha256':sha(FIELD),
            'field_frozen':True,'gate_input':'192-dimensional frozen field hidden features per query/template/view',
            'views':[0,90,180,270],'view_fusion':'shared scalar head followed by equal-prior logsumexp across four views',
            'gate_target':'template identity ranking, not angle selection','head':'192 -> 64 -> 1 with SiLU',
            'training_loss':'cross entropy across 1 correct + 7 online-sampled negatives',
            'sampling':'64 training structures x4 cases; 7 randomly selected negative training structures per case',
            'pretraining_only':True,'from_scratch_gate':True,'max_steps':args.max_steps,'effective_batch_cases':protocol.BATCH,
            'microbatch_cases':args.microbatch,'seed':SEED,'warmup_steps':protocol.WARMUP,'schedule_steps':protocol.SCHEDULE_STEPS,
            'evaluation':'all 80 unseen templates per case; top-K recall of correct template and previous correct predictions excluded',
            'selection':'mean reciprocal rank on fixed 320 validation cases',
            'validation_reused_for_development':True,'manifest_sha256':sha(data['corpus']/'manifest.tsv')}
    history=[];bestkey=None;beststep=0;overflows=[];first=0;prior=0.;selected_resume=False
    if args.resume:
        saved=torch.load(OUT/'CHECKPOINT.pt',map_location='cpu',weights_only=False)
        for k in ('field_sha256','max_steps','microbatch_cases','manifest_sha256'):
            if saved['config'][k]!=config[k]:raise ValueError(f'resume config mismatch {k}')
        model.load_state_dict(saved['model'],strict=True);opt.load_state_dict(saved['optimizer']);scaler.load_state_dict(saved['scaler'])
        torch.set_rng_state(saved['torch_rng'])
        if saved['cuda_rng'] is not None:torch.cuda.set_rng_state_all(saved['cuda_rng'])
        np.random.set_state(saved['numpy_rng']);random.setstate(saved['python_rng'])
        history=saved['history'];bestkey=saved['bestkey'];beststep=saved['beststep'];overflows=saved['overflows']
        first=int(saved['step']);prior=float(saved['elapsed_seconds']);selected_resume=bool(history and history[-1]['step']==first)
        print(json.dumps({'resume_step':first,'selection_already_done':selected_resume}),flush=True)
    (OUT/'RUNNING.json').write_text(json.dumps(config,indent=2)+'\n',encoding='utf8')
    start=time.monotonic()-prior
    for step in range(first,args.max_steps+1):
        if step%base.previous.EVAL_EVERY==0 and not (step==first and selected_resume):
            selected=evaluate(model,data,subset,device);record={'step':step,**selected};history.append(record)
            print(json.dumps({'selection_step':step,'all':record['all']}),flush=True)
            a=record['all'];key=(a['mean_reciprocal_rank'],a['recall_at_k']['8'],a['recall_at_k']['1'],-step)
            if bestkey is None or key>bestkey:
                bestkey=key;beststep=step
                torch.save({'model':snapshot(model),'step':step,'config':config,'selection':record},OUT/'BEST.pt')
                torch.save({'head':snapshot(model.head),'step':step,'field_sha256':sha(FIELD),'config':config},OUT/'HEAD.pt')
            checkpoint(model,opt,scaler,step,history,bestkey,beststep,overflows,config,start)
        if step==args.max_steps:break
        for group in opt.param_groups:
            group['lr']=base.previous.lr_at(step,protocol.SCHEDULE_STEPS,base.previous.BQ_LR,protocol.WARMUP)
        begin=time.monotonic();result=train_step(model,data,protocol.sample_queries(data,step),opt,scaler,device,args.microbatch)
        if result['overflow_retries']:overflows.append({'step':step+1,'retries':result['overflow_retries']})
        if (step+1)%10==0:checkpoint(model,opt,scaler,step+1,history,bestkey,beststep,overflows,config,start)
        if step==first or (step+1)%10==0:
            print(json.dumps({'train_step':step+1,**result,'step_seconds':round(time.monotonic()-begin,2),
                              'elapsed_seconds':round(time.monotonic()-start,1)}),flush=True)
    torch.save({'model':snapshot(model),'step':args.max_steps,'config':config},OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location=device,weights_only=False)['model'],strict=True)
    val=evaluate(model,data,base.previous.select_indices(data,'val'),device,csv_path=OUT/'VAL_PREDICTIONS.csv')
    report={**config,'steps_completed':args.max_steps,'best_step':beststep,'selection_history':history,
            'validation':val,'amp_overflows':overflows,'elapsed_seconds':time.monotonic()-start}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink()
    print(json.dumps({'complete':True,'steps':args.max_steps,'best_step':beststep,'validation':val['all']}),flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--device',default='cuda');p.add_argument('--max-steps',type=int,default=400)
    p.add_argument('--microbatch',type=int,default=32);p.add_argument('--preflight',action='store_true');p.add_argument('--resume',action='store_true')
    args=p.parse_args()
    if args.max_steps<1 or args.microbatch<1:raise ValueError('invalid arguments')
    if args.preflight:preflight(torch.device(args.device),args.microbatch)
    else:train(args)


if __name__=='__main__':main()
