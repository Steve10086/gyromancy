"""Honest WI-17 merged-corpus evaluator.

Loads the frozen bundle (encoder + rejection head + synthetic threshold), runs
synthetic metrics on merged val, recalibrates the rejection head on the
24-template synthetic support, and runs the single real/shape evaluation.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from topo_merged_data import load_merged, split_merged
from topo_raster_data import load_real
from topo_raster_model_v2 import (RasterMetricMatcher, prepare_embeddings,
                                  rotation_group_scores)
from topo_raster_pair_head import PairHead, apply_head
from topo_raster_rejection import generate_negatives
from topo_raster_rejection_calibration import (
    embeddings_for, evaluate_scores, percentile, score_and_embeddings)
from topo_raster_rich_features import rich_pair_features


def stack(items, key):
    return torch.from_numpy(
        np.stack([getattr(item, key) for item in items])).unsqueeze(1)


def distribution(values):
    if not values:
        return {key: 0.0 for key in ("n", "mean", "std", "min", "p50", "p90", "p99", "max")}
    array = np.asarray(values, dtype=np.float64)
    return {
        "n": int(array.size), "mean": float(array.mean()),
        "std": float(array.std()), "min": float(array.min()),
        "p50": float(np.percentile(array, 50)),
        "p90": float(np.percentile(array, 90)),
        "p99": float(np.percentile(array, 99)), "max": float(array.max()),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", default="build/topo_raster_merged.pt")
    parser.add_argument("--out-dir", default="build/topo_merged_eval")
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    args = parser.parse_args()
    started = time.time()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    device = torch.device(args.device)
    bundle = torch.load(ROOT / args.bundle, map_location=device)
    config = bundle.get("config", {})
    widths = tuple(int(v) for v in config.get("widths", "64,128,192,256").split(","))
    blocks = tuple(int(v) for v in config.get("blocks", "2,2,2,2").split(","))
    model = RasterMetricMatcher(
        dim=int(config.get("dim", 128)), widths=widths, blocks=blocks,
        multi_scale=not config.get("single_scale", False),
        stem_level=bool(config.get("stem_level", False)))
    model.load_state_dict(bundle["model"])
    model.to(device).eval()
    centering = not bool(config.get("no_centering", False))
    scoring = bundle["scoring"]
    K = int(scoring["rotation_group"])
    pool = scoring["rotation_pool"]
    topk = int(scoring["rotation_topk"])
    rej = bundle["rejection"]
    include_local = bool(rej.get("include_local", False))
    feature_mode = rej.get("feature_mode", "rich_nolocal")
    if feature_mode not in ("rich", "rich_nolocal"):
        raise ValueError(f"unexpected feature mode {feature_mode}")
    mix = tuple(rej["negative_mix"])
    negative_seed = int(rej["negative_seed"])

    # Merged synthetic data.
    items = load_merged()
    train_items, val_items, train_structures, val_structures = split_merged(
        items, bundle["split_json"])
    train_templates = {}
    for item in train_items:
        train_templates.setdefault(item.structure, item)
    val_templates = {}
    for item in val_items:
        val_templates.setdefault(item.structure, item)
    template_items = [val_templates[s] for s in val_structures]
    labels = np.array([val_structures.index(item.structure) for item in val_items])
    structures = np.array([item.structure for item in val_items])
    rotations = np.array([item.nominal_rotation for item in val_items])
    resolutions = np.array([item.resolution for item in val_items])

    def scores_for(template_set, case_set):
        template_raw = embeddings_for(model, template_set, "template_mask", K, device)
        case_raw = embeddings_for(model, case_set, "mask", K, device)
        case_n, template_n = prepare_embeddings(case_raw, template_raw, centering)
        return rotation_group_scores(case_n, template_n, topk=topk).numpy()

    # Synthetic top1/top3/structure using all 40 val templates.
    synthetic_scores = scores_for(template_items, val_items)
    order = np.argsort(-synthetic_scores, axis=1)
    correct = order[:, 0] == labels
    top3 = np.array([label in row[:3] for label, row in zip(labels, order)])
    per_structure = {}
    for index, structure in enumerate(val_structures):
        mask = structures == structure
        per_structure[structure] = {
            "total": int(mask.sum()),
            "top1": int(correct[mask].sum()),
            "top3": int(top3[mask].sum()),
            "all_correct": int(correct[mask].all()),
        }
    structure_correct = sum(
        value["all_correct"] for value in per_structure.values())
    synthetic_rows = []
    for index, item in enumerate(val_items):
        synthetic_rows.append({
            "structure": item.structure,
            "source": item.source,
            "rotation": item.nominal_rotation,
            "resolution": item.resolution,
            "candidate": val_structures[order[index, 0]],
            "correct": int(correct[index]),
            "top3": int(top3[index]),
            "top_score": float(synthetic_scores[index, order[index, 0]]),
        })
    with (out_dir / "synthetic_cases.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(synthetic_rows[0]),
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(synthetic_rows)
    with (out_dir / "synthetic_per_structure.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["structure", "total", "top1", "top3", "all_correct"])
        for structure in val_structures:
            value = per_structure[structure]
            writer.writerow([structure, value["total"], value["top1"],
                             value["top3"], value["all_correct"]])
    rotation_rows = []
    for angle in sorted(set(rotations.tolist())):
        mask = rotations == angle
        rotation_rows.append({"rotation": angle, "total": int(mask.sum()),
                              "top1": int(correct[mask].sum()),
                              "top3": int(top3[mask].sum())})
    resolution_rows = []
    for resolution in sorted(set(resolutions.tolist())):
        mask = resolutions == resolution
        resolution_rows.append({"resolution": resolution, "total": int(mask.sum()),
                                "top1": int(correct[mask].sum()),
                                "top3": int(top3[mask].sum())})
    for name, rows in (("synthetic_rotation.tsv", rotation_rows),
                       ("synthetic_resolution.tsv", resolution_rows)):
        with (out_dir / name).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]),
                                    delimiter="\t")
            writer.writeheader()
            writer.writerows(rows)

    # Synthetic-only rejection calibration on the stored 24-template support.
    support_val = list(rej["support_val_structures"])
    support_train = list(rej["support_train_structures"])
    support_items = [val_templates[s] for s in support_val] + \
                    [train_templates[s] for s in support_train]
    calibration_val = [item for item in val_items
                       if item.structure in set(support_val)]
    negatives = generate_negatives(
        calibration_val, per_item=8, seed=negative_seed, mix=mix)
    head = PairHead(int(rej["input_dim"])).to(device)
    head.load_state_dict(rej["state_dict"])
    head.eval()
    head_mean = rej["mean"]
    head_std = rej["std"]

    def head_values(case_set, template_set):
        matrix = rich_pair_features(
            model, case_set, template_set, K, centering, pool, topk, device,
            include_local=include_local)
        return apply_head(head, head_mean, head_std, matrix, device).numpy()

    positive_values = head_values(calibration_val, support_items)
    negative_values = head_values(negatives, support_items)
    calibration = evaluate_scores(positive_values, negative_values,
                                  feature_mode)
    stored_threshold = float(rej["primary_threshold_p24"])
    if abs(calibration["p99"]["threshold"] - stored_threshold) > 1e-4:
        print(f"WARNING: recomputed threshold {calibration['p99']['threshold']} "
              f"differs from stored {stored_threshold}", flush=True)
    thresholds = {"p99": stored_threshold,
                  "p995": calibration["p995"]["threshold"],
                  "p999": calibration["p999"]["threshold"]}
    with (out_dir / "rejection_calibration.json").open(
            "w", encoding="utf-8") as stream:
        json.dump({"synthetic": calibration, "thresholds": thresholds,
                   "support_val_structures": support_val,
                   "support_train_structures": support_train,
                   "negative_count": len(negatives),
                   "positive_count": len(calibration_val),
                   "feature_mode": feature_mode,
                   "include_local": include_local,
                   "negative_mix": list(mix)}, stream, indent=2)

    # Real evaluation: 24 real templates.
    real = load_real()
    positives = [item for item in real if item.label != "none"]
    none_items = [item for item in real if item.label == "none"]
    real_templates = {}
    for item in positives:
        real_templates.setdefault(item.label, item)
    real_template_items = list(real_templates.values())
    real_labels = [item.label for item in real_template_items]
    real_scores = scores_for(real_template_items, positives)
    real_order = np.argsort(-real_scores, axis=1)
    real_rows = []
    per_class = defaultdict(lambda: [0, 0, 0])
    shape_ok = shape_total = shape_top3 = 0
    for index, item in enumerate(positives):
        ranked = [real_labels[pos] for pos in real_order[index]]
        real_correct = ranked[0] == item.label
        top3_hit = item.label in ranked[:3]
        real_rows.append({
            "id": item.path.stem, "label": item.label,
            "candidate": ranked[0],
            "top_score": float(real_scores[index, real_order[index, 0]]),
            "correct": int(real_correct), "top3": int(top3_hit),
        })
        per_class[item.label][0] += 1
        per_class[item.label][1] += int(real_correct)
        per_class[item.label][2] += int(top3_hit)
        if item.label == "gyromancy:shape":
            shape_total += 1
            shape_ok += int(real_correct)
            shape_top3 += int(top3_hit)
    none_scores_matrix = scores_for(real_template_items, none_items)
    none_order = np.argsort(-none_scores_matrix, axis=1)
    none_top = none_scores_matrix[np.arange(len(none_items)), none_order[:, 0]]
    none_rows = []
    for index, item in enumerate(none_items):
        none_rows.append({"id": item.path.stem,
                          "top_score": float(none_top[index]),
                          "candidate": real_labels[none_order[index, 0]]})
    with (out_dir / "real_scores.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(real_rows[0]),
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(real_rows)
    with (out_dir / "none_scores.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(none_rows[0]),
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(none_rows)
    with (out_dir / "per_class.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["label", "total", "top1", "top3"])
        for label in sorted(per_class):
            total, top1, top3_count = per_class[label]
            writer.writerow([label, total, top1, top3_count])

    # Real rejection head and operating points.
    real_positive_values = head_values(positives, real_template_items)
    real_none_values = head_values(none_items, real_template_items)
    shape_mask = np.array([item.label == "gyromancy:shape" for item in positives])
    real_metrics = {}
    for name, value in thresholds.items():
        accepted = real_positive_values >= value
        rejected = real_none_values >= value
        real_metrics[name] = {
            "threshold": float(value),
            "positive_accept": int(accepted.sum()),
            "positive_total": len(positives),
            "positive_accept_excluding_shape": int(accepted[~shape_mask].sum()),
            "positive_total_excluding_shape": int((~shape_mask).sum()),
            "shape_accept": int(accepted[shape_mask].sum()),
            "shape_total": int(shape_mask.sum()),
            "none_accept": int(rejected.sum()),
            "none_total": len(none_items),
        }
    per_class_rejection = defaultdict(lambda: [0, 0])
    for index, item in enumerate(positives):
        per_class_rejection[item.label][0] += 1
        per_class_rejection[item.label][1] += int(
            real_positive_values[index] >= thresholds["p99"])
    real_rejection_rows = []
    for index, item in enumerate(positives):
        real_rejection_rows.append({
            "id": item.path.stem, "label": item.label,
            "rejection_score": float(real_positive_values[index]),
            "accepted_p99": int(real_positive_values[index] >= thresholds["p99"]),
            "accepted_p995": int(real_positive_values[index] >= thresholds["p995"]),
            "accepted_p999": int(real_positive_values[index] >= thresholds["p999"]),
            "correct": real_rows[index]["correct"],
            "top3": real_rows[index]["top3"],
        })
    none_rejection_rows = []
    for index, item in enumerate(none_items):
        none_rejection_rows.append({
            "id": item.path.stem,
            "rejection_score": float(real_none_values[index]),
            "accepted_p99": int(real_none_values[index] >= thresholds["p99"]),
            "accepted_p995": int(real_none_values[index] >= thresholds["p995"]),
            "accepted_p999": int(real_none_values[index] >= thresholds["p999"]),
        })
    for name, rows in (("real_rejection.tsv", real_rejection_rows),
                       ("none_rejection.tsv", none_rejection_rows)):
        with (out_dir / name).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]),
                                    delimiter="\t")
            writer.writeheader()
            writer.writerows(rows)
    with (out_dir / "per_class_rejection.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["label", "total", "accepted_p99"])
        for label in sorted(per_class_rejection):
            total, accepted = per_class_rejection[label]
            writer.writerow([label, total, accepted])

    # Real ROC trade-off.
    roc_rows = []
    quantiles = np.quantile(real_none_values, np.linspace(0.0, 1.0, 101))
    for value in quantiles:
        roc_rows.append({"threshold": float(value),
                         "tpr": float((real_positive_values >= value).mean()),
                         "fpr": float((real_none_values >= value).mean())})
    with (out_dir / "rejection_roc.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(roc_rows[0]),
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(roc_rows)
    best_none = None
    best_positive = None
    for value in np.unique(real_none_values):
        pa = int((real_positive_values >= value).sum())
        fa = int((real_none_values >= value).sum())
        if fa <= 35 and (best_none is None or pa > best_none[1]):
            best_none = (float(value), pa, fa)
        if pa >= 78 and (best_positive is None or fa < best_positive[2]):
            best_positive = (float(value), pa, fa)
    joint = []
    for value in np.unique(real_none_values):
        pa = int((real_positive_values >= value).sum())
        fa = int((real_none_values >= value).sum())
        if fa <= 35 and pa >= 78:
            joint.append((float(value), pa, fa))
    roc_analysis = {
        "max_positive_with_none_le_35": best_none,
        "min_none_with_positive_ge_50pct": best_positive,
        "joint_thresholds": joint,
    }
    (out_dir / "real_roc_analysis.txt").write_text(
        json.dumps(roc_analysis, indent=2), encoding="utf-8")

    # Report.
    real_ok = sum(row["correct"] for row in real_rows)
    real_top3 = sum(row["top3"] for row in real_rows)
    summary = {
        "synthetic_top1": int(correct.sum()),
        "synthetic_top3": int(top3.sum()),
        "synthetic_total": len(val_items),
        "synthetic_structure_all": int(structure_correct),
        "synthetic_structures": len(val_structures),
        "real_top1": real_ok,
        "real_top3": real_top3,
        "real_total": len(real_rows),
        "shape_top1": shape_ok,
        "shape_top3": shape_top3,
        "shape_total": shape_total,
        "rejection": real_metrics,
        "real_roc": roc_analysis,
        "runtime_seconds": time.time() - started,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2),
                                          encoding="utf-8")
    lines = [
        f"synthetic_cases_top1\t{int(correct.sum())}\t{len(val_items)}",
        f"synthetic_cases_top3\t{int(top3.sum())}\t{len(val_items)}",
        f"synthetic_structure_all_correct\t{structure_correct}\t{len(val_structures)}",
        f"synthetic_gate_top1_672\t{int(correct.sum() >= 672)}",
        f"synthetic_gate_top3_816\t{int(top3.sum() >= 816)}",
        f"synthetic_gate_structure_12\t{int(structure_correct >= 12)}",
        f"rejection_synthetic_tpr_p99\t{calibration['p99']['tpr']:.6f}",
        f"rejection_synthetic_fpr_p99\t{calibration['p99']['fpr']:.6f}",
        f"rejection_primary_threshold_p24\t{thresholds['p99']:.6f}",
        f"rejection_real_positive_accept_p24\t"
        f"{real_metrics['p99']['positive_accept']}\t{len(positives)}",
        f"rejection_real_none_false_accept_p24\t"
        f"{real_metrics['p99']['none_accept']}\t{len(none_items)}",
        f"rejection_real_positive_accept_p995\t"
        f"{real_metrics['p995']['positive_accept']}\t{len(positives)}",
        f"rejection_real_none_false_accept_p995\t"
        f"{real_metrics['p995']['none_accept']}\t{len(none_items)}",
        f"rejection_real_positive_accept_p999\t"
        f"{real_metrics['p999']['positive_accept']}\t{len(positives)}",
        f"rejection_real_none_false_accept_p999\t"
        f"{real_metrics['p999']['none_accept']}\t{len(none_items)}",
        f"rejection_real_shape_accept_p24\t"
        f"{real_metrics['p99']['shape_accept']}\t{shape_total}",
        f"real_positive_top1\t{real_ok}\t{len(real_rows)}",
        f"real_positive_top3\t{real_top3}\t{len(real_rows)}",
        f"shape_top1\t{shape_ok}\t{shape_total}",
        f"shape_top3\t{shape_top3}\t{shape_total}",
        f"real_roc_max_positive_none_le_35\t{best_none}",
        f"real_roc_min_none_positive_ge_50\t{best_positive}",
        f"runtime_seconds\t{time.time() - started:.1f}",
        f"bundle\t{args.bundle}",
        f"scoring\tK={K},pool={pool},topk={topk}",
        f"rejection\t{feature_mode},local={include_local},mix={list(mix)}",
    ]
    (out_dir / "report.txt").write_text("\n".join(lines) + "\n",
                                        encoding="utf-8")
    print("\n".join(lines), flush=True)


if __name__ == "__main__":
    main()


