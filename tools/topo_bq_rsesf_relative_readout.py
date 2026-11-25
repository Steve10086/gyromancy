#!/usr/bin/env python3
"""RSESF field reader with explicit relative-group attention statistics.

The RSESF encoder and image warp are unchanged. In the existing cross
attention, append template-group indicators to the value vectors. Their
attention-weighted outputs are binned by template-minus-query orientation
and scale, separately for each query spatial position and attention head.
"""
from __future__ import annotations

import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_rsesf_shared_kernels as shared


class RelativeReadoutRSESF(shared.DelayedKernelRSESF):
    architecture_name = 'BQ_TRAN_RSESF_RELATIVE_ATTENTION_READOUT'

    def __init__(self):
        super().__init__()
        self.relative_bins = self.rotations * (2 * self.scales - 1)
        relative = self.rotation_diff * (2 * self.scales - 1) + self.scale_diff
        self.register_buffer('relative_bin_index', relative.flatten(), persistent=False)
        self.register_buffer('group_identity', torch.eye(self.groups), persistent=False)
        # Add relative matching evidence to the original 16 spatial tokens.
        # Projection is shared across positions; the original 66 outputs stay.
        self.relative_projection = nn.Linear(self.field_cross.num_heads * self.relative_bins, 16)
        old = self.field_head[0]
        self.field_head[0] = nn.Linear(16 * (256 + 16), old.out_features)

    def cross_with_relative(self, q, t):
        batch, nq, groups, dim = q.shape
        if groups != self.groups or t.shape[0] != batch or t.shape[2:] != (groups, dim):
            raise ValueError('unexpected group-token dimensions')
        nt = t.shape[1]
        attn = self.field_cross
        heads, depth = attn.num_heads, dim // attn.num_heads
        weights, bias = attn.in_proj_weight, attn.in_proj_bias
        query = F.linear(q.reshape(batch, nq * groups, dim), weights[:dim], bias[:dim])
        template = t.reshape(batch, nt * groups, dim)
        key = F.linear(template, weights[dim:2*dim], bias[dim:2*dim])
        value = F.linear(template, weights[2*dim:], bias[2*dim:])

        def split(x):
            return x.reshape(batch, -1, heads, depth).transpose(1, 2)

        query, key, value = split(query), split(key), split(value)
        indicators = self.group_identity.to(dtype=value.dtype).repeat(nt, 1)
        indicators = indicators[None, None].expand(batch, heads, -1, -1)
        value = torch.cat((value, indicators), dim=-1)
        group_bias = self.group_bias[:, self.rotation_diff, self.scale_diff]
        group_bias = group_bias[:, None, :, None, :].expand(-1, nq, -1, nt, -1)
        group_bias = group_bias.reshape(1, heads, nq * groups, nt * groups)
        result = F.scaled_dot_product_attention(query, key, value, attn_mask=group_bias,
                                                dropout_p=0., is_causal=False)
        content = result[..., :depth].transpose(1, 2).reshape(batch, nq*groups, dim)
        content = F.linear(content, attn.out_proj.weight, attn.out_proj.bias)
        content = content.reshape(batch, nq, groups, dim).mean(dim=2)

        # result[..., depth:] is the distribution of template group slots for
        # each query group. Accumulate into signed relative-scale / cyclic
        # relative-rotation bins; do not collapse those bins before the head.
        match = result[..., depth:].reshape(batch, heads, nq, groups*groups)
        indices = self.relative_bin_index.view(1, 1, 1, -1).expand_as(match)
        relative = match.new_zeros(batch, heads, nq, self.relative_bins)
        relative = relative.scatter_add(-1, indices, match) / groups
        relative = relative.permute(0, 2, 1, 3).reshape(batch, nq, heads*self.relative_bins)
        return content, relative

    def field_parameters_from_tokens(self, q, t):
        if q.shape[1] != 16:
            raise ValueError('the field head expects 4x4 query positions')
        content, relative = self.cross_with_relative(q, t)
        relative_features = self.relative_projection(relative * self.groups)
        return self.field_head(torch.cat((q.mean(dim=2), content, relative_features), dim=-1).flatten(1))
