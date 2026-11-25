#!/usr/bin/env python3
"""Read an input-conditioned token from the frozen liquid cross-attention."""
from __future__ import annotations

import argparse
import json
import random
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_frozen_template_gate as previous


base=previous.base
protocol=previous.protocol
reconstruction=previous.reconstruction
OUT=previous.ROOT/'bq_quadrant_attention_token_gate'
SEED=previous.SEED


class JointHead(nn.Module):
    def __init__(self):
        super().__init__()
        self.pool=nn.Linear(128,1,bias=False)
        self.token_offset=nn.Parameter(torch.zeros(1,1,128))
        self.view=nn.Sequential(nn.Linear(256,64),nn.SiLU())
        self.fusion=nn.Sequential(nn.Linear(4*64,64),nn.SiLU(),nn.Linear(64,1))

    def query_token(self,qtokens):
        weights=self.pool(qtokens).softmax(dim=1)
        return (weights*qtokens).sum(dim=1,keepdim=True)+self.token_offset

    def logits(self,hidden):
        if hidden.shape[-2:]!=(4,256):raise ValueError('expected four 256-dimensional token features')
        projected=self.view(hidden)
        return self.fusion(projected.flatten(-2)).squeeze(-1)

    def forward(self,hidden):
        return torch.sigmoid(self.logits(hidden))


class JointTemplateGate(previous.FrozenTemplateGate):
    def __init__(self):
        super().__init__()
        self.head=JointHead()

    def score_hidden(self,hidden):
        # Logits are used for stable BCE training and equivalent ranking.
        return self.head.logits(hidden).float()

    def pair_hidden(self,qtokens,ids):
        b,k=ids.shape
        if len(qtokens)!=b or self.template_tokens.numel()==0:raise ValueError('cache or batch mismatch')
        with torch.autocast(device_type=qtokens.device.type,enabled=False):
            # MHA outputs for different queries are independent. Computing just
            # the appended query is exactly equivalent to computing all 17 and
            # selecting the new token; it leaves the field's 16 outputs intact.
            token=self.head.query_token(qtokens.float())
            query=token[:,None,None].expand(b,k,4,1,128).reshape(b*k*4,1,128)
            template=self.template_tokens[ids].reshape(b*k*4,16,128)
            result,_=self.field.field_cross(query,template,template,need_weights=False)
            return torch.cat((query,result),dim=-1).reshape(b,k,4,256)

    def confidence(self,q,ids):
        return self.head(self.pair_hidden(self.encode_query(q),ids)).float()


