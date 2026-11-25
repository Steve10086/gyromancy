#!/usr/bin/env python3
"""Two-stage field then BQ post-training on the round7 symbol corpus.

Select on ten held-out symbols first, then refit both stages on all 70 symbols.
The frozen four-warp aligner uses actual soft Dice, never a confidence head.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import time
from collections import defaultdict

import numpy as np
import torch

import topo_bq_tran_reconstruct as rec
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_rank_batch256 as batching
import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_frozen_fourwarp_pretrain as frozen
import topo_bq_dual_posttrain as old
from scipy.ndimage import distance_transform_edt
from topo_pm45_aspect_preserved import resize32_aspect

ROOT=rec.base.ROOT
OUT=ROOT/'build/topo_vector_calibration_round11/bq_quadrant_posttrain'
FIELD_DATA=ROOT/'build/topo_vector_calibration_round11/corpus_train_angle0_90_balanced'
MAIN_DATA=ROOT/'build/topo_vector_calibration_round9/corpus_train_angle360'
FIELD_INIT=ROOT/'build/topo_vector_calibration_round10/bq_tran_reconstruct_quadrant_equal_data/BEST.pt'
MAIN_INIT=ROOT/'build/topo_vector_calibration_round10/bq_quadrant_pixel_overlap/MODEL.pt'
SEED=4101
LR=3e-4
WD=1e-4
BATCH=64
EVAL_EVERY=40
PATIENCE=10


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def load_data(directory,device):
    if not (directory/'AUDIT.json').exists():raise FileNotFoundError(f'incomplete corpus: {directory}')
    with (directory/'manifest.tsv').open(encoding='utf8',newline='') as f:rows=list(csv.DictReader(f,delimiter='\t'))
    split=json.loads((directory/'split.json').read_text(encoding='utf8'))
    val=set(split['validation_symbols']);names=sorted({r['symbol'] for r in rows})
    if len(rows)!=10840 or len(names)!=70 or len(val)!=10:raise ValueError('unexpected round7 data')
    groups={n:[] for n in names};templates={}
    for i,r in enumerate(rows):
        r['structure']=r['symbol'];groups[r['symbol']].append(i)
        if r['split']!=('val' if r['symbol'] in val else 'train'):raise ValueError('symbol split mismatch')
        if r['symbol'] not in templates or r['template_id']<templates[r['symbol']][0]:
            templates[r['symbol']]=(r['template_id'],r['template_path'])
    masks=[rec.base.load_frame(str(directory/templates[n][1])) for n in names]
    if any(m.shape!=(32,32) for m in masks):raise ValueError('unexpected native template size')
    data={'rows':rows,'groups':groups,'names':names,'name_index':{n:i for i,n in enumerate(names)},
          'split':{'train':[n for n in names if n not in val],'val':sorted(val)},
          'corpus':directory,'templates':torch.from_numpy(np.stack(masks)[:,None]).to(device)}
    data=rec.prepare(data,device)
    if directory==FIELD_DATA:
        # Several distinct template shapes share one game symbol. Image and
        # angle reconstruction must target the actual source template, not
        # the single canonical template selected for symbol ranking.
        paths={r['template_id']:r['template_path'] for r in rows}
        ids=sorted(paths);extra=[]
        for template_id in ids:
            mask=rec.base.load_frame(str(directory/paths[template_id]))
            extra.append(resize32_aspect(mask).astype(np.uint8))
        extra=np.stack(extra)
        data['field_target_index']={name:len(names)+i for i,name in enumerate(ids)}
        data['target_masks']=torch.cat((data['target_masks'],torch.from_numpy(extra[:,None]).to(device)))
        dt=np.stack([distance_transform_edt(m==0)/16. for m in extra]).astype(np.float32)
        data['target_distances']=torch.cat((data['target_distances'],torch.from_numpy(dt[:,None]).to(device)))
    return data


def field_buckets(data,labels):
    result={}
    for name in labels:
        bins=[[] for _ in range(6)]
        for i in data['groups'][name]:
            angle=float(data['rows'][i]['angle'])
            if not 0<=angle<90:raise ValueError('field angle outside 0-90')
            bins[int(angle//15)].append(i)
        if any(not b for b in bins):raise ValueError(f'missing angle sector for {name}')
        result[name]=bins
    return result


def field_sample(data,buckets,labels,step,seed):
    rng=np.random.default_rng([seed,step]);selected=rng.choice(sorted(labels),16,replace=False);items=[]
    for i,name in enumerate(selected):
        # Four different sectors per symbol, balanced over each group of three.
        order=np.random.default_rng([seed,step,i//3]).permutation(6)
        for j in range(4):
            sector=int(order[(4*(i%3)+j)%6]);index=int(rng.choice(buckets[str(name)][sector]))
            template=data['rows'][index]['template_id']
            items.append((index,[data['field_target_index'][template]]))
    if len(items)!=BATCH:raise AssertionError('field batch mismatch')
    return items


def main_sample(data,labels,step,seed):
    rng=np.random.default_rng([seed,step]);names=sorted(labels);selected=rng.choice(names,16,replace=False);items=[]
    for name0 in selected:
        name=str(name0);others=[x for x in names if x!=name]
        for i in rng.choice(data['groups'][name],4,replace=False):
            chosen=rng.choice(others,7,replace=False)
            items.append((int(i),[data['name_index'][name]]+[data['name_index'][str(n)] for n in chosen]))
    return items


def subset(data,labels,count,seed):
    rng=np.random.default_rng(seed)
    return [int(i) for n in sorted(labels) for i in rng.choice(data['groups'][n],size=count,replace=False)]


def load_reused_test(main_data,device):
    directory=old.R7/'corpus_test'
    with (directory/'manifest.tsv').open(encoding='utf8',newline='') as f:rows=list(csv.DictReader(f,delimiter='\t'))
    names=sorted({r['symbol'] for r in rows})
    if len(rows)!=690 or len(names)!=18 or set(names)&set(main_data['names']):raise ValueError('unexpected reused test')
    paths={}
    for r in rows:
        if r['symbol'] not in paths or r['template_id']<paths[r['symbol']][0]:
            paths[r['symbol']]=(r['template_id'],r['template'].replace('\\','/'))
    masks=np.stack([old.frame(directory/paths[n][1]) for n in names])
    all_names=main_data['names']+names
    converted=[{'symbol':r['symbol'],'image_path':r['path'].replace('\\','/'),
                'resolution':r['resolution'],'angle':r['rotation']} for r in rows]
    return {'rows':converted,'corpus':directory,'names':all_names,
            'name_index':{name:i for i,name in enumerate(all_names)},
            'target_masks':torch.cat((main_data['target_masks'],torch.from_numpy(masks[:,None]).to(device)),dim=0)}


def field_evaluate(model,data,indices,device):
    items=[(i,[data['field_target_index'][data['rows'][i]['template_id']]]) for i in indices]
    dice=[];angle=[]
    model.eval()
    with torch.inference_mode():
        for _,part in batching.split_batches(data,items):
            q,_,t,_=rec.make_batch(data,part,device);out,params=model(q,t)
            dice.extend(rec.reconstruction_scores(out,t)[0].cpu().tolist())
            grid=rec.field.field_points(params,rec.base.unit_grid(32,32,len(part),device))
            vec,_=quad.field_orientation(grid);pred=torch.rad2deg(torch.atan2(vec[:,1],vec[:,0])).cpu().numpy()
            true=np.asarray([float(data['rows'][i]['angle']) for i,_ in part])
            angle.extend(np.abs((pred-true+180)%360-180).tolist())
    return {'cases':len(dice),'soft_dice_mean':float(np.mean(dice)),
            'angle_mae_deg':float(np.mean(angle)),'angle_within15':sum(x<=15 for x in angle)}


class Matcher(pixel.PixelOverlapMatcher):
    def score_pairs(self,q,ids,targets,template_maps=None):
        qt=self.aligner.query_tokens(q);aligned,selected=self.aligner.align(q,qt,ids)
        qm=self.bq.encode(aligned,None);flat=ids.flatten()
        if template_maps is None:
            unique,inverse=torch.unique(flat,sorted=True,return_inverse=True)
            maps=self.bq.encode(targets[unique].float(),None);tm=[m[inverse] for m in maps]
        else:tm=[m[flat] for m in template_maps]
        return self.bq.score_maps(qm,None,tm,None).reshape_as(ids),selected


def initial_matcher(field_weights,device):
    baseline,_=pixel.load_model(device)
    model=Matcher().to(device);model.load_state_dict(baseline.state_dict(),strict=True)
    model.aligner.field.load_state_dict(field_weights,strict=True)
    model.aligner.requires_grad_(False);return model


def main_evaluate(model,data,indices,device,query_batch=4,chunk=10,csv_path=None):
    names=data['names'];candidate=torch.arange(len(names),device=device);results=[];details=[]
    items=[(i,[data['name_index'][data['rows'][i]['symbol']]]) for i in indices]
    model.eval()
    with torch.inference_mode():
        maps=model.bq.encode(data['target_masks'].float(),None)
        for _,whole in batching.split_batches(data,items):
            for start in range(0,len(whole),query_batch):
                part=whole[start:start+query_batch]
                q=torch.cat([rec.base.get_query(data,i,device) for i,_ in part]);qt=model.aligner.query_tokens(q);scores=[]
                for j in range(0,len(names),chunk):
                    ids=candidate[j:j+chunk].view(1,-1).expand(len(q),-1)
                    aligned,_=model.aligner.align(q,qt,ids)
                    qm=model.bq.encode(aligned,None);tm=[m[ids.flatten()] for m in maps]
                    scores.append(model.bq.score_maps(qm,None,tm,None).reshape(len(q),-1).float())
                values=torch.cat(scores,1);order=values.argsort(1,descending=True)
                for z,(i,_) in enumerate(part):
                    row=data['rows'][i];true=data['name_index'][row['symbol']]
                    rank=int((order[z]==true).nonzero()[0])+1;results.append(rank)
                    if csv_path is not None:
                        details.append({'symbol':row['symbol'],'source_case':row.get('source_case',row['image_path']),
                            'variant':row.get('variant',0),'resolution':row['resolution'],'angle':row['angle'],
                            'rank':rank,'predicted_symbol':names[int(order[z,0])]})
    if csv_path is not None:
        with csv_path.open('w',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(details[0]));writer.writeheader();writer.writerows(details)
    return {'cases':len(results),'top1':sum(x==1 for x in results),'top3':sum(x<=3 for x in results)}


def save(path,model,opt,scaler,step,history,bestkey,beststep,stale,seed):
    tmp=path.with_suffix('.tmp')
    torch.save({'model':frozen.snapshot(model),'optimizer':opt.state_dict(),'scaler':scaler.state_dict(),
        'step':step,'history':history,'bestkey':bestkey,'beststep':beststep,'stale':stale,'seed':seed,
        'torch_rng':torch.get_rng_state(),'cuda_rng':torch.cuda.get_rng_state_all() if torch.cuda.is_available() else None,
        'numpy_rng':np.random.get_state(),'python_rng':random.getstate()},tmp)
    tmp.replace(path)


def load_progress(path,model,opt,scaler,seed):
    if not path.exists():return 0,[],None,0,0
    s=torch.load(path,map_location='cpu',weights_only=False)
    if s['seed']!=seed:raise ValueError('checkpoint seed mismatch')
    model.load_state_dict(s['model'],strict=True);opt.load_state_dict(s['optimizer']);scaler.load_state_dict(s['scaler'])
    torch.set_rng_state(s['torch_rng'])
    if s['cuda_rng'] is not None:torch.cuda.set_rng_state_all(s['cuda_rng'])
    np.random.set_state(s['numpy_rng']);random.setstate(s['python_rng'])
    return s['step'],s['history'],s['bestkey'],s['beststep'],s['stale']


def selection(stage,model,data,device,limit,microbatch):
    seed=SEED if stage=='field' else SEED+1
    rec.base.previous.seed_everything(seed);labels=data['split']['train'];val=data['split']['val']
    buckets=field_buckets(data,labels) if stage=='field' else None
    indices=subset(data,val,16 if stage=='field' else 32,SEED+9)
    opt=torch.optim.AdamW(model.parameters() if stage=='field' else model.bq.parameters(),lr=LR,weight_decay=WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    path=OUT/f'{stage.upper()}_SELECTION_CHECKPOINT.pt';bestpath=OUT/f'{stage.upper()}_SELECTION_BEST.pt'
    step,history,bestkey,beststep,stale=load_progress(path,model,opt,scaler,seed)
    if stage=='main':model.aligner.cache_templates(data['target_masks'])
    started=time.monotonic()
    while step<=limit:
        if step%EVAL_EVERY==0 and (not history or history[-1]['step']!=step):
            metrics=field_evaluate(model,data,indices,device) if stage=='field' else main_evaluate(model,data,indices,device)
            key=(metrics['soft_dice_mean'],-metrics['angle_mae_deg'],-step) if stage=='field' else (metrics['top1'],metrics['top3'],-step)
            history.append({'step':step,'metrics':metrics});print(json.dumps({'phase':stage+'_selection','step':step,**metrics}),flush=True)
            if bestkey is None or key>tuple(bestkey):
                bestkey=key;beststep=step;stale=0
                torch.save({'model':frozen.snapshot(model),'step':step,'metrics':metrics},bestpath)
            else:stale+=1
            save(path,model,opt,scaler,step,history,bestkey,beststep,stale,seed)
        if step==limit or stale>=PATIENCE:break
        if stage=='field':stats=quad.do_step(model,data,field_sample(data,buckets,labels,step,seed),opt,scaler,device)
        else:stats=frozen.train_step(model,data,main_sample(data,labels,step,seed),opt,scaler,device,microbatch)
        step+=1
        if step%10==0:
            save(path,model,opt,scaler,step,history,bestkey,beststep,stale,seed)
            print(json.dumps({'phase':stage+'_train','step':step,'seconds':round(time.monotonic()-started,1),'stats':stats}),flush=True)
    result={'selected_step':beststep,'steps_run':step,'history':history,'patience':PATIENCE,'max_steps':limit}
    (OUT/f'{stage.upper()}_SELECTION.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    return result


def refit(stage,model,data,device,steps,microbatch):
    seed=SEED+(100 if stage=='field' else 101);rec.base.previous.seed_everything(seed)
    labels=data['names'];buckets=field_buckets(data,labels) if stage=='field' else None
    opt=torch.optim.AdamW(model.parameters() if stage=='field' else model.bq.parameters(),lr=LR,weight_decay=WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    path=OUT/f'{stage.upper()}_FINAL_CHECKPOINT.pt'
    step,history,_,_,_=load_progress(path,model,opt,scaler,seed)
    if stage=='main':model.aligner.cache_templates(data['target_masks'])
    while step<steps:
        if stage=='field':stats=quad.do_step(model,data,field_sample(data,buckets,labels,step,seed),opt,scaler,device)
        else:stats=frozen.train_step(model,data,main_sample(data,labels,step,seed),opt,scaler,device,microbatch)
        step+=1
        if step%10==0 or step==steps:
            save(path,model,opt,scaler,step,history,None,steps,0,seed)
            print(json.dumps({'phase':stage+'_final','step':step,'total':steps,'stats':stats}),flush=True)
    torch.save({'model':frozen.snapshot(model),'step':steps},OUT/f'{stage.upper()}_FINAL.pt')


def preflight(data_field,data_main,device,microbatch):
    rec.base.previous.seed_everything(SEED)
    field=rec.ReconstructionField().to(device);field.load_state_dict(torch.load(FIELD_INIT,map_location='cpu',weights_only=False)['model'])
    fit=data_field['split']['train'];buckets=field_buckets(data_field,fit);items=field_sample(data_field,buckets,fit,0,SEED)
    before=frozen.snapshot(field);opt=torch.optim.AdamW(field.parameters(),lr=LR,weight_decay=WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    start=time.monotonic();fstats=quad.do_step(field,data_field,items,opt,scaler,device)
    if not any(not torch.equal(v,field.state_dict()[k].cpu()) for k,v in before.items()):raise AssertionError('field did not train')
    field_seconds=time.monotonic()-start
    model=initial_matcher(before,device);model.aligner.cache_templates(data_main['target_masks'])
    fit=data_main['split']['train'];items=main_sample(data_main,fit,0,SEED)
    before_field=frozen.snapshot(model.aligner.field);before_main=frozen.snapshot(model.bq)
    opt=torch.optim.AdamW(model.bq.parameters(),lr=LR,weight_decay=WD);start=time.monotonic()
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    mstats=frozen.train_step(model,data_main,items,opt,scaler,device,microbatch)
    if any(not torch.equal(v,model.aligner.field.state_dict()[k].cpu()) for k,v in before_field.items()):raise AssertionError('field changed')
    if any(p.grad is not None for p in model.aligner.field.parameters()):raise AssertionError('field gradient')
    if not any(not torch.equal(v,model.bq.state_dict()[k].cpu()) for k,v in before_main.items()):raise AssertionError('BQ did not train')
    print(json.dumps({'preflight':'passed','field_trainable':True,'field_seconds':round(field_seconds,2),
        'main_step_seconds':round(time.monotonic()-start,2),'field_frozen_in_main':True,
        'main_trainable':True,'field_stats':fstats,'main_stats':mstats,
        'peak_gpu_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None}),flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--device',default='cuda');p.add_argument('--preflight',action='store_true')
    p.add_argument('--max-steps',type=int,default=1000);p.add_argument('--microbatch',type=int,default=4)
    p.add_argument('--diagnostics-only',action='store_true');args=p.parse_args()
    device=torch.device(args.device);torch.set_num_threads(1)
    fd=load_data(FIELD_DATA,device);md=load_data(MAIN_DATA,device)
    if fd['names']!=md['names'] or fd['split']!=md['split']:raise ValueError('field/main split mismatch')
    if args.preflight:preflight(fd,md,device,args.microbatch);return
    if args.diagnostics_only:
        report=json.loads((OUT/'METRICS.json').read_text(encoding='utf8'))
        state=torch.load(OUT/'MAIN_FINAL.pt',map_location='cpu',weights_only=False)['model']
        field=torch.load(OUT/'FIELD_FINAL.pt',map_location='cpu',weights_only=False)['model']
        model=initial_matcher(field,device);model.load_state_dict(state,strict=True)
        model.aligner.cache_templates(md['target_masks'])
        indices=[i for n in md['split']['val'] for i in md['groups'][n]]
        fit=main_evaluate(model,md,indices,device,csv_path=OUT/'FINAL_FIT_PREDICTIONS.csv')
        test=load_reused_test(md,device);model.aligner.cache_templates(test['target_masks'])
        result=main_evaluate(model,test,list(range(len(test['rows']))),device,csv_path=OUT/'REUSED_TEST_PREDICTIONS.csv')
        if fit!=report['final_fit_on_former_validation_symbols'] or result!=report['reused_synthetic_test']:
            raise AssertionError(f'prediction replay mismatch {fit=} {result=}')
        print(json.dumps({'diagnostics_replayed':True,'fit':fit,'reused_test':result}),flush=True);return
    OUT.mkdir(parents=True,exist_ok=True)
    if (OUT/'METRICS.json').exists():raise FileExistsError('run already complete')
    metadata={'field_initial_sha256':sha(FIELD_INIT),'main_initial_sha256':sha(MAIN_INIT),
        'field_manifest_sha256':sha(FIELD_DATA/'manifest.tsv'),'main_manifest_sha256':sha(MAIN_DATA/'manifest.tsv'),
        'batch':BATCH,'microbatch':args.microbatch,'max_steps':args.max_steps,'eval_every':EVAL_EVERY,
        'patience':PATIENCE,'field_loss':'dice + symmetric distance + field penalty + 0.1 field angle',
        'main_loss':'8-way CE + 0.5 BCE; frozen field; actual 4-view soft Dice selection',
        'validation':'10 held-out symbols vs all 70 templates; 160 field cases and 320 main cases for checkpoint selection',
        'final_refit':'both stages restart from original pretraining weights and train all 70 symbols for selected steps',
        'top_n_filter':False}
    manifest=OUT/'CONFIG.json'
    if manifest.exists() and json.loads(manifest.read_text(encoding='utf8'))!=metadata:raise ValueError('run config changed')
    manifest.write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf8')
    field=rec.ReconstructionField().to(device);field.load_state_dict(torch.load(FIELD_INIT,map_location='cpu',weights_only=False)['model'])
    fs=selection('field',field,fd,device,args.max_steps,args.microbatch)
    field_selected=torch.load(OUT/'FIELD_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model']
    model=initial_matcher(field_selected,device)
    ms=selection('main',model,md,device,args.max_steps,args.microbatch)
    model.load_state_dict(torch.load(OUT/'MAIN_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model'],strict=True)
    model.aligner.cache_templates(md['target_masks'])
    full_val=[i for n in md['split']['val'] for i in md['groups'][n]]
    selected_validation=main_evaluate(model,md,full_val,device,csv_path=OUT/'SELECTION_VAL_PREDICTIONS.csv')
    print(json.dumps({'phase':'main_selection_full_validation',**selected_validation}),flush=True)
    field=rec.ReconstructionField().to(device);field.load_state_dict(torch.load(FIELD_INIT,map_location='cpu',weights_only=False)['model'])
    refit('field',field,fd,device,fs['selected_step'],args.microbatch)
    field_final=torch.load(OUT/'FIELD_FINAL.pt',map_location='cpu',weights_only=False)['model']
    model=initial_matcher(field_final,device)
    refit('main',model,md,device,ms['selected_step'],args.microbatch)
    model.aligner.cache_templates(md['target_masks'])
    final_fit=main_evaluate(model,md,full_val,device,csv_path=OUT/'FINAL_FIT_PREDICTIONS.csv')
    test=load_reused_test(md,device);model.aligner.cache_templates(test['target_masks'])
    reused_test=main_evaluate(model,test,list(range(len(test['rows']))),device,csv_path=OUT/'REUSED_TEST_PREDICTIONS.csv')
    print(json.dumps({'phase':'final_diagnostics','fit_heldout_symbols_after_refit':final_fit,
                      'reused_synthetic_test':reused_test}),flush=True)
    summary={**metadata,'field_selection':fs,'main_selection':ms,
             'selection_full_validation':selected_validation,'final_fit_on_former_validation_symbols':final_fit,
             'reused_synthetic_test':reused_test,'test_is_clean':False,
             'field_final_sha256':sha(OUT/'FIELD_FINAL.pt'),'model_final_sha256':sha(OUT/'MAIN_FINAL.pt')}
    (OUT/'METRICS.json').write_text(json.dumps(summary,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'complete':True,'field_selected_steps':fs['selected_step'],'main_selected_steps':ms['selected_step']}),flush=True)


if __name__=='__main__':main()
