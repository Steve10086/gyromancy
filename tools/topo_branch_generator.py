#!/usr/bin/env python3
"""Generate a graph-branch synthetic raster corpus.

This is a separate corpus from ``build/topo_synthetic_raster``.  It starts with
one base primitive or curve, then grows ``n`` short line/curve branches at
arbitrary arc-length positions.  The branch endpoint is offset slightly from the
parent centreline (so it starts on the parent stroke edge), and the canonical
template is checked at 32 px with a one-pixel 8-neighbourhood dilation: a branch
may share or 8-touch its parent only within a 2 px endpoint zone and may not
touch any non-parent stroke at all.  Cases are deformed, rotated, fitted, and
cropped through the same shared contract as the approved generator.

The approved generator (``tools/topo_synthetic_generator.py``) is imported
read-only.  This script never imports torch and never loads a checkpoint.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from topo_synthetic_generator import (
    Case,
    bezier,
    connected_components,
    fit_cell,
    fit_paths,
    render,
    rotate,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "build/topo_synthetic_branch_raster"
FORBIDDEN_OUT = (ROOT / "build/topo_synthetic_raster", ROOT / "build/topo_synthetic")

TEMPLATE_SIZE = 32
STROKE_WIDTH = 2
MARGIN = 2
RESOLUTIONS = (8, 12, 16, 24, 32, 48)
ROTATIONS = (0, 10, 20, 30, 45, 60)
GROUPS = 6

BRANCH_N_MIN = 3
BRANCH_N_MAX = 7
BRANCH_LENGTH_MIN = 0.06
BRANCH_LENGTH_MAX = 0.12
BRANCH_DEPART_MIN_DEG = 78.0
BRANCH_DEPART_MAX_DEG = 102.0
BRANCH_INITIAL_TANGENT_MIN_DEG = 68.0
BRANCH_INITIAL_TANGENT_MAX_DEG = 112.0
BRANCH_CURVE_OFFSET_MIN = 0.004
BRANCH_CURVE_OFFSET_MAX = 0.010
ATTACH_OFFSET_NORM = 0.016
BRANCH_ANGLE_JITTER_DEG = 4.0
BRANCH_LENGTH_JITTER = 0.10
BRANCH_POSITION_JITTER = 0.008
BRANCH_CONTROL_JITTER = 0.010
BASE_POSITION_JITTER = 0.012
BASE_CURVE_JITTER = 0.030
BASE_RADIAL_JITTER = 0.035

# Placement-time centerline clearance beyond the endpoint zone.  The strict
# raster rule is checked separately at the final 32 px template.
CENTERLINE_CLEARANCE_PX = 3.0
CENTERLINE_ALLOW_PX = 2.6
NONPARENT_CLEARANCE_PX = 3.0
ENDPOINT_NEIGHBORHOOD_PX = 2.0
FUTURE_SPAN_PAD = 0.24

BASE_KINDS = ("circle", "square", "line", "curve")
BRANCH_KINDS = ("line", "curve")
MANIFEST_FIELDS = [
    "structure", "template", "template_connected", "template_size", "resolution",
    "group", "rotation", "nodes", "edges", "edge_kinds", "primitives", "loops",
    "width", "position_jitter", "curve_jitter", "radial_jitter", "connected",
    "size", "path", "source", "base_kind", "branches", "branch_kinds",
    "branch_length_min", "branch_length_max", "attach_info",
    "uncropped_border_px", "case_seed",
]
BRANCH_METADATA_FIELDS = [
    "structure", "branch", "parent_stroke", "parent_kind", "attach_frac",
    "attach_arc", "attach_offset", "parent_attach_x", "parent_attach_y",
    "attach_x", "attach_y", "kind", "length_norm", "length_px32",
    "overlap_pixels", "max_overlap_dist_px", "max_overlap_dist_ideal_px",
    "max_overlap_arc_px", "parent_contact_pixels", "parent_shared_pixels",
    "parent_contact_max_dist_px", "parent_contact_max_ideal_px",
    "parent_contact_max_arc_px", "nonparent_adjacent_pixels",
    "nonparent_max_arc_px", "strict_isolation", "endpoint_only",
    "min_clearance_px", "self_intersections", "validation",
]

Point = tuple[float, float]


@dataclass
class Branch:
    index: int
    parent: int
    attach_frac: float
    kind: str
    length: float
    parent_point: Point
    attach_offset: float
    attach: Point
    end: Point
    c1: Point | None
    c2: Point | None
    stroke: list[Point]


@dataclass
class BranchStructure:
    index: int
    base_kind: str
    base_strokes: list[list[Point]]
    base_params: dict
    branches: list[Branch]
    seed: int

    @property
    def name(self) -> str:
        return f"b{self.index:03d}"

    @property
    def base_count(self) -> int:
        return len(self.base_strokes)

    @property
    def strokes(self) -> list[list[Point]]:
        return self.base_strokes + [branch.stroke for branch in self.branches]

    @property
    def nodes(self) -> int:
        return (1 if self.base_kind in ("circle", "square") else 2) + len(self.branches)

    @property
    def edges(self) -> int:
        return (0 if self.base_kind in ("circle", "square") else 1) + len(self.branches)

    @property
    def edge_kinds(self) -> list[str]:
        base = [] if self.base_kind in ("circle", "square") else [self.base_kind]
        return base + [branch.kind for branch in self.branches]

    @property
    def primitives(self) -> list[str]:
        return [self.base_kind]

    @property
    def loops(self) -> int:
        return max(0, self.edges - self.nodes + 1) + (
            1 if self.base_kind in ("circle", "square") else 0)


def polyline_cumulative(points: list[Point]) -> list[float]:
    cumulative = [0.0]
    for first, second in zip(points, points[1:]):
        cumulative.append(cumulative[-1] + math.dist(first, second))
    return cumulative


def polyline_length(points: list[Point]) -> float:
    return polyline_cumulative(points)[-1]


def point_at_fraction(points: list[Point], fraction: float):
    cumulative = polyline_cumulative(points)
    total = cumulative[-1]
    if total <= 1e-12:
        return points[0], (1.0, 0.0), 0.0
    target = min(max(fraction, 0.0), 1.0) * total
    for index in range(len(points) - 1):
        if cumulative[index + 1] + 1e-12 >= target:
            segment = cumulative[index + 1] - cumulative[index]
            t = 0.0 if segment <= 1e-12 else (target - cumulative[index]) / segment
            first, second = points[index], points[index + 1]
            x = first[0] + (second[0] - first[0]) * t
            y = first[1] + (second[1] - first[1]) * t
            dx, dy = second[0] - first[0], second[1] - first[1]
            length = math.hypot(dx, dy) or 1.0
            return (x, y), (dx / length, dy / length), target
    return points[-1], (1.0, 0.0), total


def rotate_vector(vector: Point, radians: float) -> Point:
    co, si = math.cos(radians), math.sin(radians)
    return (vector[0] * co - vector[1] * si, vector[0] * si + vector[1] * co)


def add(first: Point, second: Point) -> Point:
    return (first[0] + second[0], first[1] + second[1])


def scale_vector(vector: Point, factor: float) -> Point:
    return (vector[0] * factor, vector[1] * factor)


def unit(vector: Point) -> Point:
    length = math.hypot(vector[0], vector[1]) or 1.0
    return (vector[0] / length, vector[1] / length)


def angle_between(first: Point, second: Point) -> float:
    first = unit(first)
    second = unit(second)
    dot = max(-1.0, min(1.0, first[0] * second[0] + first[1] * second[1]))
    return math.degrees(math.acos(dot))


def inside_bounds(point: Point, low: float = 0.04, high: float = 0.96) -> bool:
    return low <= point[0] <= high and low <= point[1] <= high


def circle_points(center: Point, radius: float, count: int = 65) -> list[Point]:
    return [(center[0] + radius * math.cos(math.tau * step / (count - 1)),
             center[1] + radius * math.sin(math.tau * step / (count - 1)))
            for step in range(count)]


def make_base(rng: random.Random):
    for _attempt in range(80):
        base_kind = rng.choice(BASE_KINDS)
        if base_kind == "circle":
            radius = rng.uniform(0.16, 0.21)
            center = (0.5, 0.5)
            stroke = circle_points(center, radius)
            params = {"kind": base_kind, "center": center, "radius": radius}
        elif base_kind == "square":
            side = rng.uniform(0.28, 0.36)
            x0, y0 = 0.5 - side / 2.0, 0.5 - side / 2.0
            x1, y1 = x0 + side, y0 + side
            corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            stroke = corners + [corners[0]]
            params = {"kind": base_kind, "corners": corners}
        elif base_kind == "line":
            length = rng.uniform(0.52, 0.62)
            angle = rng.uniform(0.0, math.tau)
            direction = (math.cos(angle), math.sin(angle))
            first = (0.5 - direction[0] * length / 2.0,
                     0.5 - direction[1] * length / 2.0)
            second = (0.5 + direction[0] * length / 2.0,
                      0.5 + direction[1] * length / 2.0)
            stroke = [first, second]
            params = {"kind": base_kind, "a": first, "b": second}
        else:
            length = rng.uniform(0.56, 0.66)
            angle = rng.uniform(-math.radians(30), math.radians(30))
            direction = (math.cos(angle), math.sin(angle))
            normal = (-direction[1], direction[0])
            first = (0.5 - direction[0] * length / 2.0,
                     0.5 - direction[1] * length / 2.0)
            second = (0.5 + direction[0] * length / 2.0,
                      0.5 + direction[1] * length / 2.0)
            side = rng.choice((-1.0, 1.0))
            bend_one = rng.uniform(0.10, 0.15)
            bend_two = bend_one * rng.uniform(0.80, 1.20)
            control_one = add(add(first, scale_vector(direction, length / 3.0)),
                              scale_vector(normal, side * bend_one))
            control_two = add(add(first, scale_vector(direction, 2.0 * length / 3.0)),
                              scale_vector(normal, side * bend_two))
            stroke = bezier(first, second, control_one, control_two)
            params = {"kind": base_kind, "a": first, "b": second,
                      "c1": control_one, "c2": control_two}
        if all(inside_bounds(point, 0.05, 0.95) for point in stroke):
            return base_kind, [stroke], params
    raise RuntimeError("could not create a base shape inside bounds")


def line_intersection(first_a: Point, first_b: Point, second_a: Point,
                      second_b: Point, epsilon: float = 1e-9):
    rx, ry = first_b[0] - first_a[0], first_b[1] - first_a[1]
    sx, sy = second_b[0] - second_a[0], second_b[1] - second_a[1]
    denominator = rx * sy - ry * sx
    qx, qy = second_a[0] - first_a[0], second_a[1] - first_a[1]
    if abs(denominator) <= epsilon:
        if abs(qx * ry - qy * rx) > epsilon:
            return None
        rr = rx * rx + ry * ry
        if rr <= epsilon:
            return None
        t0 = (qx * rx + qy * ry) / rr
        t1 = t0 + (sx * rx + sy * ry) / rr
        low, high = max(0.0, min(t0, t1)), min(1.0, max(t0, t1))
        if high < low - epsilon:
            return None
        t = (low + high) / 2.0
        return (first_a[0] + t * rx, first_a[1] + t * ry)
    t = (qx * sy - qy * sx) / denominator
    u = (qx * ry - qy * rx) / denominator
    if -epsilon <= t <= 1.0 + epsilon and -epsilon <= u <= 1.0 + epsilon:
        return (first_a[0] + t * rx, first_a[1] + t * ry)
    return None


def self_intersection(points: list[Point]) -> bool:
    segments = list(zip(points, points[1:]))
    for first in range(len(segments)):
        for second in range(first + 1, len(segments)):
            if second == first + 1:
                continue
            hit = line_intersection(*segments[first], *segments[second])
            if hit is not None:
                return True
    return False


def centerline_crossing(branch_points: list[Point], prior: list[list[Point]],
                        attach: Point) -> bool:
    for stroke in prior:
        for first in range(len(branch_points) - 1):
            for second in range(len(stroke) - 1):
                hit = line_intersection(branch_points[first], branch_points[first + 1],
                                        stroke[second], stroke[second + 1])
                if hit is None:
                    continue
                if math.dist(hit, attach) <= 1e-6:
                    continue
                return True
    return False


def point_polyline_distance(point: Point, polyline: list[Point]) -> float:
    best = math.inf
    for first, second in zip(polyline, polyline[1:]):
        vx, vy = second[0] - first[0], second[1] - first[1]
        wx, wy = point[0] - first[0], point[1] - first[1]
        length_sq = vx * vx + vy * vy
        if length_sq <= 1e-18:
            candidate = math.dist(point, first)
        else:
            t = max(0.0, min(1.0, (wx * vx + wy * vy) / length_sq))
            candidate = math.hypot(point[0] - (first[0] + t * vx),
                                   point[1] - (first[1] + t * vy))
        best = min(best, candidate)
    return best


def project_point(point: Point, polyline: list[Point]):
    cumulative = polyline_cumulative(polyline)
    best_distance = math.inf
    best_arc = 0.0
    for index in range(len(polyline) - 1):
        first, second = polyline[index], polyline[index + 1]
        vx, vy = second[0] - first[0], second[1] - first[1]
        wx, wy = point[0] - first[0], point[1] - first[1]
        length_sq = vx * vx + vy * vy
        t = 0.0 if length_sq <= 1e-18 else max(
            0.0, min(1.0, (wx * vx + wy * vy) / length_sq))
        qx, qy = first[0] + t * vx, first[1] + t * vy
        distance = math.hypot(point[0] - qx, point[1] - qy)
        if distance < best_distance:
            best_distance = distance
            best_arc = cumulative[index] + t * math.hypot(vx, vy)
    return best_distance, best_arc


def draw_mask(fitted_strokes, resolution: int) -> np.ndarray:
    image = Image.new("L", (resolution, resolution), 255)
    draw = ImageDraw.Draw(image)
    for stroke in fitted_strokes:
        pixels = [(round(x), round(y)) for x, y in stroke]
        if len(pixels) >= 2:
            draw.line(pixels, fill=0, width=STROKE_WIDTH, joint="curve")
    return np.asarray(image).copy()


def dilate8(foreground: np.ndarray) -> np.ndarray:
    result = foreground.copy()
    height, width = foreground.shape
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            shifted = np.zeros_like(foreground)
            dst_y = slice(max(0, dy), height + min(0, dy))
            dst_x = slice(max(0, dx), width + min(0, dx))
            src_y = slice(max(0, -dy), height - max(0, dy))
            src_x = slice(max(0, -dx), width - max(0, dx))
            shifted[dst_y, dst_x] = foreground[src_y, src_x]
            result |= shifted
    return result


def strict_branch_metrics(fitted, branch_index: int, parent_index: int,
                          resolution: int = TEMPLATE_SIZE):
    branch_fg = draw_mask([fitted[branch_index]], resolution) < 128
    attach = fitted[branch_index][0]
    attach_pixel = (round(attach[0]), round(attach[1]))
    arc_by_pixel = {}
    for y, x in zip(*np.where(branch_fg)):
        _, arc = project_point((float(x), float(y)), fitted[branch_index])
        arc_by_pixel[(int(x), int(y))] = arc

    parent_contacts = 0
    parent_shared = 0
    parent_max_arc = 0.0
    parent_max_distance = 0.0
    parent_max_ideal = 0.0
    shared_max_arc = 0.0
    shared_max_distance = 0.0
    shared_max_ideal = 0.0
    parent_violations = 0
    nonparent_contacts = 0
    nonparent_shared = 0
    nonparent_max_arc = 0.0
    for index in range(branch_index):
        stroke_fg = draw_mask([fitted[index]], resolution) < 128
        contacts = branch_fg & dilate8(stroke_fg)
        shared = branch_fg & stroke_fg
        if index == parent_index:
            parent_shared += int(shared.sum())
            for y, x in zip(*np.where(shared)):
                arc = arc_by_pixel[(int(x), int(y))]
                shared_max_arc = max(shared_max_arc, arc)
                shared_max_distance = max(
                    shared_max_distance,
                    math.hypot(x - attach_pixel[0], y - attach_pixel[1]))
                shared_max_ideal = max(
                    shared_max_ideal,
                    math.hypot(x - attach[0], y - attach[1]))
            for y, x in zip(*np.where(contacts)):
                arc = arc_by_pixel[(int(x), int(y))]
                parent_contacts += 1
                parent_max_arc = max(parent_max_arc, arc)
                parent_max_distance = max(
                    parent_max_distance,
                    math.hypot(x - attach_pixel[0], y - attach_pixel[1]))
                parent_max_ideal = max(
                    parent_max_ideal, math.hypot(x - attach[0], y - attach[1]))
                if (arc > ENDPOINT_NEIGHBORHOOD_PX + 1e-9
                        or parent_max_distance > ENDPOINT_NEIGHBORHOOD_PX + 1e-9
                        or parent_max_ideal > ENDPOINT_NEIGHBORHOOD_PX + 1e-9):
                    parent_violations += 1
        else:
            nonparent_shared += int(shared.sum())
            for y, x in zip(*np.where(contacts)):
                nonparent_contacts += 1
                nonparent_max_arc = max(nonparent_max_arc,
                                        arc_by_pixel[(int(x), int(y))])
    return {
        "overlap_pixels": parent_shared,
        "max_overlap_dist_px": shared_max_distance,
        "max_overlap_dist_ideal_px": shared_max_ideal,
        "max_overlap_arc_px": shared_max_arc,
        "parent_contacts": parent_contacts,
        "parent_shared": parent_shared,
        "parent_max_arc": parent_max_arc,
        "parent_max_distance": parent_max_distance,
        "parent_max_ideal": parent_max_ideal,
        "parent_violations": parent_violations,
        "nonparent_contacts": nonparent_contacts,
        "nonparent_shared": nonparent_shared,
        "nonparent_max_arc": nonparent_max_arc,
        "strict_ok": (parent_contacts > 0 and parent_shared > 0
                      and parent_violations == 0 and nonparent_contacts == 0),
    }


def strict_isolation_ok(metrics) -> bool:
    return bool(metrics["strict_ok"])


def check_trial(strokes: list[list[Point]], branch_index: int, parent_index: int):
    fitted = fit_paths(strokes, 0.0, TEMPLATE_SIZE, MARGIN)
    full_mask = draw_mask(fitted, TEMPLATE_SIZE)
    if connected_components(full_mask) != 1:
        return False, None
    metrics = strict_branch_metrics(fitted, branch_index, parent_index)
    return strict_isolation_ok(metrics), metrics


def estimate_scale(prior: list[list[Point]]) -> float:
    points = [point for stroke in prior for point in stroke]
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    span = max(max(xs) - min(xs), max(ys) - min(ys), 0.20) + FUTURE_SPAN_PAD
    return (TEMPLATE_SIZE - 1 - 2 * MARGIN) / span


def clearance_ok(prior: list[list[Point]], branch_points: list[Point],
                 attach: Point) -> bool:
    scale = estimate_scale(prior)
    clearance = CENTERLINE_CLEARANCE_PX / scale
    allowance = CENTERLINE_ALLOW_PX / scale
    cumulative = polyline_cumulative(branch_points)
    for point, arc in zip(branch_points, cumulative):
        if arc <= allowance:
            continue
        best = min(point_polyline_distance(point, stroke) for stroke in prior)
        if best < clearance:
            return False
    return True


def attach_clearance_ok(prior: list[list[Point]], parent: int,
                        parent_point: Point, attach: Point) -> bool:
    scale = estimate_scale(prior)
    clearance = NONPARENT_CLEARANCE_PX / scale
    for index, stroke in enumerate(prior):
        if index == parent:
            continue
        if point_polyline_distance(parent_point, stroke) < clearance:
            return False
        if point_polyline_distance(attach, stroke) < clearance:
            return False
    return True


def place_branch(existing: list[list[Point]], base_count: int, base_kind: str,
                 rng: random.Random, branch_index: int):
    for _attempt in range(520):
        weights = [6.0 if index < base_count else 1.0 for index in range(len(existing))]
        parent = rng.choices(range(len(existing)), weights=weights, k=1)[0]
        parent_stroke = existing[parent]
        if rng.random() < 0.80:
            fraction = rng.uniform(0.12, 0.88)
        else:
            fraction = rng.uniform(0.0, 1.0)
        parent_point, tangent, attach_arc = point_at_fraction(parent_stroke, fraction)

        outward = None
        if parent < base_count and base_kind in ("circle", "square"):
            outward = unit((parent_point[0] - 0.5, parent_point[1] - 0.5))

        departure = math.radians(rng.uniform(BRANCH_DEPART_MIN_DEG,
                                             BRANCH_DEPART_MAX_DEG))
        if outward is None:
            direction = rotate_vector(tangent, rng.choice((-1.0, 1.0)) * departure)
        else:
            plus = rotate_vector(tangent, departure)
            minus = rotate_vector(tangent, -departure)
            plus_dot = plus[0] * outward[0] + plus[1] * outward[1]
            minus_dot = minus[0] * outward[0] + minus[1] * outward[1]
            direction = plus if plus_dot >= minus_dot else minus
            if max(plus_dot, minus_dot) <= 0.0:
                continue

        length = rng.uniform(BRANCH_LENGTH_MIN, BRANCH_LENGTH_MAX)
        kind = rng.choice(BRANCH_KINDS)
        attach = add(parent_point, scale_vector(direction, ATTACH_OFFSET_NORM))
        end = add(attach, scale_vector(direction, length))
        if kind == "line":
            c1 = c2 = None
            points = [attach, end]
        else:
            normal = (-direction[1], direction[0])
            sign = rng.choice((-1.0, 1.0))
            offset_one = sign * rng.uniform(BRANCH_CURVE_OFFSET_MIN,
                                            BRANCH_CURVE_OFFSET_MAX)
            offset_two = sign * rng.uniform(BRANCH_CURVE_OFFSET_MIN,
                                            BRANCH_CURVE_OFFSET_MAX)
            c1 = add(add(attach, scale_vector(direction, length / 3.0)),
                     scale_vector(normal, offset_one))
            c2 = add(add(attach, scale_vector(direction, 2.0 * length / 3.0)),
                     scale_vector(normal, offset_two))
            points = bezier(attach, end, c1, c2)

        if not all(inside_bounds(point) for point in points):
            continue
        if c1 is not None and not (inside_bounds(c1) and inside_bounds(c2)):
            continue
        actual_length = polyline_length(points)
        if not (0.055 <= actual_length <= 0.128):
            continue
        if self_intersection(points):
            continue

        initial_tangent = (points[1][0] - points[0][0], points[1][1] - points[0][1])
        initial_angle = angle_between(initial_tangent, tangent)
        if not (BRANCH_INITIAL_TANGENT_MIN_DEG <= initial_angle
                <= BRANCH_INITIAL_TANGENT_MAX_DEG):
            continue

        ok, _metrics = check_trial(existing + [points], len(existing), parent)
        if not ok:
            continue
        if not clearance_ok(existing, points, attach):
            continue
        if not attach_clearance_ok(existing, parent, parent_point, attach):
            continue
        if centerline_crossing(points, existing, attach):
            continue
        return Branch(branch_index, parent, fraction, kind, actual_length,
                      parent_point, ATTACH_OFFSET_NORM, attach, end, c1, c2,
                      points), attach_arc
    return None


def analyze_canonical(structure: BranchStructure, template: np.ndarray | None = None):
    strokes = structure.strokes
    fitted = fit_paths(strokes, 0.0, TEMPLATE_SIZE, MARGIN)
    if template is None:
        template, _, _ = render(strokes, TEMPLATE_SIZE, 0.0, crop=False)
    foreground = template < 128
    border_pixels = int(foreground[0].sum() + foreground[-1].sum()
                        + foreground[:, 0].sum() + foreground[:, -1].sum())
    connected = connected_components(template) == 1
    rows = []
    overall = connected and border_pixels == 0
    for branch in structure.branches:
        branch_index = structure.base_count + branch.index
        metrics = strict_branch_metrics(fitted, branch_index, branch.parent)
        branch_fitted = fitted[branch_index]
        self_hits = self_intersection(branch_fitted)
        crossing = centerline_crossing(branch_fitted, fitted[:branch_index],
                                       branch_fitted[0])
        cumulative = polyline_cumulative(branch_fitted)
        interior_distances = [
            min(point_polyline_distance(point, stroke)
                for stroke in fitted[:branch_index])
            for point, arc in zip(branch_fitted, cumulative)
            if arc > ENDPOINT_NEIGHBORHOOD_PX
        ]
        min_clearance = min(interior_distances) if interior_distances else -1.0
        endpoint_ok = strict_isolation_ok(metrics) and not crossing
        valid = endpoint_ok and not self_hits
        overall = overall and valid
        parent_kind = (f"base_{structure.base_kind}"
                       if branch.parent < structure.base_count else "branch")
        rows.append({
            "structure": structure.name,
            "branch": branch.index,
            "parent_stroke": branch.parent,
            "parent_kind": parent_kind,
            "attach_frac": f"{branch.attach_frac:.6f}",
            "attach_arc": f"{point_at_fraction(strokes[branch.parent], branch.attach_frac)[2]:.6f}",
            "attach_offset": f"{branch.attach_offset:.6f}",
            "parent_attach_x": f"{branch.parent_point[0]:.6f}",
            "parent_attach_y": f"{branch.parent_point[1]:.6f}",
            "attach_x": f"{branch.attach[0]:.6f}",
            "attach_y": f"{branch.attach[1]:.6f}",
            "kind": branch.kind,
            "length_norm": f"{branch.length:.6f}",
            "length_px32": f"{polyline_length(branch_fitted):.4f}",
            "overlap_pixels": metrics["overlap_pixels"],
            "max_overlap_dist_px": f"{metrics['max_overlap_dist_px']:.4f}",
            "max_overlap_dist_ideal_px": f"{metrics['max_overlap_dist_ideal_px']:.4f}",
            "max_overlap_arc_px": f"{metrics['max_overlap_arc_px']:.4f}",
            "parent_contact_pixels": metrics["parent_contacts"],
            "parent_shared_pixels": metrics["parent_shared"],
            "parent_contact_max_dist_px": f"{metrics['parent_max_distance']:.4f}",
            "parent_contact_max_ideal_px": f"{metrics['parent_max_ideal']:.4f}",
            "parent_contact_max_arc_px": f"{metrics['parent_max_arc']:.4f}",
            "nonparent_adjacent_pixels": metrics["nonparent_contacts"],
            "nonparent_max_arc_px": f"{metrics['nonparent_max_arc']:.4f}",
            "strict_isolation": int(metrics["strict_ok"]),
            "endpoint_only": int(endpoint_ok),
            "min_clearance_px": f"{min_clearance:.4f}",
            "self_intersections": int(self_hits),
            "validation": "PASS" if valid else "FAIL",
        })
    return overall, rows, {"connected": connected, "border_pixels": border_pixels}


def make_structure(index: int, rng: random.Random):
    base_kind, base_strokes, base_params = make_base(rng)
    count = rng.randint(BRANCH_N_MIN, BRANCH_N_MAX)
    branches: list[Branch] = []
    for branch_index in range(count):
        existing = base_strokes + [branch.stroke for branch in branches]
        placed = place_branch(existing, len(base_strokes), base_kind, rng, branch_index)
        if placed is None:
            return None
        branch, _attach_arc = placed
        branches.append(branch)
    structure = BranchStructure(index, base_kind, base_strokes, base_params,
                                branches, rng.randrange(2 ** 31))
    ok, _rows, _details = analyze_canonical(structure)
    if not ok:
        return None
    return structure


def case_base_strokes(structure: BranchStructure, rng: random.Random):
    params = structure.base_params
    if structure.base_kind == "circle":
        center = tuple(params["center"])
        radius = float(params["radius"])
        phase = rng.uniform(0.0, math.tau)
        wobble = rng.uniform(-BASE_RADIAL_JITTER, BASE_RADIAL_JITTER)
        points = []
        for step in range(65):
            t = math.tau * step / 64
            local_radius = radius * (1.0 + wobble * math.sin(3.0 * t + phase))
            points.append((center[0] + math.cos(t) * local_radius,
                           center[1] + math.sin(t) * local_radius))
        return [points]
    if structure.base_kind == "square":
        corners = [(float(x) + rng.uniform(-BASE_POSITION_JITTER, BASE_POSITION_JITTER),
                    float(y) + rng.uniform(-BASE_POSITION_JITTER, BASE_POSITION_JITTER))
                   for x, y in params["corners"]]
        return [corners + [corners[0]]]
    if structure.base_kind == "line":
        first = tuple(params["a"])
        second = tuple(params["b"])
        first = (first[0] + rng.uniform(-BASE_POSITION_JITTER, BASE_POSITION_JITTER),
                 first[1] + rng.uniform(-BASE_POSITION_JITTER, BASE_POSITION_JITTER))
        second = (second[0] + rng.uniform(-BASE_POSITION_JITTER, BASE_POSITION_JITTER),
                  second[1] + rng.uniform(-BASE_POSITION_JITTER, BASE_POSITION_JITTER))
        return [[first, second]]
    first = tuple(params["a"])
    second = tuple(params["b"])
    c1 = tuple(params["c1"])
    c2 = tuple(params["c2"])
    first = (first[0] + rng.uniform(-BASE_POSITION_JITTER, BASE_POSITION_JITTER),
             first[1] + rng.uniform(-BASE_POSITION_JITTER, BASE_POSITION_JITTER))
    second = (second[0] + rng.uniform(-BASE_POSITION_JITTER, BASE_POSITION_JITTER),
              second[1] + rng.uniform(-BASE_POSITION_JITTER, BASE_POSITION_JITTER))
    c1 = (c1[0] + rng.uniform(-BASE_CURVE_JITTER, BASE_CURVE_JITTER),
          c1[1] + rng.uniform(-BASE_CURVE_JITTER, BASE_CURVE_JITTER))
    c2 = (c2[0] + rng.uniform(-BASE_CURVE_JITTER, BASE_CURVE_JITTER),
          c2[1] + rng.uniform(-BASE_CURVE_JITTER, BASE_CURVE_JITTER))
    return [[*bezier(first, second, c1, c2)]]


def case_paths(structure: BranchStructure, rng: random.Random):
    deformed = case_base_strokes(structure, rng)
    for branch in structure.branches:
        parent = deformed[branch.parent]
        parent_point = point_at_fraction(parent, branch.attach_frac)[0]
        angle_jitter = math.radians(rng.uniform(-BRANCH_ANGLE_JITTER_DEG,
                                                BRANCH_ANGLE_JITTER_DEG))
        length_factor = 1.0 + rng.uniform(-BRANCH_LENGTH_JITTER, BRANCH_LENGTH_JITTER)
        canonical_direction = unit((branch.end[0] - branch.attach[0],
                                    branch.end[1] - branch.attach[1]))
        direction = rotate_vector(canonical_direction, angle_jitter)
        attach = add(parent_point, scale_vector(direction, branch.attach_offset))
        vector = rotate_vector((branch.end[0] - branch.attach[0],
                                branch.end[1] - branch.attach[1]), angle_jitter)
        vector = scale_vector(vector, length_factor)
        end = add(attach, vector)
        end = (end[0] + rng.uniform(-BRANCH_POSITION_JITTER, BRANCH_POSITION_JITTER),
               end[1] + rng.uniform(-BRANCH_POSITION_JITTER, BRANCH_POSITION_JITTER))
        if branch.kind == "line":
            deformed.append([attach, end])
            continue
        rel_one = rotate_vector((branch.c1[0] - branch.attach[0],
                                 branch.c1[1] - branch.attach[1]), angle_jitter)
        rel_two = rotate_vector((branch.c2[0] - branch.attach[0],
                                 branch.c2[1] - branch.attach[1]), angle_jitter)
        c1 = add(attach, scale_vector(rel_one, length_factor))
        c2 = add(attach, scale_vector(rel_two, length_factor))
        c1 = (c1[0] + rng.uniform(-BRANCH_CONTROL_JITTER, BRANCH_CONTROL_JITTER),
              c1[1] + rng.uniform(-BRANCH_CONTROL_JITTER, BRANCH_CONTROL_JITTER))
        c2 = (c2[0] + rng.uniform(-BRANCH_CONTROL_JITTER, BRANCH_CONTROL_JITTER),
              c2[1] + rng.uniform(-BRANCH_CONTROL_JITTER, BRANCH_CONTROL_JITTER))
        deformed.append([*bezier(attach, end, c1, c2)])
    return deformed


def case_topology_ok(structure: BranchStructure, paths) -> bool:
    for branch in structure.branches:
        branch_index = structure.base_count + branch.index
        stroke = paths[branch_index]
        if self_intersection(stroke):
            return False
        if centerline_crossing(stroke, paths[:branch_index], stroke[0]):
            return False
    return True


def render_case(paths, resolution: int, angle: float, crop: bool):
    width = STROKE_WIDTH
    fitted = fit_paths(paths, angle, resolution, MARGIN)
    image = Image.new("L", (resolution, resolution), 255)
    draw = ImageDraw.Draw(image)
    for stroke in fitted:
        pixels = [(round(x), round(y)) for x, y in stroke]
        if len(pixels) >= 2:
            draw.line(pixels, fill=0, width=width, joint="curve")
    array = np.asarray(image).copy()
    foreground = array < 128
    border_pixels = int(foreground[0].sum() + foreground[-1].sum()
                        + foreground[:, 0].sum() + foreground[:, -1].sum())
    components = connected_components(array)
    if crop:
        ys, xs = np.where(foreground)
        if len(xs):
            array = array[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    return array, width, components == 1, border_pixels


def digest(array: np.ndarray) -> bytes:
    return hashlib.sha256(array.shape.__repr__().encode("ascii") + array.tobytes()).digest()


def contact_sheet(structure: BranchStructure, template: np.ndarray, cases: list[Case],
                  resolutions, groups, out_dir: Path):
    cell = 92
    label_h = 18
    footer_h = 32
    margin = 10
    width = margin + cell + len(groups) * cell + margin
    height = margin + label_h + len(resolutions) * (cell + label_h) + footer_h + margin
    sheet = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    draw.text((margin, 3), "template", fill="black", font=font)
    lengths = [branch.length for branch in structure.branches]
    line_one = (f"{structure.name} base={structure.base_kind} "
                f"branches={len(structure.branches)} "
                f"kinds={','.join(branch.kind for branch in structure.branches)}")
    line_two = (f"nodes={structure.nodes} edges={structure.edges} "
                f"loops={structure.loops} primitives={structure.base_kind} "
                f"len={min(lengths):.3f}-{max(lengths):.3f}")
    draw.text((margin, height - footer_h + 2), line_one, fill="black", font=font)
    draw.text((margin, height - footer_h + 14), line_two, fill="black", font=font)
    for j, group in enumerate(groups):
        draw.text((margin + cell + j * cell + 2, 3), f"g{group}",
                  fill="black", font=font)
    sheet.paste(fit_cell(template, cell).convert("RGB"), (margin, margin + label_h))
    by_key = {(case.resolution, case.group): case for case in cases}
    for i, resolution in enumerate(resolutions):
        y = margin + label_h + i * (cell + label_h)
        draw.text((margin, y + 2), f"{resolution}px", fill="black", font=font)
        for j, group in enumerate(groups):
            x = margin + cell + j * cell
            case = by_key[(resolution, group)]
            sheet.paste(fit_cell(case.image, cell).convert("RGB"), (x, y))
            draw.rectangle((x, y, x + cell - 1, y + cell - 1), outline="#999999")
    sheet.save(out_dir / f"{structure.name}_contact.png")


def templates_overview(templates: dict[str, np.ndarray], out_dir: Path):
    cell = 64
    label_h = 14
    margin = 10
    columns = 10
    rows = math.ceil(len(templates) / columns)
    width = margin + columns * cell + margin
    height = margin + rows * (cell + label_h) + margin
    sheet = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    for index, name in enumerate(sorted(templates)):
        column, row = index % columns, index // columns
        x = margin + column * cell
        y = margin + row * (cell + label_h)
        sheet.paste(fit_cell(templates[name], cell).convert("RGB"), (x, y))
        draw.rectangle((x, y, x + cell - 1, y + cell - 1), outline="#999999")
        text_width = draw.textlength(name, font=font)
        draw.text((x + (cell - text_width) / 2.0, y + cell + 1), name,
                  fill="black", font=font)
    sheet.save(out_dir / "templates_overview.png")


def structure_json(structure: BranchStructure, template_digest: str) -> dict:
    return {
        "index": structure.index,
        "name": structure.name,
        "seed": structure.seed,
        "base_kind": structure.base_kind,
        "base_params": structure.base_params,
        "base_strokes": structure.base_strokes,
        "branches": [
            {
                "index": branch.index,
                "parent": branch.parent,
                "attach_frac": branch.attach_frac,
                "kind": branch.kind,
                "length": branch.length,
                "parent_point": branch.parent_point,
                "attach_offset": branch.attach_offset,
                "attach": branch.attach,
                "end": branch.end,
                "c1": branch.c1,
                "c2": branch.c2,
                "stroke": branch.stroke,
            }
            for branch in structure.branches
        ],
        "nodes": structure.nodes,
        "edges": structure.edges,
        "edge_kinds": structure.edge_kinds,
        "primitives": structure.primitives,
        "loops": structure.loops,
        "template_sha256": template_digest,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--structures", type=int, default=100)
    parser.add_argument("--template-size", type=int, default=TEMPLATE_SIZE)
    parser.add_argument("--groups", type=int, default=GROUPS)
    parser.add_argument("--seed", type=int, default=14)
    parser.add_argument("--resolutions", default=",".join(map(str, RESOLUTIONS)))
    parser.add_argument("--rotations", default=",".join(map(str, ROTATIONS)))
    args = parser.parse_args()

    if args.template_size != TEMPLATE_SIZE:
        raise SystemExit("this branch corpus is fixed at template size 32")
    out_dir = Path(args.out).resolve()
    if out_dir in {path.resolve() for path in FORBIDDEN_OUT}:
        raise SystemExit(f"refusing to overwrite protected corpus: {out_dir}")

    started = time.time()
    rng = random.Random(args.seed)
    if out_dir.exists():
        for path in sorted(out_dir.rglob("*"), reverse=True):
            if path.is_file():
                path.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)
    resolutions = tuple(int(value) for value in args.resolutions.split(",") if value)
    rotations = tuple(int(value) for value in args.rotations.split(",") if value)
    groups = tuple(range(1, args.groups + 1))
    template_dir = out_dir / "templates"
    case_dir = out_dir / "cases"
    template_dir.mkdir(exist_ok=True)
    case_dir.mkdir(exist_ok=True)

    manifest = []
    branch_metadata = []
    structures = {}
    templates = {}
    template_hashes = set()
    case_hashes = {}

    for index in range(args.structures):
        accepted = None
        for _structure_attempt in range(640):
            candidate = make_structure(index, rng)
            if candidate is None:
                continue
            template, _width, template_connected = render(
                candidate.strokes, TEMPLATE_SIZE, 0.0, crop=False)
            template_digest = hashlib.sha256(
                template.shape.__repr__().encode("ascii") + template.tobytes()).hexdigest()
            if not template_connected or template_digest in template_hashes:
                continue
            ok, branch_rows, _details = analyze_canonical(candidate, template)
            if not ok:
                continue

            local_cases = []
            valid_structure = True
            for resolution in resolutions:
                for group in groups:
                    placement = None
                    for attempt in range(160):
                        case_seed = (candidate.seed ^ (resolution * 131)
                                     ^ (group * 977) ^ (attempt * 104729))
                        angle = rotations[(group - 1) % len(rotations)] + attempt * 0.25
                        paths = case_paths(candidate, random.Random(case_seed))
                        if not case_topology_ok(candidate, paths):
                            continue
                        case_image, width, connected, border_pixels = render_case(
                            paths, resolution, angle, crop=True)
                        case_digest = digest(case_image)
                        owner = case_hashes.get(case_digest)
                        if not connected or border_pixels != 0:
                            continue
                        if owner is not None and owner != candidate.name:
                            continue
                        placement = (resolution, group, angle, case_image, width,
                                     case_digest, border_pixels, case_seed)
                        break
                    if placement is None:
                        valid_structure = False
                        break
                    local_cases.append(placement)
                if not valid_structure:
                    break
            if not valid_structure:
                continue
            accepted = (candidate, template, template_digest, branch_rows, local_cases)
            break

        if accepted is None:
            raise RuntimeError(
                f"could not create a complete branch structure for {index}")

        candidate, template, template_digest, branch_rows, local_cases = accepted
        template_hashes.add(template_digest)
        template_path = template_dir / f"{candidate.name}_template.png"
        Image.fromarray(template).save(template_path)
        templates[candidate.name] = template
        structures[candidate.name] = structure_json(candidate, template_digest)
        branch_metadata.extend(branch_rows)

        cases = []
        lengths = [branch.length for branch in candidate.branches]
        attach_info = ";".join(
            f"{branch.index}:{branch.parent}@{branch.attach_frac:.4f}"
            for branch in candidate.branches)
        for (resolution, group, angle, case_image, width, case_digest,
             border_pixels, case_seed) in local_cases:
            case_path = case_dir / f"{candidate.name}_{resolution:03d}_g{group:02d}.png"
            Image.fromarray(case_image).save(case_path)
            case_hashes.setdefault(case_digest, candidate.name)
            case = Case(candidate, resolution, group, angle, case_image, case_path,
                        width, True)
            cases.append(case)
            manifest.append({
                "structure": candidate.name,
                "template": str(template_path.relative_to(out_dir)),
                "template_connected": 1,
                "template_size": TEMPLATE_SIZE,
                "resolution": resolution,
                "group": group,
                "rotation": angle,
                "nodes": candidate.nodes,
                "edges": candidate.edges,
                "edge_kinds": ",".join(candidate.edge_kinds),
                "primitives": ",".join(candidate.primitives),
                "loops": candidate.loops,
                "width": width,
                "position_jitter": BRANCH_POSITION_JITTER,
                "curve_jitter": BRANCH_CONTROL_JITTER,
                "radial_jitter": BASE_RADIAL_JITTER,
                "connected": 1,
                "size": f"{case_image.shape[1]}x{case_image.shape[0]}",
                "path": str(case_path.relative_to(out_dir)),
                "source": "branch",
                "base_kind": candidate.base_kind,
                "branches": len(candidate.branches),
                "branch_kinds": ",".join(branch.kind for branch in candidate.branches),
                "branch_length_min": f"{min(lengths):.6f}",
                "branch_length_max": f"{max(lengths):.6f}",
                "attach_info": attach_info,
                "uncropped_border_px": border_pixels,
                "case_seed": case_seed,
            })
        contact_sheet(candidate, template, cases, resolutions, groups, out_dir)
        if (index + 1) % 10 == 0 or index + 1 == args.structures:
            print(f"structure {index + 1}/{args.structures} "
                  f"(n={len(candidate.branches)}, base={candidate.base_kind})",
                  flush=True)

    with (out_dir / "manifest.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=MANIFEST_FIELDS, delimiter="\t")
        writer.writeheader()
        writer.writerows(manifest)
    with (out_dir / "branch_metadata.tsv").open("w", encoding="utf-8",
                                                newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=BRANCH_METADATA_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(branch_metadata)
    with (out_dir / "structures.json").open("w", encoding="utf-8") as stream:
        json.dump(structures, stream, indent=1)
    templates_overview(templates, out_dir)

    elapsed = time.time() - started
    print("output", out_dir)
    print("structures", args.structures, "cases", len(manifest),
          "branches", len(branch_metadata), "elapsed_sec", round(elapsed, 2))
    print("seed", args.seed, "resolutions", resolutions, "groups", len(groups),
          "rotations", rotations)


if __name__ == "__main__":
    main()
