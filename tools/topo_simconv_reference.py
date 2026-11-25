#!/usr/bin/env python3
"""Discrete reference implementation of the ICLR 2023 SimConv operator.

Reference: https://arxiv.org/abs/2303.00326, equations (8), (12), (13), (15),
(23)-(24). The paper does not specify an official implementation or all
discretization hyperparameters. The local reference filter, finite harmonics,
orientation/scale grid and multichannel reduction are therefore explicit
experimental choices, not an assertion of identical paper implementation.
The assembled candidate filters are normalized after harmonic combination;
this differs from the paper's individual-basis normalization in equation (12).
"""
from __future__ import annotations

import math
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F


def _make_basis(radius=4, n_angles=32, scales=(.5,2**-.5,1.,2**.5,2.),
                angular_order=3, radial_order=2):
    """Numerically compute Fourier-Argand coefficients and candidate phases."""
    a,b=.5,float(radius)
    logspan=math.log(b/a);omega=2*math.pi/logspan
    logr=np.linspace(math.log(a),math.log(b),128,endpoint=False)
    angle=np.linspace(0,2*math.pi,256,endpoint=False)
    lr,th=np.meshgrid(logr,angle,indexing='ij');r=np.exp(lr)
    x,y=r*np.cos(th),r*np.sin(th)
    # Fixed asymmetric elongated reference pattern; the paper leaves h open.
    h=np.exp(-.5*((x-.8)/1.1)**2-.5*((y-.15)/.55)**2)
    h+=.35*np.exp(-.5*((x+1.05)/.50)**2-.5*((y-.65)/.65)**2)
    freq=[(u,v) for u in range(-angular_order,angular_order+1)
                for v in range(-radial_order,radial_order+1)]
    coeff=np.array([np.mean(h*r*np.exp(-1j*(u*th+v*omega*lr))) for u,v in freq])
    coords=np.arange(-radius,radius+1,dtype=np.float64)
    yy,xx=np.meshgrid(coords,coords,indexing='ij');rr=np.sqrt(xx*xx+yy*yy)
    tt=np.arctan2(yy,xx);safe=np.maximum(rr,a)
    support=(rr>=a)&(rr<=b)
    basis=np.stack([coef/safe*np.exp(1j*(u*tt+v*omega*np.log(safe)))*support
                    for coef,(u,v) in zip(coeff,freq)])
    # Keep relative harmonic magnitudes when reconstructing the candidate.
    basis=basis-basis.mean(axis=(-1,-2),keepdims=True)
    real_imag=np.concatenate((basis.real,basis.imag),axis=0).astype(np.float32)
    gammas=np.arange(n_angles,dtype=np.float64)*(2*math.pi/n_angles)
    candidates=[];lookup=[]
    for scale in scales:
        for gamma in gammas:
            c=np.array([scale*np.exp(-1j*(u*gamma+v*omega*math.log(scale))) for u,v in freq])
            candidates.append(np.concatenate((c.real,-c.imag)))
            lookup.append((scale,math.cos(gamma),math.sin(gamma)))
    candidates=np.asarray(candidates)
    reconstructed=np.einsum('kh,hij->kij',candidates,real_imag)
    norms=np.sqrt((reconstructed**2).sum(axis=(-1,-2))).clip(1e-12)
    candidates=candidates/norms[:,None]
    return torch.from_numpy(real_imag[:,None]),torch.tensor(candidates,dtype=torch.float32),torch.tensor(lookup,dtype=torch.float32)


class FourierArgandGeometry(nn.Module):
    def __init__(self):
        super().__init__();basis,phases,lookup=_make_basis()
        self.register_buffer('basis',basis);self.register_buffer('phases',phases);self.register_buffer('lookup',lookup)
        self.kernel=basis.shape[-1];self.harmonics=basis.shape[0]

    def forward(self,x):
        # Paper shares a local geometric indicator across output filters; the
        # multi-channel extension is one scalar mean feature at each position.
        with torch.autocast(device_type=x.device.type,enabled=False):
            signal=x.float().mean(dim=1,keepdim=True)
            area=self.kernel*self.kernel
            mean=F.avg_pool2d(signal,self.kernel,stride=1,padding=self.kernel//2,count_include_pad=True)
            mean2=F.avg_pool2d(signal.square(),self.kernel,stride=1,padding=self.kernel//2,count_include_pad=True)
            std=((mean2-mean.square()).clamp_min(0)*area).sqrt()
            responses=F.conv2d(signal,self.basis,padding=self.kernel//2)/std.clamp_min(1e-5)
            scores=torch.einsum('kh,bhwj->bkwj',self.phases,responses.permute(0,1,3,2))
            # scores is B,candidates,W,H; put spatial axes back to H,W.
            scores=scores.transpose(-1,-2)
            index=scores.argmax(dim=1)
            geometry=self.lookup[index].permute(0,3,1,2)
            # Undefined frame for a uniform patch: identity rather than argmax tie.
            identity=torch.tensor([1.,1.,0.],device=x.device).view(1,3,1,1)
            return torch.where(std<1e-5,identity,geometry)


class SimConv2d(nn.Module):
    """Equation (23): sample 3x3 offsets via local scale/rotation, then mix."""
    def __init__(self,in_channels,out_channels,stride=1):
        super().__init__();self.stride=stride
        self.weight=nn.Parameter(torch.empty(out_channels,in_channels,3,3))
        nn.init.kaiming_uniform_(self.weight,a=math.sqrt(5))
        offsets=torch.tensor([(x,y) for y in (-1.,0.,1.) for x in (-1.,0.,1.)])
        self.register_buffer('offsets',offsets)

    def forward(self,x,geometry):
        batch,channels,height,width=x.shape;step=self.stride
        # Evaluate frames at the same integer centers as a padded stride-k conv.
        geom=geometry[:,:,::step,::step]
        oh,ow=geom.shape[-2:]
        yy,xx=torch.meshgrid(torch.arange(0,height,step,device=x.device,dtype=torch.float32),
                             torch.arange(0,width,step,device=x.device,dtype=torch.float32),indexing='ij')
        scale,c,s=geom[:,0],geom[:,1],geom[:,2]
        dx,dy=self.offsets[:,0],self.offsets[:,1]
        px=xx[None,:,:,None]+scale[:,:,:,None]*(c[:,:,:,None]*dx-s[:,:,:,None]*dy)
        py=yy[None,:,:,None]+scale[:,:,:,None]*(s[:,:,:,None]*dx+c[:,:,:,None]*dy)
        grid=torch.stack(((px+.5)*(2./width)-1.,(py+.5)*(2./height)-1.),dim=-1).reshape(batch,oh,ow*9,2)
        with torch.autocast(device_type=x.device.type,enabled=False):
            sampled=F.grid_sample(x.float(),grid.float(),mode='bilinear',padding_mode='zeros',align_corners=False)
        sampled=sampled.reshape(batch,channels,oh,ow,9).permute(0,1,4,2,3).reshape(batch,channels*9,oh,ow)
        return F.conv2d(sampled,self.weight.reshape(self.weight.shape[0],channels*9,1,1))


def identity_geometry(x):
    result=torch.zeros(x.shape[0],3,x.shape[-2],x.shape[-1],device=x.device)
    result[:,0]=1;result[:,1]=1
    return result
