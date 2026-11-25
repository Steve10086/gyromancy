#!/usr/bin/env python3
"""Experimental batched implementation of the author's order-2 RSESF basis.

Mathematical operations and trainable variables are unchanged. Directions and
scales are evaluated together on a padded, masked grid. Use only after the
caller independently verifies outputs and gradients against the author code.
"""
from __future__ import annotations

import math
import types

import torch
import torch.nn.functional as F

import topo_bq_rsesf_reconstruct as reference
from topo_bq_rsesf_shared_kernels import DelayedKernelRSESF


def initialize_basis(layer):
    if layer.init_order != 2 or not layer.share_alpha or layer.learn_sigma is not True:
        raise ValueError('only the verified order-2 shared-alpha configuration is supported')
    radius = int(torch.ceil(layer.Max.max()*layer.init_k).item())
    coordinates = torch.arange(-radius, radius+1, dtype=torch.float32)
    cosines = torch.stack([torch.cos(a) for a in layer.angles])
    sines = torch.stack([torch.sin(a) for a in layer.angles])
    cos_quarter = torch.stack([torch.cos(math.pi/2+a) for a in layer.angles])
    sin_quarter = torch.stack([torch.sin(math.pi/2+a) for a in layer.angles])
    for name, value in (('_vec_coordinates', coordinates), ('_vec_cos', cosines),
                        ('_vec_sin', sines), ('_vec_cosq', cos_quarter), ('_vec_sinq', sin_quarter)):
        layer.register_buffer(name, value, persistent=False)


def vector_filter(layer, hidden):
    sigma = ((layer.Max-layer.Min)/2)*torch.tanh(layer.scales)+(layer.Min+layer.Max)/2
    sig = sigma[:, None]
    coords = layer._vec_coordinates[None, :]
    support = coords.abs() <= torch.ceil(layer.init_k*sigma.detach())[:, None]
    g = (1./(math.sqrt(2.*math.pi)*sig))*torch.exp(coords.square()/(-2.*sig.square()))
    g = g*support.to(g.dtype)
    g = g/g.sum(dim=-1, keepdim=True)
    u = coords/(math.sqrt(2.)*sig)
    fact = -1./(math.sqrt(2.)*sig)
    b0 = g
    b1 = sig*fact*(2.*u)*g
    b2 = sig.square()*fact.square()*(4.*u.square()-2.)*g
    outer = lambda x, y: x[:, :, None]*y[:, None, :]
    basis0, basis1, basis2 = outer(b0,b2), outer(b0,b1), outer(b0,b0)
    basis3, basis4, basis5 = outer(b1,b1), outer(b1,b0), outer(b2,b0)
    c = layer._vec_cos[:, None, None, None]
    s = layer._vec_sin[:, None, None, None]
    cq = layer._vec_cosq[:, None, None, None]
    sq = layer._vec_sinq[:, None, None, None]
    b = [z[None] for z in (basis0, basis1, basis2, basis3, basis4, basis5)]
    tb0 = b[0]*c.square()+b[5]*s.square()+b[3]*s*c*2
    tb1 = b[1]*c+b[4]*s
    tb2 = b[2].expand_as(tb1)
    tb4 = b[1]*cq+b[4]*sq
    tb5 = b[0]*cq.square()+b[5]*sq.square()+b[3]*sq*cq*2
    support2 = (support[:, :, None] & support[:, None, :])[None]
    denom = torch.where(support2, tb2, torch.ones_like(tb2))
    tb3 = tb1*tb4/denom
    basis = torch.stack((tb0, tb1, tb2, tb3, tb4, tb5), dim=2)
    # [rotation, scale, output, input, height, width]
    filters = torch.einsum('fco,rsfij->rsocij', layer.alphas, basis)
    angles, scales, out, inc, h, w = filters.shape
    if hidden:
        return filters.reshape(angles*scales*out, inc, h, w)
    return filters.permute(2, 0, 1, 3, 4, 5).reshape(out*angles*scales, inc, h, w)


def vector_forward(layer, data):
    hidden = isinstance(layer, reference.Rh_layer)
    if layer._pair_filter is None:
        weight = vector_filter(layer, hidden)
        if getattr(layer, '_delay_filter_backward', False):
            layer._filter_graph = weight
            layer._pair_filter = weight.detach().float().requires_grad_(True)
        else:
            layer._pair_filter = weight
    weight = layer._pair_filter
    groups = len(layer.angles)*layer.n_scales
    if not hidden:
        out = F.conv2d(data, weight, padding=weight.shape[-1]//2)
        return out.reshape(out.shape[0], layer.outC, groups, out.shape[-2], out.shape[-1]).squeeze(3)
    batch, channels, actual_groups, h, w = data.shape
    if actual_groups != groups or layer.rotation_size != 1 or layer.scale_size != 1:
        raise ValueError('unexpected group configuration')
    source = data.permute(0, 2, 1, 3, 4).reshape(batch, groups*channels, h, w)
    out = F.conv2d(source, weight, padding=weight.shape[-1]//2, groups=groups, stride=layer.stride)
    return out.reshape(batch, groups, layer.outC, out.shape[-2], out.shape[-1]).permute(0, 2, 1, 3, 4).contiguous()


class VectorBasisRSESF(DelayedKernelRSESF):
    def __init__(self):
        super().__init__()
        for layer in self._filter_layers:
            initialize_basis(layer)
            layer.forward = types.MethodType(vector_forward, layer)
