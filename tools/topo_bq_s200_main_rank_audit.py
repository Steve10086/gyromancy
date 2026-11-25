#!/usr/bin/env python3
"""Replay previous main checkpoint and pair its ranks with the S200 run."""
import csv
import json
from collections import defaultdict

import torch

import topo_bq_quadrant_posttrain as post

ROOT=post.ROOT/'build/topo_vector_calibration_round11'
OUT=ROOT/'bq_s200_investigation'


def key(r):return (r['symbol'],r['source_case'],str(r.get('variant',0)),str(r['resolution']))


def read(path):
    with path.open(encoding='utf8',newline='') as f:return {key(r):r for r in csv.DictReader(f)}


def summarize(keys,old,new):
    if not keys:return None
    prev=[int(old[k]['rank']) for k in keys];curr=[int(new[k]['rank']) for k in keys]
    return {'cases':len(keys),'old_top1':sum(x==1 for x in prev),'s200_top1':sum(x==1 for x in curr),
        'old_top3':sum(x<=3 for x in prev),'s200_top3':sum(x<=3 for x in curr),
        'old_correct_new_wrong':sum(a==1 and b!=1 for a,b in zip(prev,curr)),
        'old_wrong_new_correct':sum(a!=1 and b==1 for a,b in zip(prev,curr))}


def main():
    torch.set_num_threads(1);device=torch.device('cuda');OUT.mkdir(parents=True,exist_ok=True)
    data=post.load_data(post.MAIN_DATA,device)
    out=OUT/'OLD_MAIN_SELECTION_VAL.csv'
    if not out.exists():
        field=torch.load(post.OUT/'FIELD_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model']
        model=post.initial_matcher(field,device)
        model.load_state_dict(torch.load(post.OUT/'MAIN_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model'],strict=True)
        model.aligner.cache_templates(data['target_masks'])
        allval=[i for n in data['split']['val'] for i in data['groups'][n]]
        metrics=post.main_evaluate(model,data,allval,device,csv_path=out)
        print(json.dumps({'baseline_replay':metrics}),flush=True)
    old=read(out);new=read(ROOT/'bq_quadrant_posttrain_symbolic_S200/SELECTION_VAL_PREDICTIONS.csv')
    if old.keys()!=new.keys():raise ValueError('candidate records differ')
    selected=post.subset(data,data['split']['val'],32,post.SEED+9)
    excluded={key(data['rows'][i]) for i in selected}
    remaining=[k for k in old if k not in excluded]
    if len(remaining)!=1160:raise AssertionError('unexpected remaining selection size')
    results={'all_val':summarize(list(old),old,new),'excluding_320_selection':summarize(remaining,old,new),
        'by_symbol':{},'by_resolution':{},'by_angle_mod90':{}}
    for symbol in sorted({k[0] for k in remaining}):
        results['by_symbol'][symbol]=summarize([k for k in remaining if k[0]==symbol],old,new)
    for z in (16,24,32,48):
        results['by_resolution'][str(z)]=summarize([k for k in remaining if int(k[3])==z],old,new)
    for sector in range(6):
        results['by_angle_mod90'][f'{sector*15}-{sector*15+15}']=summarize(
            [k for k in remaining if sector*15<=float(old[k]['angle'])%90<sector*15+15],old,new)
    (OUT/'MAIN_RANK_COMPARISON.json').write_text(json.dumps(results,indent=2),encoding='utf8')
    print(json.dumps(results),flush=True)


if __name__=='__main__':main()
