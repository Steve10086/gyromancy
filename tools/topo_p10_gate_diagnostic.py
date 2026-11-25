#!/usr/bin/env python3
"""P10 historical POLAR checkpoint: paired 60-degree gate ablation."""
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
OUT = R8 / "p10_gate_diagnostic"
for directory in (P4, R8, ROOT / "tools"):
    sys.path.insert(0, str(directory))
from fusion32 import BQ32Polar, polar_grid_rt
from p4_data32 import load_pretrain32
from p4_train import bq_image


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / "METRICS.json").exists() or (OUT / "cases.csv").exists():
        raise FileExistsError("Refusing to overwrite existing diagnostic")
    corpus = ROOT / "build/topo_synthetic_vector_expanded_cavity32_raster"
    checkpoint_path = R8 / "BQ32_S1_POLAR_JOINT_P10.pt"
    data = load_pretrain32(corpus, corpus / "split.json", canonicalize_high=False)
    labels = sorted(data["val_structures"])
    templates = [data["templates"][s] for s in labels]
    cases = sorted([c for c in data["val"] if c.rotation == 60.0], key=lambda c: str(c.path))
    assert len(labels) == 80 and len(cases) == 480
    idx = {label: i for i, label in enumerate(labels)}
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = BQ32Polar().to(device).eval()
    model.load_state_dict(torch.load(checkpoint_path, map_location="cpu", weights_only=False)["model"], strict=True)
    rows = []
    with torch.inference_mode():
        gate = model.adapter.gate.detach().clone()
        tf = torch.cat([bq_image(t.frame, device, binary=False, size=32) for t in templates])
        tg = torch.from_numpy(np.stack([polar_grid_rt(t.frame) for t in templates]))[:, None].to(device)
        tm = model.bq.encode(tf, None)
        tt = model.polar(tg)
        for i, case in enumerate(cases):
            q = bq_image(case.frame, device, binary=False, size=32)
            qp = torch.from_numpy(polar_grid_rt(case.frame))[None, None].to(device)
            qm = [x.expand(len(labels), -1, -1, -1) for x in model.bq.encode(q, None)]
            qt = model.polar(qp).expand(len(labels), -1)
            aq, at = model.adapter(qm, tm, qt, tt)
            normal = model.bq.score_maps(aq, None, at, None)
            if i == 0:
                direct = model(q, tf, qp, tg)
                assert torch.allclose(normal, direct, atol=1e-5, rtol=1e-4)
            model.adapter.gate.zero_()
            aq, at = model.adapter(qm, tm, qt, tt)
            zero = model.bq.score_maps(aq, None, at, None)
            model.adapter.gate.copy_(gate)
            assert torch.isfinite(normal).all() and torch.isfinite(zero).all()
            n = np.argsort(-normal.cpu().numpy()); z = np.argsort(-zero.cpu().numpy())
            rows.append({"path": str(case.path.relative_to(ROOT)), "structure": case.structure,
                         "resolution": case.resolution,
                         "normal_rank": int(np.flatnonzero(n == idx[case.structure])[0])+1,
                         "zero_rank": int(np.flatnonzero(z == idx[case.structure])[0])+1,
                         "max_logit_diff": float((normal-zero).abs().max())})
            if (i + 1) % 160 == 0:
                print(json.dumps({"cases_done": i+1}), flush=True)
    result = {"cases": len(rows), "gate": float(gate),
              "normal_top1": sum(r["normal_rank"] == 1 for r in rows),
              "zero_top1": sum(r["zero_rank"] == 1 for r in rows),
              "normal_top3": sum(r["normal_rank"] <= 3 for r in rows),
              "zero_top3": sum(r["zero_rank"] <= 3 for r in rows),
              "rank_changed": sum(r["normal_rank"] != r["zero_rank"] for r in rows),
              "max_logit_diff": max(r["max_logit_diff"] for r in rows),
              "checkpoint_sha256": sha(checkpoint_path),
              "script_sha256": sha(Path(__file__)),
              "canonicalize_high": False}
    if result["normal_top1"] != 138 or result["normal_top3"] != 279:
        raise AssertionError(f"Original published 60-degree metrics did not reproduce: {result}")
    with (OUT / "cases.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    (OUT / "METRICS.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
