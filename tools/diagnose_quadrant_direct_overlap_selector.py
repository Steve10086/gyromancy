#!/usr/bin/env python3
"""Read-only candidate selection by actual overlap for all 80 templates.

For each query/template pair this diagnostic warps all four alternatives and
chooses the maximum overlap with that pair's template. It uses no ground-truth
identity, but needs four image samples and is not the single-warp deployment.
"""
import csv
import json
import time

import numpy as np
import torch
import torch.nn.functional as F

import eval_bq_quadrant_field_swap as direct
import topo_bq_tran_reconstruct as reconstruction


def align_all(field,q,qt,ids,targets):
    b,k=ids.shape;n=b*k
    tt=field.template_tokens[ids].reshape(n*4,16,128)
    query=qt[:,None,None].expand(b,k,4,16,128).reshape(n*4,16,128)
    attention,_=field.field.field_cross(query,tt,tt,need_weights=False)
    hidden=field.field.field_head[1](field.field.field_head[0](torch.cat((query,attention),-1).flatten(1)))
    params=field.field.field_head[2](hidden)
    unit=reconstruction.base.unit_grid(32,32,1,q.device)
    rotations=torch.stack([torch.rot90(unit,-i,(1,2))[0] for i in range(4)])
    grid=reconstruction.field.field_points(params,rotations.repeat(n,1,1,1))
    source=q.repeat_interleave(k*4,dim=0)
    warped=F.grid_sample(source,grid,mode='bilinear',padding_mode='zeros',align_corners=False)
    target=targets[ids.flatten()].float().repeat_interleave(4,dim=0)
    dice=reconstruction.reconstruction_scores(warped,target)[0].reshape(n,4)
    chosen=dice.argmax(1)
    return warped.reshape(n,4,1,32,32)[torch.arange(n,device=q.device),chosen]


def main():
    device=torch.device('cuda');data,model,_=direct.setup(device)
    rng=np.random.default_rng(reconstruction.base.SEED)
    indices=[int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name],size=4,replace=False)]
    items=[(i,[data['name_index'][data['rows'][i]['structure']]]) for i in indices]
    names=sorted(data['split']['val']);lookup={n:i for i,n in enumerate(names)}
    candidates=torch.tensor([data['name_index'][n] for n in names],device=device)
    rows=[];start=time.monotonic()
    with torch.inference_mode():
        tmaps=model.bq.encode(data['target_masks'].float(),None)
        for _,whole in reconstruction.batching.split_batches(data,items):
            for offset in range(0,len(whole),4):
                part=whole[offset:offset+4]
                q=torch.cat([reconstruction.base.get_query(data,i,device) for i,_ in part]);qt=model.aligner.query_tokens(q)
                scores=[]
                for i in range(0,len(names),16):
                    ids=candidates[i:i+16].view(1,-1).expand(len(q),-1)
                    aligned=align_all(model.aligner,q,qt,ids,data['target_masks'])
                    qm=model.bq.encode(aligned,None);tm=[m[ids.flatten()] for m in tmaps]
                    scores.append(model.bq.score_maps(qm,None,tm,None).reshape(len(q),-1).float())
                scores=torch.cat(scores,1).cpu().numpy()
                for j,(index,_) in enumerate(part):
                    raw=data['rows'][index];order=np.argsort(-scores[j])
                    rows.append({'structure':raw['structure'],'source_case':raw['source_case'],
                                 'variant':int(raw['variant']),'resolution':int(raw['resolution']),
                                 'true_angle':float(raw['angle'])%360,
                                 'rank':int(np.flatnonzero(order==lookup[raw['structure']])[0])+1})
    count=len(rows);result={'scope':'320 selection cases; each query compared against all 80 validation templates',
        'selection':'maximize soft Dice between each candidate warp and its own template; four warps per template; no identity labels used',
        'count':count,'top1':sum(r['rank']==1 for r in rows),'top3':sum(r['rank']<=3 for r in rows),
        'elapsed_seconds':time.monotonic()-start}
    with (direct.OUT/'OVERLAP_SELECTOR_320.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    (direct.OUT/'OVERLAP_SELECTOR_320.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
