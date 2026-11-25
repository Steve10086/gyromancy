#!/usr/bin/env python3
"""Does each field leave an already matching case unchanged?"""
import csv
import json

import numpy as np
from PIL import Image, ImageDraw
import torch

import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec

ROOT=post.ROOT/'build/topo_vector_calibration_round11'
OUT=ROOT/'bq_s200_investigation'
MODELS={
    'old_pretrain':post.FIELD_INIT,
    's200_pretrain':ROOT/'bq_sync_pretrain_4x4_symbolic_S200/BEST.pt',
    'old_selection60':post.OUT/'FIELD_SELECTION_BEST.pt',
    's200_selection60':ROOT/'bq_quadrant_posttrain_symbolic_S200/FIELD_SELECTION_BEST.pt',
    'old_final70':post.OUT/'FIELD_FINAL.pt',
    's200_final70':ROOT/'bq_quadrant_posttrain_symbolic_S200/FIELD_FINAL.pt',
}


def summary(rows):
    if not rows:return None
    return {'templates':len(rows),**{key:float(np.mean([r[key] for r in rows]))
        for key in ('single_dice','four_dice','abs_rotation','fg_grid_displacement_px','outside_fraction',
                    'affine_scale_x','affine_scale_y')},
        'single_dice_below_08':sum(r['single_dice']<.8 for r in rows),
        'four_dice_below_08':sum(r['four_dice']<.8 for r in rows),
        'mean_abs_rotation_at_least_15':sum(r['abs_rotation']>=15 for r in rows)}


def main():
    torch.set_num_threads(1);device=torch.device('cuda');OUT.mkdir(parents=True,exist_ok=True)
    data=post.load_data(post.FIELD_DATA,device)
    names=sorted(data['field_target_index'],key=data['field_target_index'].get)
    id_to_symbol={r['template_id']:r['symbol'] for r in data['rows']}
    tids=torch.tensor([data['field_target_index'][n] for n in names],device=device)
    masks=data['target_masks'][tids].float();rows=[];outputs={}
    for name,path in MODELS.items():
        model=rec.ReconstructionField().to(device)
        model.load_state_dict(torch.load(path,map_location='cpu',weights_only=False)['model'],strict=True);model.eval()
        aligner=pixel.PixelOverlapWarp().to(device)
        aligner.field.load_state_dict(model.state_dict(),strict=True);aligner.cache_templates(masks)
        with torch.inference_mode():
            out,p=model(masks,masks);dice=rec.reconstruction_scores(out,masks)[0]
            unit=rec.base.unit_grid(32,32,len(masks),device)
            grid=rec.field.field_points(p,unit);vec,_=quad.field_orientation(grid)
            angle=torch.rad2deg(torch.atan2(vec[:,1],vec[:,0]));delta=(grid-unit).square().sum(-1).sqrt()*16
            ux,uy=unit[...,0],unit[...,1];gx,gy=grid[...,0],grid[...,1]
            xx=(gx*ux).mean((-2,-1))/ux.square().mean();yx=(gy*ux).mean((-2,-1))/ux.square().mean()
            xy=(gx*uy).mean((-2,-1))/uy.square().mean();yy=(gy*uy).mean((-2,-1))/uy.square().mean()
            sx=(xx.square()+yx.square()).sqrt();sy=(xy.square()+yy.square()).sqrt()
            weights=masks[:,0];displacement=(delta*weights).sum((-2,-1))/weights.sum((-2,-1)).clamp_min(1)
            inverse=rec.field.field_points(p,unit,inverse=True)
            outside=(((inverse.abs()>1).any(-1))*weights).sum((-2,-1))/weights.sum((-2,-1)).clamp_min(1)
            ids=torch.arange(len(names),device=device)[:,None]
            warped,selected=aligner.align(masks,aligner.query_tokens(masks),ids)
            four=rec.reconstruction_scores(warped,masks)[0]
            if torch.any(four+1e-3<dice):raise AssertionError('four-view should contain the zero view')
            arrays=[v.cpu().numpy() for v in (dice,four,angle,displacement,outside,selected[:,0],sx,sy)]
            outputs[name]=out[:,0].cpu().numpy()
            for i,tid in enumerate(names):
                symbol=id_to_symbol[tid]
                rows.append({'model':name,'template_id':tid,'symbol':symbol,
                    'split':'val' if symbol in data['split']['val'] else 'train',
                    'single_dice':float(arrays[0][i]),'four_dice':float(arrays[1][i]),
                    'rotation':float(arrays[2][i]),'abs_rotation':abs(float(arrays[2][i])),
                    'fg_grid_displacement_px':float(arrays[3][i]),'outside_fraction':float(arrays[4][i]),
                    'four_selected':int(arrays[5][i]),'affine_scale_x':float(arrays[6][i]),
                    'affine_scale_y':float(arrays[7][i])})
        print(json.dumps({'model':name,'all':summary([r for r in rows if r['model']==name])}),flush=True)
    report={name:{s:summary([r for r in rows if r['model']==name and (s=='all' or r['split']==s)])
                  for s in ('all','train','val')} for name in MODELS}
    (OUT/'IDENTITY.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    with (OUT/'IDENTITY.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=rows[0].keys());w.writeheader();w.writerows(rows)
    old={r['template_id']:r for r in rows if r['model']=='old_selection60'}
    new={r['template_id']:r for r in rows if r['model']=='s200_selection60'}
    vals=[n for n in names if old[n]['split']=='val']
    chosen=sorted(vals,key=lambda n:new[n]['single_dice']-old[n]['single_dice'])[:4]
    cell=112;head=33;sheet=Image.new('RGB',(cell*3,(cell+head)*len(chosen)),'white');draw=ImageDraw.Draw(sheet)
    for row,tid in enumerate(chosen):
        i=names.index(tid);y=row*(cell+head)
        draw.text((2,y+1),f"{tid} (input == template)",fill='black')
        for col,(label,img) in enumerate((('input/template',masks[i,0].cpu().numpy()),
            (f"old {old[tid]['single_dice']:.2f}",outputs['old_selection60'][i]),
            (f"S200 {new[tid]['single_dice']:.2f}",outputs['s200_selection60'][i]))):
            x=col*cell;draw.text((x+2,y+17),label,fill='black')
            pic=Image.fromarray((255-(np.clip(img,0,1)*255).astype(np.uint8))).resize((cell,cell),Image.Resampling.NEAREST)
            sheet.paste(pic.convert('RGB'),(x,y+head))
    sheet.save(OUT/'IDENTITY_EXAMPLES.png')


if __name__=='__main__':main()
