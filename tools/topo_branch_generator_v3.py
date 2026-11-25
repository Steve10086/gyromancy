#!/usr/bin/env python3
"""Generate the WI-16 v3 graph-branch corpus.

The v3 corpus starts with k=2-3 initial primitive/curve structures, attaches
later initials to the existing composite, then grows 3-7 short line/curve
branches. Every addition after the root uses the same strict endpoint-only
isolation as v1/v2: one-pixel 8-neighbourhood dilation, parent contacts only
inside a 2 px endpoint zone, zero non-parent contacts, and at least one shared
parent pixel. The v1 and v2 corpora are kept untouched.

CPU only; no torch, checkpoint, training, or GPU use.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
import json
import math
import random
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

from topo_synthetic_generator import (
    Case,
    bezier,
    connected_components,
    fit_cell,
    fit_paths,
    render,
    rotate,
)
from topo_branch_generator import (
    Branch,
    BRANCH_METADATA_FIELDS,
    add,
    angle_between,
    attach_clearance_ok,
    centerline_crossing,
    clearance_ok,
    digest,
    dilate8,
    draw_mask,
    estimate_scale,
    line_intersection,
    point_at_fraction,
    point_polyline_distance,
    polyline_cumulative,
    polyline_length,
    project_point,
    render_case,
    rotate_vector,
    scale_vector,
    self_intersection,
    unit,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "build/topo_synthetic_branch_raster_v3"
FORBIDDEN_OUT = (
    ROOT / "build/topo_synthetic_raster",
    ROOT / "build/topo_synthetic_branch_raster",
    ROOT / "build/topo_synthetic_branch_raster_v2",
    ROOT / "build/topo_synthetic",
)

TEMPLATE_SIZE = 32
STROKE_WIDTH = 2
MARGIN = 2
RESOLUTIONS = (8, 12, 16, 24, 32, 48)
ROTATIONS = (0, 10, 20, 30, 45, 60)
GROUPS = 6

INITIAL_COUNTS = (2, 3)
INITIAL_SCALE = {2: 0.52, 3: 0.36}
INITIAL_KINDS = ("circle", "square", "line", "curve")
BRANCH_N_MIN = 3
BRANCH_N_MAX = 7
BRANCH_LENGTH_MIN = 0.050
BRANCH_LENGTH_MAX = 0.140
BRANCH_DEPART_MIN_DEG = 78.0
BRANCH_DEPART_MAX_DEG = 102.0
BRANCH_INITIAL_TANGENT_MIN_DEG = 68.0
BRANCH_INITIAL_TANGENT_MAX_DEG = 112.0
BRANCH_CURVE_OFFSET_MIN = 0.004
BRANCH_CURVE_OFFSET_MAX = 0.010
ATTACH_OFFSET_NORM = 0.016
ENDPOINT_NEIGHBORHOOD_PX = 2.0
CENTERLINE_CLEARANCE_PX = 3.0
CENTERLINE_ALLOW_PX = 2.6
NONPARENT_CLEARANCE_PX = 3.0
MAX_INITIAL_SPAN = 0.82
MAX_TOTAL_SPAN = 0.95

BRANCH_ANGLE_JITTER_DEG = 4.0
BRANCH_LENGTH_JITTER = 0.10
BRANCH_POSITION_JITTER = 0.008
BRANCH_CONTROL_JITTER = 0.010
INITIAL_POSITION_JITTER = 0.012
INITIAL_CURVE_JITTER = 0.030
INITIAL_RADIAL_JITTER = 0.035

MANIFEST_FIELDS = [
    "structure", "template", "template_connected", "template_size", "resolution",
    "group", "rotation", "nodes", "edges", "edge_kinds", "primitives", "loops",
    "width", "position_jitter", "curve_jitter", "radial_jitter", "connected",
    "size", "path", "source", "initial_count", "initial_kinds",
    "initial_span_min", "initial_span_max", "initial_length_min",
    "initial_length_max", "branches", "branch_kinds", "branch_length_min",
    "branch_length_max", "initial_attach_info", "branch_attach_info",
    "uncropped_border_px", "case_seed",
]
INITIAL_METADATA_FIELDS = [
    "structure", "initial", "kind", "root", "parent", "parent_kind",
    "attach_frac", "attach_arc", "attach_offset", "parent_attach_x",
    "parent_attach_y", "attach_x", "attach_y", "size_span_norm",
    "length_norm", "length_px32", "span_px32", "parent_contact_pixels",
    "parent_shared_pixels", "parent_contact_max_dist_px",
    "parent_contact_max_ideal_px", "parent_contact_max_arc_px",
    "nonparent_adjacent_pixels", "strict_isolation", "validation",
]




def connected_components(array: np.ndarray) -> int:
    _, count = ndimage.label(array < 128, structure=np.ones((3, 3), dtype=np.uint8))
    return int(count)


def line_intersection(first_a, first_b, second_a, second_b, epsilon=1e-9):
    if (max(first_a[0], first_b[0]) < min(second_a[0], second_b[0]) - epsilon
            or max(second_a[0], second_b[0]) < min(first_a[0], first_b[0]) - epsilon
            or max(first_a[1], first_b[1]) < min(second_a[1], second_b[1]) - epsilon
            or max(second_a[1], second_b[1]) < min(first_a[1], first_b[1]) - epsilon):
        return None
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


def self_intersection(points):
    segments = list(zip(points, points[1:]))
    if len(segments) < 2:
        return False
    boxes = [(min(a[0], b[0]), max(a[0], b[0]), min(a[1], b[1]), max(a[1], b[1]))
             for a, b in segments]
    for first in range(len(segments)):
        for second in range(first + 2, len(segments)):
            ba, bb = boxes[first], boxes[second]
            if ba[1] < bb[0] - 1e-9 or bb[1] < ba[0] - 1e-9:
                continue
            if ba[3] < bb[2] - 1e-9 or bb[3] < ba[2] - 1e-9:
                continue
            if line_intersection(*segments[first], *segments[second]) is not None:
                return True
    return False


def centerline_crossing(branch_points, prior, attach):
    branch_boxes = []
    for a, b in zip(branch_points, branch_points[1:]):
        branch_boxes.append((min(a[0], b[0]), max(a[0], b[0]),
                             min(a[1], b[1]), max(a[1], b[1])))
    for stroke in prior:
        sx = [p[0] for p in stroke]
        sy = [p[1] for p in stroke]
        if (max(sx) < min(p[0] for p in branch_points) - 1e-9
                or min(sx) > max(p[0] for p in branch_points) + 1e-9
                or max(sy) < min(p[1] for p in branch_points) - 1e-9
                or min(sy) > max(p[1] for p in branch_points) + 1e-9):
            continue
        stroke_boxes = []
        for a, b in zip(stroke, stroke[1:]):
            stroke_boxes.append((min(a[0], b[0]), max(a[0], b[0]),
                                 min(a[1], b[1]), max(a[1], b[1])))
        for first, first_box in enumerate(branch_boxes):
            for second, second_box in enumerate(stroke_boxes):
                if (first_box[1] < second_box[0] - 1e-9
                        or second_box[1] < first_box[0] - 1e-9
                        or first_box[3] < second_box[2] - 1e-9
                        or second_box[3] < first_box[2] - 1e-9):
                    continue
                hit = line_intersection(branch_points[first], branch_points[first + 1],
                                        stroke[second], stroke[second + 1])
                if hit is None:
                    continue
                if math.dist(hit, attach) <= 1e-6:
                    continue
                return True
    return False


def point_polyline_distance(point, polyline):
    best = math.inf
    for first, second in zip(polyline, polyline[1:]):
        bx0, bx1 = min(first[0], second[0]), max(first[0], second[0])
        by0, by1 = min(first[1], second[1]), max(first[1], second[1])
        dx = max(bx0 - point[0], 0.0, point[0] - bx1)
        dy = max(by0 - point[1], 0.0, point[1] - by1)
        if math.hypot(dx, dy) >= best:
            continue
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


def stroke_bbox(stroke):
    xs = [p[0] for p in stroke]
    ys = [p[1] for p in stroke]
    return (min(xs), max(xs), min(ys), max(ys))


def bbox_distance(point, box):
    dx = max(box[0] - point[0], 0.0, point[0] - box[1])
    dy = max(box[2] - point[1], 0.0, point[1] - box[3])
    return math.hypot(dx, dy)


def project_arc(point, polyline, cumulative):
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


def clearance_ok(prior, branch_points, attach):
    scale = estimate_scale(prior)
    clearance = CENTERLINE_CLEARANCE_PX / scale
    allowance = CENTERLINE_ALLOW_PX / scale
    boxes = [stroke_bbox(stroke) for stroke in prior]
    cumulative = polyline_cumulative(branch_points)
    for point, arc in zip(branch_points, cumulative):
        if arc <= allowance:
            continue
        for box, stroke in zip(boxes, prior):
            if bbox_distance(point, box) >= clearance:
                continue
            if point_polyline_distance(point, stroke) < clearance:
                return False
    return True


def attach_clearance_ok(prior, parent, parent_point, attach):
    scale = estimate_scale(prior)
    clearance = NONPARENT_CLEARANCE_PX / scale
    for index, stroke in enumerate(prior):
        if index == parent:
            continue
        box = stroke_bbox(stroke)
        if bbox_distance(parent_point, box) < clearance and \
                point_polyline_distance(parent_point, stroke) < clearance:
            return False
        if bbox_distance(attach, box) < clearance and \
                point_polyline_distance(attach, stroke) < clearance:
            return False
    return True


def bezier(a, b, c1, c2):
    points = []
    for i in range(24):
        t = i / 23.0
        u = 1.0 - t
        points.append((
            u ** 3 * a[0] + 3 * u ** 2 * t * c1[0] + 3 * u * t ** 2 * c2[0] + t ** 3 * b[0],
            u ** 3 * a[1] + 3 * u ** 2 * t * c1[1] + 3 * u * t ** 2 * c2[1] + t ** 3 * b[1],
        ))
    return points


Point = tuple[float, float]


@dataclass
class InitialShape:
    index: int
    kind: str
    parent: int
    attach_frac: float
    attach_offset: float
    parent_point: Point | None
    anchor: Point
    angle: float
    attach_angle: float
    local_stroke: list[Point]
    stroke: list[Point]
    params: dict
    closed: bool
    length: float
    span: float
    root_center: Point | None = None


@dataclass
class StructureV2:
    index: int
    initials: list[InitialShape]
    branches: list[Branch]
    seed: int

    @property
    def name(self) -> str:
        return f"b{self.index:03d}"

    @property
    def initial_count(self) -> int:
        return len(self.initials)

    @property
    def strokes(self) -> list[list[Point]]:
        return [initial.stroke for initial in self.initials] + [
            branch.stroke for branch in self.branches]

    @property
    def nodes(self) -> int:
        return self.initial_count + len(self.branches)

    @property
    def edges(self) -> int:
        return (self.initial_count - 1) + len(self.branches)

    @property
    def loops(self) -> int:
        return sum(1 for initial in self.initials if initial.closed)

    @property
    def edge_kinds(self) -> list[str]:
        return [initial.kind for initial in self.initials] + [
            branch.kind for branch in self.branches]

    @property
    def primitives(self) -> list[str]:
        return [initial.kind for initial in self.initials]


def bbox_span(strokes: list[list[Point]]) -> float:
    xs = [point[0] for stroke in strokes for point in stroke]
    ys = [point[1] for stroke in strokes for point in stroke]
    return max(max(xs) - min(xs), max(ys) - min(ys))


def bbox_center(stroke: list[Point]) -> Point:
    xs = [point[0] for point in stroke]
    ys = [point[1] for point in stroke]
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)


def rotate_points(points: list[Point], angle: float) -> list[Point]:
    return [rotate_vector(point, angle) for point in points]


def translate_points(points: list[Point], offset: Point) -> list[Point]:
    return [add(point, offset) for point in points]


def make_local_initial(kind: str, scale: float, rng: random.Random):
    if kind == "circle":
        radius = rng.uniform(0.16, 0.21) * scale
        center = (radius, 0.0)
        stroke = []
        for step in range(65):
            angle = math.pi + math.tau * step / 64.0
            stroke.append((center[0] + radius * math.cos(angle),
                           center[1] + radius * math.sin(angle)))
        params = {"radius": radius, "center": center}
        closed = True
    elif kind == "square":
        side = rng.uniform(0.28, 0.36) * scale
        corners = [(0.0, 0.0), (side, 0.0), (side, side), (0.0, side)]
        stroke = corners + [corners[0]]
        params = {"side": side, "corners": corners}
        closed = True
    elif kind == "line":
        length = rng.uniform(0.52, 0.62) * scale
        stroke = [(0.0, 0.0), (length, 0.0)]
        params = {"length": length}
        closed = False
    else:
        length = rng.uniform(0.56, 0.66) * scale
        bend = length * rng.uniform(0.12, 0.20) * rng.choice((-1.0, 1.0))
        c1 = (length / 3.0, bend)
        c2 = (2.0 * length / 3.0, bend)
        stroke = bezier((0.0, 0.0), (length, 0.0), c1, c2)
        params = {"length": length, "c1": c1, "c2": c2}
        closed = False
    return stroke, params, closed, polyline_length(stroke), bbox_span([stroke])


def make_root(kind: str, scale: float, rng: random.Random) -> InitialShape:
    local_stroke, params, closed, length, span = make_local_initial(kind, scale, rng)
    angle = rng.uniform(0.0, math.tau)
    rotated = rotate_points(local_stroke, angle)
    center = bbox_center(rotated)
    translation = (0.5 - center[0], 0.5 - center[1])
    stroke = translate_points(rotated, translation)
    anchor = stroke[0]
    return InitialShape(0, kind, -1, 0.0, 0.0, None, anchor, angle, angle,
                        local_stroke, stroke, params, closed, length,
                        bbox_span([stroke]), (0.5, 0.5))


def initial_center(initial: InitialShape) -> Point:
    return bbox_center(initial.stroke)


def strict_addition_metrics(fitted, new_index: int, parent_index: int,
                            closed: bool, resolution: int = TEMPLATE_SIZE,
                            early_exit: bool = False):
    new_fg = draw_mask([fitted[new_index]], resolution) < 128
    attach = fitted[new_index][0]
    attach_pixel = (round(attach[0]), round(attach[1]))
    total_arc = polyline_length(fitted[new_index])
    cumulative = polyline_cumulative(fitted[new_index])
    arc_by_pixel = {}

    def arc_for(x, y):
        key = (int(x), int(y))
        if key not in arc_by_pixel:
            _, arc = project_arc((float(x), float(y)), fitted[new_index], cumulative)
            if closed:
                arc = min(arc, max(0.0, total_arc - arc))
            arc_by_pixel[key] = arc
        return arc_by_pixel[key]

    parent_contacts = 0
    parent_shared = 0
    parent_max_arc = 0.0
    parent_max_distance = 0.0
    parent_max_ideal = 0.0
    parent_violations = 0
    nonparent_contacts = 0
    for index in range(new_index):
        stroke_fg = draw_mask([fitted[index]], resolution) < 128
        contacts = new_fg & dilate8(stroke_fg)
        shared = new_fg & stroke_fg
        if index == parent_index:
            parent_shared += int(shared.sum())
            for y, x in zip(*np.where(contacts)):
                distance = math.hypot(x - attach_pixel[0], y - attach_pixel[1])
                ideal = math.hypot(x - attach[0], y - attach[1])
                parent_contacts += 1
                parent_max_distance = max(parent_max_distance, distance)
                parent_max_ideal = max(parent_max_ideal, ideal)
                if (distance > ENDPOINT_NEIGHBORHOOD_PX + 1e-9
                        or ideal > ENDPOINT_NEIGHBORHOOD_PX + 1e-9):
                    parent_violations += 1
                    continue
                arc = arc_for(x, y)
                parent_max_arc = max(parent_max_arc, arc)
                if arc > ENDPOINT_NEIGHBORHOOD_PX + 1e-9:
                    parent_violations += 1
            if early_exit and (parent_shared == 0 or parent_violations):
                return {
                    "parent_contacts": parent_contacts, "parent_shared": parent_shared,
                    "parent_max_distance": parent_max_distance,
                    "parent_max_ideal": parent_max_ideal,
                    "parent_max_arc": parent_max_arc,
                    "parent_violations": parent_violations,
                    "nonparent_contacts": nonparent_contacts, "strict_ok": False,
                }
        else:
            count = int(contacts.sum())
            if early_exit and count:
                return {
                    "parent_contacts": parent_contacts, "parent_shared": parent_shared,
                    "parent_max_distance": parent_max_distance,
                    "parent_max_ideal": parent_max_ideal,
                    "parent_max_arc": parent_max_arc,
                    "parent_violations": parent_violations,
                    "nonparent_contacts": nonparent_contacts + count,
                    "strict_ok": False,
                }
            nonparent_contacts += count
    strict_ok = (parent_contacts > 0 and parent_shared > 0
                 and parent_violations == 0 and nonparent_contacts == 0)
    return {
        "parent_contacts": parent_contacts,
        "parent_shared": parent_shared,
        "parent_max_arc": parent_max_arc,
        "parent_max_distance": parent_max_distance,
        "parent_max_ideal": parent_max_ideal,
        "parent_violations": parent_violations,
        "nonparent_contacts": nonparent_contacts,
        "strict_ok": strict_ok,
    }


def place_initial(existing: list[InitialShape], kind: str, scale: float,
                  rng: random.Random, initial_index: int) -> InitialShape | None:
    prior = [initial.stroke for initial in existing]
    for attempt in range(500):
        local_scale = scale * (0.85 if attempt >= 250 else 1.0)
        parent = rng.randrange(len(existing))
        parent_initial = existing[parent]
        if rng.random() < 0.65:
            fraction = rng.uniform(0.12, 0.88)
        else:
            fraction = rng.uniform(0.0, 1.0)
        parent_point, tangent, attach_arc = point_at_fraction(
            parent_initial.stroke, fraction)

        if parent_initial.closed:
            center = initial_center(parent_initial)
            outward = unit((parent_point[0] - center[0],
                            parent_point[1] - center[1]))
            offset_base = math.atan2(outward[1], outward[0])
        else:
            offset_base = math.atan2(tangent[1], tangent[0]) + (
                math.pi / 2.0 if rng.random() < 0.5 else -math.pi / 2.0)
        offset_angle = offset_base + math.radians(rng.uniform(-20.0, 20.0))
        angle = offset_angle + math.radians(rng.uniform(-75.0, 75.0))

        direction = (math.cos(offset_angle), math.sin(offset_angle))
        local_stroke, params, closed, length, _local_span = make_local_initial(
            kind, local_scale, rng)
        anchor = add(parent_point, scale_vector(direction, ATTACH_OFFSET_NORM))
        world = translate_points(rotate_points(local_stroke, angle), anchor)

        if not closed and self_intersection(world):
            continue
        if centerline_crossing(world, prior, anchor):
            continue
        if not attach_clearance_ok(prior, parent, parent_point, anchor):
            continue

        trial = prior + [world]
        if bbox_span(trial) > MAX_INITIAL_SPAN:
            continue
        fitted = fit_paths(trial, 0.0, TEMPLATE_SIZE, MARGIN)
        full_mask = draw_mask(fitted, TEMPLATE_SIZE)
        if connected_components(full_mask) != 1:
            continue
        metrics = strict_addition_metrics(fitted, len(prior), parent, closed, early_exit=True)
        if not metrics["strict_ok"]:
            continue
        return InitialShape(initial_index, kind, parent, fraction,
                            ATTACH_OFFSET_NORM, parent_point, anchor, angle,
                            offset_angle, local_stroke, world, params, closed,
                            length, bbox_span([world]))

    return None


def place_branch_v2(initials: list[InitialShape], branches: list[Branch],
                    rng: random.Random, branch_index: int,
                    branch_max: float = BRANCH_LENGTH_MAX):
    existing = [initial.stroke for initial in initials] + [
        branch.stroke for branch in branches]
    initial_count = len(initials)
    for _attempt in range(500):
        weights = [4.0 if index < initial_count else 1.0
                   for index in range(len(existing))]
        parent = rng.choices(range(len(existing)), weights=weights, k=1)[0]
        parent_stroke = existing[parent]
        if rng.random() < 0.65:
            fraction = rng.uniform(0.12, 0.88)
        else:
            fraction = rng.uniform(0.0, 1.0)
        parent_point, tangent, attach_arc = point_at_fraction(parent_stroke, fraction)

        outward = None
        if parent < initial_count and initials[parent].closed:
            center = initial_center(initials[parent])
            outward = unit((parent_point[0] - center[0],
                            parent_point[1] - center[1]))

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

        length = rng.uniform(BRANCH_LENGTH_MIN, branch_max)
        kind = rng.choice(("line", "curve"))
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

        actual_length = polyline_length(points)
        if not (0.045 <= actual_length <= 0.150):
            continue
        if self_intersection(points):
            continue
        initial_tangent = (points[1][0] - points[0][0],
                           points[1][1] - points[0][1])
        initial_angle = angle_between(initial_tangent, tangent)
        if not (BRANCH_INITIAL_TANGENT_MIN_DEG <= initial_angle
                <= BRANCH_INITIAL_TANGENT_MAX_DEG):
            continue
        if bbox_span(existing + [points]) > MAX_TOTAL_SPAN:
            continue
        if not clearance_ok(existing, points, attach):
            continue
        if not attach_clearance_ok(existing, parent, parent_point, attach):
            continue
        if centerline_crossing(points, existing, attach):
            continue

        trial = existing + [points]
        fitted = fit_paths(trial, 0.0, TEMPLATE_SIZE, MARGIN)
        full_mask = draw_mask(fitted, TEMPLATE_SIZE)
        if connected_components(full_mask) != 1:
            continue
        metrics = strict_addition_metrics(fitted, len(existing), parent, False, early_exit=True)
        if not metrics["strict_ok"]:
            continue
        return Branch(branch_index, parent, fraction, kind, actual_length,
                      parent_point, ATTACH_OFFSET_NORM, attach, end, c1, c2,
                      points), attach_arc
    return None


def analyze_canonical(structure: StructureV2,
                      template: np.ndarray | None = None):
    strokes = structure.strokes
    fitted = fit_paths(strokes, 0.0, TEMPLATE_SIZE, MARGIN)
    if template is None:
        template, _, _ = render(strokes, TEMPLATE_SIZE, 0.0, crop=False)
    foreground = template < 128
    border_pixels = int(foreground[0].sum() + foreground[-1].sum()
                        + foreground[:, 0].sum() + foreground[:, -1].sum())
    connected = connected_components(template) == 1
    overall = connected and border_pixels == 0
    initial_rows = []
    branch_rows = []

    for initial in structure.initials:
        if initial.parent < 0:
            initial_rows.append({
                "structure": structure.name,
                "initial": initial.index,
                "kind": initial.kind,
                "root": 1,
                "parent": -1,
                "parent_kind": "root",
                "attach_frac": "",
                "attach_arc": "",
                "attach_offset": "",
                "parent_attach_x": "",
                "parent_attach_y": "",
                "attach_x": f"{initial.anchor[0]:.6f}",
                "attach_y": f"{initial.anchor[1]:.6f}",
                "size_span_norm": f"{initial.span:.6f}",
                "length_norm": f"{initial.length:.6f}",
                "length_px32": f"{polyline_length(fitted[initial.index]):.4f}",
                "span_px32": f"{bbox_span([fitted[initial.index]]):.4f}",
                "parent_contact_pixels": 0,
                "parent_shared_pixels": 0,
                "parent_contact_max_dist_px": "0.0000",
                "parent_contact_max_ideal_px": "0.0000",
                "parent_contact_max_arc_px": "0.0000",
                "nonparent_adjacent_pixels": 0,
                "strict_isolation": 1,
                "validation": "PASS",
            })
            continue

        metrics = strict_addition_metrics(fitted, initial.index, initial.parent,
                                          initial.closed)
        initial_fitted = fitted[initial.index]
        self_hits = 0 if initial.closed else int(self_intersection(initial_fitted))
        crossing = centerline_crossing(initial_fitted, fitted[:initial.index],
                                       initial_fitted[0])
        valid = metrics["strict_ok"] and not self_hits and not crossing
        overall = overall and valid
        initial_rows.append({
            "structure": structure.name,
            "initial": initial.index,
            "kind": initial.kind,
            "root": 0,
            "parent": initial.parent,
            "parent_kind": structure.initials[initial.parent].kind,
            "attach_frac": f"{initial.attach_frac:.6f}",
            "attach_arc": f"{point_at_fraction(structure.initials[initial.parent].stroke, initial.attach_frac)[2]:.6f}",
            "attach_offset": f"{initial.attach_offset:.6f}",
            "parent_attach_x": f"{initial.parent_point[0]:.6f}",
            "parent_attach_y": f"{initial.parent_point[1]:.6f}",
            "attach_x": f"{initial.anchor[0]:.6f}",
            "attach_y": f"{initial.anchor[1]:.6f}",
            "size_span_norm": f"{initial.span:.6f}",
            "length_norm": f"{initial.length:.6f}",
            "length_px32": f"{polyline_length(initial_fitted):.4f}",
            "span_px32": f"{bbox_span([initial_fitted]):.4f}",
            "parent_contact_pixels": metrics["parent_contacts"],
            "parent_shared_pixels": metrics["parent_shared"],
            "parent_contact_max_dist_px": f"{metrics['parent_max_distance']:.4f}",
            "parent_contact_max_ideal_px": f"{metrics['parent_max_ideal']:.4f}",
            "parent_contact_max_arc_px": f"{metrics['parent_max_arc']:.4f}",
            "nonparent_adjacent_pixels": metrics["nonparent_contacts"],
            "strict_isolation": int(metrics["strict_ok"]),
            "validation": "PASS" if valid else "FAIL",
        })

    for branch in structure.branches:
        branch_index = structure.initial_count + branch.index
        metrics = strict_addition_metrics(fitted, branch_index, branch.parent, False)
        branch_fitted = fitted[branch_index]
        self_hits = int(self_intersection(branch_fitted))
        crossing = centerline_crossing(branch_fitted, fitted[:branch_index],
                                       branch_fitted[0])
        valid = metrics["strict_ok"] and not self_hits and not crossing
        overall = overall and valid
        branch_rows.append({
            "structure": structure.name,
            "branch": branch.index,
            "parent_stroke": branch.parent,
            "parent_kind": ("initial" if branch.parent < structure.initial_count
                            else "branch"),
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
            "overlap_pixels": metrics["parent_shared"],
            "max_overlap_dist_px": f"{metrics['parent_max_distance']:.4f}",
            "max_overlap_dist_ideal_px": f"{metrics['parent_max_ideal']:.4f}",
            "max_overlap_arc_px": f"{metrics['parent_max_arc']:.4f}",
            "parent_contact_pixels": metrics["parent_contacts"],
            "parent_shared_pixels": metrics["parent_shared"],
            "parent_contact_max_dist_px": f"{metrics['parent_max_distance']:.4f}",
            "parent_contact_max_ideal_px": f"{metrics['parent_max_ideal']:.4f}",
            "parent_contact_max_arc_px": f"{metrics['parent_max_arc']:.4f}",
            "nonparent_adjacent_pixels": metrics["nonparent_contacts"],
            "nonparent_max_arc_px": "0.0000",
            "strict_isolation": int(metrics["strict_ok"]),
            "endpoint_only": int(metrics["strict_ok"] and not crossing),
            "min_clearance_px": "0.0000",
            "self_intersections": self_hits,
            "validation": "PASS" if valid else "FAIL",
        })

    return overall, initial_rows, branch_rows, {
        "connected": connected, "border_pixels": border_pixels}


def make_structure(index: int, initial_count: int, kinds: list[str],
                   rng: random.Random, mode: str = "mixed",
                   branch_count: int | None = None):
    mode_settings = {
        "open3": (1.10, (3, 4), 0.080),
        "open7": (0.85, (5, 7), 0.075),
        "closed5": (0.90, (4, 6), 0.090),
        "mixed": (1.00, (3, 6), 0.120),
        "safe": (0.80, (3, 3), 0.060),
        "n7": (0.95, (7, 7), 0.060),
        "n6": (0.68, (6, 6), 0.065),
        "n5": (0.75, (5, 5), 0.075),
    }
    factor, count_range, branch_max = mode_settings[mode]
    scale = INITIAL_SCALE[initial_count] * factor
    root = make_root(kinds[0], scale * rng.uniform(0.75, 1.20), rng)
    initials = [root]
    for initial_index in range(1, initial_count):
        placed = place_initial(initials, kinds[initial_index],
                               scale * rng.uniform(0.70, 1.25), rng,
                               initial_index)
        if placed is None:
            return None
        initials.append(placed)
    if branch_count is None:
        branch_count = rng.randint(*count_range)
    branches: list[Branch] = []
    for branch_index in range(branch_count):
        placed = place_branch_v2(initials, branches, rng, branch_index,
                                 branch_max)
        if placed is None:
            return None
        branch, _attach_arc = placed
        branches.append(branch)
    structure = StructureV2(index, initials, branches, rng.randrange(2 ** 31))
    ok, _initial_rows, _branch_rows, _details = analyze_canonical(structure)
    return structure if ok else None


def deform_local_initial(initial: InitialShape, rng: random.Random):
    if initial.kind == "circle":
        center = (initial.params["radius"], 0.0)
        phase = rng.uniform(0.0, math.tau)
        wobble = rng.uniform(-INITIAL_RADIAL_JITTER, INITIAL_RADIAL_JITTER)
        points = []
        for step in range(65):
            t = math.pi + math.tau * step / 64.0
            radius = initial.params["radius"] * (1.0 + wobble * math.sin(3.0 * t + phase))
            points.append((center[0] + math.cos(t) * radius,
                           center[1] + math.sin(t) * radius))
        anchor = points[0]
        return [(point[0] - anchor[0], point[1] - anchor[1]) for point in points]
    if initial.kind == "square":
        corners = [(x + rng.uniform(-INITIAL_POSITION_JITTER, INITIAL_POSITION_JITTER),
                    y + rng.uniform(-INITIAL_POSITION_JITTER, INITIAL_POSITION_JITTER))
                   for x, y in initial.params["corners"]]
        points = corners + [corners[0]]
        anchor = points[0]
        return [(point[0] - anchor[0], point[1] - anchor[1]) for point in points]
    if initial.kind == "line":
        length = initial.params["length"]
        first = (rng.uniform(-INITIAL_POSITION_JITTER, INITIAL_POSITION_JITTER),
                 rng.uniform(-INITIAL_POSITION_JITTER, INITIAL_POSITION_JITTER))
        second = (length + rng.uniform(-INITIAL_POSITION_JITTER, INITIAL_POSITION_JITTER),
                  rng.uniform(-INITIAL_POSITION_JITTER, INITIAL_POSITION_JITTER))
        return [(0.0, 0.0), (second[0] - first[0], second[1] - first[1])]
    c1 = (initial.params["c1"][0] + rng.uniform(-INITIAL_CURVE_JITTER, INITIAL_CURVE_JITTER),
          initial.params["c1"][1] + rng.uniform(-INITIAL_CURVE_JITTER, INITIAL_CURVE_JITTER))
    c2 = (initial.params["c2"][0] + rng.uniform(-INITIAL_CURVE_JITTER, INITIAL_CURVE_JITTER),
          initial.params["c2"][1] + rng.uniform(-INITIAL_CURVE_JITTER, INITIAL_CURVE_JITTER))
    second = (initial.params["length"] + rng.uniform(-INITIAL_POSITION_JITTER, INITIAL_POSITION_JITTER),
              rng.uniform(-INITIAL_POSITION_JITTER, INITIAL_POSITION_JITTER))
    points = bezier((0.0, 0.0), second, c1, c2)
    return points


def case_paths_v2(structure: StructureV2, rng: random.Random):
    deformed = []
    for initial in structure.initials:
        local = deform_local_initial(initial, rng)
        rotated = rotate_points(local, initial.angle)
        if initial.parent < 0:
            center = bbox_center(rotated)
            translation = (initial.root_center[0] - center[0],
                           initial.root_center[1] - center[1])
            deformed.append(translate_points(rotated, translation))
        else:
            parent = deformed[initial.parent]
            parent_point = point_at_fraction(parent, initial.attach_frac)[0]
            direction = (math.cos(initial.attach_angle), math.sin(initial.attach_angle))
            anchor = add(parent_point, scale_vector(direction, initial.attach_offset))
            deformed.append(translate_points(rotated, anchor))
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


def case_topology_ok_v2(structure: StructureV2, paths) -> bool:
    for initial in structure.initials:
        if initial.parent < 0:
            continue
        stroke = paths[initial.index]
        if not initial.closed and self_intersection(stroke):
            return False
        if centerline_crossing(stroke, paths[:initial.index], stroke[0]):
            return False
    for branch in structure.branches:
        branch_index = structure.initial_count + branch.index
        stroke = paths[branch_index]
        if self_intersection(stroke):
            return False
        if centerline_crossing(stroke, paths[:branch_index], stroke[0]):
            return False
    return True


def contact_sheet(structure: StructureV2, template: np.ndarray, cases: list[Case],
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
    branch_lengths = [branch.length for branch in structure.branches]
    line_one = (f"{structure.name} init={structure.initial_count} "
                f"ikinds={','.join(initial.kind for initial in structure.initials)} "
                f"branches={len(structure.branches)} "
                f"bkinds={','.join(branch.kind for branch in structure.branches)}")
    line_two = (f"nodes={structure.nodes} edges={structure.edges} "
                f"loops={structure.loops} primitives={','.join(structure.primitives)} "
                f"blen={min(branch_lengths):.3f}-{max(branch_lengths):.3f}")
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


def structure_json(structure: StructureV2, template_digest: str) -> dict:
    return {
        "index": structure.index,
        "name": structure.name,
        "seed": structure.seed,
        "initial_count": structure.initial_count,
        "initial_kinds": [initial.kind for initial in structure.initials],
        "initials": [
            {
                "index": initial.index,
                "kind": initial.kind,
                "parent": initial.parent,
                "attach_frac": initial.attach_frac,
                "attach_offset": initial.attach_offset,
                "parent_point": initial.parent_point,
                "anchor": initial.anchor,
                "angle": initial.angle,
                "attach_angle": initial.attach_angle,
                "local_stroke": initial.local_stroke,
                "stroke": initial.stroke,
                "params": initial.params,
                "closed": initial.closed,
                "length": initial.length,
                "span": initial.span,
                "root_center": initial.root_center,
            }
            for initial in structure.initials
        ],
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


def make_plans(seed: int):
    plan_rng = random.Random(seed ^ 0x5EED)
    k_values = [2] * 50 + [3] * 50
    plan_rng.shuffle(k_values)
    n_by_k = {
        2: [4] * 5 + [5] * 10 + [6] * 15 + [7] * 20,
        3: [3] * 20 + [4] * 15 + [5] * 10 + [6] * 5,
    }
    for values in n_by_k.values():
        plan_rng.shuffle(values)
    open_modes = ["open3", "closed5", "mixed"]
    plans = []
    for k in k_values:
        n = n_by_k[k].pop()
        if n == 7:
            mode = "n7"
            kinds = [plan_rng.choice(("circle", "square")) for _ in range(k)]
        elif n == 6:
            mode = "n6"
            source_kinds = (("circle", "square") if k == 3 else ("line", "curve"))
            kinds = [plan_rng.choice(source_kinds) for _ in range(k)]
        elif n == 5:
            mode = "n5"
            kinds = [plan_rng.choice(INITIAL_KINDS) for _ in range(k)]
        else:
            mode = plan_rng.choice(open_modes)
            if mode == "open3":
                kinds = [plan_rng.choice(("line", "curve")) for _ in range(k)]
            elif mode == "closed5":
                kinds = [plan_rng.choice(("circle", "square")) for _ in range(k)]
            else:
                kinds = [plan_rng.choice(INITIAL_KINDS) for _ in range(k)]
        plans.append((k, kinds, n, mode))
    plan_rng.shuffle(plans)
    return plans


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--structures", type=int, default=100)
    parser.add_argument("--template-size", type=int, default=TEMPLATE_SIZE)
    parser.add_argument("--groups", type=int, default=GROUPS)
    parser.add_argument("--seed", type=int, default=16)
    parser.add_argument("--resolutions", default=",".join(map(str, RESOLUTIONS)))
    parser.add_argument("--rotations", default=",".join(map(str, ROTATIONS)))
    args = parser.parse_args()

    if args.template_size != TEMPLATE_SIZE:
        raise SystemExit("this corpus is fixed at template size 32")
    out_dir = Path(args.out).resolve()
    if out_dir in {path.resolve() for path in FORBIDDEN_OUT}:
        raise SystemExit(f"refusing to overwrite protected corpus: {out_dir}")

    started = time.time()
    timing = {"structure": 0.0, "template": 0.0, "cases": 0.0, "io": 0.0}
    rng = random.Random(args.seed)
    plans = make_plans(args.seed)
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
    initial_metadata = []
    branch_metadata = []
    structures = {}
    templates = {}
    template_hashes = set()
    case_hashes = {}

    selected_plans = plans[:args.structures]
    for index, (initial_count, planned_kinds, planned_n, mode) in enumerate(selected_plans):
        accepted = None
        for structure_attempt in range(240):
            if structure_attempt < 4:
                kinds = planned_kinds
                mode_attempt = mode
                n_attempt = planned_n
            else:
                if planned_n >= 5:
                    source_kinds = (("circle", "square")
                                    if initial_count == 3 else ("line", "curve"))
                    kinds = [rng.choice(source_kinds)
                             for _ in range(initial_count)]
                    reduce_after = 40 if initial_count == 3 else 160
                    if structure_attempt >= reduce_after and planned_n > 5:
                        n_attempt = planned_n - 1
                    else:
                        n_attempt = planned_n
                    mode_attempt = f"n{n_attempt}"
                else:
                    kinds = [rng.choice(INITIAL_KINDS)
                             for _ in range(initial_count)]
                    n_attempt = planned_n
                    mode_attempt = "safe"
            structure_started = time.time()
            candidate = make_structure(index, initial_count, kinds, rng,
                                       mode_attempt, n_attempt)
            timing["structure"] += time.time() - structure_started
            if candidate is None:
                continue
            template_started = time.time()
            template, _width, template_connected = render(
                candidate.strokes, TEMPLATE_SIZE, 0.0, crop=False)
            template_digest = hashlib.sha256(
                template.shape.__repr__().encode("ascii") + template.tobytes()).hexdigest()
            if not template_connected or template_digest in template_hashes:
                continue
            ok, initial_rows, branch_rows, _details = analyze_canonical(
                candidate, template)
            timing["template"] += time.time() - template_started
            if not ok:
                continue

            cases_started = time.time()
            local_cases = []
            valid_structure = True
            for resolution in resolutions:
                for group in groups:
                    placement = None
                    for attempt in range(160):
                        case_seed = (candidate.seed ^ (resolution * 131)
                                     ^ (group * 977) ^ (attempt * 104729))
                        angle = rotations[(group - 1) % len(rotations)] + attempt * 0.25
                        paths = case_paths_v2(candidate, random.Random(case_seed))
                        if not case_topology_ok_v2(candidate, paths):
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
            timing["cases"] += time.time() - cases_started
            if not valid_structure:
                continue
            accepted = (candidate, template, template_digest, initial_rows,
                        branch_rows, local_cases)
            break

        if accepted is None:
            raise RuntimeError(
                f"could not create a complete v3 structure for {index}")

        io_started = time.time()
        (candidate, template, template_digest, initial_rows, branch_rows,
         local_cases) = accepted
        template_hashes.add(template_digest)
        template_path = template_dir / f"{candidate.name}_template.png"
        Image.fromarray(template).save(template_path)
        templates[candidate.name] = template
        structures[candidate.name] = structure_json(candidate, template_digest)
        initial_metadata.extend(initial_rows)
        branch_metadata.extend(branch_rows)

        cases = []
        initial_spans = [initial.span for initial in candidate.initials]
        initial_lengths = [initial.length for initial in candidate.initials]
        branch_lengths = [branch.length for branch in candidate.branches]
        initial_attach = ";".join(
            f"{initial.index}:{initial.parent}@{initial.attach_frac:.4f}"
            for initial in candidate.initials if initial.parent >= 0)
        branch_attach = ";".join(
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
                "radial_jitter": INITIAL_RADIAL_JITTER,
                "connected": 1,
                "size": f"{case_image.shape[1]}x{case_image.shape[0]}",
                "path": str(case_path.relative_to(out_dir)),
                "source": "branch_v3",
                "initial_count": candidate.initial_count,
                "initial_kinds": ",".join(initial.kind for initial in candidate.initials),
                "initial_span_min": f"{min(initial_spans):.6f}",
                "initial_span_max": f"{max(initial_spans):.6f}",
                "initial_length_min": f"{min(initial_lengths):.6f}",
                "initial_length_max": f"{max(initial_lengths):.6f}",
                "branches": len(candidate.branches),
                "branch_kinds": ",".join(branch.kind for branch in candidate.branches),
                "branch_length_min": f"{min(branch_lengths):.6f}",
                "branch_length_max": f"{max(branch_lengths):.6f}",
                "initial_attach_info": initial_attach,
                "branch_attach_info": branch_attach,
                "uncropped_border_px": border_pixels,
                "case_seed": case_seed,
            })
        contact_sheet(candidate, template, cases, resolutions, groups, out_dir)
        timing["io"] += time.time() - io_started
        if (index + 1) % 10 == 0 or index + 1 == args.structures:
            print(f"structure {index + 1}/{args.structures} "
                  f"(k={candidate.initial_count}, n={len(candidate.branches)}, "
                  f"ikinds={','.join(initial.kind for initial in candidate.initials)})",
                  flush=True)

    with (out_dir / "manifest.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=MANIFEST_FIELDS, delimiter="\t")
        writer.writeheader()
        writer.writerows(manifest)
    with (out_dir / "initial_metadata.tsv").open("w", encoding="utf-8",
                                                 newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=INITIAL_METADATA_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(initial_metadata)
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
          "initials", len(initial_metadata), "branches", len(branch_metadata),
          "elapsed_sec", round(elapsed, 2))
    print("seed", args.seed, "resolutions", resolutions, "groups", len(groups),
          "rotations", rotations)
    timing["total"] = round(time.time() - started, 2)
    timing["structure"] = round(timing["structure"], 2)
    timing["template"] = round(timing["template"], 2)
    timing["cases"] = round(timing["cases"], 2)
    timing["io"] = round(timing["io"], 2)
    print("timing", timing)
    (out_dir / "timing.json").write_text(json.dumps(timing, indent=2) + "\n",
                                         encoding="utf-8")


if __name__ == "__main__":
    main()




