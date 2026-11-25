#!/usr/bin/env python3
"""Short in-memory fitting probe, not a new comparable training run."""
import json
import time

import numpy as np
import torch

import topo_bq_s200_capacity as cap
import topo_bq_s200_residual_readout as residual
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec


def measure(model,data,items,device):
    dice=[];angles=[];model.eval()
    with torch.inference_mode():
        for _,part in cap.batching.split_batches(data,items):
            q,_,t,_=rec.make_batch(data,part,device);out,params=model(q,t)
            dice.extend(rec.reconstruction_scores(out,t)[0].cpu().tolist())
            grid=rec.field.field_points(params,rec.base.unit_grid(32,32,len(part),device))
            vec,_=quad.field_orientation(grid)
            pred=torch.rad2deg(torch.atan2(vec[:,1],vec[:,0])).cpu().numpy()
            true=np.array([float(data['rows'][i]['angle']) for i,_ in part])
            angles.extend(np.abs((pred-true+180)%360-180).tolist())
    return {'cases':len(dice),'dice':float(np.mean(dice)),'angle_mae':float(np.mean(angles))}


def main():
    torch.set_num_threads(1);device=torch.device('cuda');data,_=cap.load_s200(device)
    items=quad.sample_queries(data,quad.build_buckets(data),0)[:64]
    chosen={i for i,_ in items}
    other=[entry for entry in quad.sample_queries(data,quad.build_buckets(data),37) if entry[0] not in chosen][:64]
    report={'description':'each trained model separately fitted to the same fixed 64 pairs for 100 updates at lr 0.0003; fresh AdamW; no checkpoints are changed',
        'runs':{}}
    for arm in ('base4','residual4'):
        cap.base.previous.seed_everything(cap.SEED)
        model=(cap.create_model('base4',device) if arm=='base4' else residual.make_model('residual4',device))
        checkpoint=torch.load(cap.OUT/arm/'BEST.pt',map_location='cpu',weights_only=False)
        model.load_state_dict(checkpoint['model'],strict=True)
        opt=torch.optim.AdamW(model.parameters(),lr=.0003,weight_decay=cap.base.previous.BQ_WD)
        scaler=torch.amp.GradScaler('cuda')
        entry={'source_step':checkpoint['step'],'fixed_before':measure(model,data,items,device),
            'other_before':measure(model,data,other,device),'progress':[]}
        start=time.monotonic()
        for step in range(1,101):
            quad.do_step(model,data,items,opt,scaler,device)
            if step in (20,50,100):
                metric=measure(model,data,items,device);entry['progress'].append({'step':step,**metric})
                print(json.dumps({'arm':arm,'step':step,**metric}),flush=True)
        entry['other_after']=measure(model,data,other,device);entry['seconds']=time.monotonic()-start
        report['runs'][arm]=entry
    (cap.OUT/'FIXED_BATCH_DIAGNOSTIC.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps(report),flush=True)


if __name__=='__main__':main()
