"""Synthetic-only rejection scores and negative generation for WI-12.

All negatives are generated from approved synthetic masks. No real capture or
shape raster is loaded here.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import torch
import torch.nn as nn
from PIL import Image, ImageDraw

CANVAS = 128
FEATURE_NAMES = (
    "top1", "margin", "mean_top5_gap", "zscore",
    "negative_entropy", "rotation_consistency", "support_size",
)


@dataclass
class MaskItem:
    mask: np.ndarray
    source_structure: str
    kind: str
    source_index: int


def _scribble(rng) -> np.ndarray:
    image = Image.new("L", (CANVAS, CANVAS), 0)
    draw = ImageDraw.Draw(image)
    for _ in range(int(rng.integers(1, 4))):
        points = [(int(rng.integers(8, CANVAS - 8)),
                   int(rng.integers(8, CANVAS - 8)))
                  for _ in range(int(rng.integers(2, 5)))]
        draw.line(points, fill=255, width=2, joint="curve")
    array = np.asarray(image, dtype=np.float32) / 255.0
    array = (array > 0.5).astype(np.float32)
    if array.sum() < 20:
        draw.line([(16, 16), (CANVAS - 16, CANVAS - 16)], fill=255, width=2)
        array = (np.asarray(image, dtype=np.float32) / 255.0 > 0.5).astype(np.float32)
    return array


def _erase(mask: np.ndarray, rng) -> np.ndarray:
    ys, xs = np.where(mask > 0)
    if len(xs) == 0:
        return _scribble(rng)
    original = float(mask.sum())
    for _ in range(16):
        index = int(rng.integers(0, len(xs)))
        center_y = int(ys[index])
        center_x = int(xs[index])
        width = int(rng.integers(8, 25))
        height = int(rng.integers(8, 25))
        left = min(max(0, center_x - width // 2
                       + int(rng.integers(-4, 5))), CANVAS - width)
        top = min(max(0, center_y - height // 2
                      + int(rng.integers(-4, 5))), CANVAS - height)
        result = mask.copy()
        result[top:top + height, left:left + width] = 0
        if result.sum() >= 20 and result.sum() < original:
            return result
    return _dropout(mask, rng)


def _dropout(mask: np.ndarray, rng) -> np.ndarray:
    result = mask.copy()
    ys, xs = np.where(result > 0)
    if len(xs) == 0:
        return _scribble(rng)
    count = max(1, int(0.35 * len(xs)))
    selected = rng.choice(len(xs), size=count, replace=False)
    for index in selected:
        y = int(ys[index])
        x = int(xs[index])
        result[max(0, y - 2):min(CANVAS, y + 3),
               max(0, x - 2):min(CANVAS, x + 3)] = 0
    if result.sum() < 20:
        return _scribble(rng)
    return result


def _partial(mask: np.ndarray, rng) -> np.ndarray:
    ys, xs = np.where(mask > 0)
    if len(xs) == 0:
        return _scribble(rng)
    index = int(rng.integers(0, len(xs)))
    center_y, center_x = int(ys[index]), int(xs[index])
    angle = float(rng.uniform(0.0, 2.0 * np.pi))
    normal_x, normal_y = math.cos(angle), math.sin(angle)
    yy, xx = np.mgrid[0:CANVAS, 0:CANVAS]
    keep = (xx - center_x) * normal_x + (yy - center_y) * normal_y <= 0
    result = mask * keep
    if result.sum() < 20:
        return _dropout(mask, rng)
    return result.astype(np.float32)


def _extra_strokes(mask: np.ndarray, rng) -> np.ndarray:
    image = Image.fromarray((mask * 255).astype(np.uint8))
    draw = ImageDraw.Draw(image)
    for _ in range(int(rng.integers(1, 3))):
        points = [(int(rng.integers(4, CANVAS - 4)),
                   int(rng.integers(4, CANVAS - 4)))
                  for _ in range(2)]
        draw.line(points, fill=255, width=2)
    array = (np.asarray(image, dtype=np.float32) / 255.0 > 0.5).astype(np.float32)
    if array.sum() < 20:
        return _scribble(rng)
    return array


def _tiny_noise(rng) -> np.ndarray:
    result = np.zeros((CANVAS, CANVAS), dtype=np.float32)
    for _ in range(int(rng.integers(1, 13))):
        result[int(rng.integers(0, CANVAS)), int(rng.integers(0, CANVAS))] = 1.0
    return result


def _shift(mask: np.ndarray, dx: int, dy: int) -> np.ndarray:
    result = np.zeros_like(mask)
    source_x0 = max(0, -dx)
    source_x1 = min(CANVAS, CANVAS - dx)
    source_y0 = max(0, -dy)
    source_y1 = min(CANVAS, CANVAS - dy)
    target_x0 = max(0, dx)
    target_x1 = target_x0 + (source_x1 - source_x0)
    target_y0 = max(0, dy)
    target_y1 = target_y0 + (source_y1 - source_y0)
    if source_x1 > source_x0 and source_y1 > source_y0:
        result[target_y0:target_y1, target_x0:target_x1] = \
            mask[source_y0:source_y1, source_x0:source_x1]
    return result


def _random_primitives(rng) -> np.ndarray:
    image = Image.new("L", (CANVAS, CANVAS), 0)
    draw = ImageDraw.Draw(image)
    for _ in range(int(rng.integers(2, 6))):
        kind = int(rng.integers(0, 3))
        center_x = int(rng.integers(16, CANVAS - 16))
        center_y = int(rng.integers(16, CANVAS - 16))
        size = int(rng.integers(8, 40))
        radius = max(4, size // 2)
        if kind == 0:
            other_x = min(CANVAS - 1, max(0, center_x + int(rng.integers(-40, 41))))
            other_y = min(CANVAS - 1, max(0, center_y + int(rng.integers(-40, 41))))
            draw.line([(center_x, center_y), (other_x, other_y)],
                      fill=255, width=2)
        elif kind == 1:
            draw.ellipse([center_x - radius, center_y - radius,
                          center_x + radius, center_y + radius],
                         outline=255, width=2)
        else:
            draw.rectangle([center_x - radius, center_y - radius,
                            center_x + radius, center_y + radius],
                           outline=255, width=2)
    array = (np.asarray(image, dtype=np.float32) / 255.0 > 0.5).astype(np.float32)
    if array.sum() < 20:
        return _scribble(rng)
    return array


def _overlay(mask: np.ndarray, other: np.ndarray, rng) -> np.ndarray:
    dx = int(rng.integers(-12, 13))
    dy = int(rng.integers(-12, 13))
    result = np.maximum(mask, _shift(other, dx, dy))
    if result.sum() < 20:
        return _scribble(rng)
    return result


def generate_negatives(items, per_item: int = 8, seed: int = 23100, mix=None):
    """Generate deterministic synthetic none-like canvases from item masks."""
    rng = np.random.default_rng(seed)
    by_structure = {}
    for index, item in enumerate(items):
        by_structure.setdefault(item.structure, []).append(index)
    structures = sorted(by_structure)
    kinds = tuple(mix) if mix else (
        "scribble", "scribble", "scribble", "primitives",
        "primitives", "erase", "dropout", "overlay")
    negatives = []
    for index, item in enumerate(items):
        mask = item.mask.astype(np.float32)
        for offset in range(per_item):
            kind = kinds[(offset + index) % len(kinds)]
            if kind == "erase":
                result = _erase(mask, rng)
            elif kind == "dropout":
                result = _dropout(mask, rng)
            elif kind == "overlay":
                other_structures = [s for s in structures if s != item.structure]
                if not other_structures:
                    result = _scribble(rng)
                else:
                    other_structure = other_structures[
                        int(rng.integers(0, len(other_structures)))]
                    other_index = by_structure[other_structure][
                        int(rng.integers(0, len(by_structure[other_structure])))]
                    result = _overlay(
                        mask, items[other_index].mask.astype(np.float32), rng)
            elif kind == "primitives":
                result = _random_primitives(rng)
            elif kind == "partial":
                result = _partial(mask, rng)
            elif kind == "extra_strokes":
                result = _extra_strokes(mask, rng)
            elif kind == "tiny_noise":
                result = _tiny_noise(rng)
            else:
                result = _scribble(rng)
            negatives.append(MaskItem(
                mask=result, source_structure=item.structure,
                kind=kind, source_index=index))
    return negatives


def score_features(scores: torch.Tensor, case_embeddings: torch.Tensor,
                   template_embeddings: torch.Tensor,
                   logit_scale: float, topk: int) -> dict[str, torch.Tensor]:
    """Compute the six label-free rejection features from a score matrix."""
    count, templates = scores.shape
    ordered, order = scores.sort(dim=1, descending=True)
    top1 = ordered[:, 0]
    second = ordered[:, 1] if templates > 1 else torch.zeros_like(top1)
    margin = top1 - second
    top5_count = min(5, templates)
    mean_top5 = ordered[:, :top5_count].mean(dim=1)
    mean_top5_gap = top1 - mean_top5
    mean_all = scores.mean(dim=1)
    std_all = scores.std(dim=1, unbiased=False).clamp(min=1e-6)
    zscore = (top1 - mean_all) / std_all
    probabilities = torch.softmax(scores * float(logit_scale), dim=1)
    negative_entropy = (probabilities
                        * torch.log(probabilities.clamp(min=1e-12))).sum(dim=1)
    top_index = order[:, 0]
    top_template = template_embeddings[top_index]
    similarities = torch.einsum(
        "nkd,nld->nkl", case_embeddings, top_template)
    if similarities.shape[1] > 1:
        flat = similarities.reshape(count, -1)
        topk_count = min(int(topk), flat.shape[1])
        topk_mean = flat.topk(topk_count, dim=-1).values.mean(dim=-1)
        rotation_consistency = topk_mean - flat.mean(dim=1)
    else:
        rotation_consistency = torch.zeros_like(top1)
    return {
        "top1": top1,
        "margin": margin,
        "mean_top5_gap": mean_top5_gap,
        "zscore": zscore,
        "negative_entropy": negative_entropy,
        "rotation_consistency": rotation_consistency,
    }


def feature_matrix(features: dict[str, torch.Tensor],
                   support_size: int) -> torch.Tensor:
    columns = [features[name] for name in FEATURE_NAMES[:-1]]
    size_feature = torch.full_like(columns[0], float(np.log2(max(2, support_size))
                                                     / np.log2(80)))
    return torch.stack(columns + [size_feature], dim=1)


class RejectionHead(nn.Module):
    def __init__(self, input_dim: int = len(FEATURE_NAMES), hidden: int = 32):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(input_dim, hidden),
            nn.SiLU(inplace=True),
            nn.Linear(hidden, hidden // 2),
            nn.SiLU(inplace=True),
            nn.Linear(hidden // 2, 1),
        )

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        return self.net(features).squeeze(-1)




