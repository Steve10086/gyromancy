#!/usr/bin/env python3
"""Generate Java integration reference scores with the original PyTorch model."""
import csv
from pathlib import Path
import numpy as np
from PIL import Image
import torch

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec
import topo_bq_pixel_stable as stable
from topo_pm45_aspect_preserved import resize32_aspect

NAMES=('arrow','arrow_up','circle_outer','cross','curl','dark','drain','earth','eliminate',
       'engaging','fire','fix','loop','mana','motion','outer_circle_1','outer_circle_2',
       'outer_circle_3','revert','space','split','star','water','wind')
DIR=post.ROOT/'src/main/resources/assets/gyromancy/textures/symbol'
DEST=post.ROOT/'src/test/resources/bq_liquid_reference.csv'


def template(name):
    rgba=np.asarray(Image.open(DIR/f'{name}.png').convert('RGBA')).astype(np.int32)
    rgb=(rgba[:,:,0]<<16)|(rgba[:,:,1]<<8)|rgba[:,:,2]
    return ((rgba[:,:,3]>0)&(rgb<0x202020)).astype(np.uint8)


def synthetic(side):
    image=np.zeros((side,side),dtype=np.uint8)
    for y in range(side):
        image[y,y]=1;image[y,(y*7+3)%side]=1
        if y%4==0:image[y,:]=1
    return image


def main():
    torch.set_num_threads(1);device=torch.device('cpu')
    field=torch.load(post.OUT/'FIELD_FINAL.pt',map_location=device,weights_only=False)['model']
    model=stable.use_stable(post.initial_matcher(field,device))
    model.load_state_dict(torch.load(post.OUT/'MAIN_FINAL.pt',map_location=device,weights_only=False)['model'],strict=True)
    masks=torch.from_numpy(np.stack([resize32_aspect(template(name)) for name in NAMES])[:,None]).float()
    (DEST.parent/'bq_liquid_reference_masks.bin').write_bytes(masks.to(torch.uint8).numpy().tobytes())
    model.prepare_templates(masks);ids=torch.arange(len(NAMES)).view(1,-1);results=[]
    with torch.inference_mode():
        for case in ('water','s32','s45','s64','s125'):
            raw=template('water') if case=='water' else synthetic(int(case[1:]))
            q=torch.from_numpy(rec.base.native_square(raw).copy()).float()[None,None]
            qt=model.aligner.query_tokens(q);aligned,_=model.aligner.align(q,qt,ids)
            dice=rec.reconstruction_scores(aligned,masks)[0]
            selected=dice.argsort(descending=True,stable=True)[:22]
            scores,_=model.score_templates(q,ids,chunk=4);kept=set(selected.tolist())
            for i,name in enumerate(NAMES):results.append({'case':case,'symbol':name,'selected':int(i in kept),
                                                            'score':float(scores[0,i]),'overlap':float(dice[i])})
    DEST.parent.mkdir(parents=True,exist_ok=True)
    with DEST.open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(results[0]));writer.writeheader();writer.writerows(results)
    print(f'wrote {len(results)} reference scores to {DEST}',flush=True)


if __name__=='__main__':main()
