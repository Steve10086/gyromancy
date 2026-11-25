#!/usr/bin/env python3
"""Paired inference of old/new PM45 on all validation angle-resolution cells."""
from __future__ import annotations

import collections
import csv
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
R8 = ROOT / "build/topo_vector_calibration_round8"
P4 = ROOT / "build/topo_research/p4"
CORPUS = ROOT / "build/topo_synthetic_vector_expanded_cavity32_raster"
OUT = R8 / "pm45_aspect_preserved/angle_resolution_analysis"
for directory in (P4, R8, ROOT / "tools"):
    sys.path.insert(0, str(directory))

import p4_data32
from fusion32 import BQ32Polar, polar_grid_rt
from p4_train import bq_image
from topo_pm45_aspect_preserved import resize32_aspect

ORIGINAL_RESIZE = p4_data32.resize32


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def score_model(name, model_path, resize, device):
    p4_data32.resize32 = resize
    data = p4_data32.load_pretrain32(CORPUS, CORPUS / "split.json", canonicalize_high=True)
    labels = sorted(data["val_structures"])
    templates = [data["templates"][label] for label in labels]
    cases = sorted(data["val"], key=lambda c: (c.structure, c.resolution, c.rotation, str(c.path)))
    assert len(labels) == 80 and len(cases) == 2880
    model = BQ32Polar().to(device).eval()
    checkpoint = torch.load(model_path, map_location="cpu", weights_only=False)
    model.load_state_dict(checkpoint["model"], strict=True)
    indices = {label: i for i, label in enumerate(labels)}
    result = {}
    with torch.inference_mode():
        frames = torch.cat([bq_image(t.frame, device, binary=False, size=32) for t in templates])
        tp = torch.from_numpy(np.stack([polar_grid_rt(t.frame) for t in templates]))[:, None].to(device)
        template_maps = model.bq.encode(frames, None)
        template_tokens = model.polar(tp)
        for index, case in enumerate(cases):
            q = bq_image(case.frame, device, binary=False, size=32)
            qp = torch.from_numpy(polar_grid_rt(case.frame))[None, None].to(device)
            qm = [x.expand(len(labels), -1, -1, -1) for x in model.bq.encode(q, None)]
            qt = model.polar(qp).expand(len(labels), -1)
            aq, at = model.adapter(qm, template_maps, qt, template_tokens)
            scores = model.bq.score_maps(aq, None, at, None)
            if not torch.isfinite(scores).all():
                raise ValueError(f"Non-finite scores: {name} {case.path}")
            if index == 0:
                direct = model(q, frames, qp, tp)
                diff = float((scores - direct).abs().max())
                if not torch.allclose(scores, direct, atol=1e-5, rtol=1e-4):
                    raise ValueError(f"Cached and ordinary scores differ: {name} {diff}")
                print(json.dumps({"model": name, "cached_direct_max_difference": diff}), flush=True)
            order = np.argsort(-scores.cpu().numpy())
            rank = int(np.flatnonzero(order == indices[case.structure])[0]) + 1
            key = str(case.path.relative_to(ROOT))
            if key in result:
                raise ValueError(f"duplicate case path: {key}")
            result[key] = {"structure": case.structure, "resolution": int(case.resolution),
                           "rotation": int(case.rotation), "rank": rank,
                           "predicted": labels[int(order[0])]}
            if (index + 1) % 480 == 0:
                print(json.dumps({"model": name, "cases_done": index+1, "total": len(cases)}), flush=True)
    return labels, result


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    metrics_path = OUT / "METRICS.json"
    if metrics_path.exists() or (OUT / "cases.csv").exists():
        raise FileExistsError("Refusing to overwrite an existing analysis")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    started = time.time()
    baseline_path = R8 / "BQ32_S1_POLAR_PM45.pt"
    aspect_path = R8 / "pm45_aspect_preserved/BQ32_S1_POLAR_PM45.pt"
    baseline_labels, baseline = score_model("original", baseline_path, ORIGINAL_RESIZE, device)
    aspect_labels, aspect = score_model("aspect", aspect_path, resize32_aspect, device)
    if baseline_labels != aspect_labels or baseline.keys() != aspect.keys():
        raise ValueError("Original and aspect cases/candidate sets differ")
    cells = collections.defaultdict(list)
    rows = []
    for key in sorted(baseline):
        a, b = baseline[key], aspect[key]
        if any(a[field] != b[field] for field in ("structure", "rotation", "resolution")):
            raise ValueError(f"Case metadata mismatch: {key}")
        row = {"path": key, "structure": a["structure"], "rotation": a["rotation"],
               "resolution": a["resolution"], "original_rank": a["rank"],
               "aspect_rank": b["rank"], "original_prediction": a["predicted"],
               "aspect_prediction": b["predicted"]}
        rows.append(row)
        cells[(a["rotation"], a["resolution"])].append(row)
    for angle in (-30, 0, 10, 20, 30, 45):
        for resolution in (16, 24, 32, 48, 64, 128):
            assert len(cells[(angle, resolution)]) == 80, (angle, resolution)
    def stats(items):
        ret = {"cases": len(items)}
        for model in ("original", "aspect"):
            for top in (1, 3):
                ret[f"{model}_top{top}"] = sum(row[f"{model}_rank"] <= top for row in items)
        for top in (1, 3):
            ret[f"top{top}_gained"] = sum(row["original_rank"] > top and row["aspect_rank"] <= top for row in items)
            ret[f"top{top}_lost"] = sum(row["original_rank"] <= top and row["aspect_rank"] > top for row in items)
        return ret
    summary = stats(rows)
    # Reproduce the exact published full-validation totals for both checkpoints.
    expected = {"original_top1": 2087, "original_top3": 2512,
                "aspect_top1": 2153, "aspect_top3": 2619}
    if any(summary[k] != v for k, v in expected.items()):
        raise AssertionError(f"Published totals failed to reproduce: {summary}")
    result = {"summary": summary,
              "cells": {str(angle): {str(res): stats(cells[(angle, res)])
                                     for res in (16, 24, 32, 48, 64, 128)}
                        for angle in (-30, 0, 10, 20, 30, 45)},
              "candidate_labels": baseline_labels, "device": str(device),
              "baseline_sha256": sha(baseline_path), "aspect_sha256": sha(aspect_path),
              "manifest_sha256": sha(CORPUS / "manifest.tsv"),
              "split_sha256": sha(CORPUS / "split.json"),
              "elapsed_seconds": time.time() - started}
    with (OUT / "cases.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    metrics_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"summary": summary, "elapsed_seconds": result["elapsed_seconds"]}), flush=True)


if __name__ == "__main__":
    main()
