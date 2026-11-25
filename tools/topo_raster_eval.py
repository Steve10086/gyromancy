"""Honest evaluation for the complete-raster matcher.

The metric definitions are unchanged from the WI-9/WI-10 pipeline:

- synthetic results are structure-held-out (the 20 validation structures);
- real captures are exact-pixel deduplicated by the shared manifest;
- the `none` threshold is the p99 of the maximum *wrong-template* score on the
  synthetic validation cases only;
- `shape` is reported separately as a 2-sample smoke test;
- real and `shape` are evaluation-only and never used for tuning.

The evaluator supports the old `RasterPairMatcher` checkpoint and the WI-11
`RasterMetricMatcher` checkpoint. `--out-dir` defaults to the historical
`build/topo_raster_eval`, so old evidence is only overwritten when explicitly
requested.
"""

from __future__ import annotations

import argparse
import csv
import json
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import torch

from topo_raster_data import (CANVAS, REAL_DIR, extent_feature, load_real,
                               load_synthetic, split_synthetic)
from topo_raster_meta import load_synthetic_metadata, relative_path
from topo_raster_model import RasterPairMatcher
from topo_raster_model_v2 import (RasterMetricMatcher, prepare_embeddings,
                                  rotation_group_scores)
from topo_raster_pair_head import apply_head, load_head, pair_features
from topo_raster_rich_features import rich_pair_features
from topo_raster_rich_head import load_rich_head
from topo_raster_rejection import (FEATURE_NAMES, generate_negatives,
                                   score_features)
from topo_raster_rejection_calibration import (evaluate_scores,
                                               score_and_embeddings)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "build/topo_raster_eval"


def stack(items, key: str):
    return torch.from_numpy(np.stack([getattr(item, key) for item in items])).unsqueeze(1)


def extents(items, key: str):
    return torch.tensor([[extent_feature(getattr(item, key))] for item in items],
                        dtype=torch.float32)


def percentile(values, fraction):
    if not values:
        return 0.0
    values = sorted(values)
    index = min(len(values) - 1, max(0, int(round(fraction * (len(values) - 1)))))
    return values[index]


def distribution(values):
    if not values:
        return {key: 0.0 for key in ("n", "mean", "std", "min", "p50", "p90", "p99", "max")}
    array = np.asarray(values, dtype=np.float64)
    return {
        "n": int(array.size),
        "mean": float(array.mean()),
        "std": float(array.std()),
        "min": float(array.min()),
        "p50": float(np.percentile(array, 50)),
        "p90": float(np.percentile(array, 90)),
        "p99": float(np.percentile(array, 99)),
        "max": float(array.max()),
    }


def load_model(checkpoint, device):
    arch = checkpoint.get("arch")
    if arch == RasterMetricMatcher.arch:
        config = checkpoint.get("config", {})
        widths = tuple(int(value) for value in config.get("widths", "64,128,192,256").split(","))
        blocks = tuple(int(value) for value in config.get("blocks", "2,2,2,2").split(","))
        model = RasterMetricMatcher(
            dim=int(config.get("dim", 128)), widths=widths, blocks=blocks,
            multi_scale=not config.get("single_scale", False),
            stem_level=bool(config.get("stem_level", False)))
        model.load_state_dict(checkpoint["model"])
        model.to(device).eval()
        centering = not bool(config.get("no_centering", False))
        rotation_pool = checkpoint.get(
            "rotation_pool", config.get("rotation_pool", "max"))
        rotation_topk = int(checkpoint.get(
            "rotation_topk", config.get("rotation_topk", 1)))
        return (model, "v2", int(checkpoint.get("rotation_group", 1)),
                centering, rotation_pool, rotation_topk)
    model = RasterPairMatcher().to(device)
    model.load_state_dict(checkpoint["model"])
    model.eval()
    return model, "v1", 1, False, "max", 1


def score_all_old(model, template_items, case):
    device = next(model.parameters()).device
    templates = stack(template_items, "template_mask").to(device)
    template_extent = extents(template_items, "template_extent").to(device)
    cases = stack([case for _ in template_items], "mask").to(device)
    case_extent = extents([case for _ in template_items], "extent").to(device)
    return model(templates, template_extent, cases, case_extent).detach().cpu().tolist()


