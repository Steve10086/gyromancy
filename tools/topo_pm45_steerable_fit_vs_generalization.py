#!/usr/bin/env python3
"""Matched 80-template seen/unseen diagnostic for local-steerable PM45."""
from __future__ import annotations
import sys
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import topo_pm45_aspect_preserved as aspect
import topo_pm45_fit_vs_generalization as diagnostic
from topo_pm45_local_steerable import BQ32LocalSteerable
from topo_pm45_frequency_tokens import FrequencyAdapter


class DiagnosticAdapter(FrequencyAdapter):
    def forward(self, q_maps, t_maps, q_tokens, t_tokens):
        # The old diagnostic expects a 2-D cache, so flatten 64x64 local tokens
        # for the cache and restore their original shape at the adapter boundary.
        return super().forward(q_maps, t_maps,
                               q_tokens.reshape(-1, 64, 64),
                               t_tokens.reshape(-1, 64, 64))


class DiagnosticModel(BQ32LocalSteerable):
    def __init__(self):
        super().__init__()
        self.adapter = DiagnosticAdapter(self.adapter)

    def polar(self, frame):
        # The reused diagnostic's "polar" cache is the independent local
        # encoder. Its "grid" is patched below to be the 32x32 input frame.
        return self.local(frame).reshape(frame.shape[0], 64 * 64)


def main():
    aspect.p4_data32.resize32 = aspect.resize32_aspect
    if diagnostic.load_pretrain32.__globals__["resize32"] is not aspect.resize32_aspect:
        raise RuntimeError("Diagnostic is not using the aspect-preserving adapter")
    diagnostic.OUT = ROOT / "build/topo_vector_calibration_round8/pm45_local_steerable/fit_vs_generalization"
    diagnostic.CHECKPOINT = ROOT / "build/topo_vector_calibration_round8/pm45_local_steerable/BQ32_S1_POLAR_PM45.pt"
    diagnostic.BQ32Polar = DiagnosticModel
    diagnostic.polar_grid_rt = lambda frame: np.asarray(frame, dtype=np.float32).copy()
    diagnostic.main()


if __name__ == "__main__":
    main()
