#!/usr/bin/env python3
"""Paired PM45 resize diagnostics with structure-cluster bootstrap intervals."""
from __future__ import annotations
import collections
import csv
import json
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
R8 = ROOT / "build/topo_vector_calibration_round8"
OLD = R8 / "pm45_fit_vs_generalization"
NEW = R8 / "pm45_aspect_preserved/fit_vs_generalization"


def read(directory):
    with (directory / "cases.csv").open(encoding="utf-8", newline="") as stream:
        return {(r["split"], r["group"], r["path"]): r for r in csv.DictReader(stream)}


def main():
    before, after = read(OLD), read(NEW)
    if before.keys() != after.keys():
        raise ValueError("Diagnostics do not contain identical case IDs")
    old_meta = json.loads((OLD / "METRICS.json").read_text(encoding="utf-8"))
    new_meta = json.loads((NEW / "METRICS.json").read_text(encoding="utf-8"))
    for name in old_meta["groups"]:
        if old_meta["groups"][name]["candidate_labels"] != new_meta["groups"][name]["candidate_labels"]:
            raise ValueError(f"Candidate sets differ: {name}")
    rng = np.random.default_rng(4401)
    result = {"bootstrap_seed": 4401, "bootstrap_draws": 20000,
              "note": "Paired structure-cluster bootstrap with fixed candidate sets; does not capture training-seed variability."}
    for split in ("train", "val"):
        result[split] = {}
        for top in (1, 3):
            groups = collections.defaultdict(list)
            counts = collections.Counter()
            for key, x in before.items():
                if key[0] != split or x["rotation"] != "45":
                    continue
                y = after[key]
                was = int(x["rank"]) <= top
                now = int(y["rank"]) <= top
                counts[(was, now)] += 1
                groups[x["structure"]].append(int(now) - int(was))
            means = np.asarray([np.mean(v) for v in groups.values()])
            bootstrap = rng.choice(means, size=(20000, len(means)), replace=True).mean(axis=1)
            result[split][f"top{top}"] = {
                "structures": len(means), "cases": sum(counts.values()),
                "both_correct": counts[(True, True)],
                "improved": counts[(False, True)],
                "regressed": counts[(True, False)],
                "both_incorrect": counts[(False, False)],
                "difference_percentage_points": float(means.mean() * 100),
                "bootstrap_95_percentage_points": (np.quantile(bootstrap, [0.025, 0.975]) * 100).tolist()}
    (NEW / "PAIRED_ANALYSIS.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
