#!/usr/bin/env python3
"""Compare synthetic and fixed-project glyphs under a common renderer.

Structure descriptors use 128px renders. The prediction control uses exactly
the same canonical geometry, six angles, four resolutions and two widths for
each held-out synthetic and fixed-project template; it deliberately omits
local length/jitter perturbations so their differing generators do not confound
the comparison. Correct target templates are supplied to both fields.
"""
import csv
import json
import math
from collections import defaultdict

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage
from scipy.stats import ks_2samp, spearmanr
import torch

import topo_bq_fast_raster as raster
import topo_bq_quadrant_posttrain as post
import topo_bq_sync_pretrain_corpus as synth
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
from topo_pm45_aspect_preserved import resize32_aspect
from topo_vector_template import template_to_structure

OUT=post.ROOT/'build/topo_vector_calibration_round11/bq_template_structure_analysis'
ANGLES=(7.5,22.5,37.5,52.5,67.5,82.5)
RES=(16,24,32,48)
WIDTHS=(1.0,2.0)


def canvas(mask,side):
    fg=(mask<128);h,w=fg.shape
    if max(h,w)>side:raise ValueError('mask does not fit canvas')
    result=np.zeros((side,side),dtype=bool)
    y=(side-h)//2;x=(side-w)//2;result[y:y+h,x:x+w]=fg
    return result


def zhang_suen(mask):
    im=np.pad(mask.astype(np.uint8),1)
    while True:
        changed=False
        for step in (0,1):
            center=im[1:-1,1:-1]
            p2=im[:-2,1:-1];p3=im[:-2,2:];p4=im[1:-1,2:];p5=im[2:,2:]
            p6=im[2:,1:-1];p7=im[2:,:-2];p8=im[1:-1,:-2];p9=im[:-2,:-2]
            ns=(p2,p3,p4,p5,p6,p7,p8,p9)
            count=sum(ns);transitions=sum((a==0)&(b==1) for a,b in zip(ns,ns[1:]+ns[:1]))
            if step==0:rule=((p2*p4*p6)==0)&((p4*p6*p8)==0)
            else:rule=((p2*p4*p8)==0)&((p2*p6*p8)==0)
            remove=(center==1)&(count>=2)&(count<=6)&(transitions==1)&rule
            if remove.any():center[remove]=0;changed=True
        if not changed:break
    return im[1:-1,1:-1].astype(bool)


def shift(image,dy,dx):
    out=np.zeros_like(image);h,w=image.shape
    ys=max(0,dy);ye=min(h,h+dy);xs=max(0,dx);xe=min(w,w+dx)
    out[ys:ye,xs:xe]=image[ys-dy:ye-dy,xs-dx:xe-dx]
    return out


def symmetry(mask,k):
    rotated=np.rot90(mask,k);best=(-1,None)
    for dy in range(-2,3):
        for dx in range(-2,3):
            moved=shift(rotated,dy,dx)
            dice=2*np.count_nonzero(mask&moved)/max(1,mask.sum()+moved.sum())
            if dice>best[0]:best=(float(dice),moved)
    difference=mask^best[1];tile=difference.reshape(4,32,4,32).sum((1,3)).ravel()
    concentration=float(np.sort(tile)[-2:].sum()/tile.sum()) if tile.sum() else 0.0
    return best[0],concentration


def symmetry45(mask):
    # Put the 128px vector raster on a larger canvas before rotating, so a
    # diagonal glyph is not clipped. Resampling is only for this descriptor.
    base=np.pad(mask,32)
    rot=np.asarray(Image.fromarray(base.astype(np.uint8)*255).rotate(
        45,resample=Image.Resampling.BICUBIC,fillcolor=0))>=128
    return max(float(2*np.count_nonzero(base&shift(rot,dy,dx))/max(1,base.sum()+shift(rot,dy,dx).sum()))
        for dy in range(-2,3) for dx in range(-2,3))


def orthogonal_direction_strength(paths):
    total=0.0;moment=0j
    for stroke in paths:
        for a,b in zip(stroke,stroke[1:]):
            dx=b[0]-a[0];dy=b[1]-a[1];length=math.hypot(dx,dy)
            if length:
                angle=math.atan2(dy,dx);moment+=length*complex(math.cos(4*angle),math.sin(4*angle));total+=length
    return abs(moment)/max(total,1e-12)