@torch.no_grad()
def embeddings_for(model, items, key, rotation_group, device, batch_size=64):
    tensors = stack(items, key)
    outputs = []
    for start in range(0, tensors.shape[0], batch_size):
        chunk = tensors[start:start + batch_size].to(device)
        outputs.append(model.rotation_encode(chunk, rotation_group).cpu())
    return torch.cat(outputs, 0)


def score_matrix(model, arch, rotation_group, centering, rotation_pool,
                 rotation_topk, template_items, case_items, device):
    if arch == "v2":
        template_raw = embeddings_for(
            model, template_items, "template_mask", rotation_group, device)
        case_raw = embeddings_for(
            model, case_items, "mask", rotation_group, device)
        case_embeddings, template_embeddings = prepare_embeddings(
            case_raw, template_raw, centering)
        topk = rotation_topk if rotation_pool == "topk" else 1
        return rotation_group_scores(
            case_embeddings, template_embeddings, topk=topk).numpy()
    rows = [score_all_old(model, template_items, case) for case in case_items]
    return np.asarray(rows, dtype=np.float64)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", default="build/topo_raster.pt")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    parser.add_argument("--rotation-group", type=int, default=None,
                        help="override the checkpoint rotation group (ablation only)")
    parser.add_argument("--rotation-pool", choices=("max", "topk"), default=None,
                        help="override the checkpoint rotation aggregation")
    parser.add_argument("--rotation-topk", type=int, default=None,
                        help="override the checkpoint soft rotation pooling count")
    parser.add_argument("--rejection-selection", default=None,
                        help="WI-12 rejection selection JSON (synthetic-only)")
    parser.add_argument("--rejection-head", default=None,
                        help="WI-12 pair-feature rejection head checkpoint")
    parser.add_argument("--rejection-mechanism", choices=("head", "top1"),
                        default="top1")
    parser.add_argument("--negative-seed", type=int, default=23100)
    parser.add_argument("--negatives-per-item", type=int, default=8)
    parser.add_argument("--negative-mix", default=None)
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    args = parser.parse_args()
    started = time.time()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    device = torch.device(args.device)
    checkpoint = torch.load(ROOT / args.checkpoint, map_location=device)
    if checkpoint.get("canvas") != CANVAS:
        raise ValueError("checkpoint canvas does not match raster preprocessing")
    (model, arch, rotation_group, centering, rotation_pool,
     rotation_topk) = load_model(checkpoint, device)
    if args.rotation_group is not None:
        rotation_group = args.rotation_group
    if args.rotation_pool is not None:
        rotation_pool = args.rotation_pool
    if args.rotation_topk is not None:
        rotation_topk = args.rotation_topk

    synthetic = load_synthetic()
    train_items, val_items, train_structures, val_structures = split_synthetic(synthetic)
    checkpoint_validation = sorted(checkpoint.get("validation_structures", []))
    if checkpoint_validation != sorted(val_structures):
        raise ValueError(
            "checkpoint validation structures do not match the current split")
    metadata = load_synthetic_metadata()
    templates = {}
    cases = defaultdict(list)
    for item in val_items:
        templates.setdefault(item.structure, item)
        cases[item.structure].append(item)
    template_items = [templates[structure] for structure in val_structures]
    val_labels = np.array([val_structures.index(item.structure) for item in val_items])
    val_rotations = np.array([float(metadata[relative_path(item)]["rotation"])
                              for item in val_items])
    val_resolutions = np.array([int(metadata[relative_path(item)]["resolution"])
                                for item in val_items])
    val_structures_array = np.array([item.structure for item in val_items])

    train_templates = {}
    for item in train_items:
        train_templates.setdefault(item.structure, item)
    extra_structures = sorted(train_structures)[:4]
    extra_template_items = [train_templates[structure] for structure in extra_structures]
    template_items_24 = template_items + extra_template_items

    synthetic_scores = score_matrix(
        model, arch, rotation_group, centering, rotation_pool, rotation_topk,
        template_items, val_items, device)
    synthetic_scores_24 = score_matrix(
        model, arch, rotation_group, centering, rotation_pool, rotation_topk,
        template_items_24, val_items, device)
    synthetic_order = np.argsort(-synthetic_scores, axis=1)
    synthetic_correct = synthetic_order[:, 0] == val_labels
    synthetic_top3 = np.array([
        label in order[:3] for label, order in zip(val_labels, synthetic_order)])
    structure_correct = 0
    for structure in val_structures:
        mask = val_structures_array == structure
        structure_correct += int(synthetic_correct[mask].all())
    negative_max = np.array([
        np.max(np.delete(row, label)) for row, label in zip(synthetic_scores, val_labels)])
    threshold = percentile(negative_max.tolist(), 0.99)
    negative_max_24 = np.array([
        np.max(np.delete(row, label))
        for row, label in zip(synthetic_scores_24, val_labels)])
    threshold_24 = percentile(negative_max_24.tolist(), 0.99)
    spread = synthetic_scores.max(axis=1) - synthetic_scores.min(axis=1)
    synthetic_rows = []
    for index, item in enumerate(val_items):
        synthetic_rows.append({
            "structure": item.structure,
            "path": str(item.path),
            "rotation": val_rotations[index],
            "resolution": val_resolutions[index],
            "candidate": val_structures[synthetic_order[index, 0]],
            "correct": int(synthetic_correct[index]),
            "top3": int(synthetic_top3[index]),
            "top_score": float(synthetic_scores[index, synthetic_order[index, 0]]),
            "negative_max": float(negative_max[index]),
            "negative_max_p24": float(negative_max_24[index]),
            "spread": float(spread[index]),
        })

    real = load_real()
    positives = [item for item in real if item.label != "none"]
    none_items = [item for item in real if item.label == "none"]
    real_templates = {}
    for item in positives:
        real_templates.setdefault(item.label, item)
    real_template_items = list(real_templates.values())
    real_labels = [candidate.label for candidate in real_template_items]
    real_scores = score_matrix(
        model, arch, rotation_group, centering, rotation_pool, rotation_topk,
        real_template_items, positives, device)
    real_order = np.argsort(-real_scores, axis=1)
    real_rows = []
    per_class = defaultdict(lambda: [0, 0, 0])
    shape_ok = shape_total = shape_top3 = 0
    for index, item in enumerate(positives):
        ranked = [real_labels[position] for position in real_order[index]]
        correct = ranked[0] == item.label
        top3 = item.label in ranked[:3]
        top_score = float(real_scores[index, real_order[index, 0]])
        real_rows.append({
            "id": item.path.stem,
            "label": item.label,
            "candidate": ranked[0],
            "top_score": top_score,
            "correct": int(correct),
            "top3": int(top3),
        })
        per_class[item.label][0] += 1
        per_class[item.label][1] += int(correct)
        per_class[item.label][2] += int(top3)
        if item.label == "gyromancy:shape":
            shape_total += 1
            shape_ok += int(correct)
            shape_top3 += int(top3)
    none_scores_matrix = score_matrix(
        model, arch, rotation_group, centering, rotation_pool, rotation_topk,
        real_template_items, none_items, device)
    none_order = np.argsort(-none_scores_matrix, axis=1)
    none_top = none_scores_matrix[np.arange(len(none_items)), none_order[:, 0]]
    none_rows = []
    for index, item in enumerate(none_items):
        none_rows.append({
            "id": item.path.stem,
            "candidate": real_labels[none_order[index, 0]],
            "top_score": float(none_top[index]),
            "accepted": int(none_top[index] >= threshold),
            "accepted_p24": int(none_top[index] >= threshold_24),
        })
    real_ok = sum(row["correct"] for row in real_rows)
    real_top3 = sum(row["top3"] for row in real_rows)
    false_accepts = sum(row["accepted"] for row in none_rows)
    false_accepts_24 = sum(row["accepted_p24"] for row in none_rows)

    rejection_metrics = None
    rejection_lines = []
    if args.rejection_selection or args.rejection_head:
        selection = None
        if args.rejection_selection:
            selection = json.loads(
                Path(args.rejection_selection).read_text(encoding="utf-8"))
        negative_seed = int(selection.get("negative_seed", args.negative_seed)) \
            if selection else args.negative_seed
        mix_value = selection.get("negative_mix") if selection else None
        if mix_value is None:
            mix_value = (tuple(part.strip() for part in args.negative_mix.split(","))
                         if args.negative_mix else None)
        else:
            mix_value = tuple(mix_value)
        mechanism = "head" if (args.rejection_head
                               or (selection and selection.get("head_used"))) else "top1"
        if args.rejection_mechanism == "head":
            mechanism = "head"
        head = head_mean = head_std = None
        feature_mode = "old"
        include_local = False
        if mechanism == "head":
            if not args.rejection_head:
                raise ValueError("head rejection requires --rejection-head")
            head_data = torch.load(args.rejection_head, map_location=device)
            if "feature_mode" in head_data:
                head, loaded = load_rich_head(args.rejection_head, device)
                head_mean = loaded["mean"]
                head_std = loaded["std"]
                feature_mode = str(loaded.get("feature_mode", "old"))
                include_local = bool(loaded.get("include_local", False))
                if loaded.get("negative_mix"):
                    mix_value = tuple(loaded["negative_mix"])
            else:
                head, head_mean, head_std = load_head(args.rejection_head, device)
        val_negatives = generate_negatives(
            val_items, per_item=args.negatives_per_item,
            seed=negative_seed, mix=mix_value)
        singleton_negative_items = generate_negatives(
            val_items, per_item=2, seed=negative_seed, mix=mix_value)

        def pair_for(case_items, support):
            if feature_mode in ("rich", "rich_nolocal"):
                matrix = rich_pair_features(
                    model, case_items, support, rotation_group, centering,
                    rotation_pool, rotation_topk, device,
                    include_local=include_local)
                _, _, _, features = score_and_embeddings(
                    model, case_items, support, rotation_group, centering,
                    rotation_pool, rotation_topk, device)
                return matrix, features
            case_n, template_n, scores, features = score_and_embeddings(
                model, case_items, support, rotation_group, centering,
                rotation_pool, rotation_topk, device)
            return pair_features(case_n, template_n, scores, features), features

        pos24_pair, pos24_feat = pair_for(val_items, template_items_24)
        neg24_pair, neg24_feat = pair_for(val_negatives, template_items_24)
        pos20_pair, pos20_feat = pair_for(val_items, template_items)
        neg20_pair, neg20_feat = pair_for(val_negatives, template_items)

        def mechanism_values(features, pair):
            if mechanism == "head":
                return apply_head(
                    head, head_mean, head_std, pair, device).numpy()
            return features["top1"].numpy()

        chosen24 = evaluate_scores(
            mechanism_values(pos24_feat, pos24_pair),
            mechanism_values(neg24_feat, neg24_pair), mechanism)
        chosen20 = evaluate_scores(
            mechanism_values(pos20_feat, pos20_pair),
            mechanism_values(neg20_feat, neg20_pair), mechanism)
        top1_24 = evaluate_scores(
            pos24_feat["top1"].numpy(), neg24_feat["top1"].numpy(), "top1")
        top1_20 = evaluate_scores(
            pos20_feat["top1"].numpy(), neg20_feat["top1"].numpy(), "top1")

        singleton_neg = defaultdict(list)
        singleton_pos = defaultdict(list)
        if feature_mode in ("rich", "rich_nolocal"):
            for structure in val_structures:
                support = [templates[structure]]
                negative_matrix = rich_pair_features(
                    model, singleton_negative_items, support, rotation_group,
                    centering, rotation_pool, rotation_topk, device,
                    include_local=include_local)
                positive_matrix = rich_pair_features(
                    model, val_items, support, rotation_group, centering,
                    rotation_pool, rotation_topk, device,
                    include_local=include_local)
                structure_mask = np.array([item.structure == structure
                                           for item in val_items])
                singleton_neg["head"].extend(
                    apply_head(head, head_mean, head_std, negative_matrix,
                               device).numpy().tolist())
                singleton_pos["head"].extend(
                    apply_head(head, head_mean, head_std, positive_matrix,
                               device).numpy()[structure_mask].tolist())
        else:
            neg_raw = embeddings_for(
                model, singleton_negative_items, "mask", rotation_group, device)
            pos_raw = embeddings_for(
                model, val_items, "mask", rotation_group, device)
            for structure in val_structures:
                template_raw = embeddings_for(
                    model, [templates[structure]], "template_mask",
                    rotation_group, device)
                topk = rotation_topk if rotation_pool == "topk" else 1
                case_n, template_n = prepare_embeddings(
                    neg_raw, template_raw, centering)
                scores = rotation_group_scores(case_n, template_n, topk=topk)
                features = score_features(
                    scores, case_n, template_n,
                    float(model.logit_scale.exp().item()), topk)
                pair = pair_features(case_n, template_n, scores, features)
                for name in features:
                    singleton_neg[name].extend(
                        features[name].numpy().tolist())
                if head is not None:
                    singleton_neg["head"].extend(
                        apply_head(head, head_mean, head_std, pair, device)
                        .numpy().tolist())
                case_p, template_p = prepare_embeddings(
                    pos_raw, template_raw, centering)
                scores_p = rotation_group_scores(case_p, template_p, topk=topk)
                features_p = score_features(
                    scores_p, case_p, template_p,
                    float(model.logit_scale.exp().item()), topk)
                pair_p = pair_features(case_p, template_p, scores_p, features_p)
                structure_mask = np.array([item.structure == structure
                                           for item in val_items])
                for name in features_p:
                    singleton_pos[name].extend(
                        features_p[name].numpy()[structure_mask].tolist())
                if head is not None:
                    singleton_pos["head"].extend(
                        apply_head(head, head_mean, head_std, pair_p, device)
                        .numpy()[structure_mask].tolist())
        singleton_mechanism = mechanism
        singleton_threshold = percentile(
            singleton_neg[singleton_mechanism], 0.99)
        singleton_accepted = int((
            np.asarray(singleton_pos[singleton_mechanism])
            >= singleton_threshold).sum())
        singleton_fallback = None
        if mechanism == "head" and not (0.10 <= singleton_accepted / len(val_items)
                                        <= 0.99):
            if feature_mode in ("rich", "rich_nolocal"):
                singleton_fallback = {
                    "mechanism": "see_registration_test",
                    "note": "rich singleton fallback not recomputed",
                }
            else:
                fallback_name = None
                if selection:
                    fallback_name = selection.get("singleton", {}).get(
                        "fallback_mechanism")
                if not fallback_name:
                    fallback_name = "top1"
                fallback_threshold = percentile(
                    singleton_neg[fallback_name], 0.99)
                singleton_fallback = {
                    "mechanism": fallback_name,
                    "threshold": float(fallback_threshold),
                    "accepted": int((
                        np.asarray(singleton_pos[fallback_name])
                        >= fallback_threshold).sum()),
                    "total": len(val_items),
                }

        real_pos_pair, real_pos_feat = pair_for(positives, real_template_items)
        real_none_pair, real_none_feat = pair_for(none_items, real_template_items)
        real_pos_values = mechanism_values(real_pos_feat, real_pos_pair)
        real_none_values = mechanism_values(real_none_feat, real_none_pair)
        top1_real_pos = real_pos_feat["top1"].numpy()
        top1_real_none = real_none_feat["top1"].numpy()
        thresholds = {
            "p24": chosen24["p99"]["threshold"],
            "p20": chosen20["p99"]["threshold"],
            "p995": chosen24["p995"]["threshold"],
            "p999": chosen24["p999"]["threshold"],
        }
        shape_mask = np.array([
            item.label == "gyromancy:shape" for item in positives])
        real_metrics = {}
        for label, value in thresholds.items():
            accepted = real_pos_values >= value
            rejected = real_none_values >= value
            real_metrics[label] = {
                "threshold": float(value),
                "positive_accept": int(accepted.sum()),
                "positive_total": len(positives),
                "positive_accept_excluding_shape": int(
                    accepted[~shape_mask].sum()),
                "positive_total_excluding_shape": int((~shape_mask).sum()),
                "shape_accept": int(accepted[shape_mask].sum()),
                "shape_total": int(shape_mask.sum()),
                "none_accept": int(rejected.sum()),
                "none_total": len(none_items),
            }
        top1_thresholds = {
            "p24": top1_24["p99"]["threshold"],
            "p20": top1_20["p99"]["threshold"],
            "p995": top1_24["p995"]["threshold"],
            "p999": top1_24["p999"]["threshold"],
        }
        top1_real = {}
        for label, value in top1_thresholds.items():
            top1_real[label] = {
                "threshold": float(value),
                "positive_accept": int((top1_real_pos >= value).sum()),
                "none_accept": int((top1_real_none >= value).sum()),
            }
        per_class_rejection = defaultdict(lambda: [0, 0])
        for index, item in enumerate(positives):
            per_class_rejection[item.label][0] += 1
            per_class_rejection[item.label][1] += int(
                real_pos_values[index] >= thresholds["p24"])
        real_rejection_rows = []
        for index, item in enumerate(positives):
            real_rejection_rows.append({
                "id": item.path.stem,
                "label": item.label,
                "top1": float(real_pos_feat["top1"][index]),
                "rejection_score": float(real_pos_values[index]),
                "accepted_p24": int(real_pos_values[index] >= thresholds["p24"]),
                "accepted_p20": int(real_pos_values[index] >= thresholds["p20"]),
                "accepted_p995": int(real_pos_values[index] >= thresholds["p995"]),
                "accepted_p999": int(real_pos_values[index] >= thresholds["p999"]),
                "correct": real_rows[index]["correct"],
                "top3": real_rows[index]["top3"],
            })
        none_rejection_rows = []
        for index, item in enumerate(none_items):
            none_rejection_rows.append({
                "id": item.path.stem,
                "top1": float(real_none_feat["top1"][index]),
                "rejection_score": float(real_none_values[index]),
                "accepted_p24": int(real_none_values[index] >= thresholds["p24"]),
                "accepted_p20": int(real_none_values[index] >= thresholds["p20"]),
                "accepted_p995": int(real_none_values[index] >= thresholds["p995"]),
                "accepted_p999": int(real_none_values[index] >= thresholds["p999"]),
            })
        roc_rows = []
        for name, pos_values, neg_values in (
                (mechanism, mechanism_values(pos24_feat, pos24_pair),
                 mechanism_values(neg24_feat, neg24_pair)),
                ("top1", pos24_feat["top1"].numpy(),
                 neg24_feat["top1"].numpy())):
            quantiles = np.quantile(neg_values, np.linspace(0.0, 1.0, 101))
            for value in quantiles:
                roc_rows.append({
                    "mechanism": name,
                    "threshold": float(value),
                    "tpr": float((pos_values >= value).mean()),
                    "fpr": float((neg_values >= value).mean()),
                })
        with (out_dir / "real_rejection.tsv").open(
                "w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=list(real_rejection_rows[0]), delimiter="\t")
            writer.writeheader()
            writer.writerows(real_rejection_rows)
        with (out_dir / "none_rejection.tsv").open(
                "w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=list(none_rejection_rows[0]), delimiter="\t")
            writer.writeheader()
            writer.writerows(none_rejection_rows)
        with (out_dir / "per_class_rejection.tsv").open(
                "w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t")
            writer.writerow(["label", "total", "accepted_p24"])
            for label in sorted(per_class_rejection):
                total, accepted = per_class_rejection[label]
                writer.writerow([label, total, accepted])
        with (out_dir / "rejection_roc.tsv").open(
                "w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=list(roc_rows[0]), delimiter="\t")
            writer.writeheader()
            writer.writerows(roc_rows)
        rejection_metrics = {
            "mechanism": mechanism,
            "feature_mode": feature_mode,
            "include_local": include_local,
            "negative_seed": negative_seed,
            "negative_mix": list(mix_value) if mix_value else None,
            "negative_count": len(val_negatives),
            "negatives_per_item": args.negatives_per_item,
            "synthetic_support24": chosen24,
            "synthetic_support20": chosen20,
            "synthetic_top1_support24": top1_24,
            "synthetic_top1_support20": top1_20,
            "singleton": {
                "mechanism": singleton_mechanism,
                "threshold": float(singleton_threshold),
                "accepted": singleton_accepted,
                "total": len(val_items),
                "fallback": singleton_fallback,
            },
            "real": real_metrics,
            "real_top1_baseline": top1_real,
            "head_used": mechanism == "head",
        }
        with (out_dir / "rejection_calibration.json").open(
                "w", encoding="utf-8") as stream:
            json.dump(rejection_metrics, stream, indent=2)
        rejection_lines = [
            f"rejection_mechanism\t{mechanism}",
            f"rejection_feature_mode\t{feature_mode}",
            f"rejection_include_local\t{int(include_local)}",
            f"rejection_negative_seed\t{negative_seed}",
            f"rejection_negative_count\t{len(val_negatives)}",
            f"rejection_synthetic_tpr_p24\t{chosen24['p99']['tpr']:.6f}",
            f"rejection_synthetic_fpr_p24\t{chosen24['p99']['fpr']:.6f}",
            f"rejection_synthetic_balanced_p24\t{chosen24['p99']['balanced_accuracy']:.6f}",
            f"rejection_primary_threshold_p24\t{thresholds['p24']:.6f}",
            f"rejection_secondary_threshold_p20\t{thresholds['p20']:.6f}",
            f"rejection_real_positive_accept_p24\t"
            f"{real_metrics['p24']['positive_accept']}\t"
            f"{real_metrics['p24']['positive_total']}",
            f"rejection_real_positive_accept_excl_shape_p24\t"
            f"{real_metrics['p24']['positive_accept_excluding_shape']}\t"
            f"{real_metrics['p24']['positive_total_excluding_shape']}",
            f"rejection_real_shape_accept_p24\t"
            f"{real_metrics['p24']['shape_accept']}\t"
            f"{real_metrics['p24']['shape_total']}",
            f"rejection_real_none_false_accept_p24\t"
            f"{real_metrics['p24']['none_accept']}\t"
            f"{real_metrics['p24']['none_total']}",
            f"rejection_real_positive_accept_p20\t"
            f"{real_metrics['p20']['positive_accept']}\t"
            f"{real_metrics['p20']['positive_total']}",
            f"rejection_real_none_false_accept_p20\t"
            f"{real_metrics['p20']['none_accept']}\t"
            f"{real_metrics['p20']['none_total']}",
            f"rejection_real_positive_accept_p995\t"
            f"{real_metrics['p995']['positive_accept']}\t"
            f"{real_metrics['p995']['positive_total']}",
            f"rejection_real_none_false_accept_p995\t"
            f"{real_metrics['p995']['none_accept']}\t"
            f"{real_metrics['p995']['none_total']}",
            f"rejection_real_positive_accept_p999\t"
            f"{real_metrics['p999']['positive_accept']}\t"
            f"{real_metrics['p999']['positive_total']}",
            f"rejection_real_none_false_accept_p999\t"
            f"{real_metrics['p999']['none_accept']}\t"
            f"{real_metrics['p999']['none_total']}",
            f"rejection_top1_baseline_threshold_p24\t{top1_thresholds['p24']:.6f}",
            f"rejection_top1_baseline_real_positive_accept_p24\t"
            f"{top1_real['p24']['positive_accept']}\t{len(positives)}",
            f"rejection_top1_baseline_real_none_false_accept_p24\t"
            f"{top1_real['p24']['none_accept']}\t{len(none_items)}",
        ]
        if singleton_fallback:
            rejection_lines.append(
                f"rejection_singleton_fallback\t"
                f"{singleton_fallback['mechanism']}\t"
                f"{singleton_fallback['threshold']:.6f}\t"
                f"{singleton_fallback['accepted']}\t"
                f"{singleton_fallback['total']}")

    manifest_rows = list(csv.DictReader(
        (REAL_DIR / "manifest.tsv").open(encoding="utf-8"), delimiter="\t"))
    sessions = sorted({row["session"] for row in manifest_rows})
    session_summary = ",".join(sessions) if sessions else "unknown"

    with (out_dir / "synthetic_cases.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(synthetic_rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(synthetic_rows)
    with (out_dir / "real_scores.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(real_rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(real_rows)
    with (out_dir / "none_scores.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(none_rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(none_rows)
    with (out_dir / "per_class.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["label", "total", "top1", "top3"])
        for label in sorted(per_class):
            total, top1, top3 = per_class[label]
            writer.writerow([label, total, top1, top3])

    rotation_rows = []
    for angle in sorted(set(val_rotations.tolist())):
        mask = val_rotations == angle
        rotation_rows.append({
            "rotation": angle,
            "total": int(mask.sum()),
            "top1": int(synthetic_correct[mask].sum()),
            "top3": int(synthetic_top3[mask].sum()),
        })
    resolution_rows = []
    for resolution in sorted(set(val_resolutions.tolist())):
        mask = val_resolutions == resolution
        resolution_rows.append({
            "resolution": resolution,
            "total": int(mask.sum()),
            "top1": int(synthetic_correct[mask].sum()),
            "top3": int(synthetic_top3[mask].sum()),
        })
    with (out_dir / "synthetic_rotation.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rotation_rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(rotation_rows)
    with (out_dir / "synthetic_resolution.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(resolution_rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(resolution_rows)

    score_distributions = {
        "synthetic_positive_top": distribution(
            [float(synthetic_scores[i, val_labels[i]]) for i in range(len(val_items))]),
        "synthetic_negative_max": distribution(negative_max.tolist()),
        "synthetic_negative_max_p24": distribution(negative_max_24.tolist()),
        "real_positive_top": distribution([row["top_score"] for row in real_rows]),
        "real_none_top": distribution(none_top.tolist()),
    }
    with (out_dir / "score_distributions.json").open("w", encoding="utf-8") as stream:
        json.dump(score_distributions, stream, indent=2)

    embedding_stats = {}
    if arch == "v2":
        with torch.no_grad():
            template_raw = model.encode(
                stack(template_items, "template_mask").to(device)).cpu()
            case_raw = model.encode(stack(val_items, "mask").to(device)).cpu()
        raw_template = torch.nn.functional.normalize(template_raw, dim=1)
        raw_case = torch.nn.functional.normalize(case_raw, dim=1)
        case_embeddings, template_embeddings = prepare_embeddings(
            case_raw, template_raw, centering)
        template_gram = template_embeddings @ template_embeddings.T
        template_off = template_gram[~torch.eye(template_gram.shape[0], dtype=torch.bool)]
        case_gram = case_embeddings @ case_embeddings.T
        case_off = case_gram[~torch.eye(case_gram.shape[0], dtype=torch.bool)]
        raw_template_gram = raw_template @ raw_template.T
        raw_template_off = raw_template_gram[
            ~torch.eye(raw_template_gram.shape[0], dtype=torch.bool)]
        embedding_stats = {
            "template_cosine_mean": float(template_off.mean()),
            "template_cosine_min": float(template_off.min()),
            "template_cosine_max": float(template_off.max()),
            "template_cosine_raw_mean": float(raw_template_off.mean()),
            "template_norm_mean": float(template_raw.norm(dim=1).mean()),
            "case_cosine_mean": float(case_off.mean()),
            "case_cosine_min": float(case_off.min()),
            "case_cosine_max": float(case_off.max()),
            "score_spread": distribution(spread.tolist()),
        }
        with (out_dir / "embedding_stats.json").open("w", encoding="utf-8") as stream:
            json.dump(embedding_stats, stream, indent=2)

    lines = [
        f"synthetic_cases_top1\t{int(synthetic_correct.sum())}\t{len(val_items)}",
        f"synthetic_cases_top3\t{int(synthetic_top3.sum())}\t{len(val_items)}",
        f"synthetic_structure_all_correct\t{structure_correct}\t{len(val_structures)}",
        f"synthetic_negative_threshold_p99\t{threshold:.6f}",
        f"synthetic_negative_threshold_p99_p24\t{threshold_24:.6f}",
        f"real_positive_top1\t{real_ok}\t{len(real_rows)}",
        f"real_positive_top3\t{real_top3}\t{len(real_rows)}",
        f"shape_top1\t{shape_ok}\t{shape_total}",
        f"shape_top3\t{shape_top3}\t{shape_total}",
        f"real_none_false_accept\t{false_accepts}\t{len(none_rows)}",
        f"real_none_false_accept_p24\t{false_accepts_24}\t{len(none_rows)}",
        f"real_none_false_accept_primary\t{false_accepts_24}\t{len(none_rows)}",
        f"primary_threshold_support_size\t24",
        f"primary_threshold\t{threshold_24:.6f}",
        f"real_none_mean_top_score\t{np.mean(none_top) if len(none_top) else 0:.6f}",
        f"real_non_none\t{len(real_rows)}\t(includes shape {shape_total})",
        f"real_other_positives\t{len(real_rows) - shape_total}",
        f"real_none\t{len(none_rows)}",
        f"real_session\t{session_summary}",
        f"real_dedup\t{len(real)} unique rows; {len(real_rows)} non-none; {len(none_rows)} none",
        f"real_split\tno train/test split; evaluation only",
        f"model_arch\t{arch}",
        f"rotation_group\t{rotation_group}",
        f"rotation_pool\t{rotation_pool}",
        f"rotation_topk\t{rotation_topk}",
        f"tuning_data\tsynthetic train/validation structures only",
        f"test_data\treal captures and shape; all real classes unseen by the model",
        f"shape_smoke_test\t{shape_total} samples; not used for tuning",
        f"runtime_seconds\t{time.time() - started:.1f}",
    ]
    if embedding_stats:
        lines.extend([
            f"template_embedding_cosine_mean\t{embedding_stats['template_cosine_mean']:.6f}",
            f"template_embedding_cosine_min\t{embedding_stats['template_cosine_min']:.6f}",
            f"template_embedding_cosine_max\t{embedding_stats['template_cosine_max']:.6f}",
            f"case_embedding_cosine_mean\t{embedding_stats['case_cosine_mean']:.6f}",
            f"score_spread_mean\t{embedding_stats['score_spread']['mean']:.6f}",
        ])
    if rejection_lines:
        lines.extend(rejection_lines)
        (out_dir / "rejection_report.txt").write_text(
            "\n".join(rejection_lines) + "\n", encoding="utf-8")
    (out_dir / "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()









