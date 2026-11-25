#!/usr/bin/env python3
"""Compare four-view overlap ranks for the old and S200 liquid fields."""
import csv
import json
from collections import defaultdict

import numpy as np
import torch

import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec

ROOT=post.ROOT/'build/topo_vector_calibration_round11'
OUT=ROOT/'bq_s200_investigation'
MODELS={'old':post.OUT/'FIELD_SELECTION_BEST.pt',
        's200':ROOT/'bq_quadrant_posttrain_symbolic_S200/FIELD_SELECTION_BEST.pt'}


def stats(rows):
    if not rows:return None
    return {'cases':len(rows),'top1':sum(r['rank']==1 for r in rows),
        'top3':sum(r['rank']<=3 for r in rows),'top8':sum(r['rank']<=8 for r in rows),
        'top16':sum(r['rank']<=16 for r in rows),
        'positive_dice':float(np.mean([r['positive_dice'] for r in rows])),
        'max_negative_dice':float(np.mean([r['max_negative_dice'] for r in rows])),
        'positive_minus_max_negative':float(np.mean([r['margin'] for r in rows]))}


def main():
    torch.set_num_threads(1);device=torch.device('cuda');data=post.load_data(post.MAIN_DATA,device)
    exclude=set(post.subset(data,data['split']['val'],32,post.SEED+9))
    indices=[i for n in data['split']['val'] for i in data['groups'][n] if i not in exclude]
    items=[(i,[data['name_index'][data['rows'][i]['symbol']]]) for i in indices]
    candidates=torch.arange(len(data['names']),device=device);rows=[]
    for name,path in MODELS.items():
        model=pixel.PixelOverlapWarp().to(device)
        model.field.load_state_dict(torch.load(path,map_location='cpu',weights_only=False)['model'],strict=True)
        model.cache_templates(data['target_masks'])
        with torch.inference_mode():
            for _,whole in post.batching.split_batches(data,items):
                for start in range(0,len(whole),4):
                    part=whole[start:start+4]
                    q=torch.cat([rec.base.get_query(data,i,device) for i,_ in part]);qt=model.query_tokens(q);scores=[]
                    for j in range(0,len(candidates),10):
                        ids=candidates[j:j+10].view(1,-1).expand(len(q),-1)
                        out,_=model.align(q,qt,ids);t=data['target_masks'][ids.flatten()].float()
                        scores.append(rec.reconstruction_scores(out,t)[0].reshape(len(q),-1))
                    scores=torch.cat(scores,1)
                    for j,(i,_) in enumerate(part):
                        r=data['rows'][i];truth=data['name_index'][r['symbol']]
                        positive=float(scores[j,truth]);other=scores[j].clone();other[truth]=-1
                        best=float(other.max());rank=int((scores[j]>scores[j,truth]).sum())+1
                        rows.append({'model':name,'row_index':i,'symbol':r['symbol'],'resolution':int(r['resolution']),
                            'angle_mod90':float(r['angle'])%90,'positive_dice':positive,
                            'max_negative_dice':best,'margin':positive-best,'rank':rank})
        print(json.dumps({'model':name,**stats([r for r in rows if r['model']==name])}),flush=True)
    report={}
    for model in MODELS:
        part=[r for r in rows if r['model']==model]
        report[model]={'all':stats(part),
            'by_symbol':{s:stats([r for r in part if r['symbol']==s]) for s in sorted({r['symbol'] for r in part})},
            'by_angle_mod90':{f'{15*i}-{15*i+15}':stats([r for r in part if 15*i<=r['angle_mod90']<15*(i+1)]) for i in range(6)}}
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/'PREFILTER.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    with (OUT/'PREFILTER.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)


if __name__=='__main__':main()
