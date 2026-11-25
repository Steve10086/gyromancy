#!/usr/bin/env python3
"""Continue residual S200 at 600 using balanced -15..105 training views."""
import csv
import hashlib
import json
import shutil
import time
from collections import Counter

import numpy as np
import torch

import topo_bq_s200_capacity as cap
import topo_bq_s200_continue600 as control
import topo_bq_s200_extended_angles_corpus as extended
import topo_bq_tran_quadrant_equal_data as quad

OUT=cap.ROOT/'bq_s200_residual4_extended_minus15_105'
ARM='residual4'


def load(device):
    data,audit=cap.load_s200(device)
    extra_audit=json.loads((extended.OUT/'AUDIT.json').read_text(encoding='utf8'))
    manifest=extended.OUT/'extra_manifest.tsv'
    digest=hashlib.sha256(manifest.read_bytes()).hexdigest()
    if extra_audit['source_manifest_sha256']!=audit['manifest_sha256'] or digest!=extra_audit['extra_manifest_sha256']:
        raise ValueError('dataset manifest mismatch')
    with manifest.open(encoding='utf8',newline='') as f:extra=list(csv.DictReader(f,delimiter='\t'))
    if len(extra)!=15360:raise ValueError('missing extra angle cases')
    original_counts={n:len(data['groups'][n]) for n in data['names']}
    buckets={n:[[] for _ in range(8)] for n in data['split']['train']}
    for n in data['split']['train']:
        for i in data['groups'][n]:
            row=data['rows'][i];buckets[n][int(float(row['angle'])//15)+1].append(i)
    for row in extra:
        name=row['structure'];angle=float(row['angle']);sector=int(row['sector'])
        if name not in buckets or row['split']!='train' or sector not in (-1,6) or not -15<=angle<105 or int(np.floor(angle/15))!=sector:
            raise ValueError('invalid extension label or split')
        idx=len(data['rows']);data['rows'].append(row);data['groups'][name].append(idx);buckets[name][sector+1].append(idx)
    if any(len(bucket)!=24 for group in buckets.values() for bucket in group):
        raise ValueError('expected 24 cases per structure and 15-degree sector')
    if any(len(data['groups'][n])!=original_counts[n] for n in data['split']['val']):
        raise ValueError('validation dataset changed')
    return data,audit,extra_audit,buckets,original_counts


def sample(data,buckets,step):
    rng=np.random.default_rng([cap.SEED,step])
    names=[str(n) for n in rng.choice(data['split']['train'],size=64,replace=False)]
    items=[]
    for start in range(0,64,8):
        order=rng.permutation(8)
        for offset,name in enumerate(names[start:start+8]):
            for j in range(4):
                sector=int(order[(offset+j)%8])
                items.append((int(rng.choice(buckets[name][sector])),[data['name_index'][name]]))
    counts=Counter(int(np.floor(float(data['rows'][i]['angle'])/15)) for i,_ in items)
    if len(items)!=256 or sorted(counts)!=list(range(-1,7)) or set(counts.values())!={32}:
        raise AssertionError(f'eight-bin batch imbalance: {counts}')
    return items


def config(audit,extra):
    source=cap.OUT/ARM/'CHECKPOINT.pt'
    return {'arm':ARM,'source_checkpoint_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
        'source_step':600,'total_steps':control.TOTAL,'seed':cap.SEED,'effective_batch':256,
        's200_manifest_sha256':audit['manifest_sha256'],'extra_manifest_sha256':extra['extra_manifest_sha256'],
        'train_angles':'8 equal sectors in [-15,105); 32 cases per sector per step',
        'validation_angles':'original S200 [0,90), unchanged',
        'training_cases':'46080 original plus 15360 source-geometry-matched new views',
        'loss':'same S200 dice + symmetric distance + field penalty + 0.1 composed-angle',
        'schedule':'same as 0-90 residual control: warmup 600-650 to 0.0003; cosine to 1600',
        'selection':'same fixed 320 S200 0-90 validation samples as control'}


def train():
    torch.set_num_threads(1);device=torch.device('cuda');data,audit,extra,buckets,original_counts=load(device)
    OUT.mkdir(parents=True,exist_ok=True);meta=config(audit,extra)
    if (OUT/'METRICS.json').exists():raise FileExistsError('run already completed')
    cap.base.previous.seed_everything(cap.SEED);model=control.create_model(ARM,device)
    opt=torch.optim.AdamW(model.parameters(),lr=cap.base.previous.BQ_LR,weight_decay=cap.base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda');path=OUT/'CHECKPOINT.pt';bestpath=OUT/'BEST.pt'
    if path.exists():
        state=torch.load(path,map_location='cpu',weights_only=False)
        if state['config']!=meta:raise ValueError('configuration changed')
    else:
        state=torch.load(cap.OUT/ARM/'CHECKPOINT.pt',map_location='cpu',weights_only=False)
        if state['step']!=600 or state['config']['s200_manifest_sha256']!=audit['manifest_sha256']:
            raise ValueError('original step-600 checkpoint mismatch')
        shutil.copy2(cap.OUT/ARM/'BEST.pt',bestpath)
    cap.restore(state,model,opt,scaler);step=state['step'];history=state['history'];bestkey=state['bestkey'];beststep=state['beststep']
    rng=np.random.default_rng(cap.SEED)
    selection=[int(i) for n in sorted(data['split']['val']) for i in rng.choice(data['groups'][n],4,replace=False)]
    rng=np.random.default_rng(cap.SEED+1)
    # Use exactly the original 0-90 training audit cases, not extended views.
    training=[int(i) for n in sorted(data['split']['train']) for i in rng.choice(data['groups'][n][:original_counts[n]],4,replace=False)]
    print(json.dumps({'start_step':step,'preflight_bins':dict(Counter(int(np.floor(float(data['rows'][i]['angle'])/15))
        for i,_ in sample(data,buckets,step))),'selection_cases':len(selection),'training_audit_cases':len(training)}),flush=True)
    start=time.monotonic()
    while step<=control.TOTAL:
        if step%50==0 and (not history or history[-1]['step']!=step):
            result=quad.evaluate(model,data,selection,device,OUT/'SELECTION.csv')
            record={'step':step,'all':result['all'],'angle':result['final_field_angle']['all']};history.append(record)
            key=(result['all']['soft_dice_mean'],result['all']['hard_iou_mean'],-step)
            if bestkey is None or key>tuple(bestkey):
                bestkey=key;beststep=step
                torch.save({'model':cap.snapshot(model),'step':step,'metrics':record,'config':meta},bestpath)
            cap.save(path,model,opt,scaler,step,history,bestkey,beststep,meta)
            print(json.dumps({'step':step,'phase':'validation','dice':record['all']['soft_dice_mean'],
                'angle':record['angle']['mae_deg'],'seconds':round(time.monotonic()-start,1)}),flush=True)
        if step==control.TOTAL:break
        for group in opt.param_groups:group['lr']=control.lr(step)
        stats=quad.do_step(model,data,sample(data,buckets,step),opt,scaler,device);step+=1
        if step%25==0:
            cap.save(path,model,opt,scaler,step,history,bestkey,beststep,meta)
            print(json.dumps({'step':step,'phase':'train','lr':control.lr(step-1),
                'seconds':round(time.monotonic()-start,1),'overflow_retries':stats['overflow_retries']}),flush=True)
    torch.save({'model':cap.snapshot(model),'step':step,'config':meta},OUT/'LAST.pt')
    model.load_state_dict(torch.load(bestpath,map_location='cpu',weights_only=False)['model'],strict=True)
    selected=set(selection);val=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selected]
    v=quad.evaluate(model,data,val,device,OUT/'VAL_CASES.csv')
    t=quad.evaluate(model,data,training,device,OUT/'TRAIN_CASES.csv')
    report={**meta,'best_step':beststep,'history':history,'validation_excluding_selection':v,'train_sample':t}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps({'complete':True,'best_step':beststep,'val_dice':v['all']['soft_dice_mean'],
        'val_angle':v['final_field_angle']['all']['mae_deg']}),flush=True)


if __name__=='__main__':train()
