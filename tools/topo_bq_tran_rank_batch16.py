#!/usr/bin/env python3
"""BQ_TRAN with prior ranking loss and 16 simultaneously processed cases.

Cases are sampled online from exact native-square-size buckets. Grouping by
size avoids adding padding, rescaling, or processing cases one by one; bucket
selection is proportional to its number of cases so the marginal sampling
distribution over individual cases remains uniform.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import concurrent.futures
import hashlib
import json
import time

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_tran as base
import topo_bq_tran_supervised as previous
from p4_train import match_loss

OUT=base.ROOT/'build/topo_vector_calibration_round10/bq_tran_rank_batch16'
INDEX=OUT/'native_size_index.json'
BATCH=16
ANGLE_WEIGHT=previous.ANGLE_WEIGHT
FIELD_WEIGHT=previous.FIELD_WEIGHT


def build_index(data):
    """Index only native dimensions; the original corpus remains untouched."""
    digest=hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest()
    if INDEX.exists():
        result=json.loads(INDEX.read_text(encoding='utf8'))
        if result['manifest_sha256']!=digest:raise ValueError('stale native size index')
        return {int(k):v for k,v in result['buckets'].items()}
    train=set(data['split']['train'])
    indices=[i for i,r in enumerate(data['rows']) if r['structure'] in train]
    def size(i):
        path=data['corpus']/data['rows'][i]['image_path']
        return i,base.load_frame(str(path)).shape[0]
    groups=defaultdict(list)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for j,(i,side) in enumerate(pool.map(size,indices),1):
            groups[side].append(i)
            if j%10000==0:print(json.dumps({'indexed_train_cases':j,'total':len(indices)}),flush=True)
    payload={'manifest_sha256':digest,'train_cases':len(indices),
             'method':'exact foreground crop and square padding >=32',
             'buckets':{str(k):v for k,v in sorted(groups.items())}}
    INDEX.write_text(json.dumps(payload,separators=(',',':'))+'\n',encoding='utf8')
    print(json.dumps({'index_complete':len(indices),'size_buckets':len(groups),
                      'small_bucket_count':sum(len(g)<BATCH for g in groups.values())}),flush=True)
    return dict(groups)


def sample_queries(data,buckets,step):
    rng=np.random.default_rng([base.SEED,step])
    sides=sorted(buckets);weights=np.array([len(buckets[n]) for n in sides],dtype=np.float64)
    side=int(rng.choice(sides,p=weights/weights.sum()))
    candidates=buckets[side]
    # Rare size groups smaller than 16 require replacement, but are still
    # selected in proportion to their original number of cases.
    cases=rng.choice(candidates,size=BATCH,replace=len(candidates)<BATCH)
    train=data['split']['train'];items=[]
    for case in cases:
        name=data['rows'][int(case)]['structure']
        negatives=[n for n in train if n!=name]
        selected=[name]+[str(n) for n in rng.choice(negatives,base.N_CANDIDATES-1,replace=False)]
        items.append((int(case),[data['name_index'][n] for n in selected]))
    return side,items


def objectives(model,data,items,device):
    logits,params=previous.batch_forward(model,data,items,device)
    logits=logits.float().reshape(len(items),base.N_CANDIDATES)
    target=torch.zeros_like(logits);target[:,0]=1
    ce=F.cross_entropy(logits,torch.zeros(len(items),device=device,dtype=torch.long))
    bce=F.binary_cross_entropy_with_logits(logits,target)
    angles=torch.tensor([float(data['rows'][i]['angle']) for i,_ in items],device=device)*np.pi/180
    target_angle=torch.stack((angles.cos(),angles.sin()),dim=1)
    angle=F.mse_loss(params[::base.N_CANDIDATES,:2].float(),target_angle)
    field=params[:,2:].float().square().mean()
    return ce,bce,angle,field


def do_step(model,data,items,opt,scaler,device):
    for retry in range(16):
        model.train();opt.zero_grad(set_to_none=True)
        with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
            ce,bce,angle,field=objectives(model,data,items,device)
            total=ce+.5*bce+ANGLE_WEIGHT*angle+FIELD_WEIGHT*field
        if not torch.isfinite(total):raise ValueError('non-finite loss')
        scaler.scale(total).backward();scaler.unscale_(opt)
        norm=torch.nn.utils.clip_grad_norm_(model.parameters(),base.previous.BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError('non-finite gradient')
            old=scaler.get_scale();scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry':retry+1,'old_scale':old}),flush=True);continue
        scaler.step(opt);scaler.update()
        return {'ranking_ce':float(ce.detach()),'bce':float(bce.detach()),'angle_loss':float(angle.detach()),
                'field_unweighted':float(field.detach()),'grad_norm':float(norm),'parallel_cases':len(items),
                'parallel_pairs':len(items)*base.N_CANDIDATES,'overflow_retries':retry}
    raise RuntimeError('AMP failed to stabilize')


def preflight(device):
    torch.set_num_threads(1);base.previous.seed_everything(base.SEED);OUT.mkdir(parents=True,exist_ok=True)
    data=base.load_metadata(device);buckets=build_index(data)
    # Exercise largest size with >=16 distinct cases; verifies worst native size.
    maxside=max(k for k,v in buckets.items() if len(v)>=BATCH)
    items=[];train=data['split']['train'];rng=np.random.default_rng(base.SEED)
    for case in rng.choice(buckets[maxside],size=BATCH,replace=False):
        name=data['rows'][int(case)]['structure']
        neg=[n for n in train if n!=name]
        choices=[name]+[str(n) for n in rng.choice(neg,base.N_CANDIDATES-1,replace=False)]
        items.append((int(case),[data['name_index'][n] for n in choices]))
    # Match the exact historical loss, including the 0.5 BCE coefficient.
    probe=torch.randn(4,base.N_CANDIDATES,device=device)
    ref=torch.stack([match_loss(row)[0] for row in probe]).mean()
    targets=torch.zeros_like(probe);targets[:,0]=1
    vectorized=F.cross_entropy(probe,torch.zeros(4,device=device,dtype=torch.long))+.5*F.binary_cross_entropy_with_logits(probe,targets)
    parity=abs(float(ref-vectorized))
    if parity>1e-6:raise AssertionError(f'old loss mismatch {parity}')
    model=base.BQTran().to(device);opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,
                                                        weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    start=time.time();stats=do_step(model,data,items,opt,scaler,device)
    if device.type=='cuda':torch.cuda.synchronize()
    grad=model.field_head[-1].weight.grad
    if grad is None or not torch.isfinite(grad).all() or grad[:2].norm()<=0:
        raise AssertionError('angle supervision did not reach transform')
    print(json.dumps({'max_native_side':maxside,'old_loss_error':parity,'stats':stats,
                      'angle_head_gradient_norm':float(grad[:2].norm()),
                      'peak_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None,
                      'seconds':round(time.time()-start,2)}),flush=True)


def train(args):
    device=torch.device(args.device);torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('RUNNING.json','BEST.pt','METRICS.json')):
        raise FileExistsError('refusing to overwrite experiment')
    data=base.load_metadata(device);buckets=build_index(data)
    model=base.BQTran().to(device);opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,
                                                        weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    rng=np.random.default_rng(base.SEED)
    subset=[int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name],size=4,replace=False)]
    config={'architecture':'BQ_TRAN','seed':base.SEED,'from_scratch':True,'pretraining_only':True,
            'early_stopping':False,'max_steps':args.max_steps,'case_batch_size':BATCH,'parallel_cases':BATCH,
            'parallel_pairs':BATCH*base.N_CANDIDATES,'gradient_accumulation':False,
            'sampling':'online, one exact native-square-size bucket per batch, weighted by bucket case count',
            'candidates_per_case':base.N_CANDIDATES,
            'loss':'original candidate ranking CE + 0.5 BCE + positive angle cos/sin MSE + local field penalty',
            'angle_loss_weight':ANGLE_WEIGHT,'local_field_regularizer_weight':FIELD_WEIGHT,
            'input':'foreground crop, square pad >=32, no resize','template_kv_limit':'16x16 per level',
            'angle_targets':'positive templates only; no oracle angle at inference',
            'validation':'320 case selection every 50 steps; score all 80 held-out templates',
            'manifest_sha256':hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest()}
    (OUT/'RUNNING.json').write_text(json.dumps(config,indent=2)+'\n',encoding='utf8')
    history=[];bestkey=None;beststep=0;start=time.time();amp_events=[];side_counts=Counter()
    for step in range(args.max_steps+1):
        if step%base.previous.EVAL_EVERY==0:
            stats=previous.evaluate(model,data,subset,device,chunk=args.eval_chunk)
            record={'step':step,**stats};history.append(record)
            print(json.dumps({'selection':record}),flush=True)
            key=(stats['all']['top1'],stats['all']['top3'],-step)
            if bestkey is None or key>bestkey:
                bestkey,beststep=key,step
                snapshot={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
                torch.save({'model':snapshot,'step':step,'architecture':'BQ_TRAN','selection':record,'config':config},OUT/'BEST.pt')
        if step==args.max_steps:break
        for group in opt.param_groups:
            group['lr']=base.previous.lr_at(step,args.max_steps,base.previous.BQ_LR,base.previous.BQ_WARMUP)
        side,items=sample_queries(data,buckets,step);side_counts[side]+=1
        result=do_step(model,data,items,opt,scaler,device)
        if result['overflow_retries']:amp_events.append({'step':step,'retries':result['overflow_retries']})
        if (step+1)%10==0:print(json.dumps({'train_step':step+1,'native_side':side,**result,
                                            'seconds':round(time.time()-start,1)}),flush=True)
    final={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
    torch.save({'model':final,'step':step,'architecture':'BQ_TRAN','config':config},OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location=device,weights_only=False)['model'])
    val=previous.evaluate(model,data,base.previous.select_indices(data,'val'),device,chunk=args.eval_chunk,
                          csv_path=OUT/'VAL_PREDICTIONS.csv')
    report={**config,'steps_completed':step,'best_step':beststep,'selection_history':history,'val':val,
            'native_side_step_counts':dict(side_counts),'amp_overflows':amp_events,'elapsed_seconds':time.time()-start}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink();print('BQ_TRAN_RANK_BATCH16_COMPLETE',flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--device',default='cuda')
    parser.add_argument('--max-steps',type=int,default=2000);parser.add_argument('--eval-chunk',type=int,default=8)
    parser.add_argument('--preflight',action='store_true');args=parser.parse_args()
    if args.preflight:preflight(torch.device(args.device))
    else:train(args)


if __name__=='__main__':main()
