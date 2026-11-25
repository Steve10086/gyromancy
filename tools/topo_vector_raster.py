#!/usr/bin/env python3
"""Scale-consistent vector-to-raster conversion for synthetic topology data.

The vector paths and the case-angle logic are unchanged from the approved
generators. Only the raster conversion changes:

* the 32 px reference keeps the approved 2 px stroke (2/32 of the canvas);
* other resolutions use width ``max(resolution * 2/32, 1.0)`` px, because a
  sub-pixel stroke cannot stay 8-connected. The 8/12 px floor is one pixel, not
  a fixed two-pixel stroke;
* method A renders an 8x supersampled anti-aliased vector master and applies
  area downsampling plus a coverage threshold, with round caps on open strokes;
* method B is the direct coverage/distance-field comparison candidate.

No geometry, case deformation, rotation, or seed logic lives here.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from topo_synthetic_generator import fit_paths

REFERENCE_RESOLUTION = 32
REFERENCE_WIDTH = 2.0
SUPERSAMPLE = 8
COVERAGE_THRESHOLD = 0.5
MIN_EFFECTIVE_WIDTH_PX = 1.0
MARGIN = 2


@dataclass(frozen=True)
class RenderResult:
    mask: np.ndarray
    coverage: np.ndarray | None
    width_px: float
    method: str
    reference: bool


def effective_stroke_width(resolution: int) -> float:
    return max(resolution * (REFERENCE_WIDTH / REFERENCE_RESOLUTION),
               MIN_EFFECTIVE_WIDTH_PX)


def fit_margin(resolution: int) -> int:
    width_px = max(resolution * (REFERENCE_WIDTH / REFERENCE_RESOLUTION),
                   MIN_EFFECTIVE_WIDTH_PX)
    return max(MARGIN, int(math.ceil(width_px / 2.0)) + 1)


def _fitted(paths, angle: float, resolution: int):
    return fit_paths(paths, angle, resolution, fit_margin(resolution))


def _draw_reference(fitted, resolution: int) -> np.ndarray:
    image = Image.new("L", (resolution, resolution), 255)
    draw = ImageDraw.Draw(image)
    for stroke in fitted:
        pixels = [(round(x), round(y)) for x, y in stroke]
        if len(pixels) >= 2:
            draw.line(pixels, fill=0, width=int(REFERENCE_WIDTH), joint="curve")
    return np.asarray(image).copy()


def _render_master(fitted, resolution: int, supersample: int,
                   threshold: float, width_px: float) -> tuple[np.ndarray, np.ndarray]:
    master = resolution * supersample
    scaled = [[(x * supersample, y * supersample) for x, y in stroke]
              for stroke in fitted]
    master_width = max(1, int(round(width_px * supersample)))
    image = Image.new("L", (master, master), 0)
    draw = ImageDraw.Draw(image)
    for stroke in scaled:
        pixels = [(round(x), round(y)) for x, y in stroke]
        if len(pixels) < 2:
            continue
        draw.line(pixels, fill=255, width=master_width, joint="curve")
        if pixels[0] != pixels[-1]:
            radius = master_width / 2.0
            for x, y in (pixels[0], pixels[-1]):
                draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                             fill=255)
    master_array = np.asarray(image, dtype=np.float32) / 255.0
    coverage = master_array.reshape(
        resolution, supersample, resolution, supersample).mean(axis=(1, 3))
    return (coverage >= threshold), coverage


def render_method_a(paths, angle: float, resolution: int, *,
                    supersample: int = SUPERSAMPLE,
                    threshold: float = COVERAGE_THRESHOLD,
                    min_width: float = MIN_EFFECTIVE_WIDTH_PX,
                    reference_stage: bool = True) -> RenderResult:
    fitted = _fitted(paths, angle, resolution)
    width_px = max(resolution * (REFERENCE_WIDTH / REFERENCE_RESOLUTION),
                   min_width)
    if reference_stage and resolution == REFERENCE_RESOLUTION:
        mask = _draw_reference(fitted, resolution)
        return RenderResult(mask, None, REFERENCE_WIDTH, "A", True)
    coverage, cov = _render_master(fitted, resolution, supersample,
                                   threshold, width_px)
    return RenderResult(np.where(coverage, 0, 255).astype(np.uint8), cov,
                        width_px, "A", False)


def _segment_distance(x: float, y: float, ax: float, ay: float,
                      bx: float, by: float) -> float:
    vx, vy = bx - ax, by - ay
    wx, wy = x - ax, y - ay
    denominator = vx * vx + vy * vy
    if denominator == 0.0:
        return math.hypot(wx, wy)
    t = max(0.0, min(1.0, (wx * vx + wy * vy) / denominator))
    return math.hypot(x - (ax + t * vx), y - (ay + t * vy))


def render_method_b(paths, angle: float, resolution: int, *,
                    threshold: float = COVERAGE_THRESHOLD,
                    min_width: float = MIN_EFFECTIVE_WIDTH_PX,
                    reference_stage: bool = True) -> RenderResult:
    fitted = _fitted(paths, angle, resolution)
    width_px = max(resolution * (REFERENCE_WIDTH / REFERENCE_RESOLUTION),
                   min_width)
    if reference_stage and resolution == REFERENCE_RESOLUTION:
        mask = _draw_reference(fitted, resolution)
        return RenderResult(mask, None, REFERENCE_WIDTH, "B", True)
    radius = width_px / 2.0
    segments = []
    for stroke in fitted:
        for first, second in zip(stroke, stroke[1:]):
            segments.append((first[0], first[1], second[0], second[1]))
    coverage = np.zeros((resolution, resolution), dtype=np.float32)
    for y in range(resolution):
        for x in range(resolution):
            distance = min(
                _segment_distance(x + 0.5, y + 0.5, *segment)
                for segment in segments)
            coverage[y, x] = max(0.0, min(1.0, radius + 0.5 - distance))
    return RenderResult(np.where(coverage >= threshold, 0, 255).astype(np.uint8),
                        coverage, width_px, "B", False)


def connected_components(mask: np.ndarray) -> int:
    _, count = ndimage.label(mask < 128,
                             structure=np.ones((3, 3), dtype=np.uint8))
    return int(count)


def region_counts(mask: np.ndarray) -> tuple[int, int]:
    """Return (black regions, white regions) at raster connectivity.

    Black uses 8-connectivity. White uses 4-connectivity so diagonal gaps are
    not silently joined; the outer white background is counted as one region.
    """
    foreground = mask < 128
    _, black = ndimage.label(
        foreground, structure=np.ones((3, 3), dtype=np.uint8))
    cross = np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=np.uint8)
    _, white = ndimage.label(~foreground, structure=cross)
    return int(black), int(white)


def border_pixels(mask: np.ndarray) -> int:
    foreground = mask < 128
    return int(foreground[0].sum() + foreground[-1].sum()
               + foreground[:, 0].sum() + foreground[:, -1].sum())


def crop_foreground(mask: np.ndarray) -> np.ndarray:
    foreground = mask < 128
    ys, xs = np.where(foreground)
    if not len(xs):
        return mask
    return mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def render_reference_fitted(fitted, resolution: int = REFERENCE_RESOLUTION) -> np.ndarray:
    return _draw_reference(fitted, resolution)


def render_case(paths, angle: float, resolution: int, *,
                method: str = "A", crop: bool = True,
                reference_stage: bool = True) -> tuple[np.ndarray, dict]:
    renderer = render_method_a if method == "A" else render_method_b
    result = renderer(paths, angle, resolution,
                      reference_stage=reference_stage)
    image = result.mask
    components = connected_components(image)
    borders = border_pixels(image)
    uncropped_shape = image.shape
    if crop:
        image = crop_foreground(image)
    return image, {
        "width": result.width_px,
        "method": result.method,
        "reference": result.reference,
        "connected": components == 1,
        "components": components,
        "border_pixels": borders,
        "uncropped": uncropped_shape,
    }
