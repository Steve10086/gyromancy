#!/usr/bin/env python3
"""Export cacheable ONNX stages for the final frozen liquid/BQ post model."""
import argparse
import json
import math
from pathlib import Path

import numpy as np
import onnxruntime as ort
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec
import topo_bq_pixel_stable as stable
from p4_models import BQCrossAttention

OUT=post.ROOT/'build/topo_vector_calibration_round11/bq_quadrant_game_export'
FEATURES=('map0','map1','map2','map3')


def adaptive_pool4(x):
    # Equivalent to adaptive_avg_pool2d(x,4), including overlapping bins for
    # nonmultiples of four, with ONNX-dynamic spatial dimensions.
    h,w=x.shape[-2:]
    y=torch.arange(h,device=x.device);z=torch.arange(w,device=x.device)
    bins=torch.arange(4,device=x.device)
    ys=(bins*h)//4;ye=((bins+1)*h+3)//4
    xs=(bins*w)//4;xe=((bins+1)*w+3)//4
    ym=((y[None,:]>=ys[:,None]) & (y[None,:]<ye[:,None])).to(x.dtype)
    xm=((z[None,:]>=xs[:,None]) & (z[None,:]<xe[:,None])).to(x.dtype)
    ym=ym/ym.sum(1,keepdim=True);xm=xm/xm.sum(1,keepdim=True)
    return torch.einsum('bchw,ih,jw->bcij',x,ym,xm)


class FieldEncoder(nn.Module):
    def __init__(self,field):super().__init__();self.field=field
    def forward(self,image):
        x=self.field.encode(image);pooled=adaptive_pool4(x)
        coords=rec.base.unit_grid(4,4,1,image.device).flatten(1,2)
        return pooled.flatten(2).transpose(1,2)+self.field.field_position(coords)


def field_attention(module,q,t):
    w=module.in_proj_weight;b=module.in_proj_bias;c=128
    a=F.linear(q,w[:c],b[:c]);k=F.linear(t,w[c:2*c],b[c:2*c]);v=F.linear(t,w[2*c:],b[2*c:])
    n=q.shape[0]
    a=a.reshape(n,16,4,32).transpose(1,2)
    k=k.reshape(n,16,4,32).transpose(1,2)
    v=v.reshape(n,16,4,32).transpose(1,2)
    output=torch.softmax(a@k.transpose(-1,-2)/math.sqrt(32),dim=-1)@v
    return module.out_proj(output.transpose(1,2).reshape(n,16,128))


class Aligner(nn.Module):
    def __init__(self,field):
        super().__init__();self.field=field
        unit=rec.base.unit_grid(32,32,1,'cpu')
        self.register_buffer('rotations',torch.stack([torch.rot90(unit,-i,(1,2))[0] for i in range(4)]))
    def forward(self,query,query_tokens,template_tokens,templates):
        n=template_tokens.shape[0]
        q=query_tokens.expand(n*4,-1,-1);t=template_tokens.reshape(n*4,16,128)
        attention=field_attention(self.field.field_cross,q,t)
        hidden=self.field.field_head[1](self.field.field_head[0](torch.cat((q,attention),dim=-1).flatten(1)))
        params=self.field.field_head[2](hidden)
        grid=rec.field.field_points(params,self.rotations.repeat(n,1,1,1))
        warped=F.grid_sample(query.expand(n*4,-1,-1,-1),grid,mode='bilinear',padding_mode='zeros',align_corners=False)
        target=templates.repeat_interleave(4,0)
        a=warped.flatten(1);b=target.flatten(1);dice=((2*(a*b).sum(1)+1e-6)/(a.sum(1)+b.sum(1)+1e-6)).reshape(n,4)
        view=(dice>=dice.max(dim=1,keepdim=True).values-stable.TIE_EPS).to(torch.float32).argmax(1)
        maximum=dice.gather(1,view[:,None]).squeeze(1)
        selected=warped.reshape(n,4,1,32,32).gather(1,view.reshape(n,1,1,1,1).expand(-1,1,1,32,32)).squeeze(1)
        return selected,maximum,view


