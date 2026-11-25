#!/usr/bin/env python3
"""Run the existing norm-penalty experiment with weight 1.0."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import topo_angle360_norm_penalty as experiment

experiment.NORM_WEIGHT = 1.0
experiment.OUT = ROOT / 'build/topo_vector_calibration_round8/angle360_norm_strong'

if __name__ == '__main__':
    experiment.main()
