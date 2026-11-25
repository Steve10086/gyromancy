#!/usr/bin/env python3
"""Frequency-marked 33-token PM45, using the unchanged WI-54 train loop."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import torch
import torch.nn as nn

ROOT = Path(__file__).resolve().parents[1]
R8 = ROOT / "build/topo_vector_calibration_round8"
OUT = R8 / "polar_frequency_tagged"
sys.path.insert(0, str(ROOT / "tools"))

from topo_pm45_frequency_tokens import FrequencyBQ32Polar, pm45


class TaggedPolar(nn.Module):
    """Add one trainable 64-d identity vector to each angular frequency."""

    def __init__(self, untagged):
        super().__init__()
        self.encoder = untagged
        self.frequency_id = nn.Parameter(torch.empty(1, 33, 64))
        nn.init.normal_(self.frequency_id, mean=0.0, std=0.02)

    def forward(self, polar):
        return self.encoder(polar) + self.frequency_id


class TaggedFrequencyBQ32Polar(FrequencyBQ32Polar):
    def __init__(self):
        super().__init__()
        self.polar = TaggedPolar(self.polar)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    model_path = OUT / "BQ32_S1_POLAR_PM45.pt"
    metrics_path = OUT / "METRICS_BQ32_S1_POLAR_PM45.json"
    if model_path.exists() or metrics_path.exists():
        raise FileExistsError("Refusing to overwrite previous experiment artifacts")
    pm45.BQ32Polar = TaggedFrequencyBQ32Polar
    pm45.R8 = OUT
    result = pm45.main()
    if result != 0:
        return result

    payload = torch.load(model_path, map_location="cpu", weights_only=False)
    payload["result"].update({"work_item": "frequency_tagged",
        "model": "BQ32_S1_POLAR_PM45_FREQUENCY_TAGGED",
        "architecture": "BQModel(S1)+frequency-marked 33x64 Fourier tokens+CrossAdapter"})
    temporary = model_path.with_suffix(".tmp")
    torch.save(payload, temporary)
    temporary.replace(model_path)
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    metrics.update(payload["result"])
    metrics.update({"checkpoint": str(model_path), "checkpoint_sha256": digest(model_path),
        "script_sha256": digest(Path(__file__)),
        "unmarked_model_script_sha256": digest(ROOT / "tools/topo_pm45_frequency_tokens.py"),
        "reference_script_sha256": digest(R8 / "train_bq32_polar_pm45.py"),
        "baseline_checkpoint_sha256": digest(R8 / "BQ32_S1_POLAR_PM45.pt"),
        "manifest_sha256": digest(pm45.CORPUS / "manifest.tsv"),
        "split_sha256": digest(pm45.CORPUS / "split.json"),
        "frequency_marker": "learned 33x64 additive, normal std 0.02",
        "uses_nominal_rotation": True, "pretraining_only": True})
    temp_metrics = metrics_path.with_suffix(".tmp")
    temp_metrics.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    temp_metrics.replace(metrics_path)
    print("FREQUENCY_TAGGED_RUN_FINALIZED", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
