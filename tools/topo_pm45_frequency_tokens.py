#!/usr/bin/env python3
"""33 unmarked Fourier tokens with the existing WI-54 PM45 train loop."""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
R8 = ROOT / "build/topo_vector_calibration_round8"
OUT = R8 / "polar_frequency_tokens"
sys.path.insert(0, str(R8))

from fusion32 import BQ32Polar, PolarCrossAdapter
import train_bq32_polar_pm45 as pm45


class FrequencyPolar(nn.Module):
    """Keep the baseline convolutions; emit [batch, 33 frequencies, 64 channels]."""

    def __init__(self, base):
        super().__init__()
        self.conv1, self.norm1 = base.conv1, base.norm1
        self.conv2, self.norm2 = base.conv2, base.norm2
        self.conv3, self.norm3 = base.conv3, base.norm3

    def forward(self, polar):
        def circ(module, value):
            value = torch.cat([value[..., -1:], value, value[..., :1]], dim=-1)
            return module(F.pad(value, (0, 0, 1, 1), mode="constant", value=0.0))

        x = F.silu(self.norm1(circ(self.conv1, polar)))
        x = F.silu(self.norm2(circ(self.conv2, x)))
        x = F.silu(self.norm3(circ(self.conv3, x)))
        # CUDA autocast's rFFT is performed in float32, as in the baseline.
        spectrum = torch.fft.rfft(x.float(), dim=-1).abs().mean(dim=2)
        return spectrum.transpose(1, 2).contiguous()


class FrequencyAdapter(PolarCrossAdapter):
    def __init__(self, base):
        nn.Module.__init__(self)
        self.channels, self.heads = base.channels, base.heads
        self.level, self.head_dim = base.level, base.head_dim
        self.q_proj, self.kv_proj = base.q_proj, base.kv_proj
        self.out_proj, self.norm, self.gate = base.out_proj, base.norm, base.gate

    def _cross(self, q, polar_q, polar_t):
        batch, spatial, _ = q.shape
        qh = self.q_proj(q).view(batch, spatial, self.heads, self.head_dim).transpose(1, 2)
        tokens = torch.cat([polar_q, polar_t], dim=1)
        count = tokens.shape[1]
        kv = self.kv_proj(tokens).view(batch, count, 2, self.channels)
        k = kv[:, :, 0, :].reshape(batch, count, self.heads, self.head_dim).transpose(1, 2)
        v = kv[:, :, 1, :].reshape(batch, count, self.heads, self.head_dim).transpose(1, 2)
        attention = torch.softmax((qh @ k.transpose(-1, -2)) / math.sqrt(self.head_dim), dim=-1)
        out = (attention @ v).transpose(1, 2).reshape(batch, spatial, self.channels)
        return self.out_proj(out)


class FrequencyBQ32Polar(BQ32Polar):
    def __init__(self):
        super().__init__()
        self.polar = FrequencyPolar(self.polar)
        self.adapter = FrequencyAdapter(self.adapter)

    def forward(self, q_frame, t_frames, q_polar, t_polar):
        q_maps = self.bq.encode(q_frame, None)
        t_maps = self.bq.encode(t_frames, None)
        n = t_frames.shape[0]
        q_maps = [m.expand(n, -1, -1, -1) for m in q_maps]
        q_tokens = self.polar(q_polar).expand(n, -1, -1)
        t_tokens = self.polar(t_polar)
        q_maps, t_maps = self.adapter(q_maps, t_maps, q_tokens, t_tokens)
        return self.bq.score_maps(q_maps, None, t_maps, None)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    model_path = OUT / "BQ32_S1_POLAR_PM45.pt"
    metrics_path = OUT / "METRICS_BQ32_S1_POLAR_PM45.json"
    if model_path.exists() or metrics_path.exists():
        raise FileExistsError("Refusing to overwrite previous experiment artifacts")
    # Reuse the unchanged PM45 training, data loading, optimizer, selection,
    # full validation, and AMP implementation. Only its model and output dir
    # are swapped. The reference checkpoint is never loaded for initialization.
    pm45.BQ32Polar = FrequencyBQ32Polar
    pm45.R8 = OUT
    result = pm45.main()
    if result != 0:
        return result

    # PM45 writes its own historical names into both artifacts. Make the
    # experiment identity explicit in both while preserving model weights.
    payload = torch.load(model_path, map_location="cpu", weights_only=False)
    payload["result"].update({"work_item": "frequency_tokens",
        "model": "BQ32_S1_POLAR_PM45_FREQUENCY_TOKENS",
        "architecture": "BQModel(S1)+unmarked 33x64 Fourier tokens+CrossAdapter"})
    temporary = model_path.with_suffix(".tmp")
    torch.save(payload, temporary)
    temporary.replace(model_path)
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    metrics.update(payload["result"])
    metrics.update({"checkpoint": str(model_path), "checkpoint_sha256": digest(model_path),
        "script_sha256": digest(Path(__file__)),
        "reference_script_sha256": digest(R8 / "train_bq32_polar_pm45.py"),
        "baseline_checkpoint_sha256": digest(R8 / "BQ32_S1_POLAR_PM45.pt"),
        "manifest_sha256": digest(pm45.CORPUS / "manifest.tsv"),
        "split_sha256": digest(pm45.CORPUS / "split.json"),
        "uses_nominal_rotation": True, "pretraining_only": True})
    temp_metrics = metrics_path.with_suffix(".tmp")
    temp_metrics.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    temp_metrics.replace(metrics_path)
    print("FREQUENCY_TOKEN_RUN_FINALIZED", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
