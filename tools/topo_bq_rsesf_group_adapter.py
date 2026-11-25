#!/usr/bin/env python3
"""Experimental RSESF group-token adapter; no training is launched here.

Keeps orientation and scale separate until cross-attention. The shared channel
projection and relative rotation/scale bias commute with common cyclic shifts
of the orientation index. Spatial position embeddings, pooling and the field
head do not claim end-to-end rotation or scale equivariance.
"""
from __future__ import annotations

import math
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_rsesf_reconstruct as previous


class RSESFGroupField(previous.RSESFField):
    """Preserve the original attention and 66-parameter field output.

    Each 4x4 spatial location contains 8x2 tokens. Cross-attention compares
    all input/template group tokens; group aggregation occurs afterwards.
    """
    architecture_name = 'BQ_TRAN_RSESF_GROUP_ATTENTION_AUDIT'

    def __init__(self):
        super().__init__()
        del self.to_field
        self.group_projection = nn.Linear(128, 128, bias=False)
        self.rotations = previous.ROTATIONS
        self.scales = previous.SCALES
        self.groups = self.rotations * self.scales
        self._setup_group_indices()
        # Author UNet_R uses sigma bounds in adjacent 0.4-wide bands and shifts
        # the bounds with depth. Map its first four encoder levels onto the
        # existing stem/stages; widths and strides remain the BQ architecture.
        for module in self.stem.modules():
            self._set_scale_bounds(module, 0)
        for stage, offset in zip(self.stages, (0, 0, 1, 1)):
            for module in stage.modules():
                self._set_scale_bounds(module, offset)

    def _setup_group_indices(self):
        # Differences are rotation mod 8 and scale index in {-1, 0, 1}.
        # Four distinct, low-amplitude relative-orientation profiles keep the
        # template's group order observable before training. A zero bias makes
        # key/value permutation invisible after the group average.
        angles = torch.arange(8, dtype=torch.float32) * (2 * math.pi / 8)
        profiles = torch.stack((angles.cos(), angles.sin(), -angles.cos(), -angles.sin())) * .05
        self.group_bias = nn.Parameter(profiles[:, :, None].repeat(1, 1, 2*self.scales-1))
        rotation = torch.arange(self.rotations).repeat_interleave(self.scales)
        scale = torch.arange(self.scales).repeat(self.rotations)
        self.register_buffer('rotation_diff', (rotation[None, :] - rotation[:, None]) % self.rotations)
        self.register_buffer('scale_diff', scale[None, :] - scale[:, None] + self.scales - 1)

    @staticmethod
    def _set_scale_bounds(module, offset):
        if isinstance(module, (previous.R_layer, previous.Rh_layer)):
            lower = .4 + .4 * (torch.arange(previous.SCALES, dtype=module.Min.dtype, device=module.Min.device) + offset)
            module.Min.copy_(lower)
            module.Max.copy_(lower + .4)

    def tokens(self, feature):
        pooled = F.adaptive_avg_pool3d(feature, (self.groups, 4, 4))
        # B,C,(R*S),H,W -> B,16,R*S,C. Only the feature channel is projected.
        channels = feature.shape[1]
        group = pooled.permute(0, 3, 4, 2, 1).reshape(feature.shape[0], 16, self.groups, channels)
        pos = previous.base.unit_grid(4, 4, feature.shape[0], feature.device).flatten(1, 2)
        return self.group_projection(group) + self.field_position(pos)[:, :, None, :]

    def cross_group_tokens(self, q, t):
        batch, nq, groups, dim = q.shape
        if groups != self.groups or t.shape[0] != batch or t.shape[2:] != (groups, dim):
            raise ValueError('unexpected group-token dimensions')
        nt = t.shape[1]
        # The relative group bias is invariant to a common orientation shift.
        bias = self.group_bias[:, self.rotation_diff, self.scale_diff]
        bias = bias[:, None, :, None, :].expand(-1, nq, -1, nt, -1)
        mask = bias.reshape(4, nq * groups, nt * groups).repeat(batch, 1, 1)
        output, _ = self.field_cross(q.reshape(batch, nq * groups, dim),
                                     t.reshape(batch, nt * groups, dim),
                                     t.reshape(batch, nt * groups, dim),
                                     attn_mask=mask, need_weights=False)
        return output.reshape(batch, nq, groups, dim)

    def field_parameters_from_tokens(self, q, t):
        if q.shape[1] != 16:
            raise ValueError('the original field head expects 4x4 query positions')
        out = self.cross_group_tokens(q, t)
        # Group aggregation is deliberately after pairwise group attention.
        # It keeps the existing 16x256 field-head interface; this is a proposed
        # integration, not a claim of guaranteed rotation-equivariant output.
        return self.field_head(torch.cat((q.mean(dim=2), out.mean(dim=2)), dim=-1).flatten(1))

    def field_parameters(self, query, template):
        return self.field_parameters_from_tokens(self.tokens(self.encode(query)),
                                                 self.tokens(self.encode(template)))
