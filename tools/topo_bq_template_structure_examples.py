#!/usr/bin/env python3
"""Render selected real-template field results under the controlled protocol."""
import csv
import json

import numpy as np
from PIL import Image, ImageDraw
import torch

import topo_bq_fast_raster as raster
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
from topo_pm45_aspect_preserved import resize32_aspect
from topo_vector_template import template_to_structure

OUT=post.ROOT/'build/topo_vector_calibration_round11/bq_template_structure_analysis'


def main():
    torch.set_num_threads(1);device=torch.device('cuda')
    project=json.loads((post.ROOT/'build/topo_vector_calibration_round7/corpus_train/templates.json').read_text(encoding='utf8'))
    with (OUT/'TEMPLATE_SCORES.csv').open(encoding='utf8',newline='') as f:
        stats={r['id']:r for r in csv.DictReader(f) if r['set']=='project' and r['model']=='synchronized_pretrain'}
    model=rec.ReconstructionField().to(device)
    model.load_state_dict(torch.load(post.ROOT/'build/topo_vector_calibration_round11/bq_sync_pretrain_4x4/BEST.pt',map_location='cpu',weights_only=False)['model'],strict=True)
    model.eval();names=['t0032','t0088','t0077','t0089'];cell=112;header=38
    sheet=Image.new('RGB',(cell*5,(cell+header)*len(names)),'white');draw=ImageDraw.Draw(sheet)
    for row,name in enumerate(names):
        paths=template_to_structure(project[name]['template']).paths
        template,_=raster.render(paths,0,32,1);t=resize32_aspect(rec.base.native_square((template<128).astype(np.uint8)))
        target=torch.from_numpy(t.copy()).float().to(device)[None,None]
        pictures=[t];predicted=[]
        for angle in (7.5,82.5):
            case,_=raster.render(paths,angle,32,2);q=rec.base.native_square((case<128).astype(np.uint8))
            query=torch.from_numpy(q.copy()).float().to(device)[None,None]
            with torch.inference_mode():
                out,p=model(query,target)
                grid=rec.field.field_points(p,rec.base.unit_grid(32,32,1,device));v,_=quad.field_orientation(grid)
                deg=float(torch.rad2deg(torch.atan2(v[:,1],v[:,0]))[0])
            pictures.extend([q,out[0,0].cpu().numpy()]);predicted.append(deg)
        y=row*(cell+header)
        r=stats[name]
        draw.text((2,y+2),f"{name}: S90 {float(r['symmetry_90']):.2f} / S180 {float(r['symmetry_180']):.2f} / mean error {float(r['angle_error']):.1f} deg",fill='black')
        for j,label in enumerate(('template','input 7.5',f'output {predicted[0]:.1f}','input 82.5',f'output {predicted[1]:.1f}')):
            x=j*cell;draw.text((x+2,y+20),label,fill='black')
            img=(255-(np.clip(pictures[j],0,1)*255).astype(np.uint8))
            sheet.paste(Image.fromarray(img).resize((cell,cell),Image.Resampling.NEAREST).convert('RGB'),(x,y+header))
    sheet.save(OUT/'PROJECT_EXAMPLES.png')
    print(str(OUT/'PROJECT_EXAMPLES.png'))


if __name__=='__main__':main()
