#!/usr/bin/env python3
"""Compare field checkpoints on cases outside the checkpoint-selection set."""
import argparse
import json
from pathlib import Path

import torch

import topo_bq_liquid_postfit_angle as exp
import topo_bq_liquid_postfit_diagnostic as diag
import topo_bq_quadrant_posttrain as post


def main():
    parser=argparse.ArgumentParser();parser.add_argument('checkpoint',type=Path);args=parser.parse_args()
    torch.set_num_threads(1);device=torch.device('cuda');data=post.load_data(post.FIELD_DATA,device)
    selection=set(post.subset(data,data['split']['val'],16,post.SEED+9))
    held=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selection]
    train=post.subset(data,data['split']['train'],16,post.SEED+221)
    report={}
    for name,path in [('baseline',post.OUT/'FIELD_SELECTION_BEST.pt'),('candidate',args.checkpoint)]:
        model=exp.new_model(path,device)
        report[name]=diag.summarize(diag.evaluate(model,data,held+train,device,name))
    out=args.checkpoint.parent/'INDEPENDENT_COMPARISON.json'
    out.write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps({name:{split:result[split]['all'] for split in ('train','val')}
        for name,result in report.items()}),flush=True)


if __name__=='__main__':main()
