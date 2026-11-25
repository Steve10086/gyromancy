#!/usr/bin/env python3
"""Cross-swap frozen fields and main scorers on identical validation inputs."""
import csv
import json

import torch

import topo_bq_quadrant_posttrain as post

ROOT=post.ROOT/'build/topo_vector_calibration_round11'
OUT=ROOT/'bq_s200_investigation'
NEW=ROOT/'bq_quadrant_posttrain_symbolic_S200'


def main():
    torch.set_num_threads(1);device=torch.device('cuda');OUT.mkdir(parents=True,exist_ok=True)
    data=post.load_data(post.MAIN_DATA,device)
    exclude=set(post.subset(data,data['split']['val'],32,post.SEED+9))
    indices=[i for n in data['split']['val'] for i in data['groups'][n] if i not in exclude]
    if len(indices)!=1160:raise ValueError('unexpected held-out sample size')
    fields={'old':torch.load(post.OUT/'FIELD_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model'],
            's200':torch.load(NEW/'FIELD_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model']}
    weights={'old':torch.load(post.OUT/'MAIN_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model'],
             's200':torch.load(NEW/'MAIN_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model']}
    result={}
    for main,field in (('old','s200'),('s200','old')):
        model=post.initial_matcher(fields[field],device)
        model.load_state_dict(weights[main],strict=True)
        model.aligner.field.load_state_dict(fields[field],strict=True)
        model.aligner.cache_templates(data['target_masks'])
        tag=f'{main}_main_{field}_field'
        result[tag]=post.main_evaluate(model,data,indices,device,csv_path=OUT/(tag+'.csv'))
        print(json.dumps({tag:result[tag]}),flush=True)
    (OUT/'FIELD_SWAP.json').write_text(json.dumps(result,indent=2),encoding='utf8')


if __name__=='__main__':main()
