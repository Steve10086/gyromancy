#!/usr/bin/env python3
"""Directly swap the 0-90 field into the previously trained frozen-warp BQ.

No weights are trained: retain the previous BQ and confidence checkpoints,
replace only the field checkpoint, regenerate its four rotated template tokens,
then evaluate all 80 unseen templates using the original validation protocol.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import time

import numpy as np
import torch

import topo_bq_frozen_fourwarp_pretrain as pipeline
import topo_bq_tran_reconstruct as reconstruction
import topo_bq_tran_four_rotations as rotations


base=reconstruction.base
ROOT=base.ROOT/'build/topo_vector_calibration_round10'
MAIN=ROOT/'bq_fourwarp_frozen_pretrain/BEST.pt'
FIELD=ROOT/'bq_tran_reconstruct_quadrant_equal_data/BEST.pt'
OUT=ROOT/'bq_quadrant_field_direct_swap'


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def setup(device,new_field=True):
    torch.set_num_threads(1)
    data=reconstruction.prepare(base.load_metadata(device),device)
    model=pipeline.FrozenWarpMatcher().to(device)
    main=torch.load(MAIN,map_location=device,weights_only=False)
    model.load_state_dict(main['model'],strict=True)
    before={k:v.detach().clone() for k,v in model.aligner.confidence.state_dict().items()}
    backbone={k:v.detach().clone() for k,v in model.bq.state_dict().items()}
    if new_field:
        field=torch.load(FIELD,map_location=device,weights_only=False)
        model.aligner.field.load_state_dict(field['model'],strict=True)
    if not all(torch.equal(v,model.aligner.confidence.state_dict()[k]) for k,v in before.items()):
        raise AssertionError('confidence changed')
    if not all(torch.equal(v,model.bq.state_dict()[k]) for k,v in backbone.items()):
        raise AssertionError('main model changed')
    model.eval();model.aligner.cache_templates(data['target_masks'])
    return data,model,main


def predict(model,data,items,device,chunk):
    q=torch.cat([base.get_query(data,i,device) for i,_ in items])
    names=sorted(data['split']['val'])
    candidate_ids=torch.tensor([data['name_index'][s] for s in names],device=device)
    with torch.inference_mode():
        qtokens=model.aligner.query_tokens(q)
        tmaps=model.bq.encode(data['target_masks'].float(),None)
        scores=[]
        for start in range(0,len(candidate_ids),chunk):
            ids=candidate_ids[start:start+chunk].view(1,-1).expand(len(q),-1)
            warped,_=model.aligner.align(q,qtokens,ids)
            qmaps=model.bq.encode(warped,None)
            selected=[m[ids.flatten()] for m in tmaps]
            logits=model.bq.score_maps(qmaps,None,selected,None)
            scores.append(logits.reshape(len(q),-1).float())
        scores=torch.cat(scores,dim=1)
        ids=torch.tensor([[ids[0]] for _,ids in items],device=device)
        selected,chosen=model.aligner.align(q,qtokens,ids)
        targets=data['target_masks'][ids[:,0]].float()
        selected_dice=reconstruction.reconstruction_scores(selected,targets)[0]
        hidden,dice,_,_=rotations.candidates(model.aligner.field,q,targets,
                                              model.aligner.template_tokens[ids[:,0]])
        expected=model.aligner.confidence(hidden).argmax(1)
        if not torch.equal(expected,chosen[:,0]):raise AssertionError('confidence selection mismatch')
        oracle=dice.max(dim=1).values
    return scores.cpu().numpy(),selected_dice.cpu().numpy(),oracle.cpu().numpy(),chosen[:,0].cpu().numpy(),dice.argmax(dim=1).cpu().numpy()


def metrics(rows):
    def stat(block):
        if not block:return {'count':0}
        return {'count':len(block),'top1':sum(x['rank']==1 for x in block),
                'top3':sum(x['rank']<=3 for x in block),
                'positive_selected_dice':float(np.mean([x['selected_dice'] for x in block])),
                'positive_oracle_dice':float(np.mean([x['oracle_dice'] for x in block])),
                'positive_selected_best_count':sum(x['selected_view']==x['best_view'] for x in block)}
    return {'all':stat(rows),'fixed_angles':{str(a):stat([r for r in rows if r['variant']==0 and abs(r['true_angle']-a)<1e-6]) for a in (0,30,45,60)},
            'random_angle_bins':{f'{a}-{a+45}':stat([r for r in rows if r['variant']!=0 and a<=r['true_angle']<a+45]) for a in range(0,360,45)},
            'by_resolution':{str(s):stat([r for r in rows if r['resolution']==s]) for s in (16,24,32,48,64,128)}}


def evaluate(data,model,indices,device,batch,chunk):
    names=sorted(data['split']['val']);lookup={n:i for i,n in enumerate(names)}
    items=[(int(i),[data['name_index'][data['rows'][int(i)]['structure']]]) for i in indices]
    output=[];begin=time.monotonic()
    # Cache the trainable main's 400 template feature maps once. The four
    # frozen-field views were separately cached during setup.
    with torch.inference_mode():
        main_templates=model.bq.encode(data['target_masks'].float(),None)
        candidates=torch.tensor([data['name_index'][s] for s in names],device=device)
        for _,whole in reconstruction.batching.split_batches(data,items):
            for offset in range(0,len(whole),batch):
                part=whole[offset:offset+batch];q=torch.cat([base.get_query(data,i,device) for i,_ in part])
                qt=model.aligner.query_tokens(q);scores=[]
                for start in range(0,len(names),chunk):
                    ids=candidates[start:start+chunk].view(1,-1).expand(len(q),-1)
                    warped,_=model.aligner.align(q,qt,ids)
                    qm=model.bq.encode(warped,None);tm=[t[ids.flatten()] for t in main_templates]
                    scores.append(model.bq.score_maps(qm,None,tm,None).reshape(len(q),-1).float())
                scores=torch.cat(scores,1).cpu().numpy()
                pos=torch.tensor([[ids[0]] for _,ids in part],device=device)
                warped,chosen=model.aligner.align(q,qt,pos);target=data['target_masks'][pos[:,0]].float()
                quality=reconstruction.reconstruction_scores(warped,target)[0]
                hidden,all_dice,_,_=rotations.candidates(model.aligner.field,q,target,model.aligner.template_tokens[pos[:,0]])
                prediction=model.aligner.confidence(hidden).argmax(1)
                if not torch.equal(chosen[:,0],prediction):raise AssertionError('vectorized selector differs')
                selected=quality.cpu().numpy();oracle=all_dice.max(1).values.cpu().numpy()
                selected_view=chosen[:,0].cpu().numpy();best_view=all_dice.argmax(1).cpu().numpy()
                for j,(index,_) in enumerate(part):
                    raw=data['rows'][index];order=np.argsort(-scores[j]);correct=lookup[raw['structure']]
                    output.append({'structure':raw['structure'],'source_case':raw['source_case'],
                        'variant':int(raw['variant']),'resolution':int(raw['resolution']),
                        'true_angle':float(raw['angle'])%360,'rank':int(np.flatnonzero(order==correct)[0])+1,
                        'predicted_structure':names[int(order[0])],
                        'selected_dice':float(selected[j]),'oracle_dice':float(oracle[j]),
                        'selected_view':int(selected_view[j]),'best_view':int(best_view[j])})
                done=len(output)
                if done//1000!=(done-len(part))//1000 or done==len(indices):
                    print(json.dumps({'eval_cases':done,'total':len(indices),'seconds':round(time.monotonic()-begin,1)}),flush=True)
    return output


def main():
    p=argparse.ArgumentParser();p.add_argument('--device',default='cuda');p.add_argument('--batch',type=int,default=4)
    p.add_argument('--chunk',type=int,default=16);p.add_argument('--preflight',action='store_true');args=p.parse_args()
    device=torch.device(args.device);data,model,mainckpt=setup(device)
    if args.preflight:
        selected=[(int(i),[data['name_index'][data['rows'][int(i)]['structure']]])
                  for i in base.previous.select_indices(data,'val')[:8]]
        group=next(part for _,part in reconstruction.batching.split_batches(data,selected) if len(part)>=2)
        with torch.inference_mode():
            both=predict(model,data,group,device,args.chunk)
            singles=[predict(model,data,[item],device,args.chunk) for item in group]
        logit_error=float(np.max(np.abs(both[0]-np.concatenate([s[0] for s in singles]))))
        dice_error=float(np.max(np.abs(both[1]-np.concatenate([s[1] for s in singles]))))
        if logit_error>1e-3 or dice_error>1e-5:raise AssertionError(f'batch parity failed {logit_error=} {dice_error=}')
        print(json.dumps({'preflight':'passed','cases':len(group),'score_max_error':logit_error,
                          'dice_max_error':dice_error,'backbone_step':mainckpt['step'],
                          'field_step':torch.load(FIELD,map_location='cpu',weights_only=False)['step']}),flush=True)
        return
    OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('METRICS.json','VAL_PREDICTIONS.csv','RUNNING.json')):
        raise FileExistsError('refusing to overwrite direct-swap evaluation')
    info={'method':'swap field only; keep previous pretrained BQ and previous confidence unchanged',
          'main_checkpoint':str(MAIN),'main_sha256':sha(MAIN),'main_step':mainckpt['step'],
          'field_checkpoint':str(FIELD),'field_sha256':sha(FIELD),'training':False,
          'confidence':'unchanged head trained on previous field features',
          'templates':'four rotated tokens precomputed with new field; correct and negative templates treated identically'}
    (OUT/'RUNNING.json').write_text(json.dumps(info,indent=2)+'\n',encoding='utf8')
    started=time.monotonic();indices=base.previous.select_indices(data,'val')
    rows=evaluate(data,model,indices,device,args.batch,args.chunk)
    with (OUT/'VAL_PREDICTIONS.csv').open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    result={**info,'validation':metrics(rows),'elapsed_seconds':time.monotonic()-started}
    (OUT/'METRICS.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink()
    print(json.dumps({'complete':True,'metrics':result['validation']['all']}),flush=True)


if __name__=='__main__':main()
