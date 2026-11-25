#!/usr/bin/env python3
"""CPU-only validation for the graph-branch synthetic corpus.

The checks below read the saved corpus only.  They re-render canonical templates
from ``structures.json`` and reconstruct every case from its recorded
``case_seed`` so the saved PNGs are verified rather than trusted.  Canonical
branches are checked with a one-pixel 8-neighbourhood dilation: shared and
8-adjacent pixels are allowed only against the parent inside a 2 px endpoint
zone, and never against a non-parent stroke.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import random
import statistics
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

import topo_raster_data as shared_data
from topo_synthetic_generator import ROTATIONS, RESOLUTIONS, connected_components, fit_paths, render
from topo_branch_generator import (
    BRANCH_N_MAX,
    BRANCH_N_MIN,
    Branch,
    BranchStructure,
    case_paths,
    point_at_fraction,
    render_case,
)

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "build/topo_synthetic_branch_raster"
TEMPLATE_SIZE = 32
STROKE_WIDTH = 2
ENDPOINT_NEIGHBORHOOD_PX = 2.0
GROUPS = (1, 2, 3, 4, 5, 6)
REQUIRED_FIELDS = [
    "structure", "template", "template_connected", "template_size", "resolution",
    "group", "rotation", "nodes", "edges", "edge_kinds", "primitives", "loops",
    "width", "position_jitter", "curve_jitter", "radial_jitter", "connected",
    "size", "path",
]
CONTACT_SIZE = (664, 730)
OVERVIEW_SIZE = (660, 800)


def fail(failures: list[str], message: str):
    failures.append(message)


def read_mask(path: Path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image.convert("L")).copy()


def draw_mask(fitted_strokes, resolution: int = TEMPLATE_SIZE) -> np.ndarray:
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


def diagonal_adjacent(foreground: np.ndarray) -> np.ndarray:
    result = np.zeros_like(foreground)
    height, width = foreground.shape
    for dy in (-1, 1):
        for dx in (-1, 1):
            shifted = np.zeros_like(foreground)
            dst_y = slice(max(0, dy), height + min(0, dy))
            dst_x = slice(max(0, dx), width + min(0, dx))
            src_y = slice(max(0, -dy), height - max(0, dy))
            src_x = slice(max(0, -dx), width - max(0, dx))
            shifted[dst_y, dst_x] = foreground[src_y, src_x]
            result |= shifted
    return result


def cumulative(points):
    values = [0.0]
    for first, second in zip(points, points[1:]):
        values.append(values[-1] + math.dist(first, second))
    return values


def length(points) -> float:
    return cumulative(points)[-1]


def project(point, polyline):
    values = cumulative(polyline)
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
            best_arc = values[index] + t * math.hypot(vx, vy)
    return best_distance, best_arc


def point_segment_distance(point, first, second) -> float:
    vx, vy = second[0] - first[0], second[1] - first[1]
    wx, wy = point[0] - first[0], point[1] - first[1]
    length_sq = vx * vx + vy * vy
    t = 0.0 if length_sq <= 1e-18 else max(
        0.0, min(1.0, (wx * vx + wy * vy) / length_sq))
    return math.hypot(point[0] - (first[0] + t * vx),
                      point[1] - (first[1] + t * vy))


def point_polyline_distance(point, polyline) -> float:
    return min(point_segment_distance(point, first, second)
               for first, second in zip(polyline, polyline[1:]))


def intersection(first_a, first_b, second_a, second_b, epsilon=1e-9):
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


def self_intersection(points) -> bool:
    segments = list(zip(points, points[1:]))
    for first in range(len(segments)):
        for second in range(first + 1, len(segments)):
            if second == first + 1:
                continue
            if intersection(*segments[first], *segments[second]) is not None:
                return True
    return False


def centerline_crossing(branch_points, prior, attach) -> bool:
    for stroke in prior:
        for first in range(len(branch_points) - 1):
            for second in range(len(stroke) - 1):
                hit = intersection(branch_points[first], branch_points[first + 1],
                                   stroke[second], stroke[second + 1])
                if hit is None:
                    continue
                if math.dist(hit, attach) <= 1e-6:
                    continue
                return True
    return False


def describe(values) -> dict:
    ordered = sorted(values)
    if not ordered:
        return {"count": 0}
    result = {
        "count": len(ordered),
        "min": ordered[0],
        "p05": ordered[len(ordered) // 20],
        "median": statistics.median(ordered),
        "p95": ordered[len(ordered) * 19 // 20],
        "max": ordered[-1],
        "mean": statistics.fmean(ordered),
    }
    return {key: round(value, 6) if isinstance(value, float) else value
            for key, value in result.items()}


def digest(array: np.ndarray) -> bytes:
    return hashlib.sha256(array.shape.__repr__().encode("ascii") + array.tobytes()).digest()


def load_structure(name: str, raw: dict) -> BranchStructure:
    branches = []
    for index, item in enumerate(raw["branches"]):
        branches.append(Branch(
            index=int(item["index"]),
            parent=int(item["parent"]),
            attach_frac=float(item["attach_frac"]),
            kind=item["kind"],
            length=float(item["length"]),
            parent_point=tuple(float(value) for value in item["parent_point"]),
            attach_offset=float(item["attach_offset"]),
            attach=tuple(float(value) for value in item["attach"]),
            end=tuple(float(value) for value in item["end"]),
            c1=None if item["c1"] is None else tuple(float(value) for value in item["c1"]),
            c2=None if item["c2"] is None else tuple(float(value) for value in item["c2"]),
            stroke=[(float(point[0]), float(point[1])) for point in item["stroke"]],
        ))
    if [branch.index for branch in branches] != list(range(len(branches))):
        raise ValueError(f"{name}: branch indices are not sequential")
    return BranchStructure(
        index=int(raw["index"]),
        base_kind=raw["base_kind"],
        base_strokes=[[(float(point[0]), float(point[1])) for point in stroke]
                      for stroke in raw["base_strokes"]],
        base_params=raw["base_params"],
        branches=branches,
        seed=int(raw["seed"]),
    )


def canonical_branch_checks(structure: BranchStructure):
    strokes = structure.strokes
    fitted = fit_paths(strokes, 0.0, TEMPLATE_SIZE, 2)
    results = []
    for branch in structure.branches:
        branch_index = structure.base_count + branch.index
        branch_fg = draw_mask([fitted[branch_index]]) < 128
        attach = fitted[branch_index][0]
        attach_pixel = (round(attach[0]), round(attach[1]))
        arc_by_pixel = {}
        for y, x in zip(*np.where(branch_fg)):
            _, arc = project((float(x), float(y)), fitted[branch_index])
            arc_by_pixel[(int(x), int(y))] = arc

        overlap_pixels = 0
        max_distance = 0.0
        max_ideal = 0.0
        max_arc = 0.0
        parent_contacts = 0
        parent_shared = 0
        parent_max_distance = 0.0
        parent_max_ideal = 0.0
        parent_max_arc = 0.0
        parent_violations = 0
        nonparent_contacts = 0
        nonparent_shared = 0
        nonparent_max_arc = 0.0
        diagonal_outside = 0
        nonparent_diagonal = 0
        diagonal_max_arc = 0.0
        for index in range(branch_index):
            stroke_fg = draw_mask([fitted[index]]) < 128
            contacts = branch_fg & dilate8(stroke_fg)
            shared = branch_fg & stroke_fg
            diagonal = branch_fg & diagonal_adjacent(stroke_fg)
            for y, x in zip(*np.where(diagonal)):
                arc = arc_by_pixel[(int(x), int(y))]
                if index == branch.parent:
                    if arc > ENDPOINT_NEIGHBORHOOD_PX + 1e-9:
                        diagonal_outside += 1
                        diagonal_max_arc = max(diagonal_max_arc, arc)
                else:
                    nonparent_diagonal += 1
            if index == branch.parent:
                parent_shared += int(shared.sum())
                overlap_pixels += int(shared.sum())
                for y, x in zip(*np.where(shared)):
                    arc = arc_by_pixel[(int(x), int(y))]
                    max_distance = max(
                        max_distance,
                        math.hypot(x - attach_pixel[0], y - attach_pixel[1]))
                    max_ideal = max(max_ideal,
                                    math.hypot(x - attach[0], y - attach[1]))
                    max_arc = max(max_arc, arc)
                for y, x in zip(*np.where(contacts)):
                    arc = arc_by_pixel[(int(x), int(y))]
                    distance = math.hypot(x - attach_pixel[0], y - attach_pixel[1])
                    ideal = math.hypot(x - attach[0], y - attach[1])
                    parent_contacts += 1
                    parent_max_distance = max(parent_max_distance, distance)
                    parent_max_ideal = max(parent_max_ideal, ideal)
                    parent_max_arc = max(parent_max_arc, arc)
                    if (arc > ENDPOINT_NEIGHBORHOOD_PX + 1e-9
                            or distance > ENDPOINT_NEIGHBORHOOD_PX + 1e-9
                            or ideal > ENDPOINT_NEIGHBORHOOD_PX + 1e-9):
                        parent_violations += 1
            else:
                nonparent_shared += int(shared.sum())
                for y, x in zip(*np.where(contacts)):
                    nonparent_contacts += 1
                    nonparent_max_arc = max(
                        nonparent_max_arc, arc_by_pixel[(int(x), int(y))])

        self_hits = self_intersection(fitted[branch_index])
        crossing = centerline_crossing(fitted[branch_index], fitted[:branch_index],
                                       attach)
        values = cumulative(fitted[branch_index])
        clearances = [
            min(point_polyline_distance(point, stroke)
                for stroke in fitted[:branch_index])
            for point, arc in zip(fitted[branch_index], values)
            if arc > ENDPOINT_NEIGHBORHOOD_PX
        ]
        min_clearance = min(clearances) if clearances else -1.0
        strict_ok = (parent_contacts > 0
                     and parent_shared > 0
                     and parent_violations == 0
                     and parent_max_distance <= ENDPOINT_NEIGHBORHOOD_PX + 1e-9
                     and parent_max_ideal <= ENDPOINT_NEIGHBORHOOD_PX + 1e-9
                     and parent_max_arc <= ENDPOINT_NEIGHBORHOOD_PX + 1e-9
                     and nonparent_contacts == 0)
        endpoint_ok = strict_ok and not crossing
        valid = endpoint_ok and not self_hits
        results.append({
            "branch": branch.index,
            "overlap_pixels": overlap_pixels,
            "max_distance": max_distance,
            "max_ideal": max_ideal,
            "max_arc": max_arc,
            "parent_contacts": parent_contacts,
            "parent_shared": parent_shared,
            "parent_max_distance": parent_max_distance,
            "parent_max_ideal": parent_max_ideal,
            "parent_max_arc": parent_max_arc,
            "parent_violations": parent_violations,
            "nonparent_contacts": nonparent_contacts,
            "nonparent_shared": nonparent_shared,
            "nonparent_max_arc": nonparent_max_arc,
            "diagonal_outside": diagonal_outside,
            "nonparent_diagonal": nonparent_diagonal,
            "diagonal_max_arc": diagonal_max_arc,
            "strict_ok": bool(strict_ok),
            "self_intersections": int(self_hits),
            "crossing": bool(crossing),
            "min_clearance": min_clearance,
            "endpoint_only": bool(endpoint_ok),
            "valid": bool(valid),
        })
    return results, fitted


def current_generator_sample():
    import topo_synthetic_generator as current

    rng = random.Random(13)
    normalized = []
    pixels = []
    for index in range(100):
        structure = current.make_structure(index, rng)
        for edge in structure.edges:
            normalized.append(math.dist(structure.nodes[edge.a],
                                        structure.nodes[edge.b]))
        fitted = current.fit_paths(structure.paths, 0.0, 32, 2)
        for edge_index in range(len(structure.edges)):
            pixels.append(length(fitted[edge_index]))
    return describe(normalized), describe(pixels)


def main() -> int:
    started = time.time()
    failures: list[str] = []
    manifest_path = CORPUS / "manifest.tsv"
    structures_path = CORPUS / "structures.json"
    metadata_path = CORPUS / "branch_metadata.tsv"
    for path in (manifest_path, structures_path, metadata_path):
        if not path.exists():
            print(f"FAIL missing {path}")
            return 1

    rows = list(csv.DictReader(manifest_path.open(encoding="utf-8"), delimiter="\t"))
    metadata = list(csv.DictReader(metadata_path.open(encoding="utf-8"),
                                   delimiter="\t"))
    raw_structures = json.loads(structures_path.read_text(encoding="utf-8"))

    for field in REQUIRED_FIELDS:
        if not rows or field not in rows[0]:
            fail(failures, f"manifest missing required column {field!r}")

    original_synthetic_dir = shared_data.SYNTHETIC_DIR
    try:
        shared_data.SYNTHETIC_DIR = CORPUS
        loader_items = shared_data.load_synthetic()
    finally:
        shared_data.SYNTHETIC_DIR = original_synthetic_dir
    loader_structures = len({item.structure for item in loader_items})
    if len(loader_items) != 2400:
        fail(failures, f"shared loader returned {len(loader_items)} items, expected 2400")
    if loader_structures != 100:
        fail(failures, f"shared loader returned {loader_structures} structures, expected 100")

    expected_names = [f"b{index:03d}" for index in range(100)]
    structures = sorted({row["structure"] for row in rows})
    if structures != expected_names:
        fail(failures, f"structure names mismatch: {len(structures)} names")
    if set(raw_structures) != set(structures):
        fail(failures, "structures.json keys do not match manifest structures")
    if len(rows) != 3600:
        fail(failures, f"manifest rows {len(rows)} != 3600")
    if len(metadata) != sum(len(raw_structures[name]["branches"])
                            for name in raw_structures):
        fail(failures, "branch_metadata row count does not match structures.json")

    template_dir = CORPUS / "templates"
    case_dir = CORPUS / "cases"
    contact_files = sorted(CORPUS.glob("b*_contact.png"))
    template_files = sorted(template_dir.glob("b*_template.png"))
    case_files = sorted(case_dir.glob("b*_*.png"))
    if len(template_files) != 100:
        fail(failures, f"template files {len(template_files)} != 100")
    if len(case_files) != 3600:
        fail(failures, f"case files {len(case_files)} != 3600")
    if len(contact_files) != 100:
        fail(failures, f"contact sheets {len(contact_files)} != 100")
    overview_path = CORPUS / "templates_overview.png"
    if not overview_path.exists():
        fail(failures, "templates_overview.png missing")
    else:
        with Image.open(overview_path) as image:
            if image.size != OVERVIEW_SIZE:
                fail(failures, f"overview size {image.size} != {OVERVIEW_SIZE}")

    meta_by_key = {(row["structure"], int(row["branch"])): row for row in metadata}
    if len(meta_by_key) != len(metadata):
        fail(failures, "duplicate branch_metadata keys")

    template_digests: dict[bytes, str] = {}
    case_digests: dict[bytes, str] = {}
    template_duplicate_count = 0
    cross_structure_case_duplicate_count = 0
    within_structure_duplicates = 0
    case_branch_lengths = []
    overlap_counts = []
    overlap_distances = []
    overlap_arcs = []
    overlap_clearances = []
    parent_contact_counts = []
    parent_contact_distances = []
    parent_contact_ideals = []
    parent_contact_arcs = []
    nonparent_contact_counts = []
    endpoint_only_branches = 0
    strict_isolation_branches = 0
    reviewer_diagonal_contacts = 0
    reviewer_diagonal_branches: set[tuple[str, int]] = set()
    reviewer_nonparent_diagonal = 0
    reviewer_diagonal_max_arc = 0.0
    case_self_intersections = 0
    case_crossings = 0
    case_overlap_shared = []
    case_overlap_distances = []
    case_overlap_arcs = []
    case_overlap_case_max: dict[tuple[str, int], float] = {}
    connected_templates = 0
    connected_cases = 0
    clipped_templates = 0
    clipped_cases = 0
    branch_normalized = []
    branch_pixels = []
    branch_kind_counts: dict[str, int] = {}
    parent_kind_counts: dict[str, int] = {}
    base_kind_counts: dict[str, int] = {}
    n_counts: dict[int, int] = {}
    rotation_retries = 0
    case_rows_by_structure: dict[str, int] = {}
    structures_ok = {}
    reconstructed_cases = 0

    for name in structures:
        raw = raw_structures[name]
        structure = load_structure(name, raw)
        structures_ok[name] = structure
        branch_count = len(structure.branches)
        n_counts[branch_count] = n_counts.get(branch_count, 0) + 1
        if not (BRANCH_N_MIN <= branch_count <= BRANCH_N_MAX):
            fail(failures, f"{name}: branch count {branch_count} outside range")
        if structure.base_kind not in ("circle", "square", "line", "curve"):
            fail(failures, f"{name}: invalid base kind {structure.base_kind}")
        base_kind_counts[structure.base_kind] = base_kind_counts.get(structure.base_kind, 0) + 1
        for branch in structure.branches:
            if branch.kind not in ("line", "curve"):
                fail(failures, f"{name}: invalid branch kind {branch.kind}")
            branch_kind_counts[branch.kind] = branch_kind_counts.get(branch.kind, 0) + 1
            if not (0.05 <= branch.length <= 0.13):
                fail(failures, f"{name} branch {branch.index}: length {branch.length}")
            if not (0 <= branch.parent < structure.base_count + branch.index):
                fail(failures, f"{name} branch {branch.index}: parent index")
            parent_kind = ("base" if branch.parent < structure.base_count else "branch")
            parent_kind_counts[parent_kind] = parent_kind_counts.get(parent_kind, 0) + 1
            branch_normalized.append(branch.length)

        template_path = template_dir / f"{name}_template.png"
        if not template_path.exists():
            fail(failures, f"{name}: missing template {template_path}")
            continue
        template = read_mask(template_path)
        recomputed, width, connected = render(structure.strokes, TEMPLATE_SIZE, 0.0,
                                              crop=False)
        if not np.array_equal(template, recomputed):
            fail(failures, f"{name}: saved template differs from structures.json render")
        if connected and connected_components(template) == 1:
            connected_templates += 1
        else:
            fail(failures, f"{name}: canonical template is not one 8-connected component")
        foreground = template < 128
        border = int(foreground[0].sum() + foreground[-1].sum()
                     + foreground[:, 0].sum() + foreground[:, -1].sum())
        if border:
            clipped_templates += 1
            fail(failures, f"{name}: canonical template has {border} border pixels")
        template_digest = digest(template)
        owner = template_digests.get(template_digest)
        if owner is not None:
            template_duplicate_count += 1
            fail(failures, f"{name}: template duplicates {owner}")
        template_digests[template_digest] = name
        if "template_sha256" in raw and raw["template_sha256"] != template_digest.hex():
            fail(failures, f"{name}: structures.json template hash mismatch")

        branch_results, fitted = canonical_branch_checks(structure)
        for branch, result in zip(structure.branches, branch_results):
            branch_index = structure.base_count + branch.index
            branch_pixels.append(length(fitted[branch_index]))
            overlap_counts.append(result["overlap_pixels"])
            overlap_distances.append(result["max_distance"])
            overlap_arcs.append(result["max_arc"])
            overlap_clearances.append(result["min_clearance"])
            parent_contact_counts.append(result["parent_contacts"])
            parent_contact_distances.append(result["parent_max_distance"])
            parent_contact_ideals.append(result["parent_max_ideal"])
            parent_contact_arcs.append(result["parent_max_arc"])
            nonparent_contact_counts.append(result["nonparent_contacts"])
            if result["strict_ok"]:
                strict_isolation_branches += 1
            if result["endpoint_only"]:
                endpoint_only_branches += 1
            if result["diagonal_outside"]:
                reviewer_diagonal_contacts += result["diagonal_outside"]
                reviewer_diagonal_branches.add((name, branch.index))
                reviewer_diagonal_max_arc = max(reviewer_diagonal_max_arc,
                                                result["diagonal_max_arc"])
            reviewer_nonparent_diagonal += result["nonparent_diagonal"]
            if not result["valid"]:
                fail(failures, f"{name} branch {branch.index}: endpoint/intersection check")
            metadata_row = meta_by_key.get((name, branch.index))
            if metadata_row is None:
                fail(failures, f"{name} branch {branch.index}: missing metadata row")
                continue
            expected = {
                "overlap_pixels": result["overlap_pixels"],
                "parent_contact_pixels": result["parent_contacts"],
                "parent_shared_pixels": result["parent_shared"],
                "nonparent_adjacent_pixels": result["nonparent_contacts"],
                "strict_isolation": int(result["strict_ok"]),
                "endpoint_only": int(result["endpoint_only"]),
                "self_intersections": result["self_intersections"],
                "validation": "PASS" if result["valid"] else "FAIL",
                "parent_stroke": branch.parent,
                "kind": branch.kind,
                "parent_kind": ("base_" + structure.base_kind
                                if branch.parent < structure.base_count else "branch"),
            }
            for key, value in expected.items():
                if metadata_row.get(key) != str(value):
                    fail(failures, f"{name} branch {branch.index}: metadata {key}")
            _, _, attach_arc = point_at_fraction(structure.strokes[branch.parent],
                                                 branch.attach_frac)
            if result["parent_max_arc"] > ENDPOINT_NEIGHBORHOOD_PX + 1e-9:
                fail(failures, f"{name} branch {branch.index}: parent contact arc outside endpoint zone")
            if result["parent_max_distance"] > ENDPOINT_NEIGHBORHOOD_PX + 1e-9:
                fail(failures, f"{name} branch {branch.index}: parent contact distance outside endpoint zone")
            if result["parent_max_ideal"] > ENDPOINT_NEIGHBORHOOD_PX + 1e-9:
                fail(failures, f"{name} branch {branch.index}: parent contact ideal distance outside endpoint zone")
            if result["nonparent_contacts"]:
                fail(failures, f"{name} branch {branch.index}: non-parent adjacency")
            if result["parent_shared"] == 0:
                fail(failures, f"{name} branch {branch.index}: no shared parent pixel")
            for key, value in (
                    ("max_overlap_dist_px", result["max_distance"]),
                    ("max_overlap_dist_ideal_px", result["max_ideal"]),
                    ("max_overlap_arc_px", result["max_arc"]),
                    ("parent_contact_max_dist_px", result["parent_max_distance"]),
                    ("parent_contact_max_ideal_px", result["parent_max_ideal"]),
                    ("parent_contact_max_arc_px", result["parent_max_arc"]),
                    ("nonparent_max_arc_px", result["nonparent_max_arc"]),
                    ("length_px32", length(fitted[branch_index])),
                    ("length_norm", branch.length),
                    ("attach_frac", branch.attach_frac),
                    ("attach_arc", attach_arc),
                    ("attach_offset", branch.attach_offset),
                    ("parent_attach_x", branch.parent_point[0]),
                    ("parent_attach_y", branch.parent_point[1]),
                    ("attach_x", branch.attach[0]),
                    ("attach_y", branch.attach[1]),
                    ("min_clearance_px", result["min_clearance"])):
                try:
                    recorded = float(metadata_row[key])
                except (KeyError, ValueError):
                    fail(failures, f"{name} branch {branch.index}: metadata {key} missing")
                    continue
                if abs(recorded - value) > 5e-4:
                    fail(failures, f"{name} branch {branch.index}: {key} mismatch")

        contact_path = CORPUS / f"{name}_contact.png"
        if not contact_path.exists():
            fail(failures, f"{name}: contact sheet missing")
        else:
            with Image.open(contact_path) as image:
                if image.size != CONTACT_SIZE:
                    fail(failures, f"{name}: contact size {image.size} != {CONTACT_SIZE}")
                grayscale = np.asarray(image.convert("L"))
                if grayscale[0, 0] != 255:
                    fail(failures, f"{name}: contact background is not white")

        structure_rows = [row for row in rows if row["structure"] == name]
        case_rows_by_structure[name] = len(structure_rows)
        if len(structure_rows) != 36:
            fail(failures, f"{name}: case rows {len(structure_rows)} != 36")
            continue
        seen_keys = set()
        for row in structure_rows:
            key = (int(row["resolution"]), int(row["group"]))
            if key in seen_keys:
                fail(failures, f"{name}: duplicate case key {key}")
            seen_keys.add(key)
            resolution, group = key
            if resolution not in RESOLUTIONS or group not in GROUPS:
                fail(failures, f"{name}: invalid case key {key}")
                continue
            nominal = ROTATIONS[(group - 1) % len(ROTATIONS)]
            actual = float(row["rotation"])
            delta = actual - nominal
            if not (0.0 <= delta < 40.0 and
                    abs(delta / 0.25 - round(delta / 0.25)) < 1e-6):
                fail(failures, f"{name} {key}: bad actual rotation {actual}")
            if abs(delta) > 1e-9:
                rotation_retries += 1
            if row.get("source") != "branch":
                fail(failures, f"{name} {key}: source")
            if row.get("base_kind") != structure.base_kind:
                fail(failures, f"{name} {key}: base_kind")
            if int(row.get("branches", -1)) != branch_count:
                fail(failures, f"{name} {key}: branch count")
            if row.get("branch_kinds") != ",".join(b.kind for b in structure.branches):
                fail(failures, f"{name} {key}: branch kinds")
            if row.get("template_connected") != "1" or row.get("connected") != "1":
                fail(failures, f"{name} {key}: connectivity flags")
            if row.get("template_size") != "32" or row.get("width") != "2":
                fail(failures, f"{name} {key}: template/width metadata")
            if row.get("uncropped_border_px") != "0":
                fail(failures, f"{name} {key}: uncropped border flag")

            case_path = CORPUS / row["path"]
            if not case_path.exists():
                fail(failures, f"{name} {key}: case file missing")
                continue
            saved = read_mask(case_path)
            height, width_px = saved.shape
            if row["size"] != f"{width_px}x{height}":
                fail(failures, f"{name} {key}: size column")
            paths = case_paths(structure, random.Random(int(row["case_seed"])))
            reconstructed, case_width, case_connected = render(
                paths, resolution, actual, crop=True)
            if not np.array_equal(saved, reconstructed):
                fail(failures, f"{name} {key}: saved case differs from reconstruction")
            else:
                reconstructed_cases += 1
            _, _, _, border_pixels = render_case(paths, resolution, actual, crop=False)
            if border_pixels:
                clipped_cases += 1
                fail(failures, f"{name} {key}: uncropped case border pixels")
            if connected_components(saved) == 1:
                connected_cases += 1
            else:
                fail(failures, f"{name} {key}: case not one 8-connected component")
            if not case_connected:
                fail(failures, f"{name} {key}: reconstruction reports disconnected")
            if len(paths) != structure.base_count + branch_count:
                fail(failures, f"{name} {key}: case stroke count changed")
            for branch in structure.branches:
                parent_path = paths[branch.parent]
                parent_point = point_at_fraction(parent_path, branch.attach_frac)[0]
                branch_index = structure.base_count + branch.index
                branch_path = paths[branch_index]
                attached_distance = math.dist(parent_point, branch_path[0])
                if abs(attached_distance - branch.attach_offset) > 1e-9:
                    fail(failures, f"{name} {key}: branch attachment offset moved")
                if self_intersection(branch_path):
                    case_self_intersections += 1
                    fail(failures, f"{name} {key}: case branch self-intersection")
                if centerline_crossing(branch_path, paths[:branch_index],
                                       branch_path[0]):
                    case_crossings += 1
                    fail(failures, f"{name} {key}: case branch crossing")
                case_branch_lengths.append(length(branch_path))

            if resolution == 32:
                case_fitted = fit_paths(paths, actual, 32, 2)
                case_masks = [draw_mask([stroke]) < 128 for stroke in case_fitted]
                case_key = (name, group)
                for branch in structure.branches:
                    branch_index = structure.base_count + branch.index
                    branch_fg = case_masks[branch_index]
                    prior_fg = np.zeros_like(branch_fg)
                    for index in range(branch_index):
                        prior_fg |= case_masks[index]
                    shared_pixels = branch_fg & prior_fg
                    case_overlap_shared.append(int(shared_pixels.sum()))
                    if not shared_pixels.any():
                        max_distance = 0.0
                        max_arc = 0.0
                    else:
                        attach = case_fitted[branch_index][0]
                        attach_pixel = (round(attach[0]), round(attach[1]))
                        max_distance = 0.0
                        max_arc = 0.0
                        for y, x in zip(*np.where(shared_pixels)):
                            max_distance = max(
                                max_distance,
                                math.hypot(x - attach_pixel[0], y - attach_pixel[1]))
                            _, arc = project((float(x), float(y)),
                                             case_fitted[branch_index])
                            max_arc = max(max_arc, arc)
                    case_overlap_distances.append(max_distance)
                    case_overlap_arcs.append(max_arc)
                    case_overlap_case_max[case_key] = max(
                        case_overlap_case_max.get(case_key, 0.0), max_distance)

            case_digest = digest(saved)
            owner = case_digests.get(case_digest)
            if owner is not None:
                if owner != name:
                    cross_structure_case_duplicate_count += 1
                    fail(failures, f"{name} {key}: case duplicates {owner}")
                else:
                    within_structure_duplicates += 1
            case_digests[case_digest] = name

    if case_rows_by_structure and any(value != 36 for value in case_rows_by_structure.values()):
        fail(failures, "not every structure has 36 cases")

    expected_manifest_keys = {
        (name, resolution, group)
        for name in structures
        for resolution in RESOLUTIONS
        for group in GROUPS
    }
    actual_manifest_keys = {
        (row["structure"], int(row["resolution"]), int(row["group"])) for row in rows
    }
    if actual_manifest_keys != expected_manifest_keys:
        fail(failures, "manifest does not cover every structure/resolution/group")

    current_norm, current_px = current_generator_sample()
    branch_norm_stats = describe(branch_normalized)
    branch_px_stats = describe(branch_pixels)
    if branch_norm_stats["max"] >= current_norm["min"]:
        fail(failures, "branch normalized lengths are not shorter than current edges")
    if branch_px_stats["median"] >= current_px["median"]:
        fail(failures, "branch 32px median is not shorter than current edge median")
    if branch_px_stats["p95"] >= current_px["p05"]:
        fail(failures, "branch 32px p95 is not below current edge p05")

    if connected_templates != len(structures):
        fail(failures, "not all canonical templates are connected")
    if connected_cases != len(rows):
        fail(failures, "not all cases are connected")
    if clipped_templates:
        fail(failures, f"{clipped_templates} templates have border pixels")
    if clipped_cases:
        fail(failures, f"{clipped_cases} cases have uncropped border pixels")

    result = {
        "verdict": "PASS" if not failures else "FAIL",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "runtime_sec": round(time.time() - started, 3),
        "corpus": str(CORPUS),
        "counts": {
            "structures": len(structures),
            "templates": len(template_files),
            "cases": len(rows),
            "branch_records": len(metadata),
            "contact_sheets": len(contact_files),
            "reconstructed_cases": reconstructed_cases,
            "n_distribution": {str(key): value for key, value in sorted(n_counts.items())},
            "base_kinds": dict(sorted(base_kind_counts.items())),
            "branch_kinds": dict(sorted(branch_kind_counts.items())),
            "branch_parent_kinds": dict(sorted(parent_kind_counts.items())),
            "non_nominal_rotations": rotation_retries,
            "shared_loader_items_16plus": len(loader_items),
            "shared_loader_structures": loader_structures,
        },
        "branch_lengths": {
            "normalized": branch_norm_stats,
            "template_px32": branch_px_stats,
            "case_normalized": describe(case_branch_lengths),
            "current_generator_sample": {
                "normalized": current_norm,
                "template_px32": current_px,
                "seed": 13,
                "structures": 100,
            },
        },
        "overlap": {
            "pixels": describe(overlap_counts),
            "max_distance_from_attach_px": describe(overlap_distances),
            "max_arc_from_attach_px": describe(overlap_arcs),
            "min_interior_clearance_px": describe(overlap_clearances),
            "endpoint_neighborhood_px": ENDPOINT_NEIGHBORHOOD_PX,
            "endpoint_only_branches": endpoint_only_branches,
            "strict_isolation_branches": strict_isolation_branches,
            "reviewer_diagonal_contacts_outside_2px": reviewer_diagonal_contacts,
            "reviewer_diagonal_branches": len(reviewer_diagonal_branches),
            "reviewer_nonparent_diagonal_contacts": reviewer_nonparent_diagonal,
            "reviewer_diagonal_max_arc_px": reviewer_diagonal_max_arc,
            "parent_contact_pixels": describe(parent_contact_counts),
            "parent_contact_max_dist_px": describe(parent_contact_distances),
            "parent_contact_max_ideal_px": describe(parent_contact_ideals),
            "parent_contact_max_arc_px": describe(parent_contact_arcs),
            "nonparent_adjacent_pixels": describe(nonparent_contact_counts),
        },
        "connectivity": {
            "templates_connected": connected_templates,
            "cases_connected": connected_cases,
        },
        "case_topology": {
            "branch_instances": len(case_branch_lengths),
            "self_intersections": case_self_intersections,
            "crossings": case_crossings,
        },
        "case_overlap_32px": {
            "branch_instances": len(case_overlap_distances),
            "shared_pixels": describe(case_overlap_shared),
            "max_distance_from_attach_px": describe(case_overlap_distances),
            "max_arc_from_attach_px": describe(case_overlap_arcs),
            "cases": len(case_overlap_case_max),
            "cases_over_2px": sum(value > 2.0 for value in case_overlap_case_max.values()),
            "cases_over_4px": sum(value > 4.0 for value in case_overlap_case_max.values()),
            "cases_over_6px": sum(value > 6.0 for value in case_overlap_case_max.values()),
            "max_case_distance_px": max(case_overlap_case_max.values(), default=0.0),
        },
        "duplicates": {
            "template_duplicates": template_duplicate_count,
            "cross_structure_case_duplicates": cross_structure_case_duplicate_count,
            "within_structure_case_duplicates": within_structure_duplicates,
            "unique_case_digests": len(case_digests),
        },
        "clipping": {
            "clipped_templates": clipped_templates,
            "clipped_cases": clipped_cases,
        },
        "display": {
            "contact_sheets": len(contact_files),
            "contact_size": list(CONTACT_SIZE),
            "overview": str(overview_path.relative_to(ROOT)),
            "overview_size": list(OVERVIEW_SIZE),
        },
        "failures": failures,
    }

    validation_json = CORPUS / "validation.json"
    validation_txt = CORPUS / "validation.txt"
    validation_json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    lines = [
        "Branch corpus validation",
        f"verdict: {result['verdict']}",
        f"runtime_sec: {result['runtime_sec']}",
        "",
        f"structures: {result['counts']['structures']}",
        f"templates: {result['counts']['templates']} (connected {connected_templates})",
        f"cases: {result['counts']['cases']} (connected {connected_cases}, reconstructed {reconstructed_cases})",
        f"branch records: {result['counts']['branch_records']}",
        f"contact sheets: {result['counts']['contact_sheets']}",
        f"n distribution: {result['counts']['n_distribution']}",
        f"base kinds: {result['counts']['base_kinds']}",
        f"branch kinds: {result['counts']['branch_kinds']}",
        f"branch parent kinds: {result['counts']['branch_parent_kinds']}",
        f"non-nominal rotations: {result['counts']['non_nominal_rotations']}",
        f"shared loader (>=16 px): {len(loader_items)} items, {loader_structures} structures",
        "",
        f"branch normalized: {result['branch_lengths']['normalized']}",
        f"branch 32px: {result['branch_lengths']['template_px32']}",
        f"case branch normalized: {result['branch_lengths']['case_normalized']}",
        f"current edge normalized (sample): {current_norm}",
        f"current edge 32px (sample): {current_px}",
        "",
        f"overlap pixels: {result['overlap']['pixels']}",
        f"max distance from attach (px): {result['overlap']['max_distance_from_attach_px']}",
        f"max arc from attach (px): {result['overlap']['max_arc_from_attach_px']}",
        f"min interior clearance (px): {result['overlap']['min_interior_clearance_px']}",
        f"endpoint-only branches: {result['overlap']['endpoint_only_branches']}",
        f"strict-isolation branches: {result['overlap']['strict_isolation_branches']}",
        f"reviewer diagonal contacts outside 2px: "
        f"{result['overlap']['reviewer_diagonal_contacts_outside_2px']} "
        f"on {result['overlap']['reviewer_diagonal_branches']} branches, "
        f"non-parent {result['overlap']['reviewer_nonparent_diagonal_contacts']}, "
        f"max arc {result['overlap']['reviewer_diagonal_max_arc_px']}",
        f"parent contacts: {result['overlap']['parent_contact_pixels']}",
        f"parent contact max dist (px): {result['overlap']['parent_contact_max_dist_px']}",
        f"parent contact max ideal (px): {result['overlap']['parent_contact_max_ideal_px']}",
        f"parent contact max arc (px): {result['overlap']['parent_contact_max_arc_px']}",
        f"non-parent adjacency: {result['overlap']['nonparent_adjacent_pixels']}",
        "",
        f"case branch self-intersections: {case_self_intersections}",
        f"case branch crossings: {case_crossings}",
        f"case 32px shared pixels: {result['case_overlap_32px']['shared_pixels']}",
        f"case 32px max distance from attach: {result['case_overlap_32px']['max_distance_from_attach_px']}",
        f"case 32px max arc from attach: {result['case_overlap_32px']['max_arc_from_attach_px']}",
        f"case 32px cases over 2/4/6 px: {result['case_overlap_32px']['cases_over_2px']}/"
        f"{result['case_overlap_32px']['cases_over_4px']}/"
        f"{result['case_overlap_32px']['cases_over_6px']}",
        f"template duplicates: {result['duplicates']['template_duplicates']}",
        f"cross-structure case duplicates: {result['duplicates']['cross_structure_case_duplicates']}",
        f"within-structure case duplicates: {result['duplicates']['within_structure_case_duplicates']}",
        f"unique case digests: {result['duplicates']['unique_case_digests']}",
        f"clipped templates: {clipped_templates}",
        f"clipped cases: {clipped_cases}",
        f"contact sheets: {len(contact_files)} at {CONTACT_SIZE}",
        f"overview: {overview_path.relative_to(ROOT)} at {OVERVIEW_SIZE}",
        "",
    ]
    if failures:
        lines.append("failures:")
        lines.extend(f"- {message}" for message in failures)
    else:
        lines.append("failures: none")
    validation_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n".join(lines))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