def train_step(model,data,items,opt,scaler,device,microbatch):
    chunks=previous.grouped(data,items,microbatch)
    for retry in range(16):
        model.train();opt.zero_grad(set_to_none=True);loss_sum=0.;correct=0
        for part in chunks:
            q,ids=previous.get_batch(data,part,device)
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                logits=model.score(q,ids)
                labels=torch.zeros_like(logits,dtype=torch.float32);labels[:,0]=1.
                loss=F.binary_cross_entropy_with_logits(logits.float(),labels)
            if not torch.isfinite(loss):raise ValueError('non-finite confidence loss')
            scaler.scale(loss*(len(part)/len(items))).backward()
            loss_sum+=float(loss.detach())*len(part)/len(items)
            correct+=int((logits.argmax(1)==0).sum())
        scaler.unscale_(opt)
        norm=torch.nn.utils.clip_grad_norm_(model.head.parameters(),base.previous.BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError('non-finite confidence gradient')
            old=scaler.get_scale();scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry':retry+1,'old_scale':old}),flush=True);continue
        scaler.step(opt);scaler.update()
        return {'binary_cross_entropy':loss_sum,'train_top1_of_8':correct/len(items),'grad_norm':float(norm),
                'cases':len(items),'parallel_cases_max':max(map(len,chunks)),'overflow_retries':retry}
    raise RuntimeError('AMP failed to stabilize')


def preflight(device,microbatch):
    torch.set_num_threads(1);base.previous.seed_everything(SEED)
    data=reconstruction.prepare(base.load_metadata(device),device)
    model=JointTemplateGate().to(device);model.cache_templates(data['target_masks']);model.eval()
    items=protocol.sample_queries(data,0);part=next(c for c in previous.grouped(data,items,microbatch) if len(c)>1)
    q,ids=previous.get_batch(data,part,device)
    with torch.inference_mode():
        logits=model.score(q,ids);probs=model.confidence(q,ids)
        singles=torch.cat([model.score(q[i:i+1],ids[i:i+1]) for i in range(len(q))])
        batch_error=float((logits-singles).abs().max())
        sigmoid_error=float((probs-torch.sigmoid(logits)).abs().max())
        qt=model.encode_query(q[:1]);token=model.head.query_token(qt)
        template=model.template_tokens[ids[:1,0],0]
        original,_=model.field.field_cross(qt,template,template,need_weights=False)
        combined,_=model.field.field_cross(torch.cat((qt,token),dim=1),template,template,need_weights=False)
        token_only,_=model.field.field_cross(token,template,template,need_weights=False)
        preserved_error=float((original-combined[:,:16]).abs().max())
        token_error=float((token_only-combined[:,16:]).abs().max())
        swapped_query=float((model.score(q[:1],ids[:1])-model.score(q[1:2],ids[:1])).abs().max())
        swapped_template=float((model.score(q[:1],ids[:1,:1])-model.score(q[:1],ids[:1,1:2])).abs().max())
    if batch_error>1e-3 or sigmoid_error>1e-6 or not ((probs>=0)&(probs<=1)).all():
        raise AssertionError(f'head preflight failed {batch_error=} {sigmoid_error=}')
    if max(preserved_error,token_error)>1e-5 or min(swapped_query,swapped_template)<=1e-7:
        raise AssertionError(f'token check failed {preserved_error=} {token_error=} {swapped_query=} {swapped_template=}')
    # Exercise the complete differentiable fusion path from all four feature
    # groups, without changing the frozen field.
    hidden=torch.randn(2,8,4,256,device=device,requires_grad=True)
    gradients=torch.autograd.grad(model.head.logits(hidden).sum(),hidden)[0]
    view_gradients=gradients.abs().sum(dim=(0,1,3)).tolist()
    if min(view_gradients)<=0:raise AssertionError('one or more views do not reach the head')
    before=previous.snapshot(model.field)
    optimizer=torch.optim.AdamW(model.head.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    start=time.monotonic();result=train_step(model,data,items,optimizer,scaler,device,microbatch)
    if any(not torch.equal(v,model.field.state_dict()[k].cpu()) for k,v in before.items()):
        raise AssertionError('frozen field changed')
    if any(p.grad is not None for p in model.field.parameters()):raise AssertionError('field received gradients')
    if any(p.grad is None or not torch.isfinite(p.grad).all() or float(p.grad.norm())<=0 for p in model.head.parameters()):
        raise AssertionError('part of the new head has no gradient')
    print(json.dumps({'preflight':'passed','field_unchanged':True,'batch_score_max_abs_error':batch_error,
        'sigmoid_max_abs_error':sigmoid_error,'four_view_gradient_norms':view_gradients,
        'original_attention_max_abs_error':preserved_error,'appended_token_max_abs_error':token_error,
        'query_swap_score_change':swapped_query,'template_swap_score_change':swapped_template,
        'head_parameters':sum(p.numel() for p in model.head.parameters()),
        'step_seconds':round(time.monotonic()-start,2),
        'peak_gpu_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None,
        'train_step':result}),flush=True)


def train(args):
    device=torch.device(args.device);torch.set_num_threads(1);base.previous.seed_everything(SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if not args.resume and any((OUT/n).exists() for n in ('RUNNING.json','CHECKPOINT.pt','BEST.pt','METRICS.json')):raise FileExistsError('experiment exists')
    if args.resume and not (OUT/'CHECKPOINT.pt').exists():raise FileNotFoundError('checkpoint missing')
    if args.resume and (OUT/'METRICS.json').exists():raise FileExistsError('experiment already complete')
    data=reconstruction.prepare(base.load_metadata(device),device)
    model=JointTemplateGate().to(device);model.cache_templates(data['target_masks'])
    optimizer=torch.optim.AdamW(model.head.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    rng=np.random.default_rng(SEED)
    subset=[int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name],size=4,replace=False)]
    config={'architecture':'FROZEN_LIQUID_INPUT_CONDITIONED_ATTENTION_TOKEN_GATE',
            'field_checkpoint':str(previous.FIELD),'field_sha256':previous.sha(previous.FIELD),'field_frozen':True,
            'gate_input':'trainable input-token pooling; frozen field cross-attention token for four cached template views; concatenate input token and attention result',
            'head':'shared per-view 256 -> 64 + SiLU; concatenate; 256 -> 64 + SiLU -> 1; sigmoid',
            'head_parameters':sum(p.numel() for p in model.head.parameters()),
            'views':[0,90,180,270], 'gate_target':'binary template relevance, not angle selection',
            'training_loss':'binary cross entropy with logits, 1 correct + 7 online-sampled negatives; sigmoid for output',
            'sampling':'64 training structures x4 cases; 7 randomly selected negative training structures per case',
            'pretraining_only':True,'from_scratch_gate':True,'max_steps':args.max_steps,
            'effective_batch_cases':protocol.BATCH,'microbatch_cases':args.microbatch,'seed':SEED,
            'warmup_steps':protocol.WARMUP,'schedule_steps':protocol.SCHEDULE_STEPS,
            'evaluation':'all 80 unseen templates per case; Top-K recall and prior correct predictions excluded',
            'selection':'mean reciprocal rank on fixed 320 validation cases',
            'validation_reused_for_development':True,'manifest_sha256':previous.sha(data['corpus']/'manifest.tsv')}
    history=[];bestkey=None;beststep=0;overflows=[];first=0;prior=0.;selected_resume=False
    if args.resume:
        saved=torch.load(OUT/'CHECKPOINT.pt',map_location='cpu',weights_only=False)
        for k in ('field_sha256','max_steps','microbatch_cases','manifest_sha256'):
            if saved['config'][k]!=config[k]:raise ValueError(f'resume config mismatch {k}')
        model.load_state_dict(saved['model'],strict=True);optimizer.load_state_dict(saved['optimizer']);scaler.load_state_dict(saved['scaler'])
        torch.set_rng_state(saved['torch_rng'])
        if saved['cuda_rng'] is not None:torch.cuda.set_rng_state_all(saved['cuda_rng'])
        np.random.set_state(saved['numpy_rng']);random.setstate(saved['python_rng'])
        history=saved['history'];bestkey=saved['bestkey'];beststep=saved['beststep'];overflows=saved['overflows']
        first=int(saved['step']);prior=float(saved['elapsed_seconds']);selected_resume=bool(history and history[-1]['step']==first)
        print(json.dumps({'resume_step':first,'selection_already_done':selected_resume}),flush=True)
    (OUT/'RUNNING.json').write_text(json.dumps(config,indent=2)+'\n',encoding='utf8')
    start=time.monotonic()-prior
    # Reuse the previous checkpoint writer while isolating this run's files.
    previous.OUT=OUT
    for step in range(first,args.max_steps+1):
        if step%base.previous.EVAL_EVERY==0 and not (step==first and selected_resume):
            selected=previous.evaluate(model,data,subset,device);record={'step':step,**selected};history.append(record)
            print(json.dumps({'selection_step':step,'all':record['all']}),flush=True)
            a=record['all'];key=(a['mean_reciprocal_rank'],a['recall_at_k']['8'],a['recall_at_k']['1'],-step)
            if bestkey is None or key>bestkey:
                bestkey=key;beststep=step
                torch.save({'model':previous.snapshot(model),'step':step,'config':config,'selection':record},OUT/'BEST.pt')
                torch.save({'head':previous.snapshot(model.head),'step':step,'field_sha256':previous.sha(previous.FIELD),'config':config},OUT/'HEAD.pt')
            previous.checkpoint(model,optimizer,scaler,step,history,bestkey,beststep,overflows,config,start)
        if step==args.max_steps:break
        for group in optimizer.param_groups:
            group['lr']=base.previous.lr_at(step,protocol.SCHEDULE_STEPS,base.previous.BQ_LR,protocol.WARMUP)
        begin=time.monotonic();result=train_step(model,data,protocol.sample_queries(data,step),optimizer,scaler,device,args.microbatch)
        if result['overflow_retries']:overflows.append({'step':step+1,'retries':result['overflow_retries']})
        if (step+1)%10==0:previous.checkpoint(model,optimizer,scaler,step+1,history,bestkey,beststep,overflows,config,start)
        if step==first or (step+1)%10==0:
            print(json.dumps({'train_step':step+1,**result,'step_seconds':round(time.monotonic()-begin,2),
                              'elapsed_seconds':round(time.monotonic()-start,1)}),flush=True)
    torch.save({'model':previous.snapshot(model),'step':args.max_steps,'config':config},OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location=device,weights_only=False)['model'],strict=True)
    val=previous.evaluate(model,data,base.previous.select_indices(data,'val'),device,csv_path=OUT/'VAL_PREDICTIONS.csv')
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
