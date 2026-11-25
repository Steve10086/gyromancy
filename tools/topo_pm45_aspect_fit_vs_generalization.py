#!/usr/bin/env python3
"""Reuse the frozen 80-template fit/generalization diagnostic for aspect PM45."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import topo_pm45_aspect_preserved as aspect
import topo_pm45_fit_vs_generalization as diagnostic


def main():
    aspect.p4_data32.resize32 = aspect.resize32_aspect
    if diagnostic.load_pretrain32.__globals__["resize32"] is not aspect.resize32_aspect:
        raise RuntimeError("Diagnostic is not using the aspect-preserving adapter")
    diagnostic.OUT = ROOT / "build/topo_vector_calibration_round8/pm45_aspect_preserved/fit_vs_generalization"
    diagnostic.CHECKPOINT = ROOT / "build/topo_vector_calibration_round8/pm45_aspect_preserved/BQ32_S1_POLAR_PM45.pt"
    diagnostic.main()


if __name__ == "__main__":
    main()
