#!/usr/bin/env python3
"""Reuse the author's differentiable filters within one input/template pair.

The same RSESF layers normally rebuild identical filters on the input pass and
the template pass. This changes neither weights nor convolution math. Cache life
is one forward call, so every optimizer update uses newly computed filters.
"""
from __future__ import annotations

import types

import torch
import torch.nn.functional as F

import topo_bq_rsesf_author_adapter as author
import topo_bq_rsesf_reconstruct as reference


def lift_forward(layer, data):
    if layer._pair_filter is None:
        raw = layer.export()
        if getattr(layer, '_delay_filter_backward', False):
            layer._filter_graph = raw
            layer._pair_filter = raw.detach().float().requires_grad_(True)
        else:
            layer._pair_filter = raw
    weight = layer._pair_filter
    output = F.conv2d(data, weight, padding=weight.shape[-1]//2)
    return output.reshape(output.shape[0], layer.outC, len(layer.angles)*layer.n_scales,
                          output.shape[-2], output.shape[-1]).squeeze(3)


def hidden_forward(layer, data):
    if layer.rotation_size != 1 or layer.scale_size != 1:
        raise ValueError('the shared-filter optimization supports 1x1 group support only')
    groups = len(layer.angles)*layer.n_scales
    if layer._pair_filter is None:
        raw = layer.export()
        weight = raw.permute(3, 0, 1, 2, 4, 5).reshape(
            groups*layer.outC, layer.inC, raw.shape[-2], raw.shape[-1])
        if getattr(layer, '_delay_filter_backward', False):
            layer._filter_graph = weight
            layer._pair_filter = weight.detach().float().requires_grad_(True)
        else:
            layer._pair_filter = weight
    weight = layer._pair_filter
    batch, channels, actual_groups, height, width = data.shape
    if actual_groups != groups:
        raise ValueError('unexpected group count')
    source = data.permute(0, 2, 1, 3, 4).reshape(batch, groups*channels, height, width)
    output = F.conv2d(source, weight, padding=weight.shape[-1]//2,
                      groups=groups, stride=layer.stride)
    return output.reshape(batch, groups, layer.outC, output.shape[-2], output.shape[-1]).permute(0, 2, 1, 3, 4).contiguous()


class SharedKernelRSESF(author.RSESFAuthorEncoderGroupField):
    """Author encoder with per-pair filter reuse; parameter/state keys unchanged."""
    def __init__(self):
        super().__init__()
        self._filter_layers = []
        self._step_cache = False
        for layer in self.modules():
            if isinstance(layer, reference.R_layer):
                layer._pair_filter = None
                layer.forward = types.MethodType(lift_forward, layer)
                self._filter_layers.append(layer)
            elif isinstance(layer, reference.Rh_layer):
                layer._pair_filter = None
                layer.forward = types.MethodType(hidden_forward, layer)
                self._filter_layers.append(layer)

    def begin_step(self):
        if self._step_cache or any(layer._pair_filter is not None for layer in self._filter_layers):
            raise RuntimeError('filter cache was not cleared')
        self._step_cache = True

    def end_step(self):
        for layer in self._filter_layers:
            layer._pair_filter = None
        self._step_cache = False

    def cross_group_tokens(self, q, t):
        """Same MHA using a group bias broadcast across the batch dimension."""
        batch, nq, groups, dim = q.shape
        if groups != self.groups or t.shape[0] != batch or t.shape[2:] != (groups, dim):
            raise ValueError('unexpected group-token dimensions')
        nt = t.shape[1]
        attention = self.field_cross
        heads = attention.num_heads
        depth = dim//heads
        weights, biases = attention.in_proj_weight, attention.in_proj_bias
        qlinear = F.linear(q.reshape(batch, nq*groups, dim), weights[:dim], biases[:dim])
        template = t.reshape(batch, nt*groups, dim)
        klinear = F.linear(template, weights[dim:2*dim], biases[dim:2*dim])
        vlinear = F.linear(template, weights[2*dim:], biases[2*dim:])
        def split(x):
            return x.reshape(batch, -1, heads, depth).transpose(1, 2)
        bias = self.group_bias[:, self.rotation_diff, self.scale_diff]
        bias = bias[:, None, :, None, :].expand(-1, nq, -1, nt, -1)
        bias = bias.reshape(1, heads, nq*groups, nt*groups)
        out = F.scaled_dot_product_attention(split(qlinear), split(klinear), split(vlinear),
                                             attn_mask=bias, dropout_p=0., is_causal=False)
        out = out.transpose(1, 2).reshape(batch, nq*groups, dim)
        return F.linear(out, attention.out_proj.weight, attention.out_proj.bias).reshape(batch, nq, groups, dim)

    def forward(self, query, template):
        try:
            return super().forward(query, template)
        finally:
            if not self._step_cache:
                self.end_step()


class DelayedKernelRSESF(SharedKernelRSESF):
    """Accumulate filter gradients over chunks, then backpropagate the bases once.

    The convolution uses a float32 leaf copy of each differentiable generated
    filter. Autocast uses the same half-precision convolution weights. The leaf
    gradients are summed over chunks and propagated through the author filter
    construction once. Floating-point accumulation order therefore differs.
    """
    def begin_step(self):
        super().begin_step()
        for layer in self._filter_layers:
            layer._delay_filter_backward = True
            layer._filter_graph = None

    def finish_filter_backward(self):
        graph, gradients = [], []
        for layer in self._filter_layers:
            leaf = layer._pair_filter
            if leaf is not None and leaf.grad is not None:
                graph.append(layer._filter_graph)
                gradients.append(leaf.grad)
        if graph:
            torch.autograd.backward(graph, gradients)

    def end_step(self):
        for layer in self._filter_layers:
            layer._delay_filter_backward = False
            layer._filter_graph = None
        super().end_step()
