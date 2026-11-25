#!/usr/bin/env python3
"""Compare near-0 and near-90 inputs of the same held-out project template."""
import csv
import json
from collections import defaultdict

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_fast_raster as raster
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
from topo_vector_template import template_to_structure

ROOT=post.ROOT/'build/topo_vector_calibration_round11'
OUT=ROOT/'bq_s200_investigation'
MODELS={'old':post.OUT/'FIELD_SELECTION_BEST.pt',
        's200':ROOT/'bq_quadrant_posttrain_symbolic_S200/FIELD_SELECTION_BEST.pt'}


def pad(image,side):
    h,w=image.shape;out=np.zeros((side,side),dtype=np.uint8)
    y=(side-h)//2;x=(side-w)//2;out[y:y+h,x:x+w]=image
    return out


def pixel_dice(a,b):
    side=max(a.shape[0],b.shape[0]);a=pad(a,side)>0;b=pad(b,side)>0
    return float(2*np.count_nonzero(a&b)/max(1,int(a.sum()+b.sum())))


def main():
    torch.set_num_threads(1);device=torch.device('cuda');data=post.load_data(post.FIELD_DATA,device)
    records=json.loads((post.ROOT/'build/topo_vector_calibration_round7/corpus_train/templates.json').read_text(encoding='utf8'))
    with (ROOT/'pretrain_templates_symbolic_v1/AUDIT_DESCRIPTORS.csv').open(encoding='utf8',newline='') as f:
        features={r['id']:r for r in csv.DictReader(f) if r['group']=='manual_val'}
    samples=[];groups=defaultdict(list)
    for tid,entry in sorted(records.items()):
        if entry['template']['symbol'] not in data['split']['val']:continue
        paths=template_to_structure(entry['template']).paths
        target=data['target_masks'][data['field_target_index'][tid]].float()
        for res in (16,24,32,48):
            for width in (1.0,2.0,3.0):
                pair=[]
                for angle in (1.0,89.0):
                    img,meta=raster.render(paths,angle,res,width)
                    q=rec.base.native_square((img<128).astype(np.uint8))
                    sample={'id':tid,'resolution':res,'width':width,'true_angle':angle,
                        'target':target,'q':q,'connected':bool(meta['connected'])}
                    groups[q.shape[0]].append(sample);pair.append(sample)
                samples.append({'id':tid,'resolution':res,'width':width,'symmetry90':float(features[tid]['symmetry_90']),
                    'pixel_dice':pixel_dice(pair[0]['q'],pair[1]['q']),'samples':pair})
    rows=[]
    for name,path in MODELS.items():
        model=rec.ReconstructionField().to(device)
        model.load_state_dict(torch.load(path,map_location='cpu',weights_only=False)['model'],strict=True);model.eval()
        with torch.inference_mode():
            for _,block in sorted(groups.items()):
                for start in range(0,len(block),128):
                    part=block[start:start+128]
                    q=torch.from_numpy(np.stack([r['q'] for r in part])[:,None]).to(device).float()
                    t=torch.stack([r['target'] for r in part]);features4=F.adaptive_avg_pool2d(model.encode(q),(4,4)).flatten(1)
                    output,params=model(q,t)
                    grid=rec.field.field_points(params,rec.base.unit_grid(32,32,len(q),device));vec,_=quad.field_orientation(grid)
                    pred=torch.rad2deg(torch.atan2(vec[:,1],vec[:,0])).cpu().numpy()
                    for j,r in enumerate(part):
                        r[name]={'angle':float(pred[j]),'features':features4[j].cpu().numpy()}
        for pair in samples:
            a,b=pair['samples'];fa=a[name]['features'];fb=b[name]['features']
            cosine=float(np.dot(fa,fb)/max(np.linalg.norm(fa)*np.linalg.norm(fb),1e-9))
            delta=(b[name]['angle']-a[name]['angle']+180)%360-180
            rows.append({k:v for k,v in pair.items() if k!='samples'}|{'model':name,
                'predicted_at_1':a[name]['angle'],'predicted_at_89':b[name]['angle'],
                'predicted_angle_difference':delta,'feature_cosine':cosine,
                'both_connected':int(a['connected'] and b['connected'])})
    def stats(block):
        if not block:return None
        return {'pairs':len(block),'templates':len({r['id'] for r in block}),
            **{key:float(np.mean([r[key] for r in block])) for key in
               ('pixel_dice','feature_cosine','predicted_at_1','predicted_at_89','predicted_angle_difference')},
            'both_connected':sum(r['both_connected'] for r in block)}
    result={}
    for name in MODELS:
        part=[r for r in rows if r['model']==name]
        result[name]={'all':stats(part),'high_symmetry_90':stats([r for r in part if r['symmetry90']>=.4]),
            'low_symmetry_90':stats([r for r in part if r['symmetry90']<.4]),
            'by_resolution':{str(z):stats([r for r in part if r['resolution']==z]) for z in (16,24,32,48)}}
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/'ENDPOINT_AMBIGUITY.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    with (OUT/'ENDPOINT_AMBIGUITY.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