def attention(self,q,t):
    qh,kh,vh=self._qkv(q,t)
    out=torch.softmax((qh@kh.transpose(-1,-2))/math.sqrt(self.head_dim),dim=-1)@vh
    out=out.transpose(1,2).reshape(q.shape[0],q.shape[1],self.channels)
    return self.norm(q+self.out_proj(out))


class MainEncoder(nn.Module):
    def __init__(self,bq):super().__init__();self.bq=bq
    def forward(self,image):return tuple(self.bq.encode(image,None))


class MainScorer(nn.Module):
    def __init__(self,bq):super().__init__();self.bq=bq
    def forward(self,*features):return self.bq.score_maps(list(features[:4]),None,list(features[4:]),None)


def main():
    p=argparse.ArgumentParser();p.add_argument('--out',default=str(OUT));args=p.parse_args();out=Path(args.out)
    out.mkdir(parents=True,exist_ok=True);torch.set_num_threads(1);torch.manual_seed(1301)
    field=torch.load(post.OUT/'FIELD_FINAL.pt',map_location='cpu',weights_only=False)['model']
    weights=torch.load(post.OUT/'MAIN_FINAL.pt',map_location='cpu',weights_only=False)['model']
    model=stable.use_stable(post.initial_matcher(field,torch.device('cpu')));model.load_state_dict(weights,strict=True);model.eval()
    fe=FieldEncoder(model.aligner.field).eval();align=Aligner(model.aligner.field).eval();me=MainEncoder(model.bq).eval()
    # First compare the mathematically expanded original attention to SDPA.
    q0=torch.randn(3,16,128);t0=torch.randn(3,16,128)
    with torch.inference_mode():
        original=model.aligner.field.field_cross(q0,t0,t0,need_weights=False)[0]
        attn_error=float((original-field_attention(model.aligner.field.field_cross,q0,t0)).abs().max())
        pool_error=0.
        for h,w in ((4,4),(5,6),(6,6),(11,15),(16,16)):
            x=torch.randn(2,3,h,w);pool_error=max(pool_error,float((adaptive_pool4(x)-F.adaptive_avg_pool2d(x,4)).abs().max()))
        if max(attn_error,pool_error)>2e-5:raise AssertionError((attn_error,pool_error))
    BQCrossAttention.forward=attention;sc=MainScorer(model.bq).eval()
    q=(torch.rand(1,1,45,45)>.9).float();templates=(torch.rand(3,1,32,32)>.9).float()
    with torch.inference_mode():
        qtok=fe(q);ttok=torch.stack([fe(torch.rot90(templates,k,(-2,-1))) for k in range(4)],1)
        warped,overlap,view=align(q,qtok,ttok,templates);qm=me(warped);tm=me(templates)
    fep=out/'bq_liquid_field_encoder.onnx';ap=out/'bq_liquid_aligner.onnx';mep=out/'bq_liquid_main_encoder.onnx';scp=out/'bq_liquid_scorer.onnx'
    torch.onnx.export(fe,(q,),str(fep),opset_version=17,input_names=['image'],output_names=['tokens'],
        dynamic_axes={'image':{0:'batch',2:'height',3:'width'},'tokens':{0:'batch'}},dynamo=False)
    torch.onnx.export(align,(q,qtok,ttok,templates),str(ap),opset_version=17,
        input_names=['query','query_tokens','template_tokens','templates'],output_names=['warped','overlap','view'],
        dynamic_axes={'query':{2:'height',3:'width'},'template_tokens':{0:'candidates'},'templates':{0:'candidates'},
                      'warped':{0:'candidates'},'overlap':{0:'candidates'},'view':{0:'candidates'}},dynamo=False)
    torch.onnx.export(me,(templates,),str(mep),opset_version=17,input_names=['image'],output_names=list(FEATURES),
        dynamic_axes={'image':{0:'batch'},**{n:{0:'batch'} for n in FEATURES}},dynamo=False)
    names=['q_'+n for n in FEATURES]+['t_'+n for n in FEATURES]
    torch.onnx.export(sc,(*qm,*tm),str(scp),opset_version=17,input_names=names,output_names=['scores'],
        dynamic_axes={**{n:{0:'batch'} for n in names},'scores':{0:'batch'}},dynamo=False)
    opts=ort.SessionOptions();opts.intra_op_num_threads=2;opts.inter_op_num_threads=1
    sessions=[ort.InferenceSession(str(path),sess_options=opts,providers=['CPUExecutionProvider']) for path in (fep,ap,mep,scp)]
    data=post.load_data(post.MAIN_DATA,torch.device('cpu'));test=post.load_reused_test(data,torch.device('cpu'))
    model.prepare_templates(test['target_masks']);diffs=[]
    cases=[]
    for desired in (32,43,45):
        i=next(i for i in range(len(test['rows'])) if rec.base.get_query(test,i,torch.device('cpu')).shape[-1]==desired)
        cases.append((i,rec.base.get_query(test,i,torch.device('cpu'))))
    # Also verify native sizes outside the posttraining set.
    for side in (64,125):cases.append((-side,(torch.rand(1,1,side,side)>.85).float()))
    for ci,q in cases:
      for count in (1,3,22,24):
        ids=torch.arange(count).view(1,-1);templates=test['target_masks'][:count].float()
        with torch.inference_mode():
            expected_q=model.aligner.query_tokens(q);expected_w,expected_v=model.aligner.align(q,expected_q,ids)
            expected_o=rec.reconstruction_scores(expected_w,templates)[0]
            expected_main,_=model.score_templates(q,ids,chunk=16)
        actual_q=sessions[0].run(None,{'image':q.numpy()})[0]
        tt=np.stack([sessions[0].run(None,{'image':torch.rot90(templates,k,(-2,-1)).numpy()})[0] for k in range(4)],1)
        ow,oo,ov=sessions[1].run(None,{'query':q.numpy(),'query_tokens':actual_q,'template_tokens':tt,'templates':templates.numpy()})
        actual_qmaps=sessions[2].run(None,{'image':ow});actual_tmaps=sessions[2].run(None,{'image':templates.numpy()})
        actual_score=sessions[3].run(None,{**{'q_'+n:v for n,v in zip(FEATURES,actual_qmaps)},**{'t_'+n:v for n,v in zip(FEATURES,actual_tmaps)}})[0]
        entry={'case':ci,'side':q.shape[-1],'candidates':count,'field_token_error':float(np.max(np.abs(actual_q-expected_q.numpy()))),
               'warped_error':float(np.max(np.abs(ow-expected_w.numpy()))),'overlap_error':float(np.max(np.abs(oo-expected_o.numpy()))),
               'view_mismatch':int(np.count_nonzero(ov!=expected_v.numpy().flatten())),
               'score_error':float(np.max(np.abs(actual_score-expected_main.numpy().flatten())))}
        diffs.append(entry);print(json.dumps(entry),flush=True)
        if entry['field_token_error']>1e-3 or entry['warped_error']>5e-3 or entry['overlap_error']>1e-3 or entry['view_mismatch'] or entry['score_error']>2e-2:
            raise AssertionError(f'ONNX parity failure: {entry}')
    report={'checkpoint':str(post.OUT/'MAIN_FINAL.pt'),'checkpoint_sha256':post.sha(post.OUT/'MAIN_FINAL.pt'),
            'field_sha256':post.sha(post.OUT/'FIELD_FINAL.pt'),'opset':17,'field_attention_error':attn_error,
            'adaptive_pool_error':pool_error,'overlap_tie_epsilon':stable.TIE_EPS,
            'overlap_tie_rule':'first view within epsilon of maximum',
            'files':{x.name:post.sha(x) for x in (fep,ap,mep,scp)},'parity':diffs}
    (out/'EXPORT.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8');print('EXPORT_VERIFIED',flush=True)


if __name__=='__main__':main()
