#!/usr/bin/env python3
"""Render verified positive and negative predictions of the final post model."""
import csv
import json
from pathlib import Path

import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFont

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec


OUT=post.OUT/'prediction_examples'


def choose(rows):
    # Error examples are intentionally chosen from frequent confusion pairs;
    # correct examples cover the same four raster resolutions.
    plans=[('correct',16,0,None),('correct',24,30,None),
           ('correct',32,45,None),('correct',48,60,None),
           ('wrong',16,20,'gyromancy:t0001'),('wrong',24,45,'gyromancy:t0018'),
           ('wrong',32,40,'gyromancy:t0046'),('wrong',48,55,'gyromancy:t0001')]
    selected=[];used=set()
    for kind,res,angle,symbol in plans:
        choices=[r for r in rows if int(r['resolution'])==res and abs(float(r['angle'])-angle)<1e-6
                 and (int(r['rank'])==1)==(kind=='correct') and (symbol is None or r['symbol']==symbol)
                 and (symbol is not None or r['symbol'] not in used)]
        if not choices:raise RuntimeError(f'no matching sample {kind,res,angle,symbol}')
        choices.sort(key=lambda r:(r['symbol'],r['source_case']))
        row=choices[len(choices)//2];selected.append((kind,row));used.add(row['symbol'])
    return selected


def raster(array):
    a=np.asarray(array,dtype=np.float32)
    return Image.fromarray((255-np.rint(np.clip(a,0,1)*255).astype(np.uint8)),mode='L')


def make_sheet(kind,records):
    cell=176;gap=18;margin=20;row_height=240;header=55;width=margin*2+4*cell+3*gap
    canvas=Image.new('RGB',(width,header+row_height*len(records)+10),'white')
    draw=ImageDraw.Draw(canvas);fontpath=Path('C:/Windows/Fonts/arial.ttf')
    font=ImageFont.truetype(str(fontpath),16) if fontpath.exists() else ImageFont.load_default()
    small=ImageFont.truetype(str(fontpath),14) if fontpath.exists() else ImageFont.load_default()
    for i,title in enumerate(('Input','Warped input','Predicted template','Correct template')):
        draw.text((margin+i*(cell+gap),15),title,font=font,fill='black')
    for rowno,record in enumerate(records):
        y=header+rowno*row_height
        label=(f"#{record['number']}  {record['source_resolution']} px  angle {record['angle_degrees']:.0f} deg  "
               f"true {record['true_symbol']}  predicted {record['predicted_symbol']}  "
               f"rank {record['rank']}  overlap {record['predicted_dice']:.3f}")
        draw.text((margin,y),label,font=small,fill='black')
        for i,key in enumerate(('input','warped','predicted_template','correct_template')):
            with Image.open(OUT/record['files'][key]) as im:
                preview=im.convert('RGB').resize((cell,cell),Image.Resampling.NEAREST)
                canvas.paste(preview,(margin+i*(cell+gap),y+25))
        draw.line((margin,y+210,width-margin,y+210),fill='#dddddd',width=1)
    dest=OUT/f'{kind}.png';canvas.save(dest);return dest


def main():
    torch.set_num_threads(1);device=torch.device('cuda')
    with (post.OUT/'REUSED_TEST_PREDICTIONS.csv').open(encoding='utf8',newline='') as f:rows=list(csv.DictReader(f))
    picks=choose(rows);main_data=post.load_data(post.MAIN_DATA,device);data=post.load_reused_test(main_data,device)
    lookup={(r['symbol'],r['image_path']):i for i,r in enumerate(data['rows'])}
    field=torch.load(post.OUT/'FIELD_FINAL.pt',map_location='cpu',weights_only=False)['model']
    weights=torch.load(post.OUT/'MAIN_FINAL.pt',map_location='cpu',weights_only=False)['model']
    model=post.initial_matcher(field,device);model.load_state_dict(weights,strict=True);model.eval()
    model.prepare_templates(data['target_masks']);OUT.mkdir(parents=True,exist_ok=True)
    ids=torch.arange(len(data['names']),device=device).view(1,-1);records=[]
    with torch.inference_mode():
        for number,(kind,row) in enumerate(picks,1):
            index=lookup[(row['symbol'],row['source_case'])]
            q=rec.base.get_query(data,index,device)
            logits,choices=model.score_templates(q,ids,chunk=16)
            order=logits[0].argsort(descending=True);pred_index=int(order[0]);pred=data['names'][pred_index]
            true_index=data['name_index'][row['symbol']]
            rank=int((order==true_index).nonzero()[0])+1
            if pred!=row['predicted_symbol'] or rank!=int(row['rank']):
                raise AssertionError(f'prediction replay mismatch for {row["source_case"]}: {pred=} {rank=}')
            target_id=torch.tensor([[pred_index]],device=device)
            qt=model.aligner.query_tokens(q);aligned,view=model.aligner.align(q,qt,target_id)
            if int(view[0,0])!=int(choices[0,pred_index]):raise AssertionError('selected view mismatch')
            target=data['target_masks'][pred_index:pred_index+1].float()
            dice=float(rec.reconstruction_scores(aligned,target)[0][0])
            arrays={'input':q[0,0].cpu().numpy(),'warped':aligned[0,0].cpu().numpy(),
                    'predicted_template':target[0,0].cpu().numpy(),
                    'correct_template':data['target_masks'][true_index,0].cpu().numpy()}
            files={}
            for label,array in arrays.items():
                filename=f'{number:02d}_{kind}_{label}.png';raster(array).save(OUT/filename);files[label]=filename
            records.append({'number':number,'kind':kind,'source_case':row['source_case'],
                'source_resolution':int(row['resolution']),'native_input_side':int(q.shape[-1]),
                'angle_degrees':float(row['angle']),'true_symbol':row['symbol'],'predicted_symbol':pred,
                'rank':rank,'predicted_dice':dice,'selected_template_view_quarter_turns':int(view[0,0]),
                'files':files})
    sheets={kind:str(make_sheet(kind,[r for r in records if r['kind']==kind])) for kind in ('correct','wrong')}
    (OUT/'examples.json').write_text(json.dumps(records,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'sheets':sheets,'examples':records},indent=2),flush=True)


if __name__=='__main__':main()
