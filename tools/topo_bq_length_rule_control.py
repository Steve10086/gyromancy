#!/usr/bin/env python3
"""Replay identical posttrain cases with length perturbation on and off."""
import csv
import json
import argparse
from collections import defaultdict

import numpy as np
import torch
from PIL import Image

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
import topo_round7_angle360_corpus as source
from topo_vector_template_corpus import case_paths_with_jitter
from topo_vector_template import template_to_structure

OUT=post.ROOT/'build/topo_vector_calibration_round11/bq_template_rule_audit'


def main():
    import random
    parser=argparse.ArgumentParser()
    parser.add_argument('--checkpoint',default=str(post.OUT/'FIELD_SELECTION_BEST.pt'))
    parser.add_argument('--prefix',default='LENGTH_PAIRED')
    args=parser.parse_args()
    torch.set_num_threads(1);device=torch.device('cuda');data=post.load_data(post.FIELD_DATA,device)
    selection=set(post.subset(data,data['split']['val'],16,post.SEED+9))
    groups=defaultdict(list)
    for i,r in enumerate(data['rows']):
        if r['split']=='val' and r['length_applied']=='1' and i not in selection:
            groups[(r['symbol'],int(r['resolution']),int(float(r['angle'])//15))].append(i)
    rng=np.random.default_rng(6024)
    chosen=[int(rng.choice(groups[k])) for k in sorted(groups)]
    with (source.SOURCE/'manifest.tsv').open(encoding='utf8',newline='') as f:
        originals={r['path'].replace('\\','/'):r for r in csv.DictReader(f,delimiter='\t')}
    source.init_worker();by_side=defaultdict(list);metadata={}
    for i in chosen:
        r=data['rows'][i];base=originals[r['source_case']]
        length_paths,_,_=source.original_paths(base)
        structure=template_to_structure(source.STATE['templates'][base['template_id']])
        plain_paths=case_paths_with_jitter(structure,random.Random(int(base['case_seed'])),
            float(base['position_jitter']),float(base['curve_jitter']),float(base['radial_jitter']))
        resolution=int(r['resolution']);angle=float(r['angle']);width=float(r['stroke_width_32'])
        old,old_meta=source.fast_render(length_paths,angle,resolution,width)
        actual=np.asarray(Image.open(data['corpus']/r['image_path']).convert('L'))
        if not np.array_equal(old,actual):raise AssertionError(f'case replay mismatch {i}')
        plain,plain_meta=source.fast_render(plain_paths,angle,resolution,width)
        ratios=[float(v) for v in base['length_ratios'].split(',') if v.strip()]
        metadata[i]={'same_raster_regions':source.structural_counts(old)==source.structural_counts(plain),
            'max_length_delta':max((abs(v-1) for v in ratios),default=0)}
        q_old=rec.base.native_square((old<128).astype(np.uint8));q_plain=rec.base.native_square((plain<128).astype(np.uint8))
        by_side[q_old.shape[0]].append((i,'length',q_old,old_meta))
        by_side[q_plain.shape[0]].append((i,'no_length',q_plain,plain_meta))
    model=rec.ReconstructionField().to(device)
    model.load_state_dict(torch.load(args.checkpoint,map_location='cpu',weights_only=False)['model'],strict=True)
    model.eval();values=defaultdict(dict)
    with torch.inference_mode():
        for side,items in sorted(by_side.items()):
            for start in range(0,len(items),64):
                chunk=items[start:start+64]
                q=torch.from_numpy(np.stack([x[2] for x in chunk])[:,None]).to(device).float()
                ids=torch.tensor([data['field_target_index'][data['rows'][x[0]]['template_id']] for x in chunk],device=device)
                t=data['target_masks'][ids].float();out,p=model(q,t)
                dice=rec.reconstruction_scores(out,t)[0].cpu().numpy()
                grid=rec.field.field_points(p,rec.base.unit_grid(32,32,len(chunk),device));v,_=quad.field_orientation(grid)
                angle=torch.rad2deg(torch.atan2(v[:,1],v[:,0])).cpu().numpy()
                for j,(i,variant,_,meta) in enumerate(chunk):
                    truth=float(data['rows'][i]['angle'])
                    values[i][variant]={'dice':float(dice[j]),'angle_error':abs((float(angle[j])-truth+180)%360-180),
                        'connected':bool(meta['connected']),'border_pixels':int(meta['border_pixels'])}
    def summary(ids):
        return {'cases':len(ids),**{f'{variant}_{metric}':float(np.mean([values[i][variant][metric] for i in ids]))
            for variant in ('length','no_length') for metric in ('dice','angle_error')},
            'paired_dice_difference':float(np.mean([values[i]['no_length']['dice']-values[i]['length']['dice'] for i in ids]))}
    valid=[i for i in chosen if all(values[i][v]['connected'] and values[i][v]['border_pixels']==0 for v in ('length','no_length'))]
    same_topology=[i for i in valid if metadata[i]['same_raster_regions']]
    results={'all':summary(chosen),'both_connected_and_inside':summary(valid),
        'same_raster_region_counts':summary(same_topology),
        'invalid_no_length':len(chosen)-len(valid),
        'by_resolution':{str(z):summary([i for i in valid if int(data['rows'][i]['resolution'])==z])
            for z in (16,24,32,48) if any(int(data['rows'][i]['resolution'])==z for i in valid)}}
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/(args.prefix+'_CONTROL.json')).write_text(json.dumps(results,indent=2),encoding='utf8')
    with (OUT/(args.prefix+'_CASES.csv')).open('w',encoding='utf8',newline='') as f:
        fields=['symbol','resolution','angle','width32','max_length_delta','same_raster_regions',
                'length_dice','no_length_dice','length_angle_error','no_length_angle_error']
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for i in chosen:
            r=data['rows'][i];w.writerow({'symbol':r['symbol'],'resolution':r['resolution'],
                'angle':r['angle'],'width32':r['stroke_width_32'],**metadata[i],
                'length_dice':values[i]['length']['dice'],'no_length_dice':values[i]['no_length']['dice'],
                'length_angle_error':values[i]['length']['angle_error'],'no_length_angle_error':values[i]['no_length']['angle_error']})
    print(json.dumps(results),flush=True)


if __name__=='__main__':main()
