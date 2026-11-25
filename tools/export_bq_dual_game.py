#!/usr/bin/env python3
"""Export the frozen dual-angle checkpoint as cacheable ONNX encoder/scorer."""
from __future__ import annotations
import argparse
import hashlib
import json
import math
from pathlib import Path
import numpy as np
import onnxruntime as ort
import torch
import torch.nn as nn
import torch.nn.functional as F
import topo_bq_dual_posttrain_batched as post
import topo_bq_angle360_joint as joint
from p4_models import BQCrossAttention

ROOT=Path(__file__).resolve().parents[1]
CHECKPOINT=post.OUT/'BQ_ANGLE360_DUAL_POST.pt'
DEFAULT=ROOT/'build/topo_vector_calibration_round9/game_export'
COUNT=4
FEATURES=['map0','map1','map2','map3','spatial','hist','moments']


def attention(self,q,t):
    qh,kh,vh=self._qkv(q,t)
    out=torch.softmax((qh@kh.transpose(-1,-2))/math.sqrt(self.head_dim),dim=-1)@vh
    out=out.transpose(1,2).reshape(q.shape[0],q.shape[1],self.channels)
    return self.norm(q+self.out_proj(out))


def export_align(query_map,angles):
    n=angles.shape[0]
    if query_map.shape[0]==1:query_map=query_map.expand(n,-1,-1,-1)
    h,w=query_map.shape[-2:]
    y=(torch.arange(h,device=query_map.device,dtype=torch.float32)+.5)*(2./h)-1.
    x=(torch.arange(w,device=query_map.device,dtype=torch.float32)+.5)*(2./w)-1.
    yy,xx=torch.meshgrid(y,x,indexing='ij')
    c=torch.cos(angles.float()).view(-1,1,1);s=torch.sin(angles.float()).view(-1,1,1)
    grid=torch.stack((c*xx-s*yy,s*xx+c*yy),dim=-1)
    return F.grid_sample(query_map.float(),grid,mode='bilinear',padding_mode='zeros',align_corners=False)


class Encoder(nn.Module):
    def __init__(self,model):super().__init__();self.model=model
    def forward(self,image):
        maps,angle=self.model.encode(image)
        return (*maps,*angle)


class Scorer(nn.Module):
    def __init__(self,model):super().__init__();self.model=model
    def forward(self,*features):
        query=(list(features[:4]),tuple(features[4:7]))
        templates=(list(features[7:11]),tuple(features[11:14]))
        score,_=self.model.score_encoded(query,templates)
        return score


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--out',default=str(DEFAULT));args=parser.parse_args()
    out=Path(args.out);out.mkdir(parents=True,exist_ok=True)
    torch.set_num_threads(1);torch.manual_seed(1301)
    model=post.load_model('cpu');payload=torch.load(CHECKPOINT,map_location='cpu',weights_only=False)
    model.load_state_dict(payload['model'],strict=True);model.eval()
    BQCrossAttention.forward=attention
    # Verify the export-friendly grid is numerically identical before export.
    reference=joint.align_query_map
    x=torch.rand(1,24,32,32);angles=torch.linspace(-3,3,COUNT*2)
    with torch.inference_mode():grid_error=float((reference(x,angles)-export_align(x,angles)).abs().max())
    if grid_error>2e-5:raise AssertionError(f'feature grid mismatch {grid_error}')
    joint.align_query_map=export_align
    encoder=Encoder(model).eval();scorer=Scorer(model).eval()
    # Different binary shapes exercise template/query features, rotations and scores.
    q=(torch.rand(1,1,32,32)>.87).float();t=(torch.rand(COUNT,1,32,32)>.88).float()
    with torch.inference_mode():
        qf=encoder(q);tf=encoder(t);expected=scorer(*qf,*tf).numpy()
    qf=tuple(v.clone() for v in qf);tf=tuple(v.clone() for v in tf)
    enc=out/'bq_dual_encoder.onnx';score=out/'bq_dual_scorer.onnx'
    torch.onnx.export(encoder,(q,),str(enc),input_names=['image'],output_names=FEATURES,opset_version=17,do_constant_folding=True,dynamo=False)
    torch.onnx.export(scorer,(*qf,*tf),str(score),input_names=['q_'+n for n in FEATURES]+['t_'+n for n in FEATURES],output_names=['scores'],opset_version=17,do_constant_folding=True,dynamo=False)
    settings=ort.SessionOptions();settings.intra_op_num_threads=2;settings.inter_op_num_threads=1
    es=ort.InferenceSession(str(enc),sess_options=settings,providers=['CPUExecutionProvider']);ss=ort.InferenceSession(str(score),sess_options=settings,providers=['CPUExecutionProvider'])
    eq=es.run(None,{'image':q.numpy()});et=[es.run(None,{'image':t[i:i+1].numpy()}) for i in range(COUNT)]
    ets=[np.concatenate([a[k] for a in et],axis=0) for k in range(len(FEATURES))]
    inputs={**{'q_'+name:v for name,v in zip(FEATURES,eq)},**{'t_'+name:v for name,v in zip(FEATURES,ets)}}
    observed=ss.run(None,inputs)[0];err=float(np.max(np.abs(observed-expected)))
    feature_error=max(float(np.max(np.abs(a.numpy()-b))) for a,b in zip(qf,eq))
    if err>3e-3 or feature_error>3e-4:raise AssertionError((err,feature_error))
    info={'checkpoint':str(CHECKPOINT),'checkpoint_sha256':sha(CHECKPOINT),'encoder_sha256':sha(enc),'scorer_sha256':sha(score),
          'size':32,'scorer_candidates':COUNT,'feature_names':FEATURES,'feature_shapes':[list(f.shape[1:]) for f in qf],
          'grid_max_abs_error':grid_error,'onnx_feature_max_abs_error':feature_error,'onnx_score_max_abs_error':err,
          'preprocessing':'foreground crop, isotropic resize to 32 with Pillow BOX when downscaling or BICUBIC when upscaling, threshold >127, centered padding',
          'outputs':'raw match logits, not calibrated acceptance probabilities','angle_hypotheses':2}
    (out/'EXPORT.json').write_text(json.dumps(info,indent=2)+'\n',encoding='utf8');print(json.dumps(info,indent=2),flush=True)


if __name__=='__main__':main()