def descriptors(paths):
    high,_=raster.render(paths,0,128,1.0);mask=canvas(high,128)
    skel=zhang_suen(mask)
    neighbours=ndimage.convolve(skel.astype(np.uint8),np.ones((3,3),dtype=np.uint8),mode='constant')-skel
    endpoints=int(np.count_nonzero(skel&(neighbours==1)))
    _,junctions=ndimage.label(skel&(neighbours>=3),structure=np.ones((3,3)))
    padded=np.pad(mask,1);labels,n=ndimage.label(~padded,structure=np.array([[0,1,0],[1,1,1],[0,1,0]]))
    counts=np.bincount(labels.ravel());holes=int(sum(counts[i]>=9 for i in range(2,n+1)))
    y,x=np.where(mask);h=int(y.max()-y.min()+1);w=int(x.max()-x.min()+1)
    sym90,_=symmetry(mask,1);sym180,concentration=symmetry(mask,2)
    mass=mask.reshape(4,32,4,32).sum((1,3)).ravel()
    return {'aspect_short_long':min(h,w)/max(h,w),'ink_density_bbox':float(mask.sum()/(h*w)),
        'skeleton_length_norm':float(skel.sum()/128),'endpoints':endpoints,'junction_clusters':int(junctions),
        'raster_holes':holes,'symmetry_45':symmetry45(mask),'symmetry_90':sym90,'symmetry_180':sym180,
        'orthogonal_direction_strength':orthogonal_direction_strength(paths),
        'asymmetry_top2_cell_share':concentration,'ink_top2_cell_share':float(np.sort(mass)[-2:].sum()/mass.sum())}


def describe_group(rows,field):
    values=np.asarray([r[field] for r in rows],dtype=float)
    return {'n':len(values),'mean':float(values.mean()),'median':float(np.median(values)),
        'p25':float(np.quantile(values,.25)),'p75':float(np.quantile(values,.75))}


def add_case(samples,kind,name,paths,target):
    for resolution in RES:
        for width in WIDTHS:
            for angle in ANGLES:
                picture,meta=raster.render(paths,angle,resolution,width)
                q=rec.base.native_square((picture<128).astype(np.uint8))
                samples[q.shape[0]].append({'set':kind,'id':name,'resolution':resolution,'width':width,
                    'angle':angle,'connected':bool(meta['connected']),'q':q,'target':target})


