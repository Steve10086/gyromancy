#!/usr/bin/env python3
"""Compare field checkpoints on the same resolution/angle strata in two corpora."""
import json
from collections import defaultdict

import numpy as np
import torch

import topo_bq_quadrant_posttrain as post
import topo_bq_tran as base
import topo_bq_tran_reconstruct as rec

OUT=post.ROOT/'build/topo_vector_calibration_round11/bq_template_rule_audit'


def main():
    torch.set_num_threads(1);device=torch.device('cuda')
    data=rec.prepare(base.load_metadata(device),device);rng=np.random.default_rng(6551)
    groups=defaultdict(list)
    for i,r in enumerate(data['rows']):
        angle=float(r['angle']);res=int(r['resolution'])
        if r['structure'] in data['split']['val'] and res in (16,24,32,48) and 0<=angle<90:
            groups[(r['structure'],res,int(angle//15))].append(i)
    chosen=[int(rng.choice(groups[key])) for key in sorted(groups)]
    items=[(i,[data['name_index'][data['rows'][i]['structure']]]) for i in chosen]
    reports={}
    for name,path in [('pretrained',post.FIELD_INIT),('post_selected60',post.OUT/'FIELD_SELECTION_BEST.pt'),
                      ('post_final70',post.OUT/'FIELD_FINAL.pt')]:
        model=rec.ReconstructionField().to(device)
        model.load_state_dict(torch.load(path,map_location='cpu',weights_only=False)['model'],strict=True)
        model.eval();scores=[];byres=defaultdict(list)
        with torch.inference_mode():
            for _,part in post.batching.split_batches(data,items):
                q,_,t,_=rec.make_batch(data,part,device);out,_=model(q,t)
                values=rec.reconstruction_scores(out,t)[0].cpu().tolist()
                for (i,_),v in zip(part,values):scores.append(v);byres[data['rows'][i]['resolution']].append(v)
        reports[name]={'n':len(scores),'soft_dice_mean':float(np.mean(scores)),
            'by_resolution':{k:{'n':len(v),'mean':float(np.mean(v))} for k,v in byres.items()}}
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/'PRETRAIN_HELDOUT_MATCHED_STRATA.json').write_text(json.dumps(reports,indent=2),encoding='utf8')
    print(json.dumps(reports),flush=True)


if __name__=='__main__':main()
