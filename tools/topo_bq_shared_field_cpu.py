#!/usr/bin/env python3
"""Untrained shared direction-aware pre-warp BQ prototype and CPU benchmark.

One shared stem computes orientation-sensitive shallow features. A single
template-conditioned field warps query shallow features to 32x32, then the
shared BQ tail and cached-template cross attention produce a score. No
separate angle network and no multi-hypothesis/TTA. Benchmark only: random
weights and no training. The game model/resources are not modified.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_tran as base
import topo_bq_tran_longrange as deformation
from topo_pm45_local_steerable import steerable_basis
from p4_models import BQModel

OUT=base.ROOT/'build/topo_vector_calibration_round10/bq_shared_field_cpu'
GROUP=4
FIELD_DIM=64
HEADS=4


class DirectionStem(nn.Module):
    """Eight shared harmonic filters at eight directions, single shared stem."""
    def __init__(self):
        super().__init__()
        self.register_buffer('basis',steerable_basis())
        self.coefficients=nn.Parameter(torch.randn(8,10)/math.sqrt(10))
        self.orient_norm=nn.GroupNorm(8,64,affine=False)
        self.mix=nn.Conv2d(64,32,1,bias=False)
        self.norm=nn.GroupNorm(8,32)

    def forward(self,image):
        kernels=torch.einsum('fb,obij->foij',self.coefficients,self.basis).reshape(64,1,7,7)
        values=F.silu(self.orient_norm(F.conv2d(image,kernels,padding=3)))
        return F.silu(self.norm(self.mix(values)))


class Cross(nn.Module):
    """Q from input, K/V from a cacheable template; no reverse cross-attention."""
    def __init__(self,channels,heads=4,residual=True):
        super().__init__();self.channels=channels;self.heads=heads;self.d=channels//heads;self.residual=residual
        self.q=nn.Linear(channels,channels);self.k=nn.Linear(channels,channels)
        self.v=nn.Linear(channels,channels);self.out=nn.Linear(channels,channels)
        self.norm=nn.LayerNorm(channels) if residual else nn.Identity()

    def split(self,x):
        return x.reshape(x.shape[0],x.shape[1],self.heads,self.d).transpose(1,2)

    def kv(self,x):return self.split(self.k(x)),self.split(self.v(x))
    def qh(self,x):return self.split(self.q(x))

    def attend(self,q,query_heads,k,v):
        count=k.shape[0]
        q=q.expand(count,-1,-1);query_heads=query_heads.expand(count,-1,-1,-1)
        weights=torch.softmax((query_heads@k.transpose(-1,-2))/math.sqrt(self.d),dim=-1)
        result=(weights@v).transpose(1,2).reshape(count,q.shape[1],self.channels)
        value=self.out(result)
        return self.norm(q+value) if self.residual else value


class SharedFieldModel(nn.Module):
    def __init__(self,resolution):
        super().__init__();self.resolution=resolution
        trunk=BQModel(use_q=False,strides=(1,2,2,2))
        self.stem=DirectionStem();self.stages=trunk.stages
        self.field_project=nn.Linear(32,FIELD_DIM)
        self.field_position=nn.Linear(2,FIELD_DIM,bias=False)
        self.field_attention=Cross(FIELD_DIM,HEADS,residual=False)
        self.field_head=nn.Sequential(nn.Linear(resolution*resolution*FIELD_DIM*2,192),nn.SiLU(),
                                      nn.Linear(192,2+base.COUPLINGS*4*base.CONTROL_POINTS))
        # Keep a nontrivial, sample-dependent field in the latency graph.
        nn.init.normal_(self.field_head[-1].weight,mean=0,std=.01)
        nn.init.zeros_(self.field_head[-1].bias)
        with torch.no_grad():self.field_head[-1].bias[0]=1.
        self.match_positions=nn.ModuleList(nn.Linear(2,c,bias=False) for c in (32,64,96,128))
        self.match_cross=nn.ModuleList(Cross(c,4,residual=True) for c in (32,64,96,128))
        self.pools=trunk.pools
        self.readout=nn.Sequential(nn.Linear(320,256),nn.SiLU(),nn.Linear(256,1))

    def shallow(self,image):return self.stages[0](self.stem(image),None)

    def field_tokens(self,feature,side):
        r=self.resolution;k=(side+r-1)//r;pad=k*r-side
        # Static-size pooling keeps 125px samples without image rescaling.
        if pad:feature=F.pad(feature,(0,pad,0,pad))
        pooled=F.avg_pool2d(feature,kernel_size=k,stride=k)
        tokens=pooled.flatten(2).transpose(1,2)
        xy=base.unit_grid(r,r,1,feature.device).flatten(1,2)
        return self.field_project(tokens)+self.field_position(xy)

    def match_tokens(self,feature,level,template=False):
        if template and max(feature.shape[-2:])>16:feature=F.avg_pool2d(feature,2,2)
        h,w=feature.shape[-2:]
        pos=base.unit_grid(h,w,1,feature.device).flatten(1,2)
        return feature.flatten(2).transpose(1,2)+self.match_positions[level](pos)


class QueryEncoder(nn.Module):
    def __init__(self,model,side):super().__init__();self.model=model;self.side=side
    def forward(self,image):
        x=self.model.shallow(image);tokens=self.model.field_tokens(x,self.side)
        return x,tokens,self.model.field_attention.qh(tokens)


class TemplateEncoder(nn.Module):
    def __init__(self,model):super().__init__();self.model=model
    def forward(self,image):
        x=self.model.shallow(image);tokens=self.model.field_tokens(x,32)
        result=list(self.model.field_attention.kv(tokens))
        for i in range(4):
            if i:x=self.model.stages[i](x,None)
            result.extend(self.model.match_cross[i].kv(self.model.match_tokens(x,i,template=True)))
        return tuple(result)


class Scorer(nn.Module):
    def __init__(self,model):super().__init__();self.model=model
    def forward(self,source,field_query,field_qh,*cache):
        field_output=self.model.field_attention.attend(field_query,field_qh,cache[0],cache[1])
        q=field_query.expand(field_output.shape[0],-1,-1)
        params=self.model.field_head(torch.cat((q,field_output),dim=-1).flatten(1))
        grid=deformation.field_points(params,base.unit_grid(32,32,params.shape[0],params.device))
        x=F.grid_sample(source.expand(params.shape[0],-1,-1,-1),grid,mode='bilinear',padding_mode='zeros',align_corners=False)
        results=[]
        for i in range(4):
            if i:x=self.model.stages[i](x,None)
            tokens=self.model.match_tokens(x,i)
            fused=self.model.match_cross[i].attend(tokens,self.model.match_cross[i].qh(tokens),cache[2+2*i],cache[3+2*i])
            results.append(self.model.pools[i](fused))
        return self.model.readout(torch.cat(results,dim=-1)).squeeze(-1)


def percentile(samples):
    a=np.array(samples,dtype=np.float64)*1000
    return {'median_ms':float(np.median(a)),'p95_ms':float(np.percentile(a,95)),
            'mean_ms':float(a.mean()),'samples':len(a)}


def timing(call,iterations,warmup=3):
    for _ in range(warmup):call()
    a=[]
    for _ in range(iterations):
        start=time.perf_counter();call();a.append(time.perf_counter()-start)
    return percentile(a)


def sample_inputs():
    """Use existing real synthetic raster masks rather than uniform noise."""
    data=base.load_metadata(torch.device('cpu'));q={}
    for side in (32,61,125):
        for row in data['rows']:
            path=str(data['corpus']/row['image_path']);mask=base.load_frame(path)
            if mask.shape[0]==side:q[side]=mask.astype(np.float32)[None,None];break
    if set(q)!={32,61,125}:raise ValueError(f'missing native input sides: {list(q)}')
    # Cached templates are distinct existing pretraining glyphs, padded to 32.
    t=data['templates'][:80].numpy().astype(np.float32)
    return q,t


def ort_options(threads):
    opt=ort.SessionOptions();opt.intra_op_num_threads=threads;opt.inter_op_num_threads=1
    opt.graph_optimization_level=ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    return opt


def export_one(model,resolution,side,inputs,templates):
    folder=OUT/f'tokens{resolution}_side{side}';folder.mkdir(parents=True,exist_ok=True)
    query=QueryEncoder(model,side).eval();template=TemplateEncoder(model).eval();scorer=Scorer(model).eval()
    q=torch.from_numpy(inputs);t=torch.from_numpy(templates[:GROUP])
    with torch.inference_mode():
        qf=query(q);tf=template(t);expected=scorer(*qf,*tf)
    qf=tuple(x.clone() for x in qf);tf=tuple(x.clone() for x in tf)
    paths={'query':folder/'query.onnx','template':folder/'template.onnx','scorer':folder/'scorer.onnx'}
    cache_names=[f'cache_{i}' for i in range(len(tf))];query_names=['source','field_query','field_qh']
    for name,module,args,innames,outnames in [
        ('query',query,(q,),['image'],query_names),
        ('template',template,(t,),['image'],cache_names),
        ('scorer',scorer,(*qf,*tf),query_names+cache_names,['score'])]:
        torch.onnx.export(module,args,str(paths[name]),input_names=innames,output_names=outnames,
                          opset_version=17,do_constant_folding=True,dynamo=False)
    opt=ort_options(4)
    qs=ort.InferenceSession(str(paths['query']),sess_options=opt,providers=['CPUExecutionProvider'])
    ts=ort.InferenceSession(str(paths['template']),sess_options=opt,providers=['CPUExecutionProvider'])
    ss=ort.InferenceSession(str(paths['scorer']),sess_options=opt,providers=['CPUExecutionProvider'])
    qout=qs.run(None,{'image':q.numpy()});tout=ts.run(None,{'image':t.numpy()})
    feed={**dict(zip(query_names,qout)),**dict(zip(cache_names,tout))}
    actual=ss.run(None,feed)[0];diff=float(np.max(np.abs(expected.numpy()-actual)))
    qdiff=max(float(np.max(np.abs(a.detach().numpy()-b))) for a,b in zip(qf,qout))
    if diff>3e-3 or qdiff>1e-3:raise AssertionError(f'ORT parity {resolution=} {side=} {diff=} {qdiff=}')
    return paths,{'score_max_abs_error':diff,'query_feature_max_abs_error':qdiff}


def benchmark_ort(paths,query_array,templates,counts,iterations,threads):
    opt=ort_options(threads)
    qs=ort.InferenceSession(str(paths['query']),sess_options=opt,providers=['CPUExecutionProvider'])
    ts=ort.InferenceSession(str(paths['template']),sess_options=opt,providers=['CPUExecutionProvider'])
    ss=ort.InferenceSession(str(paths['scorer']),sess_options=opt,providers=['CPUExecutionProvider'])
    qnames=['source','field_query','field_qh'];cnames=[f'cache_{i}' for i in range(10)]
    qout=qs.run(None,{'image':query_array})
    cache=[]
    for start in range(0,max(counts),GROUP):
        block=templates[start:start+GROUP]
        if len(block)<GROUP:block=np.concatenate((block,np.repeat(block[-1:],GROUP-len(block),axis=0)),axis=0)
        cache.append(ts.run(None,{'image':block}))
    qtime=timing(lambda:qs.run(None,{'image':query_array}),iterations)
    def run_scorer(qfeatures,template_cache):
        feed={**dict(zip(qnames,qfeatures)),**dict(zip(cnames,template_cache))}
        return ss.run(None,feed)
    group_time=timing(lambda:run_scorer(qout,cache[0]),iterations)
    totals={}
    for count in counts:
        def run_all():
            features=qs.run(None,{'image':query_array})
            for group in cache[:(count+GROUP-1)//GROUP]:run_scorer(features,group)
        totals[str(count)]=timing(run_all,iterations)
    return {'query_encoder':qtime,'score_one_cached_group_of_4':group_time,'complete_with_cached_templates':totals}


def benchmark_game(query,templates,counts,iterations,threads):
    """Existing game ONNX models, same 4-template groups and thread policy."""
    folder=base.ROOT/'src/main/resources/assets/gyromancy/ml';opt=ort_options(threads)
    qs=ort.InferenceSession(str(folder/'bq_dual_encoder.onnx'),sess_options=opt,providers=['CPUExecutionProvider'])
    ss=ort.InferenceSession(str(folder/'bq_dual_scorer.onnx'),sess_options=opt,providers=['CPUExecutionProvider'])
    fn=['map0','map1','map2','map3','spatial','hist','moments']
    q=qs.run(None,{'image':query});tf=[qs.run(None,{'image':templates[i:i+1]}) for i in range(max(counts))]
    cached=[[np.concatenate([tf[min(start+j,len(tf)-1)][k] for j in range(4)],axis=0) for k in range(7)]
            for start in range(0,max(counts),4)]
    def score(qf,tf):
        return ss.run(None,{**{'q_'+k:v for k,v in zip(fn,qf)},**{'t_'+k:v for k,v in zip(fn,tf)}})
    qtime=timing(lambda:qs.run(None,{'image':query}),iterations)
    gtime=timing(lambda:score(q,cached[0]),iterations)
    total={}
    for count in counts:
        def run_all():
            qf=qs.run(None,{'image':query})
            for group in cached[:(count+3)//4]:score(qf,group)
        total[str(count)]=timing(run_all,iterations)
    return {'query_encoder':qtime,'score_one_cached_group_of_4':gtime,'complete_with_cached_templates':total}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--iterations',type=int,default=12)
    parser.add_argument('--threads',type=int,default=4);parser.add_argument('--counts',type=int,nargs='+',default=[4,16,64])
    args=parser.parse_args();torch.set_num_threads(args.threads);torch.manual_seed(5226)
    OUT.mkdir(parents=True,exist_ok=True)
    if (OUT/'METRICS.json').exists():raise FileExistsError('refusing to overwrite benchmark')
    queries,templates=sample_inputs();counts=sorted(args.counts)
    if max(counts)>len(templates):raise ValueError('not enough distinct templates')
    report={'model':'shared direction stem + pair-conditioned field + pre-pyramid warp + BQ attention',
        'trained':False,'angle_head':False,'single_warp_per_candidate':True,'template_group':4,
        'cpu_threads':args.threads,'ort_optimization':'BASIC_OPT','iterations':args.iterations,
        'timing_scope':'cached template K/V; query encoder + field and downstream recognition scorer; no raster preprocessing or Java tensor packing',
        'native_query_sides':[32,61,125],'counts':counts,'results':{},'reference':None}
    for r in (4,8):
        model=SharedFieldModel(r).eval()
        params=sum(p.numel() for p in model.parameters())
        for side in (32,61,125):
            paths,parity=export_one(model,r,side,queries[side],templates)
            stats=benchmark_ort(paths,queries[side],templates,counts,args.iterations,args.threads)
            report['results'][f'{r}x{r}_side{side}']={'parameters':params,'parity':parity,**stats}
            print(json.dumps({'completed':f'{r}x{r}_side{side}','parity':parity,'timing':stats}),flush=True)
    report['reference']=benchmark_game(queries[32],templates,counts,args.iterations,args.threads)
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print('SHARED_FIELD_CPU_BENCHMARK_COMPLETE',flush=True)


if __name__=='__main__':main()
