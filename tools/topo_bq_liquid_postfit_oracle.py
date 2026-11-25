#!/usr/bin/env python3
"""Optimize each field directly to probe its representation, not a predictor."""
import csv
import json

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_liquid_postfit_diagnostic as diag
import topo_bq_liquid_postfit_angle as exp
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec


def main():
    torch.set_num_threads(1); device=torch.device('cuda')
    data=post.load_data(post.FIELD_DATA,device)
    selection=set(post.subset(data,data['split']['val'],16,post.SEED+9))
    held=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selection]
    train=post.subset(data,data['split']['train'],16,post.SEED+221)
    models={'baseline':post.OUT/'FIELD_SELECTION_BEST.pt','explicit_rotation':exp.OUT/'SELECTION_BEST.pt'}
    report={}
    for name,path in models.items():
        rows=diag.evaluate(exp.new_model(path,device),data,held+train,device,name)
        report[name]=diag.summarize(rows)
    # Fixed matched pairs span all held-out structures and angle bins. Directly
    # optimize free field parameters for each target: impossible at inference,
    # and only a lower bound on what the field family could fit.
    sample=[i for i in diag.indices(data) if data['rows'][i]['split']=='val' and i not in selection]
    items=[(i,[data['field_target_index'][data['rows'][i]['template_id']]]) for i in sample]
    model=exp.new_model(models['baseline'],device).eval(); rows=[]
    for _,part in post.batching.split_batches(data,items):
        q,qd,t,td=rec.make_batch(data,part,device)
        with torch.no_grad(): initial=model.field_parameters(q,t).detach()
        params=torch.nn.Parameter(initial.clone()); opt=torch.optim.Adam([params],lr=0.03)
        with torch.no_grad():
            initial_out=F.grid_sample(q,rec.field.field_points(initial,rec.base.unit_grid(32,32,len(part),device)),align_corners=False)
            best=rec.reconstruction_scores(initial_out,t)[0].detach()
        for _ in range(200):
            opt.zero_grad()
            out=F.grid_sample(q,rec.field.field_points(params,rec.base.unit_grid(32,32,len(part),device)),align_corners=False)
            dice=rec.reconstruction_scores(out,t)[0]
            # Pixel overlap itself is the objective; best score across all
            # iterations is tracked separately for each sample.
            loss=(1-dice).mean()+1e-5*params[:,2:].square().mean()
            loss.backward();opt.step()
            best=torch.maximum(best,dice.detach())
        for j,(i,_) in enumerate(part):
            r=data['rows'][i]
            rows.append({'symbol':r['symbol'],'resolution':r['resolution'],'angle':float(r['angle']),
                'baseline_dice':float(rec.reconstruction_scores(initial_out,t)[0][j]),'oracle_dice':float(best[j])})
    report['direct_field_optimization']={'cases':len(rows),'baseline':float(np.mean([r['baseline_dice'] for r in rows])),
        'optimized':float(np.mean([r['oracle_dice'] for r in rows])),
        'by_resolution':{str(z):{'n':len(b),'baseline':float(np.mean([r['baseline_dice'] for r in b])),
            'optimized':float(np.mean([r['oracle_dice'] for r in b]))} for z in (16,24,32,48)
            if (b:=[r for r in rows if int(r['resolution'])==z])}}
    exp.OUT.mkdir(parents=True,exist_ok=True)
    with (exp.OUT/'ORACLE_CASES.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=rows[0].keys());w.writeheader();w.writerows(rows)
    (exp.OUT/'INDEPENDENT_VALIDATION.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps(report),flush=True)


if __name__=='__main__': main()
