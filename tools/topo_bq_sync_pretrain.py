#!/usr/bin/env python3
"""Same 4x4 field and training protocol on post-rule synthetic structures."""
import argparse
import csv
import json
import random
import time
from collections import Counter, defaultdict

import numpy as np
import torch

import topo_bq_quadrant_posttrain as post
import topo_bq_sync_pretrain_corpus as corpus
import topo_bq_tran as base
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_rank_batch256 as batching
import topo_bq_tran_reconstruct as rec

OUT=post.ROOT/'build/topo_vector_calibration_round11/bq_sync_pretrain_4x4'
SEED=base.SEED
STEPS=400


def load_data(device):
    root=corpus.OUT
    if not (root/'AUDIT.json').exists():raise FileNotFoundError('corpus generation has not completed')
    audit=json.loads((root/'AUDIT.json').read_text(encoding='utf8'))
    if audit['train_cases']!=46080 or audit['validation_cases']!=11520:raise ValueError('unexpected corpus audit')
    with (root/'manifest.tsv').open(encoding='utf8',newline='') as f:rows=list(csv.DictReader(f,delimiter='\t'))
    split=json.loads((root/'split.json').read_text(encoding='utf8'))
    names=sorted(split['train']+split['val']);groups={n:[] for n in names};paths={};sectors=Counter();sources=defaultdict(set)
    if set(split['train']) & set(split['val']):raise ValueError('structure leakage between splits')
    for i,r in enumerate(rows):
        groups[r['structure']].append(i);paths[r['structure']]=root/r['template_path']
        if r['split']!=('train' if r['structure'] in split['train'] else 'val'):raise ValueError('split mismatch')
        angle=float(r['angle']);resolution=int(r['resolution']);sector=int(r['sector'])
        if resolution not in corpus.RESOLUTIONS or not 0<=angle<90 or sector!=int(angle//15):
            raise ValueError('resolution or angle label mismatch')
        if not 1<=float(r['stroke_width_32'])<=3:raise ValueError('stroke width out of range')
        sectors[(r['structure'],resolution,sector)]+=1
        sources[(r['structure'],resolution,int(r['group']))].add(int(r['variant']))
    if len(rows)!=57600 or any(len(groups[n])!=144 for n in names):raise ValueError('unexpected corpus size')
    if len(sectors)!=400*4*6 or set(sectors.values())!={6}:raise ValueError('per-structure angle imbalance')
    if len(sources)!=400*4*9 or any(v!={0,1,2,3} for v in sources.values()):raise ValueError('source case variants mismatch')
    templates=[base.load_frame(str(paths[n])) for n in names]
    if any(a.shape!=(32,32) for a in templates):raise ValueError('unexpected template shape')
    data={'rows':rows,'split':split,'names':names,'groups':groups,
        'name_index':{n:i for i,n in enumerate(names)},'templates':torch.from_numpy(np.stack(templates)[:,None]).to(device),
        'corpus':root}
    return rec.prepare(data,device)


def snapshot(model):return {k:v.detach().cpu().clone() for k,v in model.state_dict().items()}


def checkpoint(model,opt,scaler,step,history,bestkey,beststep,config):
    path=OUT/'CHECKPOINT.pt';tmp=path.with_suffix('.tmp')
    torch.save({'model':snapshot(model),'optimizer':opt.state_dict(),'scaler':scaler.state_dict(),
        'step':step,'history':history,'bestkey':bestkey,'beststep':beststep,'config':config,
        'torch_rng':torch.get_rng_state(),'cuda_rng':torch.cuda.get_rng_state_all(),
        'numpy_rng':np.random.get_state(),'python_rng':random.getstate()},tmp)
    tmp.replace(path)


def train(args):
    torch.set_num_threads(1);device=torch.device('cuda');base.previous.seed_everything(SEED)
    data=load_data(device);buckets=quad.build_buckets(data);model=rec.ReconstructionField().to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda')
    if args.preflight:
        items=quad.sample_queries(data,buckets,0);counts=np.bincount([quad.angle_bin(data['rows'][i]['angle']) for i,_ in items],minlength=6)
        if len(items)!=256 or sorted(counts.tolist())!=[42,42,43,43,43,43]:raise AssertionError('incorrect batch balance')
        before=snapshot(model);torch.cuda.reset_peak_memory_stats();start=time.monotonic()
        stats=quad.do_step(model,data,items,opt,scaler,device)
        if not any(not torch.equal(v,model.state_dict()[k].cpu()) for k,v in before.items()):raise AssertionError('weights did not change')
        print(json.dumps({'preflight':'passed','batch':len(items),'angle_bins':counts.tolist(),
            'seconds':round(time.monotonic()-start,2),'peak_gib':torch.cuda.max_memory_allocated()/2**30,'stats':stats}),flush=True);return
    OUT.mkdir(parents=True,exist_ok=True)
    if (OUT/'METRICS.json').exists():raise FileExistsError('training already completed')
    audit=json.loads((corpus.OUT/'AUDIT.json').read_text(encoding='utf8'))
    config={'architecture':'BQ_TRAN_RECONSTRUCTION_FIELD_4x4','init':'random, same seed as previous 4x4',
        'steps':STEPS,'effective_batch':256,'train_structures':320,'validation_structures':80,
        'loss':'same prior reconstruction + symmetric distance + regularizer + 0.1 composed-angle loss',
        'optimizer':'AdamW; same learning rate, warmup, schedule, weight decay as prior 4x4',
        'data_audit':str(corpus.OUT/'AUDIT.json'),'data_manifest_sha256':audit['manifest_sha256']}
    rng=np.random.default_rng(SEED)
    selection=[int(i) for n in sorted(data['split']['val']) for i in rng.choice(data['groups'][n],4,replace=False)]
    train_rng=np.random.default_rng(SEED+1)
    training=[int(i) for n in sorted(data['split']['train']) for i in train_rng.choice(data['groups'][n],4,replace=False)]
    path=OUT/'CHECKPOINT.pt';first=0;history=[];bestkey=None;beststep=0
    if path.exists():
        if not args.resume:raise FileExistsError('checkpoint exists; use --resume')
        saved=torch.load(path,map_location='cpu',weights_only=False)
        if saved['config']!=config:raise ValueError('checkpoint configuration mismatch')
        model.load_state_dict(saved['model']);opt.load_state_dict(saved['optimizer']);scaler.load_state_dict(saved['scaler'])
        first=saved['step'];history=saved['history'];bestkey=saved['bestkey'];beststep=saved['beststep']
        torch.set_rng_state(saved['torch_rng']);torch.cuda.set_rng_state_all(saved['cuda_rng'])
        np.random.set_state(saved['numpy_rng']);random.setstate(saved['python_rng'])
    elif args.resume:raise FileNotFoundError('no checkpoint to resume')
    start=time.monotonic()
    for step in range(first,STEPS+1):
        if step%base.previous.EVAL_EVERY==0 and (not history or history[-1]['step']!=step):
            stat=quad.evaluate(model,data,selection,device,OUT/'SELECTION.csv')
            record={'step':step,'all':stat['all'],'angle':stat['final_field_angle']['all']};history.append(record)
            key=(stat['all']['soft_dice_mean'],stat['all']['hard_iou_mean'],-step)
            if bestkey is None or key>tuple(bestkey):
                bestkey=key;beststep=step
                torch.save({'model':snapshot(model),'step':step,'metrics':record,'config':config},OUT/'BEST.pt')
            checkpoint(model,opt,scaler,step,history,bestkey,beststep,config)
            print(json.dumps({'phase':'selection',**record}),flush=True)
        if step==STEPS:break
        for group in opt.param_groups:group['lr']=base.previous.lr_at(step,batching.SCHEDULE_STEPS,base.previous.BQ_LR,batching.WARMUP)
        stats=quad.do_step(model,data,quad.sample_queries(data,buckets,step),opt,scaler,device)
        if (step+1)%10==0:
            checkpoint(model,opt,scaler,step+1,history,bestkey,beststep,config)
            print(json.dumps({'phase':'train','step':step+1,'seconds':round(time.monotonic()-start,1),'stats':stats}),flush=True)
    torch.save({'model':snapshot(model),'step':STEPS,'config':config},OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location='cpu',weights_only=False)['model'])
    selected=set(selection)
    val=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selected]
    val_stats=quad.evaluate(model,data,val,device,OUT/'VAL_CASES.csv')
    train_stats=quad.evaluate(model,data,training,device,OUT/'TRAIN_CASES.csv')
    report={**config,'best_step':beststep,'history':history,'validation_excluding_selection':val_stats,
        'train_sample':train_stats,'seconds':round(time.monotonic()-start,1)}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps({'phase':'complete','best_step':beststep,'validation':val_stats['all'],
        'training':train_stats['all']}),flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--preflight',action='store_true');p.add_argument('--resume',action='store_true')
    train(p.parse_args())


if __name__=='__main__':main()
