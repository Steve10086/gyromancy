#!/usr/bin/env python3
"""Author RSESF UNet encoder blocks plus a group-preserving BQ adapter.

This imports the published DoubleConv and Down classes, uses the paper's four
scales, and keeps the first four encoder levels. The task-specific group-token
attention is not part of the paper. Validation only; no training entry point.
"""
from __future__ import annotations

import importlib.util
import sys
import types
from unittest.mock import patch

import torch
import torch.nn as nn

import topo_bq_rsesf_group_adapter as group
import topo_bq_rsesf_reconstruct as previous


def author_unet_parts():
    """Load author classes while stubbing optional, unrelated imports.

    The RSESF blocks do not use cv2 or e2cnn. Their module imports both for
    other model variants; neither is installed in this project environment.
    """
    path = previous.EXTERNAL / 'models/unet_parts.py'
    spec = importlib.util.spec_from_file_location('rsesf_author_unet_parts', path)
    module = importlib.util.module_from_spec(spec)
    substitutes = {}
    if importlib.util.find_spec('cv2') is None:
        substitutes['cv2'] = types.ModuleType('cv2')
    if importlib.util.find_spec('e2cnn') is None:
        dummy = types.ModuleType('e2cnn')
        dummy.nn = types.ModuleType('e2cnn.nn')
        dummy.gspaces = types.ModuleType('e2cnn.gspaces')
        substitutes['e2cnn'] = dummy
    with patch.dict(sys.modules, substitutes):
        spec.loader.exec_module(module)
    return module


class RSESFAuthorEncoderGroupField(group.RSESFGroupField):
    """Original encoder levels + group-token attention + original field head."""
    architecture_name = 'BQ_TRAN_RSESF_AUTHOR_ENCODER_GROUP_ATTENTION_AUDIT'

    def __init__(self):
        super().__init__()
        parts = author_unet_parts()
        self.scales = 4
        self.groups = self.rotations * self.scales
        self._setup_group_indices()

        def args(offset):
            k = 2.5
            return dict(init_order=2, init_scale=.65, srf='r', share_alpha=True,
                        Min=.4 + torch.tensor([(i+offset)/k for i in range(self.scales)]),
                        Max=.4 + torch.tensor([(i+offset+1)/k for i in range(self.scales)]),
                        learn_sigma=True, angles=previous.ANGLES, n_scales=self.scales,
                        rotation_size=1, k=k)

        # First four UNet_R encoder blocks and sigma settings; base width 24 is
        # chosen to match the existing BQ parameter budget, not the paper's 16.
        # The UNet decoder and segmentation output are not used here.
        self.stem = parts.DoubleConv(1, 24, first=True, **args(0))
        self.stages = nn.ModuleList([parts.Down(24, 48, **args(0)),
                                     parts.Down(48, 96, **args(1)),
                                     parts.Down(96, 192, **args(1))])
        self.group_projection = nn.Linear(192, 128, bias=False)
