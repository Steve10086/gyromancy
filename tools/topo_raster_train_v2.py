"""Train the WI-11 complete-raster metric matcher on synthetic structures only.

The objective is softmax cross-entropy over all training template embeddings
(or, as a controlled ablation, the old symmetric pair BCE). Template and case
always share one encoder. Validation is structure-held-out synthetic only; real
captures and `shape` are never loaded here.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import torch
import torch.nn.functional as F
from torchvision.transforms.functional import gaussian_blur

from topo_raster_data import (CANVAS, MIN_SYNTHETIC_RESOLUTION, SYNTHETIC_DIR,
                              load_synthetic, split_synthetic)
from topo_merged_data import DEFAULT_SPLIT, load_merged, split_merged
from topo_raster_meta import load_synthetic_metadata, relative_path
from topo_raster_model_v2 import (RasterMetricMatcher, affine_transform,
                                  rotation_group_scores, support_centered)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CHECKPOINT = ROOT / "build/topo_raster_v2.pt"
DEFAULT_RUN_DIR = ROOT / "build/topo_round2"


def stack(items, key: str) -> torch.Tensor:
    return torch.from_numpy(np.stack([getattr(item, key) for item in items])).unsqueeze(1)


def build_labels(items, structures):
    index = {structure: position for position, structure in enumerate(structures)}
    return torch.tensor([index[item.structure] for item in items], dtype=torch.long)


def percentile(values, fraction):
    if not values:
        return 0.0
    values = sorted(values)
    index = min(len(values) - 1, max(0, int(round(fraction * (len(values) - 1)))))
    return values[index]


class BatchAugmenter:
    def __init__(self, args):
        self.rotation = args.rotation_aug
        self.scale_min = args.scale_aug_min
        self.scale_max = args.scale_aug_max
        self.shift = args.shift_aug
        self.thickness = args.thickness_aug
        self.blur = args.blur_aug
        self.canvas = CANVAS

    def __call__(self, raster):
        batch = raster.shape[0]
        device = raster.device
        if self.rotation > 0:
            degrees = torch.empty(batch, device=device).uniform_(
                -self.rotation, self.rotation)
        else:
            degrees = torch.zeros(batch, device=device)
        log_min = math.log(max(1e-3, self.scale_min))
        log_max = math.log(max(1e-3, self.scale_max))
        scales = torch.exp(torch.empty(batch, device=device).uniform_(log_min, log_max))
        shift = torch.empty(batch, 2, device=device).uniform_(-1.0, 1.0)
        shift = shift * (self.shift / (self.canvas / 2.0))
        out = affine_transform(raster, degrees, scales, shift)
        if self.thickness > 0:
            thick = F.max_pool2d(out, 3, stride=1, padding=1)
            thin = -F.max_pool2d(-out, 3, stride=1, padding=1)
            operation = torch.randint(0, 3, (batch, 1, 1, 1), device=device)
            selected = torch.where(operation == 1, thick,
                                   torch.where(operation == 2, thin, out))
            use = torch.rand(batch, 1, 1, 1, device=device) < self.thickness
            out = torch.where(use, selected, out)
        if self.blur > 0:
            blurred = gaussian_blur(out, kernel_size=3, sigma=0.7)
            use = torch.rand(batch, 1, 1, 1, device=device) < self.blur
            out = torch.where(use, blurred, out)
        return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--steps", type=int, default=3000)
    parser.add_argument("--eval-every", type=int, default=200)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--warmup", type=int, default=100)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument("--dim", type=int, default=128)
    parser.add_argument("--widths", default="64,128,192,256")
    parser.add_argument("--blocks", default="2,2,2,2")
    parser.add_argument("--single-scale", action="store_true")
    parser.add_argument("--stem-level", action="store_true")
    parser.add_argument("--objective", choices=("ce", "bce"), default="ce")
    parser.add_argument("--negatives", type=int, default=4)
    parser.add_argument("--rotation-aug", type=float, default=180.0,
                        help="uniform rotation augmentation range in degrees")
    parser.add_argument("--scale-aug-min", type=float, default=0.65)
    parser.add_argument("--scale-aug-max", type=float, default=1.55)
    parser.add_argument("--shift-aug", type=float, default=4.0,
                        help="translation augmentation in canvas pixels")
    parser.add_argument("--thickness-aug", type=float, default=0.5)
    parser.add_argument("--blur-aug", type=float, default=0.3)
    parser.add_argument("--template-aug", action="store_true")
    parser.add_argument("--no-centering", action="store_true")
    parser.add_argument("--rotation-group", type=int, default=8)
    parser.add_argument("--step-selection",
                        choices=("legacy", "top1_earliest",
                                 "gate_struct_top1_earliest"),
                        default="legacy",
                        help="legacy ranks top1/top3/struct/fixed-train; "
                             "top1_earliest is the WI-11 rule; "
                             "gate_struct_top1_earliest is the WI-12 gate-aware rule")
    parser.add_argument("--init-checkpoint", default=None,
                        help="initialize weights from an existing v2 checkpoint")
    parser.add_argument("--dataset", choices=("synthetic", "merged"),
                        default="synthetic")
    parser.add_argument("--split-json", default=None)
    parser.add_argument("--template-chunk", type=int, default=0,
                        help="chunk template encoding; 0 disables")
    parser.add_argument("--seed", type=int, default=31)
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    parser.add_argument("--checkpoint", default=str(DEFAULT_CHECKPOINT))
    parser.add_argument("--run-dir", default=str(DEFAULT_RUN_DIR))
    parser.add_argument("--tag", default="final")
    args = parser.parse_args()

    started = time.time()
    torch.manual_seed(args.seed)
    torch.cuda.manual_seed_all(args.seed)
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False
    device = torch.device(args.device)
    if device.type == "cuda":
        free, total = torch.cuda.mem_get_info()
        print(f"gpu_start free_mb={free / 1024**2:.1f} "
              f"total_mb={total / 1024**2:.1f}", flush=True)
        torch.cuda.reset_peak_memory_stats()
    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    if args.dataset == "merged":
        items = load_merged()
        split_path = args.split_json or DEFAULT_SPLIT
        train_items, val_items, train_structures, val_structures = \
            split_merged(items, split_path)
        val_rotations = np.array([item.nominal_rotation for item in val_items])
        val_resolutions = np.array([item.resolution for item in val_items])
    else:
        items = load_synthetic()
        train_items, val_items, train_structures, val_structures = \
            split_synthetic(items)
        metadata = load_synthetic_metadata()
        for item in val_items:
            relative_path(item)
            if relative_path(item) not in metadata:
                raise KeyError(f"missing manifest row for {item.path}")
        val_rotations = np.array([
            float(metadata[relative_path(item)]["rotation"])
            for item in val_items])
        val_resolutions = np.array([
            int(metadata[relative_path(item)]["resolution"])
            for item in val_items])
    if not train_items or not val_items:
        raise RuntimeError("structure split is empty")

    by_structure = defaultdict(list)
    templates = {}
    for item in items:
        by_structure[item.structure].append(item)
        templates.setdefault(item.structure, item)
    train_masks = stack(train_items, "mask").to(device)
    val_masks = stack(val_items, "mask").to(device)
    train_template_masks = stack([templates[s] for s in train_structures],
                                 "template_mask").to(device)
    val_template_masks = stack([templates[s] for s in val_structures],
                               "template_mask").to(device)
    train_labels = build_labels(train_items, train_structures).to(device)
    val_labels = build_labels(val_items, val_structures)
    val_structures_array = np.array([item.structure for item in val_items])

    widths = tuple(int(value) for value in args.widths.split(","))
    blocks = tuple(int(value) for value in args.blocks.split(","))
    model = RasterMetricMatcher(dim=args.dim, widths=widths, blocks=blocks,
                                multi_scale=not args.single_scale,
                                stem_level=args.stem_level).to(device)
    if args.init_checkpoint:
        initial = torch.load(ROOT / args.init_checkpoint, map_location=device)
        if initial.get("arch") != RasterMetricMatcher.arch:
            raise ValueError("init checkpoint is not a raster_metric_v2 checkpoint")
        missing, unexpected = model.load_state_dict(initial["model"], strict=False)
        print(f"initialized from {args.init_checkpoint}; missing={len(missing)} "
              f"unexpected={len(unexpected)}", flush=True)
    def encode_templates(masks):
        chunk = args.template_chunk
        if chunk and masks.shape[0] > chunk:
            return torch.cat([
                model.encode(masks[start:start + chunk])
                for start in range(0, masks.shape[0], chunk)], dim=0)
        return model.encode(masks)

    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr,
                                  weight_decay=args.weight_decay)
    augmenter = BatchAugmenter(args)

    def lr_lambda(step):
        if step < args.warmup:
            return step / max(1, args.warmup)
        progress = (step - args.warmup) / max(1, args.steps - args.warmup)
        return 0.5 * (1.0 + math.cos(math.pi * min(1.0, progress)))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda)

    fixed_train = torch.randperm(train_masks.shape[0], device=device)[:256]
    fixed_train_masks = train_masks[fixed_train]
    fixed_train_labels = train_labels[fixed_train]

    def normalize_scores(case_raw, template_raw, reference):
        if args.no_centering:
            return F.normalize(case_raw, dim=-1), F.normalize(template_raw, dim=-1)
        return (support_centered(case_raw, reference),
                support_centered(template_raw, reference))

    def evaluate(step):
        model.eval()
        with torch.no_grad():
            case_raw = model.rotation_encode(val_masks, args.rotation_group)
            template_raw = model.rotation_encode(
                val_template_masks, args.rotation_group)
            reference = template_raw.mean(dim=(0, 1), keepdim=True)
            case_embeddings, template_embeddings = normalize_scores(
                case_raw, template_raw, reference)
            scores = rotation_group_scores(case_embeddings, template_embeddings)
            order = scores.argsort(dim=1, descending=True)
            labels = val_labels.to(scores.device)
            top1 = (order[:, 0] == labels).float().mean().item()
            top3 = (order[:, :3] == labels[:, None]).any(dim=1).float().mean().item()
            correct = (order[:, 0] == labels).cpu().numpy()
            structure_correct = 0
            for structure in val_structures:
                mask = val_structures_array == structure
                structure_correct += int(correct[mask].all())
            spread = (scores.max(dim=1).values - scores.min(dim=1).values)
            negative = scores.masked_fill(
                torch.arange(len(val_structures), device=scores.device)[None, :]
                == labels[:, None], -1e4)
            negative_max = negative.max(dim=1).values
            threshold = percentile(negative_max.cpu().tolist(), 0.99)
            template_raw0 = model.encode(val_template_masks)
            reference0 = template_raw0.mean(dim=0, keepdim=True)
            template_cosine, _ = normalize_scores(template_raw0, template_raw0,
                                                  reference0)
            grams = template_cosine @ template_cosine.T
            off = grams[~torch.eye(len(val_structures), dtype=torch.bool,
                                   device=grams.device)]
            case_raw0 = model.encode(val_masks)
            case_cosine, _ = normalize_scores(case_raw0, template_raw0,
                                              reference0)
            case_gram = case_cosine @ case_cosine.T
            case_off = case_gram[~torch.eye(len(val_items), dtype=torch.bool,
                                            device=case_gram.device)]
            per_rotation = {}
            for angle in sorted(set(val_rotations.tolist())):
                mask = val_rotations == angle
                per_rotation[str(angle)] = float(correct[mask].mean())
            per_resolution = {}
            for resolution in sorted(set(val_resolutions.tolist())):
                mask = val_resolutions == resolution
                per_resolution[str(resolution)] = float(correct[mask].mean())
            train_case_raw = model.encode(fixed_train_masks)
            train_template_raw = encode_templates(train_template_masks)
            train_reference = train_template_raw.mean(dim=0, keepdim=True)
            train_cases, train_templates = normalize_scores(
                train_case_raw, train_template_raw, train_reference)
            train_scores = train_cases @ train_templates.T
            train_top1 = (train_scores.argmax(dim=1) == fixed_train_labels).float().mean().item()
        model.train()
        return {
            "step": step,
            "val_top1": top1,
            "val_top3": top3,
            "val_structure_all": structure_correct / len(val_structures),
            "val_structures_all": structure_correct,
            "score_spread_mean": float(spread.mean().item()),
            "score_spread_median": float(spread.median().item()),
            "negative_p99": float(threshold),
            "template_cosine_mean": float(off.mean().item()),
            "template_cosine_min": float(off.min().item()),
            "template_cosine_max": float(off.max().item()),
            "case_cosine_mean": float(case_off.mean().item()),
            "train_top1_fixed": train_top1,
            "per_rotation": per_rotation,
            "per_resolution": per_resolution,
        }

    history = []
    best = None
    best_key = None
    best_struct = None
    best_struct_count = -1
    running_loss = 0.0
    running_correct = 0
    running_count = 0
    for step in range(args.steps):
        model.train()
        indices = torch.randint(0, train_masks.shape[0], (args.batch_size,),
                                device=device)
        cases = augmenter(train_masks[indices])
        if args.template_aug:
            template_batch = augmenter(train_template_masks)
        else:
            template_batch = train_template_masks
        case_raw = model.encode(cases)
        template_raw = encode_templates(template_batch)
        reference = template_raw.mean(dim=0, keepdim=True)
        case_embeddings, template_embeddings = normalize_scores(
            case_raw, template_raw, reference)
        scale = model.logit_scale.exp().clamp(max=100.0)
        targets = train_labels[indices]
        if args.objective == "ce":
            logits = case_embeddings @ template_embeddings.T * scale
            loss = F.cross_entropy(logits, targets)
            correct = (logits.argmax(dim=1) == targets).sum().item()
            count = targets.numel()
        else:
            positive = (case_embeddings * template_embeddings[targets]).sum(dim=1) * scale
            negative_index = torch.randint(
                0, template_embeddings.shape[0],
                (targets.numel(), args.negatives), device=device)
            same = negative_index == targets[:, None]
            negative_index = torch.where(
                same, (negative_index + 1) % template_embeddings.shape[0],
                negative_index)
            negative = torch.einsum(
                "bd,bnd->bn", case_embeddings,
                template_embeddings[negative_index]) * scale
            loss = (F.binary_cross_entropy_with_logits(
                        positive, torch.ones_like(positive))
                    + F.binary_cross_entropy_with_logits(
                        negative, torch.zeros_like(negative)))
            correct = int((positive > 0).sum()) + int((negative <= 0).sum())
            count = positive.numel() + negative.numel()
        optimizer.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
        optimizer.step()
        scheduler.step()
        with torch.no_grad():
            model.logit_scale.clamp_(max=math.log(100.0))
        running_loss += float(loss.detach().cpu())
        running_correct += correct
        running_count += count

        if (step + 1) % args.eval_every == 0 or step + 1 == args.steps:
            metrics = evaluate(step + 1)
            metrics["train_loss"] = running_loss / args.eval_every
            metrics["train_metric"] = running_correct / max(1, running_count)
            metrics["lr"] = scheduler.get_last_lr()[0]
            history.append(metrics)
            print("curve", json.dumps(metrics), flush=True)
            if args.step_selection == "top1_earliest":
                key = (metrics["val_top1"], -metrics["step"])
            elif args.step_selection == "gate_struct_top1_earliest":
                key = (metrics["val_structure_all"], metrics["val_top1"],
                       -metrics["step"])
            else:
                key = (metrics["val_top1"], metrics["val_top3"],
                       metrics["val_structure_all"], metrics["train_top1_fixed"])
            checkpoint = {
                "arch": RasterMetricMatcher.arch,
                "model": {name: tensor.detach().cpu().clone()
                          for name, tensor in model.state_dict().items()},
                "config": vars(args),
                "canvas": CANVAS,
                "train_structures": train_structures,
                "validation_structures": val_structures,
                "synthetic_manifest": str(SYNTHETIC_DIR / "manifest.tsv"),
                "min_synthetic_resolution": MIN_SYNTHETIC_RESOLUTION,
                "train_cases": len(train_items),
                "validation_cases": len(val_items),
                "step": step + 1,
                "rotation_group": args.rotation_group,
                "seed": args.seed,
                "history": history,
                "metrics": metrics,
            }
            torch.save(checkpoint, run_dir / f"{args.tag}_last.pt")
            torch.save(checkpoint, run_dir / f"{args.tag}_step{step + 1}.pt")
            if best_key is None or key > best_key:
                best_key = key
                best = checkpoint
                torch.save(checkpoint, run_dir / f"{args.tag}_best.pt")
                torch.save(checkpoint, Path(args.checkpoint))
            if metrics["val_structures_all"] >= best_struct_count:
                best_struct_count = metrics["val_structures_all"]
                best_struct = checkpoint
                torch.save(checkpoint, run_dir / f"{args.tag}_best_struct.pt")
            running_loss = 0.0
            running_correct = 0
            running_count = 0

    if best is None:
        raise RuntimeError("no checkpoint was saved")
    model.load_state_dict(best["model"])
    final_metrics = evaluate(best["step"])
    final_metrics["train_loss"] = history[-1]["train_loss"]
    final_metrics["train_metric"] = history[-1]["train_metric"]
    final_metrics["lr"] = history[-1]["lr"]
    history.append({**final_metrics, "final_recheck": True})

    with (run_dir / f"{args.tag}_curve.tsv").open("w", encoding="utf-8", newline="") as stream:
        fields = ["step", "train_loss", "train_metric", "lr", "val_top1", "val_top3",
                  "val_structure_all", "val_structures_all", "score_spread_mean",
                  "score_spread_median", "negative_p99", "template_cosine_mean",
                  "template_cosine_min", "template_cosine_max", "case_cosine_mean",
                  "train_top1_fixed"]
        writer = csv.DictWriter(stream, fieldnames=fields, delimiter="\t",
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(history)
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.5))
    steps = [row["step"] for row in history]
    axes[0].plot(steps, [row["train_loss"] for row in history], label="train loss")
    axes[0].plot(steps, [row["train_top1_fixed"] for row in history],
                 label="train top1 (fixed)")
    axes[0].plot(steps, [row["val_top1"] for row in history], label="val top1")
    axes[0].plot(steps, [row["val_top3"] for row in history], label="val top3")
    axes[0].set_xlabel("step")
    axes[0].set_title("WI-11 metric matcher")
    axes[0].legend()
    axes[1].plot(steps, [row["template_cosine_mean"] for row in history],
                 label="template cosine mean")
    axes[1].plot(steps, [row["score_spread_mean"] for row in history],
                 label="score spread mean")
    axes[1].plot(steps, [row["negative_p99"] for row in history],
                 label="negative p99")
    axes[1].set_xlabel("step")
    axes[1].legend()
    fig.tight_layout()
    fig.savefig(run_dir / f"{args.tag}_curve.png")
    plt.close(fig)

    peak_gpu_mb = (torch.cuda.max_memory_allocated() / 1024**2
                   if device.type == "cuda" else 0.0)
    peak_gpu_reserved_mb = (torch.cuda.max_memory_reserved() / 1024**2
                            if device.type == "cuda" else 0.0)
    final = {
        "tag": args.tag,
        "checkpoint": str(Path(args.checkpoint)),
        "seed": args.seed,
        "config": vars(args),
        "train_structures": train_structures,
        "validation_structures": val_structures,
        "best_step": best["step"],
        "best_metrics": best["metrics"],
        "final_metrics": final_metrics,
        "history": history,
        "runtime_seconds": time.time() - started,
        "peak_gpu_mb": peak_gpu_mb,
        "peak_gpu_reserved_mb": peak_gpu_reserved_mb,
        "command": " ".join(sys.argv),
    }
    (run_dir / f"{args.tag}_result.json").write_text(
        json.dumps(final, indent=2), encoding="utf-8")
    report = [
        f"tag\t{args.tag}",
        f"best_step\t{best['step']}",
        f"val_top1\t{best['metrics']['val_top1']:.6f}",
        f"val_top3\t{best['metrics']['val_top3']:.6f}",
        f"val_structure_all\t{best['metrics']['val_structures_all']}/"
        f"{len(val_structures)}",
        f"rotation_group\t{args.rotation_group}",
        f"runtime_seconds\t{time.time() - started:.1f}",
        f"peak_gpu_mb\t{peak_gpu_mb:.1f}",
        f"peak_gpu_reserved_mb\t{peak_gpu_reserved_mb:.1f}",
        f"checkpoint\t{args.checkpoint}",
        f"command\t{' '.join(sys.argv)}",
    ]
    (run_dir / f"{args.tag}_report.txt").write_text(
        "\n".join(report) + "\n", encoding="utf-8")
    print("\n".join(report), flush=True)


if __name__ == "__main__":
    main()




