#!/usr/bin/env python3
"""Official RSESF layers as the shared 4x4 BQ_TRAN field encoder.

The official R_layer/Rh_layer source is checked out in build at the pinned
commit below. Its device-specific tensor creation is patched there so the
same operators execute on CPU and CUDA. The original 4x4 cross-attention,
field, losses, sampling, and training loop are reused unchanged.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import sys
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_tran_reconstruct as original
import topo_bq_shared_field_cpu as bench

base=original.base
ROOT=base.ROOT
EXTERNAL=ROOT/'build/topo_vector_calibration_round10/external_RSESF'
OUT=ROOT/'build/topo_vector_calibration_round10/bq_tran_rsesf_4x4'
sys.path.insert(0,str(EXTERNAL))
from srf.rst_layer import R_layer, Rh_layer

ROTATIONS=8
SCALES=2
GROUPS=ROTATIONS*SCALES
LOW=torch.tensor([.4,.8]);HIGH=torch.tensor([.8,1.2])
ANGLES=[torch.tensor(i*2*math.pi/ROTATIONS) for i in range(ROTATIONS)]


def roto_layer(in_channels,out_channels,lift=False,stride=1):
    cls=R_layer if lift else Rh_layer
    kw=dict(inC=in_channels,outC=out_channels,init_k=2.5,init_order=2,init_scale=.65,
            learn_sigma=True,use_cuda=False,n_scales=SCALES,share_alpha=True,
            Min=LOW,Max=HIGH,angles=ANGLES,k=2.5)
    if not lift:kw.update(rotation_size=1,scale_size=1)
    layer=cls(**kw)
    if not lift:layer.stride=stride
    return layer


class SharedSkip(nn.Module):
    def __init__(self,ins,outs,stride):
        super().__init__();self.conv=nn.Conv2d(ins,outs,1,stride,bias=False);self.norm=nn.GroupNorm(8,outs)
    def forward(self,x):
        batch,channels,groups,h,w=x.shape
        y=self.conv(x.permute(0,2,1,3,4).reshape(batch*groups,channels,h,w))
        y=y.reshape(batch,groups,y.shape[1],y.shape[2],y.shape[3]).permute(0,2,1,3,4)
        return self.norm(y)


class EquivariantStage(nn.Module):
    def __init__(self,ins,outs,stride):
        super().__init__()
        self.conv1=roto_layer(ins,outs,stride=stride);self.norm1=nn.GroupNorm(8,outs)
        self.conv2=roto_layer(outs,outs);self.norm2=nn.GroupNorm(8,outs)
        self.skip=SharedSkip(ins,outs,stride)
    def forward(self,x):
        y=F.silu(self.norm1(self.conv1(x)))
        return F.silu(self.norm2(self.conv2(y))+self.skip(x))


class RSESFField(original.ReconstructionField):
    architecture_name='BQ_TRAN_RECONSTRUCTION_RSESF_4x4'
    experiment_config={'feature_extractor':'official RSESF R_layer/Rh_layer, shared input/template',
        'paper':'https://arxiv.org/abs/2304.04600','source':'https://github.com/ynulonger/RSESF',
        'source_commit':'ba8b699f02555ee4b00e8c067f4a9cfcdd916970',
        'source_adaptation':'remove unused cv2 and make tensor placement CPU/CUDA aware',
        'feature_orientation_channels':ROTATIONS,'feature_scale_channels':SCALES,
        'scale_basis':'learned sigmas in disjoint [0.4,0.8] and [0.8,1.2] bands',
        'attention_and_field':'original 4x4 128-channel cross-attention and 66-value field',
        'parallel_caps':'32 native pixels: 32 cases; <=45: 16; <=64: 8; larger: 4; effective batch remains 256',
        'objective_protocol':'original reconstruction, no angle supervision or balanced angle sampling'}
    def __init__(self):
        super().__init__()
        self.stem=nn.Sequential(roto_layer(1,32,lift=True),nn.GroupNorm(8,32),nn.SiLU())
        self.stages=nn.ModuleList([EquivariantStage(32,32,1),EquivariantStage(32,64,2),
                                   EquivariantStage(64,96,2),EquivariantStage(96,128,2)])
        # Keep all paper orientation/scale channels; adapt only the interface
        # to the original 128-channel 4x4 field cross-attention.
        self.to_field=nn.Linear(128*GROUPS,128,bias=False)

    def encode(self,image):
        x=self.stem(image)
        for stage in self.stages:x=stage(x)
        return x

    def tokens(self,feature):
        x=F.adaptive_avg_pool3d(feature,(GROUPS,4,4))
        x=x.permute(0,3,4,1,2).reshape(x.shape[0],16,128*GROUPS)
        coords=base.unit_grid(4,4,x.shape[0],x.device).flatten(1,2)
        return self.to_field(x)+self.field_position(coords)


class CachedLift(nn.Module):
    """Fixed inference version of the official R_layer (same learned filters)."""
    def __init__(self,layer):
        super().__init__()
        with torch.no_grad():self.register_buffer('weight',layer.export().detach().clone())
        self.out_channels=layer.outC;self.groups=len(layer.angles)*layer.n_scales
    def forward(self,x):
        y=F.conv2d(x,self.weight,padding=self.weight.shape[-1]//2)
        return y.reshape(y.shape[0],self.out_channels,self.groups,y.shape[-2],y.shape[-1])


class CachedHidden(nn.Module):
    """Fixed inference version of Rh_layer with 1x1 orientation/scale support."""
    def __init__(self,layer):
        super().__init__()
        if layer.rotation_size!=1 or layer.scale_size!=1:raise ValueError('unsupported group kernel')
        self.groups=len(layer.angles)*layer.n_scales;self.out_channels=layer.outC;self.stride=layer.stride
        with torch.no_grad():
            k=layer.export().detach()
            # [out,in,1,groups,k,k] -> official grouped 2-D convolution weights.
            k=k.permute(3,0,1,2,4,5).reshape(self.groups*self.out_channels,layer.inC,k.shape[-2],k.shape[-1])
            self.register_buffer('weight',k.clone())
    def forward(self,x):
        batch,channels,groups,h,w=x.shape
        if groups!=self.groups:raise ValueError('unexpected group count')
        x=x.permute(0,2,1,3,4).reshape(batch,groups*channels,h,w)
        y=F.conv2d(x,self.weight,padding=self.weight.shape[-1]//2,groups=groups,stride=self.stride)
        return y.reshape(batch,groups,self.out_channels,y.shape[-2],y.shape[-1]).permute(0,2,1,3,4)


def cached_inference_copy(model):
    result=copy.deepcopy(model).eval()
    def replace(parent):
        for name,child in list(parent.named_children()):
            if isinstance(child,R_layer):setattr(parent,name,CachedLift(child))
            elif isinstance(child,Rh_layer):setattr(parent,name,CachedHidden(child))
            else:replace(child)
    replace(result)
    return result


def check(device):
    torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    model=RSESFField().to(device).eval();base_model=original.ReconstructionField()
    count=sum(p.numel() for p in model.parameters());base_count=sum(p.numel() for p in base_model.parameters())
    if not .85*base_count<=count<=1.15*base_count:raise AssertionError(f'parameter mismatch {count=} {base_count=}')
    q=torch.rand(2,1,32,32,device=device);t=torch.rand(2,1,32,32,device=device)
    with torch.no_grad():
        params=model.field_parameters(q,t);out,_=model(q,t)
    if params.shape!=(2,66) or out.shape!=(2,1,32,32) or not torch.isfinite(out).all():raise AssertionError('shape/nonfinite')
    # 90 degrees is exact on the pixel grid. Test the official lift operator,
    # before stride/attention; no equivalence is claimed for the whole model.
    lift=model.stem[0];x=torch.randn(1,1,32,32,device=device)
    with torch.no_grad():
        a=lift(x).reshape(1,32,ROTATIONS,SCALES,32,32)
        rotated=lift(torch.rot90(x,1,(-2,-1))).reshape_as(a)
        ar=torch.rot90(a,1,(-2,-1))
        errors=[float((rotated-torch.roll(ar,k,2))[...,5:-5,5:-5].square().mean().sqrt() /
                      rotated[...,5:-5,5:-5].square().mean().sqrt().clamp_min(1e-8)) for k in (2,-2)]
    if min(errors)>1e-3:raise AssertionError(f'official lifting operator C4 equivariance mismatch: {errors}')
    print(json.dumps({'parameters':count,'baseline_parameters':base_count,'ratio':count/base_count,
        'output_shape':list(params.shape),'lift_90_rotation_relative_error':min(errors)}),flush=True)


def cpu_benchmark():
    torch.set_num_threads(4);base.previous.seed_everything(base.SEED);OUT.mkdir(parents=True,exist_ok=True)
    source=RSESFField().eval()
    models={'baseline':original.ReconstructionField().eval(),'rsesf_dynamic':source,
            'rsesf_cached_kernels':cached_inference_copy(source)}
    inputs,_=bench.sample_inputs();result={}
    with torch.inference_mode():
        for side in (32,61,125):
            x=torch.from_numpy(inputs[side]);stats={}
            reference=source.tokens(source.encode(x))
            actual=models['rsesf_cached_kernels'].tokens(models['rsesf_cached_kernels'].encode(x))
            error=float((reference-actual).abs().max())
            if error>1e-4:raise AssertionError(f'cached kernels differ at {side}: {error}')
            stats['cached_max_abs_difference']=error
            for name,model in models.items():
                stats[name]=bench.timing(lambda:model.tokens(model.encode(x)),10,warmup=3)
            result[str(side)]=stats;print(json.dumps({'side':side,**stats}),flush=True)
    payload={'scope':'one input encoder+4x4 tokens only; no template cache, cross-attention, field, Java or raster preprocessing',
             'runtime':'PyTorch CPU, 4 threads, evaluation mode; not ONNX Runtime',
             'parameters':{name:sum(p.numel() for p in model.parameters()) for name,model in models.items()},
             'results':result}
    (OUT/'CPU_ENCODER_BENCHMARK.json').write_text(json.dumps(payload,indent=2)+'\n',encoding='utf8')


def preflight(device):
    check(device)
    # Original full effective batch, gradients and memory checks; no objective change.
    original.batching.parallel_cap=rsesf_parallel_cap
    original.ReconstructionField=RSESFField
    original.preflight(device)


def rsesf_parallel_cap(side):
    if side<=32:return 32
    if side<=45:return 16
    if side<=64:return 8
    return 4


def main():
    p=argparse.ArgumentParser();p.add_argument('--device',default='cuda');p.add_argument('--max-steps',type=int,default=400)
    p.add_argument('--check',action='store_true');p.add_argument('--preflight',action='store_true');p.add_argument('--benchmark',action='store_true')
    args=p.parse_args()
    if args.check:check(torch.device(args.device))
    elif args.benchmark:cpu_benchmark()
    elif args.preflight:preflight(torch.device(args.device))
    else:
        original.OUT=OUT;original.ReconstructionField=RSESFField
        original.batching.parallel_cap=rsesf_parallel_cap
        original.train(args)


if __name__=='__main__':main()
