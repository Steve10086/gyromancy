#!/usr/bin/env python3
"""Read-only comparison of pretrain and posttrain template generation rules."""
import csv
import json
from collections import Counter

import numpy as np
import torch
from scipy.ndimage import label

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec
import topo_vector_template as vector
from topo_pm45_aspect_preserved import resize32_aspect

ROOT=post.ROOT
PRE=ROOT/'build/topo_synthetic_vector_expanded_cavity32_angle0_90_balanced_equal'
POST=post.FIELD_DATA
OUT=ROOT/'build/topo_vector_calibration_round11/bq_template_rule_audit'


def read(path):
    with path.open(encoding='utf8',newline='') as f:return list(csv.DictReader(f,delimiter='\t'))


def stats(values):
    a=np.asarray(values,dtype=float)
    return {'count':len(a),'mean':float(a.mean()),'median':float(np.median(a)),
        'p10':float(np.quantile(a,.1)),'p90':float(np.quantile(a,.9))}


def mask_stats(mask):
    mask=mask.astype(bool);y,x=np.where(mask)
    bbox=(int(y.max()-y.min()+1),int(x.max()-x.min()+1))
    # Pad before four-connected background labeling so boundary background is
    # one region and remaining components are enclosed holes.
    _,white=label(~np.pad(mask,1),structure=np.array([[0,1,0],[1,1,1],[0,1,0]]))
    return {'ink_pixels':int(mask.sum()),'bbox_fill':float(mask.sum()/(bbox[0]*bbox[1])),
        'bbox_aspect_short_long':float(min(bbox)/max(bbox)),'raster_holes':int(white-1)}


def template_distribution(rows,corpus,key):
    paths={r[key]:r['template_path'] for r in rows}
    measurements=[]
    for path in paths.values():
        frame=rec.base.load_frame(str(corpus/path))
        measurements.append(mask_stats(resize32_aspect(frame)>0))
    return {field:stats([r[field] for r in measurements]) for field in measurements[0]}


def main():
    torch.set_num_threads(1);device=torch.device('cuda');OUT.mkdir(parents=True,exist_ok=True)
    pre=read(PRE/'manifest.tsv');rows=read(POST/'manifest.tsv')
    source=read(ROOT/'build/topo_vector_calibration_round7/corpus_train/manifest.tsv')
    structures=json.loads((ROOT/'build/topo_vector_calibration_round7/corpus_train/templates.json').read_text(encoding='utf8'))
    lengths=[float(x) for r in source for x in r['length_ratios'].split(',') if x.strip()]
    width=[float(r['stroke_width_32']) for r in source]
    result={'templates':{'pretrain':template_distribution(pre,PRE,'structure'),
        'posttrain':template_distribution(rows,POST,'template_id')},
        'post_source_parameters':{'case_width32':stats(width),'length_applied':Counter(r['length_applied'] for r in source),
        'length_ratios_applied':stats(lengths),'resolutions':Counter(r['resolution'] for r in source),
        'position_jitter':Counter(r['position_jitter'] for r in source),
        'curve_jitter':Counter(r['curve_jitter'] for r in source),'radial_jitter':Counter(r['radial_jitter'] for r in source)}}
    data=post.load_data(POST,device);selected=set(post.subset(data,data['split']['val'],16,post.SEED+9))
    idx=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selected]
    model=rec.ReconstructionField().to(device)
    model.load_state_dict(torch.load(post.OUT/'FIELD_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model'],strict=True)
    model.eval();thick=[]
    for tid,j in sorted(data['field_target_index'].items(),key=lambda z:z[1]):
        template=structures[tid]['template'];paths=vector.template_to_structure(template).paths
        mask=vector.render_vector_paths(paths,0,32,2.0).mask
        frame=rec.base.native_square((mask<128).astype(np.uint8))
        thick.append(resize32_aspect(frame).astype(np.uint8))
    thick=torch.from_numpy(np.stack(thick)[:,None]).to(device).float()
    items=[(i,[data['field_target_index'][data['rows'][i]['template_id']]]) for i in idx]
    measurements=[]
    with torch.inference_mode():
        for _,part in post.batching.split_batches(data,items):
            q,_,target,_=rec.make_batch(data,part,device)
            alt=thick[torch.tensor([ids[0]-len(data['names']) for _,ids in part],device=device)]
            native,_=model(q,target);alternative,_=model(q,alt)
            native_score=rec.reconstruction_scores(native,target)[0].cpu().numpy()
            alternative_score=rec.reconstruction_scores(alternative,target)[0].cpu().numpy()
            for j,(i,_) in enumerate(part):
                r=data['rows'][i]
                measurements.append({'symbol':r['symbol'],'resolution':int(r['resolution']),
                    'angle':float(r['angle']),'width32':float(r['stroke_width_32']),
                    'length_applied':int(r['length_applied']),'original':float(native_score[j]),
                    'template2_input_target1_score':float(alternative_score[j])})
    result['controlled_conditioning']={'description':'Same case and fixed 1px evaluation target; only model template input rerendered at 2px',
        'overall':{k:stats([r[k] for r in measurements]) for k in ('original','template2_input_target1_score')},
        'paired_difference':stats([r['template2_input_target1_score']-r['original'] for r in measurements]),
        'by_case_width':{},'by_resolution':{},'by_length_applied':{}}
    def group(block):
        if not block:return None
        return {'n':len(block),'original':float(np.mean([r['original'] for r in block])),
            'template2_input_target1_score':float(np.mean([r['template2_input_target1_score'] for r in block]))}
    for low,high in ((1,1.5),(1.5,2),(2,2.5),(2.5,3.01)):
        result['controlled_conditioning']['by_case_width'][f'{low}-{high}']=group([r for r in measurements if low<=r['width32']<high])
    for z in (16,24,32,48):
        result['controlled_conditioning']['by_resolution'][str(z)]=group([r for r in measurements if r['resolution']==z])
    for z in (0,1):
        result['controlled_conditioning']['by_length_applied'][str(z)]=group([r for r in measurements if r['length_applied']==z])
    # Evaluate the same intervention before post-training too. Both scores use
    # the unchanged 1px reference; changing the target would confound metrics.
    premodel=rec.ReconstructionField().to(device)
    premodel.load_state_dict(torch.load(post.FIELD_INIT,map_location='cpu',weights_only=False)['model'],strict=True)
    premodel.eval();paired=[]
    with torch.inference_mode():
        for _,part in post.batching.split_batches(data,items):
            q,_,target,_=rec.make_batch(data,part,device)
            alt=thick[torch.tensor([ids[0]-len(data['names']) for _,ids in part],device=device)]
            original,_=premodel(q,target);alternative,_=premodel(q,alt)
            first=rec.reconstruction_scores(original,target)[0].cpu().numpy()
            second=rec.reconstruction_scores(alternative,target)[0].cpu().numpy()
            paired.extend(zip(first.tolist(),second.tolist()))
    result['controlled_conditioning']['pretrained_model']={
        'n':len(paired),'original':float(np.mean([p[0] for p in paired])),
        'template2_input_target1_score':float(np.mean([p[1] for p in paired]))}
    with (OUT/'heldout_cases.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=measurements[0]);w.writeheader();w.writerows(measurements)
    (OUT/'SUMMARY.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
