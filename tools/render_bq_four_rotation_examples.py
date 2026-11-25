#!/usr/bin/env python3
"""Render representative held-out cases using the learned selector and one warp."""
import json
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image, ImageDraw, ImageFont

import topo_bq_tran_four_rotations as experiment
import topo_bq_tran_reconstruct as base


def main():
    device=torch.device('cuda')
    data,model,cache,_=experiment.setup(device)
    confidence=experiment.Confidence().to(device).eval()
    confidence.load_state_dict(torch.load(experiment.OUT/'CONFIDENCE.pt',map_location=device,weights_only=False)['model'])
    records=np.load(experiment.OUT/'VAL_FEATURES.npz')
    with torch.inference_mode():
        x=torch.from_numpy(records['features']).to(device).float()
        scores=torch.cat([confidence(x[i:i+2048]) for i in range(0,len(x),2048)]).cpu().numpy()
    choice=scores.argmax(1)
    dice=records['dice'][np.arange(len(choice)),choice]
    indices=records['index']
    rows=[data['rows'][int(i)] for i in indices]
    # For each fixed angle or narrow random-angle window, choose a median-Dice
    # held-out example at the specified source resolution, with unique structure.
    targets=[(0,16,True),(30,24,True),(45,32,True),(90,48,False),
             (135,64,False),(180,128,False),(270,32,False),(330,64,False)]
    selected=[];used=set()
    for angle,resolution,fixed in targets:
        possible=[]
        for j,row in enumerate(rows):
            actual=float(row['angle'])%360
            distance=abs((actual-angle+180)%360-180)
            if int(row['resolution'])==resolution and row['structure'] not in used and ((fixed and int(row['variant'])==0 and distance<1e-6) or (not fixed and int(row['variant'])!=0 and distance<=3)):
                possible.append(j)
        if not possible:
            raise RuntimeError(f'no example for {angle=} {resolution=}')
        possible.sort(key=lambda j:float(dice[j]))
        j=possible[len(possible)//2]
        used.add(rows[j]['structure']);selected.append(j)

    fontpath=Path('C:/Windows/Fonts/arial.ttf')
    font=ImageFont.truetype(str(fontpath),19) if fontpath.exists() else ImageFont.load_default()
    small=ImageFont.truetype(str(fontpath),15) if fontpath.exists() else ImageFont.load_default()
    cell=192;pad=12;rowheight=cell+58;width=pad+3*(cell+pad);height=46+len(selected)*rowheight
    canvas=Image.new('RGB',(width,height),'white');draw=ImageDraw.Draw(canvas)
    for k,title in enumerate(('Case (native square)','Warped output (32x32)','Template (32x32)')):
        draw.text((pad+k*(cell+pad),12),title,fill=(0,0,0),font=font)
    out=experiment.OUT/'examples'
    out.mkdir(exist_ok=True)
    report=[]
    with torch.inference_mode():
        for n,j in enumerate(selected):
            index=int(indices[j]);row=rows[j];tid=data['name_index'][row['structure']]
            q,_,target,_=base.make_batch(data,[(index,[tid])],device)
            qt=model.tokens(model.encode(q));tt=cache[tid]
            q4=qt.expand(4,-1,-1)
            attn,_=model.field_cross(q4,tt,tt,need_weights=False)
            hidden=model.field_head[1](model.field_head[0](torch.cat((q4,attn),-1).flatten(1)))
            predicted=confidence(hidden)
            k=int(predicted.argmax().item())
            if k!=int(choice[j]):raise AssertionError('cached and direct confidence choose different candidates')
            params=model.field_head[2](hidden[k:k+1])
            unit=torch.rot90(base.base.unit_grid(32,32,1,device),-k,(1,2))
            grid=base.field.field_points(params,unit)
            output=F.grid_sample(q,grid,mode='bilinear',padding_mode='zeros',align_corners=False)
            actual=float(base.reconstruction_scores(output,target)[0][0])
            if abs(actual-float(dice[j]))>1e-4:raise AssertionError('selected single-warp score mismatch')
            name=f'{n+1:02d}_{row["structure"]}'
            arrays=[q[0,0].cpu().numpy(),output[0,0].cpu().numpy(),target[0,0].cpu().numpy()]
            for suffix,array in zip(('case','warped','template'),arrays):
                image=Image.fromarray((255-(np.clip(array,0,1)*255).round().astype(np.uint8)),'L')
                image.save(out/f'{name}_{suffix}.png')
                display=image.resize((cell,cell),Image.Resampling.NEAREST).convert('RGB')
                col=('case','warped','template').index(suffix)
                canvas.paste(display,(pad+col*(cell+pad),46+n*rowheight+30))
            angle=float(row['angle'])%360
            signed=angle if angle<=180 else angle-360
            caption=f'{n+1}. {row["structure"]}  angle {signed:+.1f} deg  source {row["resolution"]} px  native {q.shape[-1]} px'
            draw.text((pad,46+n*rowheight+4),caption,fill=(0,0,0),font=small)
            report.append({'number':n+1,'structure':row['structure'],'case_index':index,
                           'true_angle_degrees':signed,'source_resolution':int(row['resolution']),
                           'native_square_side':q.shape[-1],'selected_template_quarter_turn':k,
                           'soft_dice':actual,'case_file':f'{name}_case.png',
                           'warped_file':f'{name}_warped.png','template_file':f'{name}_template.png'})
    canvas.save(experiment.OUT/'EXAMPLES.png')
    (out/'examples.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'image':str(experiment.OUT/'EXAMPLES.png'),'examples':report},indent=2),flush=True)


if __name__=='__main__':main()