def main():
    torch.set_num_threads(1);device=torch.device('cuda');OUT.mkdir(parents=True,exist_ok=True)
    split=json.loads(synth.SPLIT.read_text(encoding='utf8'));val=set(split['val'])
    synth.init_worker();synth_names=sorted({**synth.STATE['old_data'],**synth.STATE['branch_data']})
    project=json.loads((post.ROOT/'build/topo_vector_calibration_round7/corpus_train/templates.json').read_text(encoding='utf8'))
    structures=[];samples=defaultdict(list);images={}
    for name in synth_names:
        _,_,paths,snapped=synth.load_structure(name)
        kind='synthetic_val' if name in val else 'synthetic_train'
        measures=descriptors(paths);measures.update({'set':kind,'id':name,'snapped':int(snapped)})
        structures.append(measures)
        if kind=='synthetic_val':
            image,_=raster.render(paths,0,32,1.0);target=resize32_aspect(rec.base.native_square((image<128).astype(np.uint8)))
            images[(kind,name)]=target;add_case(samples,kind,name,paths,target)
    for name,entry in sorted(project.items()):
        paths=template_to_structure(entry['template']).paths
        measures=descriptors(paths);measures.update({'set':'project','id':name,'snapped':0,'symbol':entry['template']['symbol']})
        structures.append(measures)
        image,_=raster.render(paths,0,32,1.0);target=resize32_aspect(rec.base.native_square((image<128).astype(np.uint8)))
        images[('project',name)]=target;add_case(samples,'project',name,paths,target)
    fields=['aspect_short_long','ink_density_bbox','skeleton_length_norm','endpoints','junction_clusters','raster_holes',
        'symmetry_45','symmetry_90','symmetry_180','orthogonal_direction_strength',
        'asymmetry_top2_cell_share','ink_top2_cell_share']
    synthetic=[r for r in structures if r['set'].startswith('synthetic')]
    projects=[r for r in structures if r['set']=='project']
    stats={field:{'synthetic_all':describe_group(synthetic,field),'project':describe_group(projects,field),
        'ks_distance':float(ks_2samp([r[field] for r in synthetic],[r[field] for r in projects]).statistic)} for field in fields}
    print(json.dumps({'phase':'structure_measured','structures':len(structures),'samples':sum(map(len,samples.values()))}),flush=True)
    checkpoints={'original_pretrain':post.FIELD_INIT,
        'synchronized_pretrain':post.ROOT/'build/topo_vector_calibration_round11/bq_sync_pretrain_4x4/BEST.pt'}
    predictions=[]
    for model_name,path in checkpoints.items():
        model=rec.ReconstructionField().to(device)
        model.load_state_dict(torch.load(path,map_location='cpu',weights_only=False)['model'],strict=True);model.eval()
        with torch.inference_mode():
            for side,whole in sorted(samples.items()):
                for start in range(0,len(whole),128):
                    chunk=whole[start:start+128]
                    q=torch.from_numpy(np.stack([r['q'] for r in chunk])[:,None]).to(device).float()
                    t=torch.from_numpy(np.stack([r['target'] for r in chunk])[:,None]).to(device).float()
                    out,p=model(q,t);dice=rec.reconstruction_scores(out,t)[0].cpu().numpy()
                    grid=rec.field.field_points(p,rec.base.unit_grid(32,32,len(chunk),device));v,_=quad.field_orientation(grid)
                    angles=torch.rad2deg(torch.atan2(v[:,1],v[:,0])).cpu().numpy()
                    for i,r in enumerate(chunk):
                        predictions.append({'model':model_name,'set':r['set'],'id':r['id'],
                            'resolution':r['resolution'],'width':r['width'],'angle':r['angle'],
                            'connected':int(r['connected']),'dice':float(dice[i]),
                            'predicted_angle':float(angles[i]),
                            'signed_angle_error':(float(angles[i])-r['angle']+180)%360-180,
                            'angle_error':abs((float(angles[i])-r['angle']+180)%360-180)})
        print(json.dumps({'phase':'inference_complete','model':model_name}),flush=True)
    agg=defaultdict(list)
    for r in predictions:agg[(r['model'],r['set'],r['id'])].append(r)
    dmap={(r['set'],r['id']):r for r in structures}
    template_scores=[]
    for (model_name,kind,name),block in agg.items():
        template_scores.append({**dmap[(kind,name)],'model':model_name,'cases':len(block),
            'dice':float(np.mean([r['dice'] for r in block])),
            'angle_error':float(np.mean([r['angle_error'] for r in block])),
            'connected_fraction':float(np.mean([r['connected'] for r in block]))})
    comparisons={};correlations={}
    for model_name in checkpoints:
        block=[r for r in template_scores if r['model']==model_name]
        p=[r for r in block if r['set']=='project'];s=[r for r in block if r['set']=='synthetic_val']
        comparisons[model_name]={k:{'synthetic_val':describe_group(s,k),'project':describe_group(p,k)}
            for k in ('dice','angle_error','connected_fraction')}
        correlations[model_name]={}
        for kind,group in [('synthetic_val',s),('project',p)]:
            correlations[model_name][kind]={}
            for f in fields:
                for measure in ('dice','angle_error'):
                    rho,pvalue=spearmanr([r[f] for r in group],[r[measure] for r in group])
                    correlations[model_name][kind][f+'__'+measure]={'rho':float(rho),'p':float(pvalue)}
    # Save labeled examples at both ends of 180-degree symmetry for inspection.
    chosen=[]
    for kind in ('synthetic_val','project'):
        group=sorted([r for r in structures if r['set']==kind],key=lambda r:r['symmetry_180'])
        chosen.extend(group[:4]+group[-4:])
    cell=128;head=31;sheet=Image.new('RGB',(cell*8,(cell+head)*2),'white');draw=ImageDraw.Draw(sheet)
    for i,r in enumerate(chosen):
        row=i//8;col=i%8;x=col*cell;y=row*(cell+head)
        draw.text((x+2,y+2),f"{r['id']} S180={r['symmetry_180']:.2f}",fill='black')
        img=(255-images[(r['set'],r['id'])]*255).astype(np.uint8)
        sheet.paste(Image.fromarray(img).resize((cell,cell),Image.Resampling.NEAREST).convert('RGB'),(x,y+head))
    sheet.save(OUT/'SYMMETRY_EXAMPLES.png')
    with (OUT/'TEMPLATE_FEATURES.csv').open('w',encoding='utf8',newline='') as f:
        columns=['set','id','snapped','symbol']+fields;w=csv.DictWriter(f,fieldnames=columns,extrasaction='ignore');w.writeheader();w.writerows(structures)
    with (OUT/'CONTROLLED_CASES.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(predictions[0]));w.writeheader();w.writerows(predictions)
    with (OUT/'TEMPLATE_SCORES.csv').open('w',encoding='utf8',newline='') as f:
        columns=['model','set','id','symbol','cases','dice','angle_error','connected_fraction']+fields
        w=csv.DictWriter(f,fieldnames=columns,extrasaction='ignore');w.writeheader();w.writerows(template_scores)
    report={'protocol':{'synthetic_templates':400,'synthetic_model_validation_templates':80,'project_templates':73,
        'descriptor_render':'same 128px vector raster, nominal 1px at 32',
        'control':'same 6 angles, 4 resolutions, 2 widths, no length/jitter perturbation; correct template supplied',
        'symmetry':'Dice overlap and at most 2px translation at 128px; 45 degrees uses bicubic rotation on an unclipped enlarged canvas',
        'structure_unit':'one template; correlation is descriptive, not causal'},
        'feature_distributions':stats,'controlled_performance':comparisons,'correlations':correlations}
    (OUT/'REPORT.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps({'phase':'complete','controlled_performance':comparisons}),flush=True)


if __name__=='__main__':main()
