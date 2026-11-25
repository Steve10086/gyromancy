#!/usr/bin/env python3
"""Post-hoc 8-case branch-update magnitude probe; inference only."""
from __future__ import annotations
import json
import statistics
import sys
from pathlib import Path
import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
R8 = ROOT / "build/topo_vector_calibration_round8"
P4 = ROOT / "build/topo_research/p4"
for directory in (P4, R8, ROOT / "tools"):
    sys.path.insert(0, str(directory))
import p4_data32
from topo_pm45_aspect_preserved import resize32_aspect
from topo_pm45_local_steerable import BQ32LocalSteerable
from fusion32 import BQ32Polar, polar_grid_rt
from p4_train import bq_image


def main():
    p4_data32.resize32 = resize32_aspect
    corpus = ROOT / "build/topo_synthetic_vector_expanded_cavity32_raster"
    data = p4_data32.load_pretrain32(corpus, corpus / "split.json", canonicalize_high=True)
    templates = [data["templates"][s] for s in sorted(data["val_structures"])]
    cases = sorted([c for c in data["val"] if c.rotation == 45], key=lambda c: str(c.path))[:8]
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    frames = torch.cat([bq_image(t.frame, device, binary=False, size=32) for t in templates])
    paths = [("polar", BQ32Polar, R8 / "pm45_aspect_preserved/BQ32_S1_POLAR_PM45.pt"),
             ("local", BQ32LocalSteerable, R8 / "pm45_local_steerable/BQ32_S1_POLAR_PM45.pt")]
    result = {"case_paths": [str(c.path.relative_to(ROOT)) for c in cases],
              "note": "First 8 sorted 45-degree cases; not a representative or full-set estimate. RMS is query-side pre-LayerNorm gated update / query-feature RMS."}
    with torch.inference_mode():
        for name, constructor, path in paths:
            model = constructor().to(device).eval()
            model.load_state_dict(torch.load(path, map_location="cpu", weights_only=False)["model"], strict=True)
            gate = model.adapter.gate.detach().clone()
            tm = model.bq.encode(frames, None)
            if name == "polar":
                tp = torch.from_numpy(np.stack([polar_grid_rt(t.frame) for t in templates]))[:, None].to(device)
                tt = model.polar(tp)
            else:
                tt = model.local(frames)
            score_changes, update_ratios = [], []
            for case in cases:
                q = bq_image(case.frame, device, binary=False, size=32)
                qm = [v.expand(len(templates), -1, -1, -1) for v in model.bq.encode(q, None)]
                if name == "polar":
                    qp = torch.from_numpy(polar_grid_rt(case.frame))[None, None].to(device)
                    qt = model.polar(qp).expand(len(templates), -1)
                else:
                    qt = model.local(q).expand(len(templates), -1, -1)
                qflat = qm[model.adapter.level].flatten(2).transpose(1, 2)
                update = torch.tanh(gate) * model.adapter._cross(qflat, qt, tt)
                update_ratios.append(float((update.square().mean().sqrt() / qflat.square().mean().sqrt()).item()))
                aq, at = model.adapter(qm, tm, qt, tt)
                normal = model.bq.score_maps(aq, None, at, None)
                model.adapter.gate.zero_()
                aq, at = model.adapter(qm, tm, qt, tt)
                zero = model.bq.score_maps(aq, None, at, None)
                model.adapter.gate.copy_(gate)
                score_changes.append(float((normal-zero).abs().max().item()))
            result[name] = {"gate": float(gate), "cases": len(cases),
                "max_logit_difference": max(score_changes),
                "median_case_max_logit_difference": statistics.median(score_changes),
                "median_relative_update_rms": statistics.median(update_ratios)}
    out = R8 / "pm45_local_steerable/gate_diagnostic/MAGNITUDE_PROBE.json"
    out.write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
