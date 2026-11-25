#!/usr/bin/env python3
"""Round7 post-training of dual-angle BQ using only positive/negative pairs."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
import topo_bq_angle360_dual as dual
import topo_bq_angle360_joint as joint
from topo_pm45_aspect_preserved import resize32_aspect
from topo_raster_data import read_mask
from p4_common import seed_everything
from p4_train import match_loss,BQ_CLIP

R7=ROOT/'build/topo_vector_calibration_round7'
CORPUS=ROOT/'build/topo_vector_calibration_round9/corpus_train_angle360'
OUT=ROOT/'build/topo_vector_calibration_round9/bq_angle360_dual_posttrain'
CHECKPOINT=ROOT/'build/topo_vector_calibration_round8/bq_angle360_dual/BQ_ANGLE360_DUAL.pt'
SEED=4101;MAX_STEPS=200;EVAL_EVERY=20;PATIENCE=3;LR=3e-4;WD=1e-4


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def frame(path):
    return (resize32_aspect(read_mask(path))>0).astype(np.uint8)


def load_train(device):
    if not (CORPUS/'AUDIT.json').exists():raise FileNotFoundError('angle corpus not complete')
    with (CORPUS/'manifest.tsv').open(encoding='utf8',newline='') as f:rows=list(csv.DictReader(f,delimiter='\t'))
    split=json.loads((CORPUS/'split.json').read_text(encoding='utf8'));val_labels=set(split['validation_symbols'])
    names=sorted({r['symbol'] for r in rows});assert len(rows)==10840 and len(names)==70 and len(val_labels)==10
    if not val_labels.issubset(names):raise ValueError('validation labels do not match')
    groups={s:[] for s in names};frames=np.empty((len(rows),32,32),dtype=np.uint8);templates={}
    for i,row in enumerate(rows):
        label=row['symbol'];frames[i]=frame(CORPUS/row['image_path']);groups[label].append(i)
        previous=templates.get(label)
        if previous is None or row['template_id']<previous[0]:templates[label]=(row['template_id'],row['template_path'])
        expected='val' if label in val_labels else 'train'
        if row['split']!=expected:raise ValueError(f'bad split for {label}')
        if (i+1)%2500==0:print(f'loaded {i+1}/{len(rows)} post-training cases',flush=True)
    template_array=np.stack([frame(CORPUS/templates[name][1]) for name in names])
    labels=np.array([r['symbol'] for r in rows],dtype=object)
    return {'rows':rows,'names':names,'groups':groups,'labels':labels,'val_labels':val_labels,
        'frames':torch.from_numpy(frames[:,None]).to(device),
        'templates':torch.from_numpy(template_array[:,None]).to(device)}


def load_test(train,device):
    """Read the existing reused synthetic test once only after final freeze."""
    directory=R7/'corpus_test'
    with (directory/'manifest.tsv').open(encoding='utf8',newline='') as f:rows=list(csv.DictReader(f,delimiter='\t'))
    names=sorted({r['symbol'] for r in rows});assert len(rows)==690 and len(names)==18
    if set(names)&set(train['names']):raise ValueError('test/train symbol overlap')
    templates={}
    for row in rows:
        label=row['symbol'];previous=templates.get(label)
        if previous is None or row['template_id']<previous[0]:templates[label]=(row['template_id'],row['template'])
    test_frames=np.stack([frame(directory/r['path'].replace('\\','/')) for r in rows])
    test_templates=np.stack([frame(directory/templates[n][1].replace('\\','/')) for n in names])
    result_rows=[{'symbol':r['symbol'],'source_case':r['path'].replace('\\','/'),
        'variant':'0','resolution':r['resolution'],'angle':r['rotation']} for r in rows]
    return {'rows':result_rows,'names':train['names']+names,'labels':np.array([r['symbol'] for r in rows],dtype=object),
        'frames':torch.from_numpy(test_frames[:,None]).to(device),
        'templates':torch.cat((train['templates'],torch.from_numpy(test_templates[:,None]).to(device)),dim=0)}


def queries(data,labels,seed,step):
    rng=np.random.default_rng([int(seed),int(step)])
    selected=rng.choice(np.asarray(sorted(labels),dtype=object),size=4,replace=False)
    index={name:i for i,name in enumerate(data['names'])};result=[]
    for label0 in selected:
        label=str(label0)
        for case in rng.choice(data['groups'][label],size=4,replace=False):
            negatives=[name for name in sorted(labels) if name!=label]
            chosen=rng.choice(np.asarray(negatives,dtype=object),size=7,replace=False)
            result.append((int(case),[index[label]]+[index[str(s)] for s in chosen]))
    if len(result)!=16:raise ValueError('expected 16 training queries')
    return result


def train_step(model,data,labels,optimizer,scaler,step,steps,seed,device,events):
    batch=queries(data,labels,seed,step);model.train()
    for retry in range(16):
        optimizer.zero_grad(set_to_none=True)
        for ix,template_ids in batch:
            q=data['frames'][ix:ix+1].float();t=data['templates'][torch.as_tensor(template_ids,device=device)].float()
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                scores,_=model(q,t)
                loss,_,_=match_loss(scores)
            if not torch.isfinite(loss):raise ValueError(f'nonfinite matching loss at step {step}')
            scaler.scale(loss/len(batch)).backward()
        scaler.unscale_(optimizer)
        norm=torch.nn.utils.clip_grad_norm_(model.parameters(),BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError(f'nonfinite gradient at step {step}')
            old=scaler.get_scale();scaler.update(new_scale=old/2);events.append({'step':step,'retry':retry+1})
            print(json.dumps({'amp_overflow_step':step,'retry':retry+1,'old_scale':old,'new_scale':scaler.get_scale()}),flush=True)
            continue
        scaler.step(optimizer);scaler.update();return
    raise RuntimeError(f'AMP failed to stabilize at step {step}')


def evaluate(model,data,indices,device,chunk=8,save_path=None,progress=0):
    """Rank every candidate; angle metadata is used only for reporting."""
    model.eval(); names=data['names'];index={name:i for i,name in enumerate(names)};result=[]
    with torch.inference_mode():
        templates=model.encode(data['templates'].float())
        for counter,i in enumerate(indices,1):
            row=data['rows'][int(i)];q=model.encode(data['frames'][int(i):int(i)+1].float());scores=[]
            for start in range(0,len(names),chunk):
                values,_=model.score_encoded(q,joint.slice_encoded(templates,start,start+chunk))
                if not torch.isfinite(values).all():raise ValueError(f'nonfinite scores for {row["source_case"]}')
                scores.append(values.float().cpu().numpy())
            scores=np.concatenate(scores);order=np.argsort(-scores);true=index[row['symbol']]
            result.append({'symbol':row['symbol'],'source_case':row['source_case'],'variant':int(row['variant']),
                'resolution':int(row['resolution']),'angle':float(row['angle'])%360,
                'rank':int(np.flatnonzero(order==true)[0])+1,'predicted_symbol':names[int(order[0])]})
            if progress and counter%progress==0:print(json.dumps({'evaluation':counter,'total':len(indices)}),flush=True)
    def block(items):
        return {'cases':len(items),'top1':sum(r['rank']==1 for r in items),'top3':sum(r['rank']<=3 for r in items)}
    allstats=block(result)
    allstats['original']=block([r for r in result if r['variant']==0])
    allstats['random360']=block([r for r in result if r['variant']>0])
    allstats['by_resolution']={str(k):block([r for r in result if r['resolution']==k]) for k in (16,24,32,48)}
    random=[r for r in result if r['variant']>0]
    allstats['random_near_angles']={str(k):block([r for r in random if abs((r['angle']-k+180)%360-180)<=5])
        for k in (0,45,90,135,180,225,270,315)}
    if save_path is not None:
        with save_path.open('w',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(result[0]));writer.writeheader();writer.writerows(result)
    return allstats


def load_model(device):
    payload=torch.load(CHECKPOINT,map_location='cpu',weights_only=False)
    if payload.get('angle_hypotheses')!=2 or payload.get('fusion')!='equal-prior logsumexp of matching logits':
        raise ValueError('checkpoint is not the requested dual-angle model')
    model=dual.BQDualAngle().to(device);model.load_state_dict(payload['model'],strict=True)
    return model


def snapshot(model):return {k:v.detach().cpu().clone() for k,v in model.state_dict().items()}


def self_test(device):
    torch.set_num_threads(1);seed_everything(SEED);model=load_model(device).train()
    q=(torch.rand(1,1,32,32,device=device)>.8).float();t=(torch.rand(8,1,32,32,device=device)>.8).float()
    with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
        scores,_=model(q,t);loss,_,_=match_loss(scores)
    loss.backward()
    angle_grad=model.angle.readout[-1].weight.grad
    bq_grad=model.bq.stem[0].weight.grad
    if angle_grad is None or bq_grad is None or angle_grad.norm()<=0 or bq_grad.norm()<=0:
        raise AssertionError('ranking loss did not update both branches')
    if not all(torch.isfinite(p.grad).all() for p in model.parameters() if p.grad is not None):raise AssertionError('nonfinite gradients')
    print(json.dumps({'checkpoint_sha256':sha(CHECKPOINT),'matching_loss':float(loss),
        'angle_branch_matching_gradient':float(angle_grad.norm()),'bq_matching_gradient':float(bq_grad.norm()),
        'angle_labels_in_loss':False,'finite_gradients':True}),flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--device',default='cuda')
    parser.add_argument('--eval-chunk',type=int,default=8);parser.add_argument('--self-test',action='store_true')
    args=parser.parse_args();device=torch.device(args.device);torch.set_num_threads(1)
    if args.self_test:self_test(device);return
    seed_everything(SEED);OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('BQ_ANGLE360_DUAL_POST.pt','METRICS_POST.json','SELECTION_BEST.pt')):
        raise FileExistsError('refusing to overwrite existing post-training outputs')
    data=load_train(device);val_indices=np.flatnonzero(np.isin(data['labels'],list(data['val_labels'])))
    fit_names=[n for n in data['names'] if n not in data['val_labels']]
    assert len(fit_names)==60 and len(val_indices)==1480
    model=load_model(device);optim=torch.optim.AdamW(model.parameters(),lr=LR,weight_decay=WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda');history=[];best_key=None;best_step=0;best=None;events=[];start=time.time();stale=0
    for step in range(MAX_STEPS+1):
        if step%EVAL_EVERY==0:
            metrics=evaluate(model,data,val_indices,device,chunk=args.eval_chunk,progress=500)
            key=(metrics['top1'],metrics['top3'],-step);record={'phase':'selection','step':step,'metrics':metrics};history.append(record)
            print(json.dumps(record),flush=True)
            if best_key is None or key>best_key:
                best_key=key;best_step=step;best=snapshot(model)
                stale=0
                torch.save({'model':best,'step':step,'val':metrics,'init_sha256':sha(CHECKPOINT)},OUT/'SELECTION_BEST.pt')
            else:
                stale+=1
                if stale>=PATIENCE:
                    print(json.dumps({'phase':'selection','early_stop_step':step,'patience':PATIENCE}),flush=True)
                    break
        if step==MAX_STEPS:break
        train_step(model,data,fit_names,optim,scaler,step,MAX_STEPS,SEED,device,events)
    # Round7 protocol: restart from the pretraining checkpoint and train on all
    # 70 labels for the selected step count, with the final-phase seed.
    final_steps=best_step;seed_everything(SEED+100);model=load_model(device)
    optim=torch.optim.AdamW(model.parameters(),lr=LR,weight_decay=WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda');final_events=[]
    for step in range(final_steps):
        train_step(model,data,data['names'],optim,scaler,step,max(1,final_steps),SEED+100,device,final_events)
        if (step+1)%20==0:print(json.dumps({'phase':'final','step':step+1,'total':final_steps}),flush=True)
    model.eval();checkpoint=OUT/'BQ_ANGLE360_DUAL_POST.pt'
    torch.save({'model':snapshot(model),'architecture':'BQ32 dual theta/theta+180',
        'fusion':'equal-prior logsumexp of matching logits','angle_hypotheses':2,'image_size':32,
        'init_checkpoint':str(CHECKPOINT),'init_sha256':sha(CHECKPOINT),'best_selection_step':best_step,
        'final_steps':final_steps,'angle_supervision':False,'training_loss':'positive/negative matching only',
        'train_manifest_sha256':sha(CORPUS/'manifest.tsv')},checkpoint)
    # Diagnostics after final freeze; all 70 training symbols, including the
    # selection symbols, have now been used in training.
    train_metrics=evaluate(model,data,np.arange(len(data['rows'])),device,chunk=args.eval_chunk,
        save_path=OUT/'TRAIN_FIT_PREDICTIONS.csv',progress=500)
    test_data=load_test(data,device)
    test_metrics=evaluate(model,test_data,np.arange(len(test_data['rows'])),device,chunk=args.eval_chunk,
        save_path=OUT/'REUSED_SYNTHETIC_TEST_PREDICTIONS.csv',progress=200)
    result={'initial_checkpoint':str(CHECKPOINT),'initial_checkpoint_sha256':sha(CHECKPOINT),
        'checkpoint_sha256':sha(checkpoint),'angle_supervision':False,'trainable':'full model via matching loss',
        'training_loss':'matching CE + 0.5 * BCE','selection_train_labels':60,'selection_val_labels':10,
        'support_labels':70,'best_selection_step':best_step,'final_steps':final_steps,
        'selection_history':history,'selection_amp_overflows':events,'final_amp_overflows':final_events,
        'final_train_fit':train_metrics,'reused_synthetic_test':test_metrics,'test_is_clean':False,
        'train_manifest_sha256':sha(CORPUS/'manifest.tsv'),'split_sha256':sha(CORPUS/'split.json'),
        'elapsed_seconds':time.time()-start}
    (OUT/'METRICS_POST.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print('BQ_DUAL_POSTTRAIN_COMPLETE',flush=True)
    print(json.dumps({'best_selection_step':best_step,'final_steps':final_steps,
        'train_fit':train_metrics,'reused_synthetic_test':test_metrics},indent=2),flush=True)


if __name__=='__main__':main()
