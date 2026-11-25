#!/usr/bin/env python3
"""PM45 pretraining experiment with one shared aspect-preserving 32px adapter."""
from __future__ import annotations

import collections
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import torch
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
R8 = ROOT / "build/topo_vector_calibration_round8"
P4 = ROOT / "build/topo_research/p4"
OUT = R8 / "pm45_aspect_preserved"
for directory in (P4, R8, ROOT / "tools"):
    sys.path.insert(0, str(directory))

import p4_data32
import train_bq32_polar_pm45 as pm45
from p4_data import canonical_frame
from topo_raster_data import foreground_crop


def resize32_aspect(mask: np.ndarray) -> np.ndarray:
    """Crop, scale both axes together to fit 32, threshold and center-pad."""
    crop = foreground_crop((mask > 0).astype(np.uint8))
    height, width = crop.shape
    scale = 32.0 / max(height, width)
    target_w = max(1, min(32, int(width * scale + 0.5)))
    target_h = max(1, min(32, int(height * scale + 0.5)))
    if (width, height) == (target_w, target_h):
        resized = crop
    else:
        method = Image.Resampling.BOX if scale < 1.0 else Image.Resampling.BICUBIC
        resized = (np.asarray(Image.fromarray(crop * 255).resize(
            (target_w, target_h), method)) > 127).astype(np.uint8)
    return canonical_frame(resized, 32)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def frame_hash(frame):
    return hashlib.sha256(np.asarray(frame, dtype=np.uint8).tobytes()).hexdigest()


def audit():
    """Inspect actual post-adapter frames, including PM45 canonicalization."""
    p4_data32.resize32 = resize32_aspect
    data = p4_data32.load_pretrain32(pm45.CORPUS, pm45.CORPUS / "split.json",
                                    canonicalize_high=True)
    groups = collections.defaultdict(list)
    for split in ("train", "val"):
        for item in data[split]:
            groups[frame_hash(item.frame)].append({"type": "case", "split": split,
                "structure": item.structure, "path": str(item.path.relative_to(ROOT))})
    train_labels = set(data["train_structures"])
    for label, template in data["templates"].items():
        groups[frame_hash(template.frame)].append({"type": "template",
            "split": "train" if label in train_labels else "val",
            "structure": label, "path": str(template.path.relative_to(ROOT))})
    cross_class = []
    cross_split = []
    same_class_duplicates = 0
    for sha, items in groups.items():
        if len(items) <= 1:
            continue
        if len({x["structure"] for x in items}) > 1:
            cross_class.append({"hash": sha, "items": items})
        else:
            same_class_duplicates += 1
        if len({x["split"] for x in items}) > 1:
            cross_split.append({"hash": sha, "items": items})
    result = {"source_cases": len(data["train"]) + len(data["val"]),
              "source_templates": len(data["templates"]),
              "unique_prepared_masks": len(groups),
              "same_class_duplicate_groups": same_class_duplicates,
              "cross_class_duplicate_groups": len(cross_class),
              "cross_split_duplicate_groups": len(cross_split),
              "cross_class_examples": cross_class[:5],
              "cross_split_examples": cross_split[:5]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "PREPROCESS_AUDIT.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(result, indent=2), flush=True)
    return result


def main():
    if "--audit-only" in sys.argv:
        audit()
        return 0
    model_path = OUT / "BQ32_S1_POLAR_PM45.pt"
    metrics_path = OUT / "METRICS_BQ32_S1_POLAR_PM45.json"
    if model_path.exists() or metrics_path.exists():
        raise FileExistsError("Refusing to overwrite previous experiment artifacts")
    audit_path = OUT / "PREPROCESS_AUDIT.json"
    if not audit_path.exists():
        raise FileNotFoundError("Run --audit-only before training")
    audit_result = json.loads(audit_path.read_text(encoding="utf-8"))
    if audit_result["cross_class_duplicate_groups"] or audit_result["cross_split_duplicate_groups"]:
        raise ValueError("Prepared masks have conflicting labels or cross-split overlap")
    p4_data32.resize32 = resize32_aspect
    if pm45.load_pretrain32.__globals__["resize32"] is not resize32_aspect:
        raise RuntimeError("PM45 data loader is not using the aspect-preserving adapter")
    pm45.R8 = OUT
    status = pm45.main()
    if status != 0:
        return status
    payload = torch.load(model_path, map_location="cpu", weights_only=False)
    payload["result"].update({"work_item": "aspect_preserved",
        "model": "BQ32_S1_POLAR_PM45_ASPECT_PRESERVED",
        "preprocessing": "foreground crop, isotropic fit to 32, binary threshold, center pad"})
    temporary = model_path.with_suffix(".tmp")
    torch.save(payload, temporary)
    temporary.replace(model_path)
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    metrics.update(payload["result"])
    metrics.update({"checkpoint": str(model_path), "checkpoint_sha256": digest(model_path),
        "script_sha256": digest(Path(__file__)),
        "reference_script_sha256": digest(R8 / "train_bq32_polar_pm45.py"),
        "baseline_checkpoint_sha256": digest(R8 / "BQ32_S1_POLAR_PM45.pt"),
        "manifest_sha256": digest(pm45.CORPUS / "manifest.tsv"),
        "split_sha256": digest(pm45.CORPUS / "split.json"),
        "preprocess_audit_sha256": digest(OUT / "PREPROCESS_AUDIT.json"),
        "uses_nominal_rotation": True, "pretraining_only": True})
    temp_metrics = metrics_path.with_suffix(".tmp")
    temp_metrics.write_text(json.dumps(metrics, indent=2)+"\n", encoding="utf-8")
    temp_metrics.replace(metrics_path)
    print("ASPECT_PRESERVED_RUN_FINALIZED", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
