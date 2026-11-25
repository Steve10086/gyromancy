#!/usr/bin/env python3
"""Inference-only conditional ablation of trained PM45 branch gate on 45°."""
from __future__ import annotations
import csv
import hashlib
import json
import sys
from pathlib import Path
import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
R8 = ROOT / "build/topo_vector_calibration_round8"
P4 = ROOT / "build/topo_research/p4"
OUT = R8 / "pm45_local_steerable/gate_diagnostic"
for directory in (P4, R8, ROOT / "tools"):
    sys.path.insert(0, str(directory))
import p4_data32
from p4_train import bq_image
from fusion32 import BQ32Polar, polar_grid_rt
from topo_pm45_local_steerable import BQ32LocalSteerable
from topo_pm45_aspect_preserved import resize32_aspect


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / "METRICS.json").exists() or (OUT / "cases.csv").exists():
        raise FileExistsError("Refusing to overwrite prior diagnostic")
    p4_data32.resize32 = resize32_aspect
    corpus = ROOT / "build/topo_synthetic_vector_expanded_cavity32_raster"
    data = p4_data32.load_pretrain32(corpus, corpus / "split.json", canonicalize_high=True)
    labels = sorted(data["val_structures"])
    templates = [data["templates"][label] for label in labels]
    cases = sorted([c for c in data["val"] if c.rotation == 45], key=lambda c: str(c.path))
    assert len(labels) == 80 and len(cases) == 480
    candidates = {s: i for i, s in enumerate(labels)}
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    frames = torch.cat([bq_image(t.frame, device, binary=False, size=32) for t in templates])
    models = [("polar", BQ32Polar, R8 / "pm45_aspect_preserved/BQ32_S1_POLAR_PM45.pt",
               R8 / "pm45_aspect_preserved/fit_vs_generalization/cases.csv"),
              ("local", BQ32LocalSteerable, R8 / "pm45_local_steerable/BQ32_S1_POLAR_PM45.pt",
               R8 / "pm45_local_steerable/fit_vs_generalization/cases.csv")]
    all_rows, results = [], {}
    with torch.inference_mode():
        for name, constructor, checkpoint_path, prior_path in models:
            with prior_path.open(encoding="utf-8", newline="") as f:
                prior = {r["path"]: r for r in csv.DictReader(f)
                         if r["split"] == "val" and r["rotation"] == "45"}
            model = constructor().to(device).eval()
            checkpoint = torch.load(checkpoint_path, map_location="cpu", weights_only=False)
            model.load_state_dict(checkpoint["model"], strict=True)
            learned_gate = float(model.adapter.gate)
            model.adapter.gate.zero_()  # in-memory inference intervention only
            template_maps = model.bq.encode(frames, None)
            if name == "polar":
                grids = torch.from_numpy(np.stack([polar_grid_rt(t.frame) for t in templates]))[:, None].to(device)
                template_tokens = model.polar(grids)
            else:
                template_tokens = model.local(frames)
            rows = []
            for i, case in enumerate(cases):
                path = str(case.path.relative_to(ROOT))
                q = bq_image(case.frame, device, binary=False, size=32)
                qm = [x.expand(len(labels), -1, -1, -1) for x in model.bq.encode(q, None)]
                if name == "polar":
                    qp = torch.from_numpy(polar_grid_rt(case.frame))[None, None].to(device)
                    qt = model.polar(qp).expand(len(labels), -1)
                else:
                    qt = model.local(q).expand(len(labels), -1, -1)
                aq, at = model.adapter(qm, template_maps, qt, template_tokens)
                scores = model.bq.score_maps(aq, None, at, None)
                assert torch.isfinite(scores).all()
                order = np.argsort(-scores.cpu().numpy())
                rank = int(np.flatnonzero(order == candidates[case.structure])[0]) + 1
                rows.append({"model": name, "path": path, "structure": case.structure,
                             "resolution": case.resolution, "learned_gate_rank": int(prior[path]["rank"]),
                             "zero_gate_rank": rank})
                if (i+1) % 160 == 0:
                    print(json.dumps({"model": name, "cases_done": i+1}), flush=True)
            results[name] = {"learned_gate": learned_gate, "cases": len(rows),
                "learned_top1": sum(r["learned_gate_rank"] == 1 for r in rows),
                "zero_top1": sum(r["zero_gate_rank"] == 1 for r in rows),
                "learned_top3": sum(r["learned_gate_rank"] <= 3 for r in rows),
                "zero_top3": sum(r["zero_gate_rank"] <= 3 for r in rows),
                "top1_changed": sum((r["learned_gate_rank"] == 1) != (r["zero_gate_rank"] == 1) for r in rows),
                "checkpoint_sha256": sha(checkpoint_path)}
            all_rows.extend(rows)
    with (OUT / "cases.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(all_rows[0])); writer.writeheader(); writer.writerows(all_rows)
    (OUT / "METRICS.json").write_text(json.dumps(results, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(results, indent=2), flush=True)


if __name__ == "__main__":
    main()
