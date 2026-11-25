#!/usr/bin/env python3
"""Parallel local steerable-feature branch replacing POLAR in PM45 pretraining."""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
R8 = ROOT / "build/topo_vector_calibration_round8"
OUT = R8 / "pm45_local_steerable"
sys.path.insert(0, str(R8))
sys.path.insert(0, str(ROOT / "tools"))

from fusion32 import BQ32Polar
from topo_pm45_frequency_tokens import FrequencyAdapter
from topo_pm45_aspect_preserved import p4_data32, pm45, resize32_aspect


def steerable_basis(kernel_size=7, orientations=8):
    """Sample continuously rotated Gaussian harmonics, orders 0, 1 and 2.

    Two radial envelopes, five basis components each. A pair shares one
    normalization factor so rotation mixes its two components consistently.
    """
    assert kernel_size % 2 == 1
    coord = torch.arange(kernel_size, dtype=torch.float32) - kernel_size // 2
    y, x = torch.meshgrid(coord, coord, indexing="ij")
    sets = []
    for sigma in (1.0, 2.0):
        radial = torch.exp(-(x.square() + y.square()) / (2 * sigma * sigma))
        zero = radial / radial.norm()
        first_x, first_y = radial * x / sigma, radial * y / sigma
        norm1 = ((first_x.square().sum() + first_y.square().sum()) / 2).sqrt()
        first_x, first_y = first_x / norm1, first_y / norm1
        second_x = radial * (x.square() - y.square()) / (sigma * sigma)
        second_y = radial * (2 * x * y) / (sigma * sigma)
        norm2 = ((second_x.square().sum() + second_y.square().sum()) / 2).sqrt()
        second_x, second_y = second_x / norm2, second_y / norm2
        sets.append((zero, first_x, first_y, second_x, second_y))
    bank = []
    for index in range(orientations):
        angle = 2 * math.pi * index / orientations
        pieces = []
        for zero, x1, y1, x2, y2 in sets:
            pieces.extend((zero,
                math.cos(angle) * x1 + math.sin(angle) * y1,
                -math.sin(angle) * x1 + math.cos(angle) * y1,
                math.cos(2 * angle) * x2 + math.sin(2 * angle) * y2,
                -math.sin(2 * angle) * x2 + math.cos(2 * angle) * y2))
        bank.append(torch.stack(pieces))
    return torch.stack(bank)


class LocalSteerableBranch(nn.Module):
    """Eight shared filters × eight orientations, then 8x8 spatial tokens."""

    def __init__(self):
        super().__init__()
        self.register_buffer("basis", steerable_basis())
        self.coefficients = nn.Parameter(torch.empty(8, 10))
        nn.init.normal_(self.coefficients, mean=0.0, std=1.0 / math.sqrt(10))
        # Each group covers all eight orientations of one filter, so orientation
        # channel permutations do not alter its statistics or affine weights.
        self.norm = nn.GroupNorm(8, 64, affine=False)

    def feature_map(self, image):
        kernels = torch.einsum("fb,obij->foij", self.coefficients, self.basis)
        kernels = kernels.reshape(64, 1, 7, 7)
        response = F.conv2d(image, kernels, padding=3)
        response = F.silu(self.norm(response))
        response = F.avg_pool2d(response, kernel_size=4, stride=4)
        return response.reshape(image.shape[0], 8, 8, 8, 8)

    def forward(self, image):
        # One 64-D vector (8 filters x 8 orientations) per 8x8 spatial cell.
        maps = self.feature_map(image)
        return maps.permute(0, 3, 4, 1, 2).reshape(image.shape[0], 64, 64)


class BQ32LocalSteerable(nn.Module):
    def __init__(self):
        super().__init__()
        # Initial BQ/adapter weights use the same construction order as PM45.
        base = BQ32Polar()
        self.bq = base.bq
        self.adapter = FrequencyAdapter(base.adapter)
        self.local = LocalSteerableBranch()

    def forward(self, q_frame, t_frames, _q_unused, _t_unused):
        q_maps = self.bq.encode(q_frame, None)
        t_maps = self.bq.encode(t_frames, None)
        count = t_frames.shape[0]
        q_maps = [m.expand(count, -1, -1, -1) for m in q_maps]
        q_tokens = self.local(q_frame).expand(count, -1, -1)
        t_tokens = self.local(t_frames)
        q_maps, t_maps = self.adapter(q_maps, t_maps, q_tokens, t_tokens)
        return self.bq.score_maps(q_maps, None, t_maps, None)


def unused_polar_grids(items, templates):
    """Keep PM45's input interface while avoiding polar sampling entirely."""
    blank = np.zeros((1, 1), dtype=np.float32)
    return ({str(item.path): blank for item in items},
            {name: blank for name in templates})


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    model_path = OUT / "BQ32_S1_POLAR_PM45.pt"
    metrics_path = OUT / "METRICS_BQ32_S1_POLAR_PM45.json"
    if model_path.exists() or metrics_path.exists():
        raise FileExistsError("Refusing to overwrite previous experiment artifacts")
    p4_data32.resize32 = resize32_aspect
    if pm45.load_pretrain32.__globals__["resize32"] is not resize32_aspect:
        raise RuntimeError("PM45 loader is not using the selected aspect adapter")
    pm45.BQ32Polar = BQ32LocalSteerable
    pm45.make_grids_rt = unused_polar_grids
    pm45.R8 = OUT
    status = pm45.main()
    if status != 0:
        return status
    payload = torch.load(model_path, map_location="cpu", weights_only=False)
    payload["result"].update({"work_item": "local_steerable",
        "model": "BQ32_S1_LOCAL_STEERABLE_PM45",
        "architecture": "BQModel(S1)+local C8 steerable tokens+cross-attention",
        "preprocessing": "foreground crop, isotropic fit to 32, binary threshold, center pad",
        "polar_branch": False})
    temporary = model_path.with_suffix(".tmp")
    torch.save(payload, temporary)
    temporary.replace(model_path)
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    metrics.update(payload["result"])
    metrics.update({"checkpoint": str(model_path), "checkpoint_sha256": digest(model_path),
        "script_sha256": digest(Path(__file__)),
        "reference_script_sha256": digest(R8 / "train_bq32_polar_pm45.py"),
        "aspect_baseline_sha256": digest(R8 / "pm45_aspect_preserved/BQ32_S1_POLAR_PM45.pt"),
        "manifest_sha256": digest(pm45.CORPUS / "manifest.tsv"),
        "split_sha256": digest(pm45.CORPUS / "split.json"),
        "uses_nominal_rotation": True, "pretraining_only": True})
    temp_metrics = metrics_path.with_suffix(".tmp")
    temp_metrics.write_text(json.dumps(metrics, indent=2)+"\n", encoding="utf-8")
    temp_metrics.replace(metrics_path)
    print("LOCAL_STEERABLE_RUN_FINALIZED", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
