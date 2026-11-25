#!/usr/bin/env python3
"""Replay S200 and prior 4x4 fields on identical posttrain positive pairs.

Both single-view diagnostics and the deployed four-view overlap selection use
the actual source template for each case. No classifier or game accuracy is
inferred. The 60/10 held-out split and sampling match the original pipeline.
"""
import csv
import json
from collections import defaultdict

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec

ROOT=post.ROOT/'build/topo_vector_calibration_round11'
OUT=ROOT/'bq_s200_investigation'
CHECKPOINTS={
    'old_pretrain':post.FIELD_INIT,
    's200_pretrain':ROOT/'bq_sync_pretrain_4x4_symbolic_S200/BEST.pt',
    'old_posttrain':post.OUT/'FIELD_SELECTION_BEST.pt',
    's200_posttrain':ROOT/'bq_quadrant_posttrain_symbolic_S200/FIELD_SELECTION_BEST.pt',
}


def evaluate(model_name,path,data,indices,device):
    model=rec.ReconstructionField().to(device)
    model.load_state_dict(torch.load(path,map_location='cpu',weights_only=False)['model'],strict=True)
    model.eval();aligner=pixel.PixelOverlapWarp().to(device)
    aligner.field.load_state_dict(model.state_dict(),strict=True);aligner.cache_templates(data['target_masks'])
    use_four=model_name in ('old_posttrain','s200_posttrain')
    items=[(i,[data['field_target_index'][data['rows'][i]['template_id']]]) for i in indices]
    rows=[]
    with torch.inference_mode():
        for _,part in post.batching.split_batches(data,items):
            q,qd,t,td=rec.make_batch(data,part,device);out,p=model(q,t)
            single,_,hard=rec.reconstruction_scores(out,t)
            ident=F.grid_sample(q,rec.base.unit_grid(32,32,len(q),device),align_corners=False)
            identity=rec.reconstruction_scores(ident,t)[0]
            _,outside=rec.geometry_per_case(p,q,qd,t,td)
            grid=rec.field.field_points(p,rec.base.unit_grid(32,32,len(q),device))
            vec,_=quad.field_orientation(grid)
            predicted=torch.rad2deg(torch.atan2(vec[:,1],vec[:,0])).cpu().numpy()
            raw=torch.rad2deg(torch.atan2(p[:,1],p[:,0])).cpu().numpy()
            if use_four:
                qt=aligner.query_tokens(q)
                ids=torch.tensor([ids for _,ids in part],device=device,dtype=torch.long)
                chosen,views=aligner.align(q,qt,ids)
                four=rec.reconstruction_scores(chosen,t)[0]
                if torch.any(four+1e-3<single):
                    delta=four-single
                    worst=int(torch.argmin(delta))
                    raise AssertionError(f'four-view overlap fell below its zero-view candidate: '
                        f'{model_name=} {len(part)=} row={part[worst][0]} single={float(single[worst])} '
                        f'four={float(four[worst])} view={int(views[worst,0])} min_delta={float(delta.min())}')
                four=four.cpu().numpy();views=views[:,0].cpu().numpy()
            vals=[x.cpu().numpy() for x in (single,hard,identity,outside)]
            for j,(i,_) in enumerate(part):
                r=data['rows'][i];angle=float(r['angle']);err=(float(predicted[j])-angle+180)%360-180
                rows.append({'model':model_name,'row_index':i,'symbol':r['symbol'],'template_id':r['template_id'],
                    'split':r['split'],'resolution':int(r['resolution']),'angle':angle,'sector':int(angle//15),
                    'width32':float(r['stroke_width_32']),'length_applied':int(r['length_applied']),
                    'predicted_angle':float(predicted[j]),'signed_angle_error':err,'absolute_angle_error':abs(err),
                    'raw_angle':float(raw[j]),'dice':float(vals[0][j]),'hard_iou':float(vals[1][j]),
                    'identity_dice':float(vals[2][j]),'outside_fraction':float(vals[3][j]),
                    'four_view_dice':float(four[j]) if use_four else '',
                    'four_view_selected':int(views[j]) if use_four else ''})
    return rows


def stats(rows):
    if not rows:return None
    keys=('dice','hard_iou','identity_dice','signed_angle_error','absolute_angle_error','outside_fraction')
    result={'cases':len(rows),**{k:float(np.mean([r[k] for r in rows])) for k in keys}}
    result['outside_fraction_at_least_10pct']=sum(r['outside_fraction']>=.1 for r in rows)
    if rows[0]['four_view_dice']!='':
        result['four_view_dice']=float(np.mean([r['four_view_dice'] for r in rows]))
        result['four_view_selection']={str(k):sum(r['four_view_selected']==k for r in rows) for k in range(4)}
    return result


def summarize(rows):
    out={}
    for model in CHECKPOINTS:
        out[model]={}
        for split in ('train','val'):
            group=[r for r in rows if r['model']==model and r['split']==split]
            out[model][split]={'all':stats(group),
                'sectors':{f'{i*15}-{i*15+15}':stats([r for r in group if r['sector']==i]) for i in range(6)},
                'resolution':{str(z):stats([r for r in group if r['resolution']==z]) for z in (16,24,32,48)},
                'length':{str(x):stats([r for r in group if r['length_applied']==x]) for x in (0,1)},
                'symbol':{n:stats([r for r in group if r['symbol']==n]) for n in sorted({r['symbol'] for r in group})}}
    return out


def main():
    torch.set_num_threads(1);device=torch.device('cuda');OUT.mkdir(parents=True,exist_ok=True)
    data=post.load_data(post.FIELD_DATA,device)
    selection=set(post.subset(data,data['split']['val'],16,post.SEED+9))
    held=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selection]
    train=post.subset(data,data['split']['train'],16,post.SEED+221)
    indices=train+held;rows=[]
    for name,path in CHECKPOINTS.items():
        measured=evaluate(name,path,data,indices,device);rows.extend(measured)
        print(json.dumps({'model':name,'train':stats([r for r in measured if r['split']=='train']),
            'heldout':stats([r for r in measured if r['split']=='val'])}),flush=True)
    with (OUT/'CASES.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    (OUT/'REPORT.json').write_text(json.dumps(summarize(rows),indent=2),encoding='utf8')


if __name__=='__main__':main()
