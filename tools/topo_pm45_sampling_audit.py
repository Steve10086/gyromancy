#!/usr/bin/env python3
"""Reconstruct the PM45 checkpoint's sampled training queries, inference only."""
from __future__ import annotations

import collections
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
P4 = ROOT / "build/topo_research/p4"
sys.path[:0] = [str(P4), str(ROOT / "tools")]
from p4_data32 import load_pretrain32
from p4_data import sample_train_batch

OUT = ROOT / "build/topo_vector_calibration_round8/pm45_fit_vs_generalization"
CORPUS = ROOT / "build/topo_synthetic_vector_expanded_cavity32_raster"
BASELINE = ROOT / "build/topo_vector_calibration_round8/METRICS_BQ32_S1_POLAR_PM45.json"


def main():
    metadata = json.loads(BASELINE.read_text(encoding="utf-8"))
    steps, seed = int(metadata["best_step"]), int(metadata["seed"])
    data = load_pretrain32(CORPUS, CORPUS / "split.json", canonicalize_high=True)
    counts = collections.Counter()
    for step in range(steps):
        for query in sample_train_batch(data, seed, step):
            counts[str(query.item.path.relative_to(ROOT))] += 1
    with (OUT / "cases.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    bins = collections.defaultdict(list)
    for row in rows:
        if row["split"] == "train" and row["rotation"] == "45":
            n = counts[row["path"]]
            bins["sampled" if n else "never_sampled"].append((int(row["rank"]), n))
    summary = {key: {"cases": len(values),
                     "top1_count": sum(rank == 1 for rank, _ in values),
                     "top3_count": sum(rank <= 3 for rank, _ in values),
                     "draws": sum(n for _, n in values)}
               for key, values in bins.items()}
    summary.update({"reconstructed_steps": steps, "seed": seed,
                    "note": "Recorded batches from deterministic sampler before checkpoint evaluation; not an assertion every sampled batch changed weights under AMP."})
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
