"""Shared complete-raster input path for the topology matcher.

Both synthetic and real data go through the same preprocessing:

    read raster -> foreground crop -> binary mask -> center pad to a canvas

No resizing, thinning, skeletonization, point sampling, or size branch is
performed. The canvas only adds background padding. `native_*` values are the
decoded file dimensions; `extent` is the foreground-crop extent used by the
feature scalar. They are deliberately separate, because cropping removes
template padding.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SYNTHETIC_DIR = ROOT / "build/topo_synthetic_raster"
REAL_DIR = ROOT / "build/topo_real_clean"
SYMBOL_DIR = ROOT / "src/main/resources/assets/gyromancy/textures/symbol"
CANVAS = 128
MIN_SYNTHETIC_RESOLUTION = 16


@dataclass(frozen=True)
class RasterItem:
    label: str
    structure: str
    path: Path
    template_path: Path | None
    mask: np.ndarray
    template_mask: np.ndarray
    native_width: int
    native_height: int
    extent: int
    template_native_width: int
    template_native_height: int
    template_extent: int


def read_mask(path: Path) -> np.ndarray:
    """Read a bitmap or matrix as a binary foreground mask.

    PNG alpha is honored: a fully transparent background is background even
    when its RGB bytes are black. This matters for the actual symbol assets.
    """
    if path.suffix.lower() == ".txt":
        rows = path.read_text(encoding="utf-8").splitlines()
        height = len(rows)
        width = max((len(row.strip()) for row in rows), default=0)
        mask = np.zeros((height, width), dtype=np.uint8)
        for y, row in enumerate(rows):
            for x, value in enumerate(row.strip()):
                mask[y, x] = 1 if value != "0" else 0
        return mask
    with Image.open(path) as image:
        rgba = np.asarray(image.convert("RGBA"))
        alpha = rgba[..., 3]
        rgb = rgba[..., :3].astype(np.int32)
        luminance = (rgb[..., 0] * 299 + rgb[..., 1] * 587 + rgb[..., 2] * 114) // 1000
        return ((alpha > 0) & (luminance < 128)).astype(np.uint8)


def foreground_crop(mask: np.ndarray) -> np.ndarray:
    ys, xs = np.where(mask > 0)
    if len(xs) == 0:
        return np.zeros((1, 1), dtype=np.uint8)
    return mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def to_canvas(mask: np.ndarray, canvas: int = CANVAS) -> np.ndarray:
    mask = foreground_crop(mask)
    height, width = mask.shape
    if height > canvas or width > canvas:
        raise ValueError(f"raster {width}x{height} exceeds canvas {canvas}")
    result = np.zeros((canvas, canvas), dtype=np.float32)
    top = (canvas - height) // 2
    left = (canvas - width) // 2
    result[top:top + height, left:left + width] = mask.astype(np.float32)
    return result


def prepare(path: Path) -> tuple[np.ndarray, int, int, int]:
    """Return canvas, native width, native height, foreground-crop extent."""
    raw = read_mask(path)
    native_height, native_width = raw.shape
    cropped = foreground_crop(raw)
    extent = max(cropped.shape)
    return to_canvas(cropped), native_width, native_height, extent


def extent_feature(extent: int, canvas: int = CANVAS) -> float:
    """Size scalar for the relation head; derived from foreground extent."""
    return math.log2(max(2, extent)) / math.log2(canvas)


def load_synthetic() -> list[RasterItem]:
    manifest = SYNTHETIC_DIR / "manifest.tsv"
    if not manifest.exists():
        raise FileNotFoundError(
            f"missing {manifest}; run tools/topo_synthetic_generator.py first")
    rows = list(csv.DictReader(manifest.open(encoding="utf-8"), delimiter="\t"))
    rows = [row for row in rows
            if int(row.get("resolution", MIN_SYNTHETIC_RESOLUTION)) >= MIN_SYNTHETIC_RESOLUTION]
    templates = {}
    for row in rows:
        structure = row["structure"]
        if structure in templates:
            continue
        template_path = SYNTHETIC_DIR / row["template"]
        prepared = prepare(template_path)
        templates[structure] = (template_path, *prepared)
    items = []
    for row in rows:
        structure = row["structure"]
        path = SYNTHETIC_DIR / row["path"]
        canvas, native_width, native_height, extent = prepare(path)
        template_path, template_mask, template_w, template_h, template_extent = templates[structure]
        items.append(RasterItem(
            label=structure,
            structure=structure,
            path=path,
            template_path=template_path,
            mask=canvas,
            template_mask=template_mask,
            native_width=native_width,
            native_height=native_height,
            extent=extent,
            template_native_width=template_w,
            template_native_height=template_h,
            template_extent=template_extent,
        ))
    return items


def load_real() -> list[RasterItem]:
    manifest = REAL_DIR / "manifest.tsv"
    if not manifest.exists():
        raise FileNotFoundError(
            f"missing {manifest}; run tools/build_topo_real_manifest.py first")
    rows = list(csv.DictReader(manifest.open(encoding="utf-8"), delimiter="\t"))
    items = []
    for row in rows:
        label = row["label"]
        if label == "none":
            template_path = None
            template_mask = np.zeros((CANVAS, CANVAS), dtype=np.float32)
            template_w = template_h = template_extent = 0
        else:
            if ":" not in label:
                raise ValueError(f"invalid real label without namespace: {label!r}")
            name = label.split(":", 1)[1]
            template_path = SYMBOL_DIR / f"{name}.png"
            if not template_path.exists():
                raise FileNotFoundError(f"missing template for {label!r}: {template_path}")
            template_mask, template_w, template_h, template_extent = prepare(template_path)
        path = REAL_DIR / "captures" / row["file"]
        canvas, native_width, native_height, extent = prepare(path)
        items.append(RasterItem(
            label=label,
            structure=label,
            path=path,
            template_path=template_path,
            mask=canvas,
            template_mask=template_mask,
            native_width=native_width,
            native_height=native_height,
            extent=extent,
            template_native_width=template_w,
            template_native_height=template_h,
            template_extent=template_extent,
        ))
    return items


def split_synthetic(items: list[RasterItem], train_structures: int = 80):
    structures = sorted({item.structure for item in items})
    train = set(structures[:train_structures])
    validation = set(structures[train_structures:])
    return ([item for item in items if item.structure in train],
            [item for item in items if item.structure in validation],
            sorted(train), sorted(validation))


def resolution_feature(resolution: int, canvas: int = CANVAS) -> float:
    """Backward-compatible alias; new code should use extent_feature."""
    return extent_feature(resolution, canvas)
