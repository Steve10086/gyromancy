#!/usr/bin/env python3
"""Measure overlap-only candidate recall without running the BQ scorer."""
import csv
import json

import numpy as np
import torch

import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_tran_reconstruct as rec


def main():
    device=torch.device('cuda');torch.set_num_threads(1)
    data=rec.prepare(rec.base.load_metadata(device),device);model,_=pixel.load_model(device)
    model.aligner.cache_templates(data['target_masks'])
    rng=np.random.default_rng(rec.base.SEED)
    cases=[int(i) for n in sorted(data['split']['val']) for i in rng.choice(data['groups'][n],size=4,replace=False)]
    items=[(i,[data['name_index'][data['rows'][i]['structure']]]) for i in cases]
    names=sorted(data['split']['val']);lookup={n:i for i,n in enumerate(names)}
    candidate_ids=torch.tensor([data['name_index'][n] for n in names],device=device)
    rows=[]
    with torch.inference_mode():
        for _,whole in rec.batching.split_batches(data,items):
            for offset in range(0,len(whole),4):
                part=whole[offset:offset+4]
                q=torch.cat([rec.base.get_query(data,i,device) for i,_ in part]);qt=model.aligner.query_tokens(q)
                scores=[]
                for start in range(0,len(names),16):
                    ids=candidate_ids[start:start+16].view(1,-1).expand(len(q),-1)
                    image,_=model.aligner.align(q,qt,ids)
                    target=data['target_masks'][ids.flatten()].float()
                    scores.append(rec.reconstruction_scores(image,target)[0].reshape(len(q),-1))
                scores=torch.cat(scores,dim=1).cpu().numpy()
                for j,(index,_) in enumerate(part):
                    raw=data['rows'][index];order=np.argsort(-scores[j]);correct=lookup[raw['structure']]
                    rows.append({'structure':raw['structure'],'source_case':raw['source_case'],
                        'variant':int(raw['variant']),'resolution':int(raw['resolution']),
                        'true_angle':float(raw['angle'])%360,
                        'overlap_rank':int(np.flatnonzero(order==correct)[0])+1})
    count=len(rows)
    result={'scope':'same 320 repeatedly used validation cases; all 80 held-out templates, no BQ scoring; top-k recall only',
            'count':count,'recall':{str(k):sum(x['overlap_rank']<=k for x in rows) for k in (1,2,4,8,16,32,64,80)}}
    with (pixel.OUT/'PIXEL_PREFILTER_320.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    (pixel.OUT/'PIXEL_PREFILTER_320.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
