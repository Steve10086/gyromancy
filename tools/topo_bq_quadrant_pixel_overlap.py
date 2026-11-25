#!/usr/bin/env python3
"""BQ with four rotation candidates selected by actual template overlap.

Loads the pretrained 0-90-degree field and BQ checkpoint, and removes the
confidence head. For every input/template pair, four fields are applied to the
native input; soft Dice against that template chooses one 32x32 result.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_frozen_fourwarp_pretrain as prior
import topo_bq_tran_reconstruct as reconstruction
from p4_models import BQModel


base=reconstruction.base
ROOT=base.ROOT/'build/topo_vector_calibration_round10'
SOURCE=ROOT/'bq_quadrant_confidence_pretrain/BEST.pt'
OUT=ROOT/'bq_quadrant_pixel_overlap'


class PixelOverlapWarp(nn.Module):
    def __init__(self):
        super().__init__()
        self.field=reconstruction.ReconstructionField()
        self.requires_grad_(False)
        self.register_buffer('template_tokens',torch.empty(0),persistent=False)
        self.register_buffer('template_masks',torch.empty(0),persistent=False)

    def train(self,mode=True):
        super().train(False)
        return self

    @torch.no_grad()
    def cache_templates(self,templates):
        self.eval();templates=templates.float()
        self.template_masks=templates
        tokens=[]
        for k in range(4):
            rotated=torch.rot90(templates,k,(-2,-1))
            tokens.append(torch.cat([self.field.tokens(self.field.encode(rotated[i:i+64]))
                                     for i in range(0,len(rotated),64)]))
        self.template_tokens=torch.stack(tokens,dim=1)

    @torch.no_grad()
    def query_tokens(self,q):
        with torch.autocast(device_type=q.device.type,enabled=False):
            return self.field.tokens(self.field.encode(q.float()))

    def field_grid(self,params,points):
        return reconstruction.field.field_points(params,points)

    def finish_views(self,q,ids,params,warped,targets,selected):
        count=selected.shape[0]
        return warped.reshape(count,4,1,32,32)[torch.arange(count,device=q.device),selected]

    @torch.no_grad()
    def align(self,q,qtokens,ids):
        """Return one selected image per pair and its selected view index."""
        b,k=ids.shape;n=b*k
        if len(q)!=b or len(qtokens)!=b or self.template_tokens.numel()==0:
            raise ValueError('query/template cache shape mismatch')
        with torch.autocast(device_type=q.device.type,enabled=False):
            tokens=self.template_tokens[ids].reshape(n*4,16,128)
            expanded=qtokens[:,None,None].expand(b,k,4,16,128).reshape(n*4,16,128)
            attention,_=self.field.field_cross(expanded,tokens,tokens,need_weights=False)
            hidden=self.field.field_head[1](self.field.field_head[0](torch.cat((expanded,attention),dim=-1).flatten(1)))
            params=self.field.field_head[2](hidden)
            unit=base.unit_grid(32,32,1,q.device)
            rotations=torch.stack([torch.rot90(unit,-angle,(1,2))[0] for angle in range(4)])
            grid=self.field_grid(params,rotations.repeat(n,1,1,1))
            source=q.float().repeat_interleave(k*4,dim=0)
            warped=F.grid_sample(source,grid,mode='bilinear',padding_mode='zeros',align_corners=False)
            targets=self.template_masks[ids.flatten()].repeat_interleave(4,dim=0)
            dice=reconstruction.reconstruction_scores(warped,targets)[0].reshape(n,4)
            selected=dice.argmax(1)
            output=self.finish_views(q,ids,params,warped,targets,selected)
        return output,selected.reshape(b,k)


class PixelOverlapMatcher(nn.Module):
    def __init__(self):
        super().__init__()
        self.aligner=PixelOverlapWarp()
        self.bq=BQModel(use_q=False,strides=(1,2,2,2))
        self.bq.acceptance=nn.Identity()
        self._template_maps=None

    def train(self,mode=True):
        super().train(mode);self.aligner.eval()
        if mode:self._template_maps=None
        return self

    @torch.no_grad()
    def prepare_templates(self,templates):
        """Cache canonical masks, their four field views, and BQ template maps.

        Call after loading weights and moving the model and templates to the
        target device. Call again whenever weights, templates or device change.
        """
        self.eval()
        self.aligner.cache_templates(templates)
        self._template_maps=self.bq.encode(templates.float(),None)

    @torch.no_grad()
    def score_templates(self,q,template_ids,chunk=16):
        """Score cached templates; return [batch,templates] logits and views."""
        if self._template_maps is None:
            raise RuntimeError('call prepare_templates after loading the model')
        if self._template_maps[0].device!=q.device:
            raise RuntimeError('rebuild template caches after changing device')
        if template_ids.ndim==1:template_ids=template_ids.view(1,-1).expand(len(q),-1)
        if template_ids.ndim!=2 or template_ids.shape[0]!=len(q) or chunk<1:
            raise ValueError('unexpected template indices or chunk size')
        qt=self.aligner.query_tokens(q);scores=[];choices=[]
        for start in range(0,template_ids.shape[1],chunk):
            ids=template_ids[:,start:start+chunk]
            aligned,selected=self.aligner.align(q,qt,ids)
            qm=self.bq.encode(aligned,None);tm=[m[ids.flatten()] for m in self._template_maps]
            scores.append(self.bq.score_maps(qm,None,tm,None).reshape(len(q),-1))
            choices.append(selected)
        return torch.cat(scores,dim=1),torch.cat(choices,dim=1)


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def load_model(device):
    old=torch.load(SOURCE,map_location='cpu',weights_only=False)
    weights={k:v for k,v in old['model'].items() if not k.startswith('aligner.confidence.')}
    model=PixelOverlapMatcher().to(device)
    model.load_state_dict(weights,strict=True)
    model.eval()
    return model,old


def predict(model,data,items,device,chunk):
    """Cached-template scores for one same-native-size batch."""
    q=torch.cat([base.get_query(data,i,device) for i,_ in items])
    names=sorted(data['split']['val'])
    candidates=torch.tensor([data['name_index'][s] for s in names],device=device)
    qt=model.aligner.query_tokens(q);tmaps=model.bq.encode(data['target_masks'].float(),None)
    scores=[]
    for start in range(0,len(names),chunk):
        ids=candidates[start:start+chunk].view(1,-1).expand(len(q),-1)
        warped,_=model.aligner.align(q,qt,ids)
        qm=model.bq.encode(warped,None);tm=[m[ids.flatten()] for m in tmaps]
        scores.append(model.bq.score_maps(qm,None,tm,None).reshape(len(q),-1).float())
    return torch.cat(scores,1)


def preflight(device):
    torch.set_num_threads(1)
    data=reconstruction.prepare(base.load_metadata(device),device)
    model,old=load_model(device);model.aligner.cache_templates(data['target_masks'])
    indices=base.previous.select_indices(data,'val')[:12]
    items=[(int(i),[data['name_index'][data['rows'][int(i)]['structure']]]) for i in indices]
    chunk=next(c for _,c in reconstruction.batching.split_batches(data,items) if len(c)>=2)
    with torch.inference_mode():
        q=torch.cat([base.get_query(data,i,device) for i,_ in chunk]);qt=model.aligner.query_tokens(q)
        ids=torch.tensor([i[0] for _,i in chunk],device=device).view(-1,1)
        image,choice=model.aligner.align(q,qt,ids)
        # Independent existing reference: compute four canonical candidates,
        # then choose their overlap with the supplied template.
        import topo_bq_tran_four_rotations as reference
        target=data['target_masks'][ids[:,0]].float()
        _,dice,_,params=reference.candidates(model.aligner.field,q,target,model.aligner.template_tokens[ids[:,0]])
        best=dice.argmax(1);actual=reconstruction.reconstruction_scores(image,target)[0]
        error=float((actual-dice[torch.arange(len(q),device=device),best]).abs().max())
        if not torch.equal(choice[:,0],best) or error>1e-5:
            raise AssertionError(f'four-candidate selector differs from reference: {error}')
        batched=predict(model,data,chunk,device,16)
        singles=torch.cat([predict(model,data,[item],device,16) for item in chunk])
        logit_error=float((batched-singles).abs().max())
        if logit_error>2e-3:raise AssertionError(f'batch scoring differs: {logit_error}')
    if any('confidence' in k for k in model.state_dict()):raise AssertionError('confidence remains in model')
    print(json.dumps({'preflight':'passed','baseline_step':old['step'],'confidence_parameters':0,
                      'selector_dice_max_error':error,'batch_score_max_error':logit_error,
                      'query_encoder_passes':1,'image_samples_per_template':4}),flush=True)


def statistics(rows):
    def block(part):
        if not part:return {'count':0,'top1':0,'top3':0}
        return {'count':len(part),'top1':sum(r['rank']==1 for r in part),
                'top3':sum(r['rank']<=3 for r in part)}
    return {'all':block(rows),
            'fixed_angles':{str(a):block([r for r in rows if r['variant']==0 and abs(r['true_angle']-a)<1e-6]) for a in (0,30,45,60)},
            'random_angle_bins':{f'{a}-{a+45}':block([r for r in rows if r['variant']!=0 and a<=r['true_angle']<a+45]) for a in range(0,360,45)},
            'by_resolution':{str(s):block([r for r in rows if r['resolution']==s]) for s in (16,24,32,48,64,128)}}


def evaluate(device,batch,chunk):
    OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('RUNNING.json','METRICS.json','MODEL.pt')):
        raise FileExistsError('refusing to overwrite evaluation')
    torch.set_num_threads(1)
    data=reconstruction.prepare(base.load_metadata(device),device)
    model,old=load_model(device);model.aligner.cache_templates(data['target_masks'])
    config={'architecture':'BQ_4ROTATION_PIXEL_OVERLAP','source_checkpoint':str(SOURCE),
            'source_sha256':sha(SOURCE),'source_step':old['step'],'training':False,
            'selection':'per-pair soft Dice against its supplied canonical template; argmax over four actual image warps',
            'confidence_head':False,'candidate_views':4,'native_image_samples_per_template':4,
            'template_cache':'four field token views and canonical template pixels; BQ template maps',
            'batch_cases':batch,'template_chunk':chunk,
            'evaluation':'complete 11520 unseen-structure cases, 80 candidate templates'}
    (OUT/'RUNNING.json').write_text(json.dumps(config,indent=2)+'\n',encoding='utf8')
    names=sorted(data['split']['val']);lookup={n:i for i,n in enumerate(names)}
    candidates=torch.tensor([data['name_index'][n] for n in names],device=device)
    indices=base.previous.select_indices(data,'val')
    items=[(int(i),[data['name_index'][data['rows'][int(i)]['structure']]]) for i in indices]
    rows=[];start=time.monotonic()
    with torch.inference_mode():
        tmaps=model.bq.encode(data['target_masks'].float(),None)
        for _,whole in reconstruction.batching.split_batches(data,items):
            for offset in range(0,len(whole),batch):
                part=whole[offset:offset+batch]
                q=torch.cat([base.get_query(data,i,device) for i,_ in part]);qt=model.aligner.query_tokens(q)
                scores=[]
                for i in range(0,len(names),chunk):
                    ids=candidates[i:i+chunk].view(1,-1).expand(len(q),-1)
                    aligned,_=model.aligner.align(q,qt,ids)
                    qm=model.bq.encode(aligned,None);tm=[m[ids.flatten()] for m in tmaps]
                    scores.append(model.bq.score_maps(qm,None,tm,None).reshape(len(q),-1).float())
                scores=torch.cat(scores,1).cpu().numpy()
                for j,(index,_) in enumerate(part):
                    raw=data['rows'][index];order=np.argsort(-scores[j]);correct=lookup[raw['structure']]
                    rows.append({'structure':raw['structure'],'source_case':raw['source_case'],
                        'variant':int(raw['variant']),'resolution':int(raw['resolution']),
                        'true_angle':float(raw['angle'])%360,'rank':int(np.flatnonzero(order==correct)[0])+1,
                        'predicted_structure':names[int(order[0])]})
                done=len(rows)
                if done//1000!=(done-len(part))//1000 or done==len(indices):
                    print(json.dumps({'eval_cases':done,'total':len(indices),'seconds':round(time.monotonic()-start,1)}),flush=True)
    with (OUT/'VAL_PREDICTIONS.csv').open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    weights={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
    torch.save({'model':weights,'source_step':old['step'],'config':config},OUT/'MODEL.pt')
    result={**config,'validation':statistics(rows),'elapsed_seconds':time.monotonic()-start}
    (OUT/'METRICS.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink()
    print(json.dumps({'complete':True,'validation':result['validation']['all']}),flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--device',default='cuda')
    parser.add_argument('--batch',type=int,default=4);parser.add_argument('--chunk',type=int,default=16)
    parser.add_argument('--preflight',action='store_true');args=parser.parse_args()
    if args.preflight:preflight(torch.device(args.device))
    else:evaluate(torch.device(args.device),args.batch,args.chunk)


if __name__=='__main__':main()
