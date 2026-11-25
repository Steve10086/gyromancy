"""Train the complete-raster template matcher on synthetic structures only.

No point cloud, skeleton, real capture, shape capture, or template-specific
classifier is used. The validation split is by synthetic structure.
"""

from __future__ import annotations

import argparse
import csv
import random
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import torch
import torch.nn.functional as F

from topo_raster_data import (CANVAS, MIN_SYNTHETIC_RESOLUTION, SYNTHETIC_DIR,
                              extent_feature, load_synthetic, split_synthetic)
from topo_raster_model import RasterPairMatcher

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "build/topo_raster_eval"
CHECKPOINT = ROOT / "build/topo_raster.pt"


def stack(items, key: str) -> torch.Tensor:
    return torch.from_numpy(np.stack([getattr(item, key) for item in items])).unsqueeze(1)


def extents(items, key: str) -> torch.Tensor:
    return torch.tensor([[extent_feature(getattr(item, key))] for item in items],
                        dtype=torch.float32)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--steps", type=int, default=1000)
    parser.add_argument("--eval-every", type=int, default=250)
    parser.add_argument("--positive-batch", type=int, default=8)
    parser.add_argument("--negatives", type=int, default=4)
    parser.add_argument("--hard-top", type=int, default=5)
    parser.add_argument("--hard-boost", type=float, default=1.5)
    parser.add_argument("--lr", type=float, default=3e-4)
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    args = parser.parse_args()

    torch.manual_seed(31)
    random.seed(31)
    device = torch.device(args.device)
    items = load_synthetic()
    train_items, val_items, train_structures, val_structures = split_synthetic(items)
    if not train_items or not val_items:
        raise RuntimeError("synthetic structure split is empty")

    by_structure = defaultdict(list)
    templates = {}
    for item in items:
        by_structure[item.structure].append(item)
        templates.setdefault(item.structure, item)
    train_cases = {structure: by_structure[structure] for structure in train_structures}
    val_cases = {structure: by_structure[structure] for structure in val_structures}

    model = RasterPairMatcher().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    hard_weights = defaultdict(lambda: 1.0)
    history = []
    running_loss = 0.0
    running_correct = 0
    running_count = 0

    def positive_batch():
        probes = [random.choice(train_items) for _ in range(args.positive_batch)]
        return probes

    def negative_structures(probes):
        result = []
        for probe in probes:
            candidates = [s for s in train_structures if s != probe.structure]
            weights = [hard_weights[(probe.structure, s)] for s in candidates]
            result.extend(random.choices(candidates, weights=weights, k=args.negatives))
        return result

    def tensor_pair(template_items, case_items):
        return (stack(template_items, "template_mask").to(device),
                extents(template_items, "template_extent").to(device),
                stack(case_items, "mask").to(device),
                extents(case_items, "extent").to(device))

    def validation_metrics():
        model.eval()
        top1 = top3 = total = 0
        with torch.no_grad():
            template_items = [templates[structure] for structure in val_structures]
            for structure in val_structures:
                for case in val_cases[structure][:2]:
                    candidates = tensor_pair(template_items,
                                             [case for _ in template_items])
                    scores = model(*candidates).detach().cpu().tolist()
                    ranked = sorted(zip(scores, val_structures), reverse=True)
                    total += 1
                    top1 += ranked[0][1] == structure
                    top3 += structure in [name for _, name in ranked[:3]]
        model.train()
        return top1, top3, total

    def update_hard_negatives():
        model.eval()
        increased = 0
        template_items = [templates[structure] for structure in train_structures]
        with torch.no_grad():
            for structure in train_structures:
                probes = train_cases[structure][:2]
                aggregate = defaultdict(float)
                for probe in probes:
                    candidates = tensor_pair(template_items,
                                             [probe for _ in template_items])
                    scores = model(*candidates).detach().cpu().tolist()
                    for candidate, score in zip(train_structures, scores):
                        if candidate != structure:
                            aggregate[candidate] += score
                ranked = sorted(
                    ((score / max(1, len(probes)), candidate)
                     for candidate, score in aggregate.items()), reverse=True)
                for _, candidate in ranked[:args.hard_top]:
                    key = (structure, candidate)
                    hard_weights[key] = min(8.0, hard_weights[key] * args.hard_boost)
                    increased += 1
        model.train()
        return increased

    for step in range(args.steps):
        model.train()
        probes = positive_batch()
        negative_names = negative_structures(probes)
        positive_templates = [templates[probe.structure] for probe in probes]
        negative_templates = [templates[name] for name in negative_names]
        positive_cases = probes
        negative_cases = [probe for probe in probes for _ in range(args.negatives)]

        pos_t, pos_te, pos_i, pos_ie = tensor_pair(positive_templates, positive_cases)
        neg_t, neg_te, neg_i, neg_ie = tensor_pair(negative_templates, negative_cases)
        pos_logits = model(pos_t, pos_te, pos_i, pos_ie)
        neg_logits = model(neg_t, neg_te, neg_i, neg_ie)
        loss = F.binary_cross_entropy_with_logits(
            pos_logits, torch.ones_like(pos_logits)) + F.binary_cross_entropy_with_logits(
            neg_logits, torch.zeros_like(neg_logits))
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()

        running_loss += float(loss.detach().cpu())
        running_correct += int((pos_logits > 0).sum()) + int((neg_logits <= 0).sum())
        running_count += pos_logits.numel() + neg_logits.numel()

        if (step + 1) % args.eval_every == 0:
            top1, top3, total = validation_metrics()
            hard_increased = update_hard_negatives()
            row = {
                "step": step + 1,
                "train_loss": running_loss / args.eval_every,
                "train_pair_acc": running_correct / max(1, running_count),
                "val_top1": top1 / max(1, total),
                "val_top3": top3 / max(1, total),
                "val_total": total,
                "hard_negative_increases": hard_increased,
                "negative_ratio": args.negatives,
            }
            history.append(row)
            print("curve", row, flush=True)
            torch.save({
                "model": model.state_dict(),
                "config": vars(args),
                "canvas": CANVAS,
                "train_structures": train_structures,
                "validation_structures": val_structures,
                "synthetic_manifest": str(SYNTHETIC_DIR / "manifest.tsv"),
                "min_synthetic_resolution": MIN_SYNTHETIC_RESOLUTION,
                "train_cases": len(train_items),
                "validation_cases": len(val_items),
                "step": step + 1,
                "history": history,
            }, CHECKPOINT)
            running_loss = 0.0
            running_correct = 0
            running_count = 0

    model.eval()
    OUT.mkdir(parents=True, exist_ok=True)
    curve_tsv = OUT / "curve.tsv"
    curve_png = OUT / "curve.png"
    if history:
        with curve_tsv.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(history[0]), delimiter="\t")
            writer.writeheader()
            writer.writerows(history)
        fig, ax1 = plt.subplots(figsize=(9, 5))
        steps = [row["step"] for row in history]
        ax1.plot(steps, [row["train_loss"] for row in history], label="train loss")
        ax1.set_xlabel("step")
        ax1.set_ylabel("loss")
        ax1.set_title("Raster pair matcher")
        ax2 = ax1.twinx()
        for key in ("val_top1", "val_top3", "train_pair_acc"):
            ax2.plot(steps, [row[key] for row in history], label=key)
        ax2.set_ylabel("accuracy")
        lines = ax1.get_lines() + ax2.get_lines()
        ax1.legend(lines, [line.get_label() for line in lines], loc="best")
        fig.tight_layout()
        fig.savefig(curve_png)
        plt.close(fig)
    torch.save({
        "model": model.state_dict(),
        "config": vars(args),
        "canvas": CANVAS,
        "train_structures": train_structures,
        "validation_structures": val_structures,
        "synthetic_manifest": str(SYNTHETIC_DIR / "manifest.tsv"),
        "min_synthetic_resolution": MIN_SYNTHETIC_RESOLUTION,
        "train_cases": len(train_items),
        "validation_cases": len(val_items),
        "step": args.steps,
        "history": history,
    }, CHECKPOINT)
    print("checkpoint", CHECKPOINT, "curve", curve_tsv, curve_png, flush=True)


if __name__ == "__main__":
    main()
