#!/usr/bin/env python3
"""Compare parameter, held-out reconstruction and cached-template CPU costs."""
import csv
import json
import time

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_liquid_postfit_diagnostic as diagnostic
import topo_bq_quadrant_posttrain as post
import topo_bq_s200_width_pareto as sweep
import topo_bq_tran_reconstruct as rec


def stats(rows):
    return {'cases':len(rows),'dice':float(np.mean([r['dice'] for r in rows])),
        'angle_mae_deg':float(np.mean([r['angle_error'] for r in rows])),
        'angle_within15_fraction':float(np.mean([r['angle_error']<=15 for r in rows]))}


def benchmark(model):
    """One 32px query against N pre-encoded templates, one rotation view."""
    torch.set_num_threads(1);model=model.cpu().eval();torch.manual_seed(912)
    q=(torch.rand(1,1,32,32)>.85).float()
    templates=(torch.rand(64,1,32,32)>.85).float()
    result={}
    with torch.inference_mode():
        tokens=model.tokens(model.encode(templates)).detach()
        for count in (1,64):
            target=tokens[:count]
            def call():
                qt=model.tokens(model.encode(q));qs=qt.expand(count,-1,-1)
                output,_=model.field_cross(qs,target,target,need_weights=False)
                p=model.field_head(torch.cat((qs,output),-1).flatten(1))
                grid=rec.field.field_points(p,rec.base.unit_grid(32,32,count,q.device))
                return F.grid_sample(q.expand(count,-1,-1,-1),grid,align_corners=False)
            for _ in range(8):call()
            times=[]
            for _ in range(40):
                start=time.perf_counter();call();times.append((time.perf_counter()-start)*1000)
            result[str(count)]={'median_ms':float(np.median(times)),'p90_ms':float(np.quantile(times,.9))}
    return result


def main():
    torch.set_num_threads(1);device=torch.device('cuda')
    data=post.load_data(post.FIELD_DATA,device)
    selection=set(post.subset(data,data['split']['val'],16,post.SEED+9))
    indices=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selection]
    report={'protocol':'S200 0-90; same 800 updates and batch, heldout posttraining synthetic cases; CPU one 32px input view and cached template tokens, single PyTorch CPU thread; timings exclude template encoding and game matcher',
        'arms':{}}
    cases=[]
    for width in sweep.WIDTHS:
        root=sweep.OUT/f'c{width}'
        m=json.loads((root/'METRICS.json').read_text(encoding='utf8'))
        entry={'parameters':m['params'],'best_step':m['best_step'],
            's200_train':m['train_sample']['all']['soft_dice_mean'],
            's200_val':m['validation_excluding_selection']['all']['soft_dice_mean'],
            's200_val_angle_mae':m['validation_excluding_selection']['final_field_angle']['all']['mae_deg'],
            'training_seconds_plus_evaluation':m['elapsed_seconds'],'post_heldout':{}}
        if m['best_step']==sweep.STEPS:
            entry['s200_step800']={'train_dice':entry['s200_train'],'val_dice':entry['s200_val'],
                'val_angle_mae_deg':entry['s200_val_angle_mae']}
        else:
            exact=json.loads((root/'METRICS_STEP800.json').read_text(encoding='utf8'))
            if exact['step']!=sweep.STEPS:raise ValueError('expected exact step-800 evaluation')
            entry['s200_step800']={'train_dice':exact['train']['all']['soft_dice_mean'],
                'val_dice':exact['val']['all']['soft_dice_mean'],
                'val_angle_mae_deg':exact['val']['final_field_angle']['all']['mae_deg']}
        for name in ('BEST','LAST'):
            state=torch.load(root/(name+'.pt'),map_location='cpu',weights_only=False)
            model=sweep.WidthField(width).to(device);model.load_state_dict(state['model'],strict=True)
            rows=diagnostic.evaluate(model,data,indices,device,f'c{width}_{name}');cases.extend(rows)
            entry['post_heldout'][name]={'step':state['step'],'all':stats(rows),
                'angle':{f'{i*15}-{(i+1)*15}':stats([r for r in rows if r['sector']==i]) for i in range(6)}}
            if name=='BEST':entry['cpu_cached_templates']=benchmark(model)
            del model
        report['arms'][str(width)]=entry
        print(json.dumps({'width':width,**entry}),flush=True)
    def frontier(metric):
        best=float('-inf');front=[]
        for width in sweep.WIDTHS:
            value=metric(report['arms'][str(width)])
            if value>best:
                best=value;front.append(width)
        return front
    report['frontier_s200_dice']=frontier(lambda x:x['s200_val'])
    report['frontier_s200_dice_step800']=frontier(lambda x:x['s200_step800']['val_dice'])
    report['frontier_post_dice_best']=frontier(lambda x:x['post_heldout']['BEST']['all']['dice'])
    report['frontier_post_dice_step800']=frontier(lambda x:x['post_heldout']['LAST']['all']['dice'])
    (sweep.OUT/'PARETO_COMPARISON.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    with (sweep.OUT/'POST_HELDOUT_CASES.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(cases[0]));w.writeheader();w.writerows(cases)
    print(json.dumps({'frontiers':{k:v for k,v in report.items() if k.startswith('frontier_')}}),flush=True)


if __name__=='__main__':main()
