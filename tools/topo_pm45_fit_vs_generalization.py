#!/usr/bin/env python3
"""Inference-only, matched-candidate PM45 seen/unseen 45-degree diagnostic."""
from __future__ import annotations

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
OUT = R8 / "pm45_fit_vs_generalization"
CORPUS = ROOT / "build/topo_synthetic_vector_expanded_cavity32_raster"
CHECKPOINT = R8 / "BQ32_S1_POLAR_PM45.pt"
for directory in (P4, R8, ROOT / "tools"):
    sys.path.insert(0, str(directory))

from fusion32 import BQ32Polar, polar_grid_rt
from p4_data32 import load_pretrain32
from p4_train import bq_image


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def summarize(rows):
    return {"cases": len(rows), "top1_count": sum(row["rank"] == 1 for row in rows),
            "top3_count": sum(row["rank"] <= 3 for row in rows),
            "top1": sum(row["rank"] == 1 for row in rows) / len(rows),
            "top3": sum(row["rank"] <= 3 for row in rows) / len(rows)}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / "METRICS.json").exists() or (OUT / "cases.csv").exists():
        raise FileExistsError("Refusing to overwrite completed diagnostic")
    start = time.time()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    data = load_pretrain32(CORPUS, CORPUS / "split.json", canonicalize_high=True)
    train_labels = np.asarray(sorted(data["train_structures"]), dtype=object)
    val_labels = sorted(data["val_structures"])
    assert len(train_labels) == 320 and len(val_labels) == 80
    train_labels = np.random.default_rng(4401).permutation(train_labels)
    groups = [(f"train_{index + 1}", sorted(train_labels[index*80:(index+1)*80].tolist()),
               data["train_by_structure"]) for index in range(4)]
    groups.append(("val", val_labels, data["val_by_structure"]))
    model = BQ32Polar().to(device)
    checkpoint = torch.load(CHECKPOINT, map_location="cpu", weights_only=False)
    model.load_state_dict(checkpoint["model"], strict=True)
    model.eval()
    rows = []
    case_scores = []
    group_meta = {}
    agreement = []
    with torch.inference_mode():
        for name, labels, by_structure in groups:
            templates = [data["templates"][label] for label in labels]
            frames = torch.cat([bq_image(t.frame, device, binary=False, size=32)
                                for t in templates])
            tpolar = torch.from_numpy(np.stack([polar_grid_rt(t.frame)
                                               for t in templates])).unsqueeze(1).to(device)
            template_maps = model.bq.encode(frames, None)
            template_tokens = model.polar(tpolar)
            cases45 = [case for label in labels for case in by_structure[label]
                       if case.rotation == 45.0]
            cases0 = [case for label in labels for case in by_structure[label]
                      if case.rotation == 0.0 and case.resolution == 32]
            assert len(cases45) == 480 and len(cases0) == 80, (name, len(cases45), len(cases0))
            cases = cases45 + cases0
            label_index = {label: index for index, label in enumerate(labels)}
            for i, case in enumerate(cases):
                q = bq_image(case.frame, device, binary=False, size=32)
                qp = torch.from_numpy(polar_grid_rt(case.frame))[None, None].to(device)
                qm = model.bq.encode(q, None)
                qm = [m.expand(len(labels), -1, -1, -1) for m in qm]
                qt = model.polar(qp).expand(len(labels), -1)
                aq, at = model.adapter(qm, template_maps, qt, template_tokens)
                scores = model.bq.score_maps(aq, None, at, None)
                assert torch.isfinite(scores).all()
                if i == 0:
                    direct = model(q, frames, qp, tpolar)
                    diff = float((scores - direct).abs().max().item())
                    agreement.append({"group": name, "max_absolute_difference": diff})
                    if not torch.allclose(scores, direct, rtol=1e-4, atol=1e-5):
                        raise AssertionError(f"cached vs original mismatch: {name} {diff}")
                s = scores.cpu().numpy()
                order = np.argsort(-s)
                rank = int(np.flatnonzero(order == label_index[case.structure])[0]) + 1
                rows.append({"split": "val" if name == "val" else "train",
                             "group": name, "structure": case.structure,
                             "rotation": int(case.rotation), "resolution": case.resolution,
                             "path": str(case.path.relative_to(ROOT)),
                             "rank": rank, "predicted": labels[int(order[0])],
                             "true_score": float(s[label_index[case.structure]]),
                             "best_score": float(s[order[0]])})
                case_scores.append(s)
                if (i + 1) % 160 == 0:
                    print(json.dumps({"group": name, "cases_done": i+1,
                                      "group_cases": len(cases)}), flush=True)
            group_meta[name] = {"candidate_labels": labels,
                                "angle45": summarize([r for r in rows if r["group"] == name and r["rotation"] == 45]),
                                "angle0_32px": summarize([r for r in rows if r["group"] == name and r["rotation"] == 0])}
            print(json.dumps({"group": name, "completed": group_meta[name]["angle45"]}), flush=True)
    train45 = [r for r in rows if r["split"] == "train" and r["rotation"] == 45]
    val45 = [r for r in rows if r["split"] == "val" and r["rotation"] == 45]
    train0 = [r for r in rows if r["split"] == "train" and r["rotation"] == 0]
    val0 = [r for r in rows if r["split"] == "val" and r["rotation"] == 0]
    def resolution(rows):
        return {str(r): summarize([x for x in rows if x["resolution"] == r])
                for r in sorted({x["resolution"] for x in rows})}
    result = {"checkpoint_sha256": sha(CHECKPOINT), "script_sha256": sha(Path(__file__)),
              "manifest_sha256": sha(CORPUS / "manifest.tsv"),
              "split_sha256": sha(CORPUS / "split.json"),
              "candidate_count": 80, "train_group_seed": 4401,
              "train_45": summarize(train45), "val_45": summarize(val45),
              "train_0_32px": summarize(train0), "val_0_32px": summarize(val0),
              "train_45_by_resolution": resolution(train45),
              "val_45_by_resolution": resolution(val45),
              "groups": group_meta, "cached_forward_agreement": agreement,
              "device": str(device), "elapsed_seconds": time.time()-start}
    with (OUT / "cases.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    np.savez_compressed(OUT / "scores.npz", scores=np.stack(case_scores))
    (OUT / "METRICS.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    print(json.dumps({key: result[key] for key in ("train_45", "val_45", "train_0_32px", "val_0_32px", "elapsed_seconds")}, indent=2), flush=True)


if __name__ == "__main__":
    main()
