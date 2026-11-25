#!/usr/bin/env python3
"""Replay the game's top-22 overlap filter plus main scorer on held-out cases."""
import csv
import json

import torch

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec

ROOT=post.ROOT/'build/topo_vector_calibration_round11'
OUT=ROOT/'bq_s200_investigation'
MODELS={'old':post.OUT,'s200':ROOT/'bq_quadrant_posttrain_symbolic_S200'}
TOPK=22


def main():
    torch.set_num_threads(1);device=torch.device('cuda');data=post.load_data(post.MAIN_DATA,device)
    excluded=set(post.subset(data,data['split']['val'],32,post.SEED+9))
    indices=[i for n in data['split']['val'] for i in data['groups'][n] if i not in excluded]
    items=[(i,[data['name_index'][data['rows'][i]['symbol']]]) for i in indices]
    candidates=torch.arange(len(data['names']),device=device);rows=[]
    for name,root in MODELS.items():
        field=torch.load(root/'FIELD_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model']
        model=post.initial_matcher(field,device)
        model.load_state_dict(torch.load(root/'MAIN_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model'],strict=True)
        model.aligner.cache_templates(data['target_masks']);model.eval()
        with torch.inference_mode():
            tmaps=model.bq.encode(data['target_masks'].float(),None)
            for _,whole in post.batching.split_batches(data,items):
                for start in range(0,len(whole),4):
                    part=whole[start:start+4]
                    q=torch.cat([rec.base.get_query(data,i,device) for i,_ in part]);qt=model.aligner.query_tokens(q)
                    scores=[];overlap=[]
                    for j in range(0,len(candidates),10):
                        ids=candidates[j:j+10].view(1,-1).expand(len(q),-1)
                        warped,_=model.aligner.align(q,qt,ids)
                        target=data['target_masks'][ids.flatten()].float()
                        overlap.append(rec.reconstruction_scores(warped,target)[0].reshape(len(q),-1))
                        qm=model.bq.encode(warped,None);tm=[m[ids.flatten()] for m in tmaps]
                        scores.append(model.bq.score_maps(qm,None,tm,None).reshape(len(q),-1).float())
                    scores=torch.cat(scores,1);overlap=torch.cat(overlap,1)
                    chosen=overlap.topk(TOPK,dim=1).indices
                    for j,(i,_) in enumerate(part):
                        r=data['rows'][i];true=data['name_index'][r['symbol']]
                        all_order=scores[j].argsort(descending=True)
                        retained=chosen[j];kept=bool((retained==true).any())
                        filtered_order=retained[scores[j,retained].argsort(descending=True)]
                        rank=int((filtered_order==true).nonzero()[0])+1 if kept else 0
                        rows.append({'model':name,'row_index':i,'symbol':r['symbol'],'resolution':r['resolution'],
                            'angle':r['angle'],'retained':int(kept),
                            'full_rank':int((all_order==true).nonzero()[0])+1,'filtered_rank':rank,
                            'full_top1_symbol':data['names'][int(all_order[0])],
                            'filtered_top1_symbol':data['names'][int(filtered_order[0])]})
        part=[r for r in rows if r['model']==name]
        print(json.dumps({'model':name,'cases':len(part),'retained':sum(r['retained'] for r in part),
            'full_top1':sum(r['full_rank']==1 for r in part),'filtered_top1':sum(r['filtered_rank']==1 for r in part),
            'filtered_top3':sum(0<r['filtered_rank']<=3 for r in part)}),flush=True)
    report={}
    for name in MODELS:
        part=[r for r in rows if r['model']==name]
        report[name]={'cases':len(part),'retained':sum(r['retained'] for r in part),
            'full_top1':sum(r['full_rank']==1 for r in part),'filtered_top1':sum(r['filtered_rank']==1 for r in part),
            'filtered_top3':sum(0<r['filtered_rank']<=3 for r in part)}
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/'RUNTIME_FILTER.json').write_text(json.dumps({'top_k':TOPK,'candidates':len(candidates),'models':report},indent=2),encoding='utf8')
    with (OUT/'RUNTIME_FILTER.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)


if __name__=='__main__':main()
