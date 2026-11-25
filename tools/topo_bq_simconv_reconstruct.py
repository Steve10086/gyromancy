#!/usr/bin/env python3
"""Discrete paper-equation SimConv encoder + unchanged 4x4 BQ_TRAN field.

The SimConv implementation is a reference reimplementation, not author code.
See topo_simconv_reference.py for its explicit finite-discretization choices.
"""
from __future__ import annotations

import argparse
import json
import sys

import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_tran_reconstruct as original
import topo_bq_shared_field_cpu as bench
from topo_simconv_reference import FourierArgandGeometry,SimConv2d,identity_geometry

base=original.base
OUT=base.ROOT/'build/topo_vector_calibration_round10/bq_tran_simconv_4x4'


class SimStage(nn.Module):
    def __init__(self,ins,outs,stride):
        super().__init__();self.stride=stride
        self.conv1=SimConv2d(ins,outs,stride);self.norm1=nn.GroupNorm(8,outs)
        self.conv2=SimConv2d(outs,outs);self.norm2=nn.GroupNorm(8,outs)
        self.skip=nn.Sequential(nn.Conv2d(ins,outs,1,stride,bias=False),nn.GroupNorm(8,outs))
    def forward(self,x,indicator):
        frame=indicator(x)
        y=F.silu(self.norm1(self.conv1(x,frame)))
        if self.stride!=1:
            frame=frame[:,:,::self.stride,::self.stride].clone()
            frame[:,0]/=self.stride
        y=self.norm2(self.conv2(y,frame))
        return F.silu(y+self.skip(x))


class SimConvField(original.ReconstructionField):
    architecture_name='BQ_TRAN_RECONSTRUCTION_SIMCONV_DISCRETE_4x4'
    experiment_config={'feature_extractor':'SimConv reference implementation, shared input/template',
        'paper':'https://arxiv.org/abs/2303.00326',
        'implementation':'finite reconstruction of equations (8),(13),(15),(23)-(24); candidate-filter normalization differs from equation (12); not author code',
        'discretization':'32 orientations, five local scales [0.5,0.7071,1,1.4142,2]; Fourier-Argand harmonics k1=-3..3, k2=-2..2',
        'local_reference':'fixed asymmetric Gaussian pattern; chosen because paper does not provide model source/reference filter',
        'multichannel_frame':'channel mean for one shared per-position local frame',
        'attention_and_field':'original 4x4 128-channel cross-attention and 66-value field',
        'objective_protocol':'original reconstruction, no angle supervision or balanced angle sampling',
        'parallel_caps':'32 pixels: 32 cases; <=45: 16; <=64: 8; larger: 4; effective batch 256'}
    def __init__(self):
        super().__init__()
        self.indicator=FourierArgandGeometry()
        self.stem=nn.ModuleDict({'conv':SimConv2d(1,32),'norm':nn.GroupNorm(8,32)})
        self.stages=nn.ModuleList([SimStage(32,32,1),SimStage(32,64,2),
                                   SimStage(64,96,2),SimStage(96,128,2)])
    def encode(self,image):
        frame=self.indicator(image)
        x=F.silu(self.stem['norm'](self.stem['conv'](image,frame)))
        for stage in self.stages:x=stage(x,self.indicator)
        return x


def caps(side):
    if side<=32:return 32
    if side<=45:return 16
    if side<=64:return 8
    return 4


def check(device):
    torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    model=SimConvField().to(device).eval();baseline=original.ReconstructionField()
    params=sum(p.numel() for p in model.parameters());ref=sum(p.numel() for p in baseline.parameters())
    if params!=ref:raise AssertionError(f'parameters differ: {params} vs {ref}')
    x=torch.randn(2,1,48,48,device=device);op=SimConv2d(1,4).to(device)
    with torch.no_grad():
        ident=op(x,identity_geometry(x));conv=F.conv2d(x,op.weight,padding=1)
        iderror=float((ident-conv).abs().max())
        geo=model.indicator(x);rotated=torch.rot90(x,1,(-2,-1));geo_rot=model.indicator(rotated)
        y=op(x,geo);yr=op(rotated,geo_rot);expected=torch.rot90(y,1,(-2,-1))
        diff=(yr-expected)[...,8:-8,8:-8];norm=expected[...,8:-8,8:-8].norm().clamp_min(1e-8)
        equiv=float(diff.norm()/norm)
    if iderror>1e-4 or equiv>1e-3:raise AssertionError(f'operator check {iderror=} {equiv=}')
    q=torch.rand(2,1,32,32,device=device);t=torch.rand_like(q)
    with torch.no_grad():
        output,p=model(q,t)
    if output.shape!=(2,1,32,32) or p.shape!=(2,66) or not torch.isfinite(output).all():raise AssertionError('bad model output')
    print(json.dumps({'parameters':params,'baseline_parameters':ref,'identity_conv_max_error':iderror,
        'discrete_simconv_90_relative_error':equiv,'score_output_shape':list(p.shape)}),flush=True)


def cpu_benchmark():
    torch.set_num_threads(4);base.previous.seed_everything(base.SEED);OUT.mkdir(parents=True,exist_ok=True)
    models={'baseline':original.ReconstructionField().eval(),'simconv_discrete':SimConvField().eval()}
    inputs,_=bench.sample_inputs();result={}
    with torch.inference_mode():
        for side in (32,61,125):
            x=torch.from_numpy(inputs[side]);stats={}
            for name,model in models.items():
                stats[name]=bench.timing(lambda:model.tokens(model.encode(x)),5,warmup=2)
            result[str(side)]=stats;print(json.dumps({'side':side,**stats}),flush=True)
    (OUT/'CPU_ENCODER_BENCHMARK.json').write_text(json.dumps({
        'scope':'one input encoder+4x4 tokens, no template, cross-attention, warp, Java or raster preprocessing',
        'runtime':'PyTorch CPU, 4 threads, eval mode; not ONNX Runtime',
        'parameters':{k:sum(p.numel() for p in m.parameters()) for k,m in models.items()},'results':result},indent=2)+'\n',encoding='utf8')


def preflight(device):
    check(device)
    original.batching.parallel_cap=caps;original.ReconstructionField=SimConvField
    original.preflight(device)


def main():
    p=argparse.ArgumentParser();p.add_argument('--device',default='cuda');p.add_argument('--max-steps',type=int,default=400)
    p.add_argument('--check',action='store_true');p.add_argument('--preflight',action='store_true');p.add_argument('--benchmark',action='store_true')
    args=p.parse_args()
    if args.check:check(torch.device(args.device))
    elif args.benchmark:cpu_benchmark()
    elif args.preflight:preflight(torch.device(args.device))
    else:
        original.OUT=OUT;original.ReconstructionField=SimConvField;original.batching.parallel_cap=caps;original.train(args)


if __name__=='__main__':main()
