#!/usr/bin/env python3
"""At zero rotation, rerender the actual vector templates with game-style inputs."""
import csv
import json
from collections import defaultdict

import numpy as np
import torch

import topo_bq_fast_raster as raster
import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
from topo_vector_template import template_to_structure

ROOT=post.ROOT/'build/topo_vector_calibration_round11'
OUT=ROOT/'bq_s200_investigation'
MODELS={'old':post.OUT/'FIELD_SELECTION_BEST.pt',
    's200':ROOT/'bq_quadrant_posttrain_symbolic_S200/FIELD_SELECTION_BEST.pt'}


def main():
    torch.set_num_threads(1);device=torch.device('cuda');data=post.load_data(post.FIELD_DATA,device)
    records=json.loads((post.ROOT/'build/topo_vector_calibration_round7/corpus_train/templates.json').read_text(encoding='utf8'))
    items=defaultdict(list)
    names=sorted(tid for tid,e in records.items() if e['template']['symbol'] in data['split']['val'])
    name_index={n:i for i,n in enumerate(names)}
    masks=torch.stack([data['target_masks'][data['field_target_index'][n]].float() for n in names])
    for tid,entry in sorted(records.items()):
        if entry['template']['symbol'] not in data['split']['val']:continue
        paths=template_to_structure(entry['template']).paths
        target=data['target_masks'][data['field_target_index'][tid]].float()
        for resolution in (16,24,32,48):
            for width in (1.0,2.0,3.0):
                image,meta=raster.render(paths,0,resolution,width)
                q=rec.base.native_square((image<128).astype(np.uint8))
                items[q.shape[0]].append({'id':tid,'resolution':resolution,'width':width,
                    'connected':meta['connected'],'q':q,'target':target})
    rows=[]
    for name,path in MODELS.items():
        model=rec.ReconstructionField().to(device)
        model.load_state_dict(torch.load(path,map_location='cpu',weights_only=False)['model'],strict=True);model.eval()
        aligner=pixel.PixelOverlapWarp().to(device)
        aligner.field.load_state_dict(model.state_dict(),strict=True);aligner.cache_templates(masks)
        with torch.inference_mode():
            for _,block in sorted(items.items()):
                for i in range(0,len(block),128):
                    part=block[i:i+128];q=torch.from_numpy(np.stack([x['q'] for x in part])[:,None]).to(device).float()
                    t=torch.stack([x['target'] for x in part]);out,params=model(q,t)
                    dice=rec.reconstruction_scores(out,t)[0].cpu().numpy()
                    identity=torch.nn.functional.grid_sample(q,rec.base.unit_grid(32,32,len(q),device),align_corners=False)
                    before=rec.reconstruction_scores(identity,t)[0].cpu().numpy()
                    grid=rec.field.field_points(params,rec.base.unit_grid(32,32,len(q),device));v,_=quad.field_orientation(grid)
                    angle=torch.rad2deg(torch.atan2(v[:,1],v[:,0])).cpu().numpy()
                    ids=torch.tensor([[name_index[x['id']]] for x in part],device=device)
                    warped,selected=aligner.align(q,aligner.query_tokens(q),ids)
                    four=rec.reconstruction_scores(warped,t)[0].cpu().numpy()
                    for j,item in enumerate(part):
                        rows.append({'model':name,'template':item['id'],'resolution':item['resolution'],
                            'width':item['width'],'connected':int(item['connected']),
                            'predicted_angle':float(angle[j]),'dice':float(dice[j]),'identity_dice':float(before[j]),
                            'four_dice':float(four[j]),'four_view':int(selected[j,0])})
    def stats(block):
        return {'n':len(block),**{key:float(np.mean([r[key] for r in block])) for key in ('predicted_angle','dice','identity_dice','four_dice')},
            'connected':sum(r['connected'] for r in block)}
    result={}
    for name in MODELS:
        part=[r for r in rows if r['model']==name]
        result[name]={'all':stats(part),'by_resolution':{str(z):stats([r for r in part if r['resolution']==z]) for z in (16,24,32,48)},
            'by_width':{str(z):stats([r for r in part if r['width']==z]) for z in (1.0,2.0,3.0)}}
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/'ZEROANGLE.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    with (OUT/'ZEROANGLE.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
