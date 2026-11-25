#!/usr/bin/env python3
"""Audit S200 labels, exact-identity coverage and held-out donor separation."""
import csv
import hashlib
import json
import random
from collections import Counter, defaultdict

import numpy as np
from PIL import Image
import torch

import topo_bq_quadrant_posttrain as post
import topo_bq_sync_pretrain as train
import topo_bq_sync_pretrain_corpus as sync
import topo_bq_sync_pretrain_corpus_symbolic as symbolic
from topo_branch_generator_v3 import case_paths_v2
from topo_length_perturbation import topology_signature
from topo_vector_template_corpus import case_paths_with_jitter

ROOT=post.ROOT/'build/topo_vector_calibration_round11'
OUT=ROOT/'bq_s200_investigation'


def describe(data,post_mode=False):
    indices=[i for i,r in enumerate(data['rows']) if r['split']=='train']
    targets=data['target_masks'].cpu().numpy()[:,0]
    cases=Counter();near=Counter();resolution=defaultdict(lambda:Counter());scores=[];near_scores=[]
    angles=[];ink_spans=defaultdict(list)
    for i in indices:
        r=data['rows'][i];angle=float(r['angle']);angles.append(angle)
        case=post.rec.base.load_frame(str(data['corpus']/r['image_path']))
        tid=(data['field_target_index'][r['template_id']] if post_mode else data['name_index'][r['structure']])
        target=targets[tid];key=str(r['resolution']);resolution[key]['cases']+=1
        yy,xx=np.where(case>0)
        if not len(yy):raise ValueError('empty input')
        ink_spans[key].append(max(yy.max()-yy.min()+1,xx.max()-xx.min()+1)/case.shape[0])
        if angle<5:cases['angle_under5']+=1
        if angle<2:cases['angle_under2']+=1
        if angle==0:cases['angle_exact_zero']+=1
        if case.shape!=(32,32):
            cases['input_not_32_square']+=1;continue
        cases['input_32_square']+=1;resolution[key]['input_32_square']+=1
        overlap=2*np.count_nonzero((case>0)&(target>0))/max(1,int((case>0).sum()+(target>0).sum()))
        scores.append(overlap)
        if np.array_equal(case,target):
            cases['exact_identity']+=1;resolution[key]['exact_identity']+=1
        if overlap>=.9:
            cases['identity_dice_ge_09']+=1;resolution[key]['identity_dice_ge_09']+=1
        if angle<5:
            near['cases_shape32']+=1;near_scores.append(overlap)
            if overlap>=.9:near['identity_dice_ge_09']+=1
    for key in ('exact_identity','identity_dice_ge_09','angle_exact_zero'):cases.setdefault(key,0)
    near.setdefault('identity_dice_ge_09',0)
    def quantiles(values):
        a=np.asarray(values);return {'n':len(a),'mean':float(a.mean()),'median':float(np.median(a)),
            'p90':float(np.quantile(a,.9)),'p99':float(np.quantile(a,.99)),'max':float(a.max())}
    return {'cases':len(indices),'min_angle':min(angles),'counts':cases,'angle_under5_shape32':near,
        'same_size_direct_overlap':quantiles(scores),'angle_under5_same_size_direct_overlap':quantiles(near_scores),
        'by_resolution':{k:{**dict(v),'mean_bbox_fraction':float(np.mean(ink_spans[k])),
            'bbox_fraction_at_least_097':int(np.count_nonzero(np.asarray(ink_spans[k])>=.97))} for k,v in resolution.items()}}


def replay(rows):
    symbolic.family_worker_init();groups=defaultdict(list)
    for r in rows:
        if r['split']=='train' and r['length_applied']=='1':
            groups['symbolic' if r['structure'].startswith('sy') else 'branch'].append(r)
    counts=Counter();rng=np.random.default_rng(87610)
    for group in ('symbolic','branch'):
        for idx in rng.choice(len(groups[group]),size=16,replace=False):
            r=groups[group][int(idx)];name=r['structure'];z=int(r['resolution']);g=int(r['group'])
            obj,template,canonical,snap=sync.load_structure(name)
            baseline=topology_signature(template) if template is not None and template['edges'] else None
            content,applied,_,_=sync.sample_deformation(name,obj,template,baseline,z,g,Counter())
            if not applied:raise AssertionError(f'recorded length deformation absent: {name}')
            jitter=random.Random(sync.deterministic(name,z,g,'jitter',int(r['jitter_attempt'])))
            if template is not None:paths=case_paths_with_jitter(content,jitter,.018,.12,.12)
            else:paths=sync.linked_paths(obj,case_paths_v2(obj,jitter),scales=content,snap=snap)
            generated,meta=sync.raster.render(paths,float(r['angle']),z,float(r['stroke_width_32']))
            actual=np.asarray(Image.open(symbolic.ARMS['S200']/r['image_path']).convert('L'))
            if not np.array_equal(generated,actual) or not meta['connected'] or meta['border_pixels']:
                raise AssertionError(f'image/angle replay failed: {name} {r["image_path"]}')
            counts[group]+=1
    return counts


def main():
    torch.set_num_threads(1);OUT.mkdir(parents=True,exist_ok=True)
    root=symbolic.ARMS['S200'];audit=json.loads((root/'AUDIT.json').read_text(encoding='utf8'))
    digest=hashlib.sha256((root/'manifest.tsv').read_bytes()).hexdigest()
    if digest!=audit['manifest_sha256']:raise AssertionError('manifest hash mismatch')
    train.corpus.OUT=root
    pre=train.load_data(torch.device('cpu'))
    real=post.load_data(post.FIELD_DATA,torch.device('cpu'))
    generator=json.loads((ROOT/'pretrain_templates_symbolic_v1/GENERATION.json').read_text(encoding='utf8'))
    family=json.loads((ROOT/'corpus_pretrain_postrules_symbolic_v1_family/split.json').read_text(encoding='utf8'))
    donors=generator['per_template']
    train_donors={donors[x]['donor'] for x in family['train']}
    shared=[x for x in family['val'] if donors[x]['donor'] in train_donors]
    report={'manifest_hash_matches':True,'s200_training_inputs':describe(pre),
        'posttraining_inputs':describe(real,True),
        'symbolic_donor_split':{'train_templates':len(family['train']),'val_templates':len(family['val']),
            'val_templates_with_a_training_donor':len(shared)},
        'deterministic_replay':replay(pre['rows'])}
    (OUT/'DATA_AUDIT.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps(report),flush=True)


if __name__=='__main__':main()
