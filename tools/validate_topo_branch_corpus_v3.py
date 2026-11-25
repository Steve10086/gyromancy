#!/usr/bin/env python3
"""CPU-only validation for the v3 2-3-initial graph-branch corpus."""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
import json
import math
import random
import statistics
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

from topo_synthetic_generator import (
    ROTATIONS,
    RESOLUTIONS,
    connected_components,
    fit_paths,
    render,
)
import topo_branch_generator_v3 as gen3
import validate_topo_branch_corpus as v1

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "build/topo_synthetic_branch_raster_v3"
V1_CORPUS = ROOT / "build/topo_synthetic_branch_raster"
V2_CORPUS = ROOT / "build/topo_synthetic_branch_raster_v2"
REPORT_DIR = ROOT / "build/topo_branch_corpus_v3"
TEMPLATE_SIZE = 32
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


def fail(failures, message):
    failures.append(message)


def read_mask(path):
    with Image.open(path) as image:
        return np.asarray(image.convert("L")).copy()


def template_digest(array):
    return hashlib.sha256(array.shape.__repr__().encode("ascii")
                          + array.tobytes()).hexdigest()


def load_structure(name, raw):
    initials = []
    for item in raw["initials"]:
        initials.append(gen3.InitialShape(
            index=int(item["index"]),
            kind=item["kind"],
            parent=int(item["parent"]),
            attach_frac=float(item["attach_frac"]),
            attach_offset=float(item["attach_offset"]),
            parent_point=(None if item["parent_point"] is None else
                          tuple(float(v) for v in item["parent_point"])),
            anchor=tuple(float(v) for v in item["anchor"]),
            angle=float(item["angle"]),
            attach_angle=float(item["attach_angle"]),
            local_stroke=[(float(p[0]), float(p[1])) for p in item["local_stroke"]],
            stroke=[(float(p[0]), float(p[1])) for p in item["stroke"]],
            params=item["params"],
            closed=bool(item["closed"]),
            length=float(item["length"]),
            span=float(item["span"]),
            root_center=(None if item["root_center"] is None else
                         tuple(float(v) for v in item["root_center"])),
        ))
    branches = []
    for item in raw["branches"]:
        branches.append(gen3.Branch(
            index=int(item["index"]),
            parent=int(item["parent"]),
            attach_frac=float(item["attach_frac"]),
            kind=item["kind"],
            length=float(item["length"]),
            parent_point=tuple(float(v) for v in item["parent_point"]),
            attach_offset=float(item["attach_offset"]),
            attach=tuple(float(v) for v in item["attach"]),
            end=tuple(float(v) for v in item["end"]),
            c1=None if item["c1"] is None else tuple(float(v) for v in item["c1"]),
            c2=None if item["c2"] is None else tuple(float(v) for v in item["c2"]),
            stroke=[(float(p[0]), float(p[1])) for p in item["stroke"]],
        ))
    if [i.index for i in initials] != list(range(len(initials))):
        raise ValueError(f"{name}: initial indices")
    if [b.index for b in branches] != list(range(len(branches))):
        raise ValueError(f"{name}: branch indices")
    return gen3.StructureV2(int(raw["index"]), initials, branches, int(raw["seed"]))


def strict_addition(fitted, new_index, parent_index, closed):
    new_fg = v1.draw_mask([fitted[new_index]]) < 128
    attach = fitted[new_index][0]
    attach_pixel = (round(attach[0]), round(attach[1]))
    total_arc = v1.length(fitted[new_index])
    arcs = {}
    for y, x in zip(*np.where(new_fg)):
        _, arc = v1.project((float(x), float(y)), fitted[new_index])
        if closed:
            arc = min(arc, max(0.0, total_arc - arc))
        arcs[(int(x), int(y))] = arc
    parent_contacts = 0
    parent_shared = 0
    parent_max_distance = 0.0
    parent_max_ideal = 0.0
    parent_max_arc = 0.0
    violations = 0
    nonparent_contacts = 0
    diagonal_outside = 0
    nonparent_diagonal = 0
    for index in range(new_index):
        stroke_fg = v1.draw_mask([fitted[index]]) < 128
        contacts = new_fg & v1.dilate8(stroke_fg)
        shared = new_fg & stroke_fg
        diagonal = new_fg & v1.diagonal_adjacent(stroke_fg)
        for y, x in zip(*np.where(diagonal)):
            arc = arcs[(int(x), int(y))]
            if index == parent_index:
                if arc > ENDPOINT_NEIGHBORHOOD_PX + 1e-9:
                    diagonal_outside += 1
            else:
                nonparent_diagonal += 1
        if index == parent_index:
            parent_shared += int(shared.sum())
            for y, x in zip(*np.where(contacts)):
                arc = arcs[(int(x), int(y))]
                distance = math.hypot(x - attach_pixel[0], y - attach_pixel[1])
                ideal = math.hypot(x - attach[0], y - attach[1])
                parent_contacts += 1
                parent_max_distance = max(parent_max_distance, distance)
                parent_max_ideal = max(parent_max_ideal, ideal)
                parent_max_arc = max(parent_max_arc, arc)
                if (arc > ENDPOINT_NEIGHBORHOOD_PX + 1e-9
                        or distance > ENDPOINT_NEIGHBORHOOD_PX + 1e-9
                        or ideal > ENDPOINT_NEIGHBORHOOD_PX + 1e-9):
                    violations += 1
        else:
            nonparent_contacts += int(contacts.sum())
    strict_ok = (parent_contacts > 0 and parent_shared > 0
                 and violations == 0 and nonparent_contacts == 0)
    return {
        "parent_contacts": parent_contacts,
        "parent_shared": parent_shared,
        "parent_max_distance": parent_max_distance,
        "parent_max_ideal": parent_max_ideal,
        "parent_max_arc": parent_max_arc,
        "violations": violations,
        "nonparent_contacts": nonparent_contacts,
        "diagonal_outside": diagonal_outside,
        "nonparent_diagonal": nonparent_diagonal,
        "strict_ok": strict_ok,
    }


def case_additions_ok(structure, paths):
    for initial in structure.initials:
        if initial.parent < 0:
            continue
        stroke = paths[initial.index]
        if not initial.closed and v1.self_intersection(stroke):
            return False
        if v1.centerline_crossing(stroke, paths[:initial.index], stroke[0]):
            return False
    for branch in structure.branches:
        index = structure.initial_count + branch.index
        stroke = paths[index]
        if v1.self_intersection(stroke):
            return False
        if v1.centerline_crossing(stroke, paths[:index], stroke[0]):
            return False
    return True


def diversity_stats(folder):
    templates = {}
    for path in sorted(Path(folder).glob("*_template.png")):
        name = path.name.replace("_template.png", "")
        templates[name] = read_mask(path) < 128
    names = sorted(templates)
    ious = []
    nccs = []
    for first, second in itertools.combinations(names, 2):
        a = templates[first]
        b = templates[second]
        intersection = np.logical_and(a, b).sum()
        union = np.logical_or(a, b).sum()
        ious.append(float(intersection / union) if union else 0.0)
        af = a.astype(np.float32)
        bf = b.astype(np.float32)
        if af.std() > 0 and bf.std() > 0:
            nccs.append(float(np.corrcoef(af.ravel(), bf.ravel())[0, 1]))
    ious = np.asarray(ious)
    nccs = np.asarray(nccs)
    return {
        "templates": len(names),
        "pairs": len(ious),
        "iou": {
            "median": float(np.median(ious)),
            "p90": float(np.percentile(ious, 90)),
            "p95": float(np.percentile(ious, 95)),
            "max": float(ious.max()),
            "ge05": float((ious >= 0.5).mean()),
            "ge06": float((ious >= 0.6).mean()),
            "ge07": float((ious >= 0.7).mean()),
            "ge05_count": int((ious >= 0.5).sum()),
            "ge06_count": int((ious >= 0.6).sum()),
            "ge07_count": int((ious >= 0.7).sum()),
        },
        "ncc": {
            "median": float(np.median(nccs)),
            "p90": float(np.percentile(nccs, 90)),
            "p95": float(np.percentile(nccs, 95)),
            "max": float(nccs.max()),
        },
    }


def main():
    global CORPUS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", default=None)
    args = parser.parse_args()
    if args.corpus:
        CORPUS = Path(args.corpus).resolve()
    started = time.time()
    failures = []
    manifest_path = CORPUS / "manifest.tsv"
    structures_path = CORPUS / "structures.json"
    initial_meta_path = CORPUS / "initial_metadata.tsv"
    branch_meta_path = CORPUS / "branch_metadata.tsv"
    for path in (manifest_path, structures_path, initial_meta_path,
                 branch_meta_path):
        if not path.exists():
            print(f"FAIL missing {path}")
            return 1
    rows = list(csv.DictReader(manifest_path.open(encoding="utf-8"),
                               delimiter="\t"))
    raw_structures = json.loads(structures_path.read_text(encoding="utf-8"))
    initial_meta = list(csv.DictReader(initial_meta_path.open(encoding="utf-8"),
                                       delimiter="\t"))
    branch_meta = list(csv.DictReader(branch_meta_path.open(encoding="utf-8"),
                                      delimiter="\t"))
    for field in REQUIRED_FIELDS:
        if not rows or field not in rows[0]:
            fail(failures, f"manifest missing column {field}")

    expected_names = [f"b{index:03d}" for index in range(100)]
    names = sorted(raw_structures)
    if names != expected_names:
        fail(failures, f"structure names {len(names)}")
    if len(rows) != 3600:
        fail(failures, f"manifest rows {len(rows)}")
    templates_dir = CORPUS / "templates"
    cases_dir = CORPUS / "cases"
    template_files = sorted(templates_dir.glob("*_template.png"))
    case_files = sorted(cases_dir.glob("*.png"))
    contact_files = sorted(CORPUS.glob("b*_contact.png"))
    if len(template_files) != 100:
        fail(failures, f"template files {len(template_files)}")
    if len(case_files) != 3600:
        fail(failures, f"case files {len(case_files)}")
    if len(contact_files) != 100:
        fail(failures, f"contact sheets {len(contact_files)}")
    overview_path = CORPUS / "templates_overview.png"
    if not overview_path.exists():
        fail(failures, "overview missing")

    meta_initial_by_key = {(r["structure"], int(r["initial"])): r
                           for r in initial_meta}
    meta_branch_by_key = {(r["structure"], int(r["branch"])): r
                          for r in branch_meta}
    if len(meta_initial_by_key) != len(initial_meta):
        fail(failures, "duplicate initial metadata keys")
    if len(meta_branch_by_key) != len(branch_meta):
        fail(failures, "duplicate branch metadata keys")

    template_digests = {}
    case_digests = {}
    cross_case_duplicates = 0
    within_case_duplicates = 0
    strict_initial = 0
    strict_branch = 0
    connected_templates = 0
    connected_cases = 0
    clipped_templates = 0
    clipped_cases = 0
    nonparent_total = 0
    diagonal_outside_total = 0
    n_counts = {}
    k_counts = {}
    initial_kind_counts = {}
    branch_kind_counts = {}
    initial_spans = []
    initial_lengths = []
    initial_px_lengths = []
    branch_lengths = []
    branch_px_lengths = []
    case_overlap_distances = []
    case_overlap_arcs = []
    case_overlap_shared = []
    case_overlap_case_max = {}
    initial_overlap_distances = []
    initial_overlap_arcs = []
    initial_overlap_shared = []
    initial_overlap_case_max = {}
    rotation_retries = 0
    reconstructed_cases = 0

    for name in names:
        raw = raw_structures[name]
        structure = load_structure(name, raw)
        k = structure.initial_count
        n = len(structure.branches)
        k_counts[k] = k_counts.get(k, 0) + 1
        n_counts[n] = n_counts.get(n, 0) + 1
        if not (2 <= k <= 3):
            fail(failures, f"{name}: k={k}")
        if not (3 <= n <= 7):
            fail(failures, f"{name}: n={n}")
        if [i.kind for i in structure.initials] != raw["initial_kinds"]:
            fail(failures, f"{name}: initial kinds")
        for initial in structure.initials:
            initial_kind_counts[initial.kind] = initial_kind_counts.get(initial.kind, 0) + 1
            initial_spans.append(initial.span)
            initial_lengths.append(initial.length)
        for branch in structure.branches:
            branch_kind_counts[branch.kind] = branch_kind_counts.get(branch.kind, 0) + 1
            branch_lengths.append(branch.length)

        template_path = CORPUS / raw.get("template", f"templates/{name}_template.png")
        if not template_path.exists():
            fail(failures, f"{name}: template missing")
            continue
        saved_template = read_mask(template_path)
        recomputed, _width, template_connected = render(
            structure.strokes, TEMPLATE_SIZE, 0.0, crop=False)
        if not np.array_equal(saved_template, recomputed):
            fail(failures, f"{name}: template does not match structures.json")
        digest = template_digest(saved_template)
        if raw.get("template_sha256") != digest:
            fail(failures, f"{name}: structures.json template hash mismatch")
        if digest in template_digests:
            fail(failures, f"{name}: template duplicates {template_digests[digest]}")
        template_digests[digest] = name
        if template_connected and connected_components(saved_template) == 1:
            connected_templates += 1
        else:
            fail(failures, f"{name}: template not one 8-connected component")
        foreground = saved_template < 128
        border = int(foreground[0].sum() + foreground[-1].sum()
                     + foreground[:, 0].sum() + foreground[:, -1].sum())
        if border:
            clipped_templates += 1
            fail(failures, f"{name}: template border pixels {border}")
        starts = [i for i in structure.initials if i.parent >= 0]
        fitted = fit_paths(structure.strokes, 0.0, TEMPLATE_SIZE, 2)
        for initial in structure.initials:
            initial_px_lengths.append(v1.length(fitted[initial.index]))
        for initial in starts:
            metrics = strict_addition(fitted, initial.index, initial.parent,
                                      initial.closed)
            if metrics["strict_ok"]:
                strict_initial += 1
            else:
                fail(failures, f"{name} initial {initial.index}: strict isolation")
            nonparent_total += metrics["nonparent_contacts"]
            diagonal_outside_total += metrics["diagonal_outside"]
            row = meta_initial_by_key.get((name, initial.index))
            if row is None:
                fail(failures, f"{name} initial {initial.index}: metadata missing")
                continue
            if row.get("kind") != initial.kind or int(row.get("parent", -2)) != initial.parent:
                fail(failures, f"{name} initial {initial.index}: metadata kind/parent")
            for key, value in (
                    ("attach_frac", initial.attach_frac),
                    ("attach_offset", initial.attach_offset),
                    ("parent_attach_x", initial.parent_point[0]),
                    ("parent_attach_y", initial.parent_point[1]),
                    ("attach_x", initial.anchor[0]),
                    ("attach_y", initial.anchor[1]),
                    ("size_span_norm", initial.span),
                    ("length_norm", initial.length),
                    ("length_px32", v1.length(fitted[initial.index])),
                    ("parent_contact_max_dist_px", metrics["parent_max_distance"]),
                    ("parent_contact_max_ideal_px", metrics["parent_max_ideal"]),
                    ("parent_contact_max_arc_px", metrics["parent_max_arc"])):
                try:
                    recorded = float(row[key])
                except (KeyError, ValueError):
                    fail(failures, f"{name} initial {initial.index}: metadata {key}")
                    continue
                if abs(recorded - value) > 5e-4:
                    fail(failures, f"{name} initial {initial.index}: {key}")
            if row.get("parent_contact_pixels") != str(metrics["parent_contacts"]):
                fail(failures, f"{name} initial {initial.index}: contact count")
            if row.get("parent_shared_pixels") != str(metrics["parent_shared"]):
                fail(failures, f"{name} initial {initial.index}: shared count")
            if row.get("nonparent_adjacent_pixels") != str(metrics["nonparent_contacts"]):
                fail(failures, f"{name} initial {initial.index}: nonparent")
            if row.get("strict_isolation") != str(int(metrics["strict_ok"])):
                fail(failures, f"{name} initial {initial.index}: strict flag")
            if row.get("validation") != ("PASS" if metrics["strict_ok"] else "FAIL"):
                fail(failures, f"{name} initial {initial.index}: validation flag")

        for branch in structure.branches:
            index = k + branch.index
            metrics = strict_addition(fitted, index, branch.parent, False)
            if metrics["strict_ok"]:
                strict_branch += 1
            else:
                fail(failures, f"{name} branch {branch.index}: strict isolation")
            nonparent_total += metrics["nonparent_contacts"]
            diagonal_outside_total += metrics["diagonal_outside"]
            branch_px_lengths.append(v1.length(fitted[index]))
            row = meta_branch_by_key.get((name, branch.index))
            if row is None:
                fail(failures, f"{name} branch {branch.index}: metadata missing")
                continue
            if row.get("kind") != branch.kind:
                fail(failures, f"{name} branch {branch.index}: kind")
            for key, value in (
                    ("attach_frac", branch.attach_frac),
                    ("attach_offset", branch.attach_offset),
                    ("parent_attach_x", branch.parent_point[0]),
                    ("parent_attach_y", branch.parent_point[1]),
                    ("attach_x", branch.attach[0]),
                    ("attach_y", branch.attach[1]),
                    ("length_norm", branch.length),
                    ("length_px32", v1.length(fitted[index])),
                    ("parent_contact_max_dist_px", metrics["parent_max_distance"]),
                    ("parent_contact_max_ideal_px", metrics["parent_max_ideal"]),
                    ("parent_contact_max_arc_px", metrics["parent_max_arc"])):
                try:
                    recorded = float(row[key])
                except (KeyError, ValueError):
                    fail(failures, f"{name} branch {branch.index}: metadata {key}")
                    continue
                if abs(recorded - value) > 5e-4:
                    fail(failures, f"{name} branch {branch.index}: {key}")
            if row.get("parent_contact_pixels") != str(metrics["parent_contacts"]):
                fail(failures, f"{name} branch {branch.index}: contact count")
            if row.get("parent_shared_pixels") != str(metrics["parent_shared"]):
                fail(failures, f"{name} branch {branch.index}: shared count")
            if row.get("nonparent_adjacent_pixels") != str(metrics["nonparent_contacts"]):
                fail(failures, f"{name} branch {branch.index}: nonparent")
            if row.get("strict_isolation") != str(int(metrics["strict_ok"])):
                fail(failures, f"{name} branch {branch.index}: strict flag")
            if row.get("validation") != ("PASS" if metrics["strict_ok"] else "FAIL"):
                fail(failures, f"{name} branch {branch.index}: validation flag")

        if sum(1 for r in initial_meta if r["structure"] == name) != k:
            fail(failures, f"{name}: initial metadata count")
        if sum(1 for r in branch_meta if r["structure"] == name) != n:
            fail(failures, f"{name}: branch metadata count")

        contact_path = CORPUS / f"{name}_contact.png"
        if not contact_path.exists():
            fail(failures, f"{name}: contact missing")
        else:
            with Image.open(contact_path) as image:
                if image.size != CONTACT_SIZE:
                    fail(failures, f"{name}: contact size {image.size}")

        structure_rows = [r for r in rows if r["structure"] == name]
        if len(structure_rows) != 36:
            fail(failures, f"{name}: case rows {len(structure_rows)}")
            continue
        seen = set()
        for row in structure_rows:
            resolution = int(row["resolution"])
            group = int(row["group"])
            key = (resolution, group)
            if key in seen:
                fail(failures, f"{name}: duplicate case key {key}")
            seen.add(key)
            if resolution not in RESOLUTIONS or group not in GROUPS:
                fail(failures, f"{name}: case key {key}")
                continue
            nominal = ROTATIONS[(group - 1) % len(ROTATIONS)]
            actual = float(row["rotation"])
            delta = actual - nominal
            if not (0.0 <= delta and abs(delta / 0.25 - round(delta / 0.25)) < 1e-6):
                fail(failures, f"{name} {key}: rotation {actual}")
            if delta > 1e-9:
                rotation_retries += 1
            if row.get("source") != "branch_v3":
                fail(failures, f"{name} {key}: source")
            if Path(row.get("template", "")).as_posix() != f"templates/{name}_template.png":
                fail(failures, f"{name} {key}: template path")
            if row.get("template_connected") != "1" or row.get("connected") != "1":
                fail(failures, f"{name} {key}: connectivity flags")
            if row.get("template_size") != "32" or row.get("width") != "2":
                fail(failures, f"{name} {key}: template/width")
            if row.get("uncropped_border_px") != "0":
                fail(failures, f"{name} {key}: border flag")
            if int(row.get("initial_count", -1)) != k:
                fail(failures, f"{name} {key}: initial_count")
            if row.get("initial_kinds") != ",".join(i.kind for i in structure.initials):
                fail(failures, f"{name} {key}: initial_kinds")
            if int(row.get("branches", -1)) != n:
                fail(failures, f"{name} {key}: branches")
            if row.get("branch_kinds") != ",".join(b.kind for b in structure.branches):
                fail(failures, f"{name} {key}: branch_kinds")
            case_path = CORPUS / row["path"]
            if not case_path.exists():
                fail(failures, f"{name} {key}: case missing")
                continue
            saved = read_mask(case_path)
            height, width = saved.shape
            if row["size"] != f"{width}x{height}":
                fail(failures, f"{name} {key}: size column")
            paths = gen3.case_paths_v2(structure, random.Random(int(row["case_seed"])))
            reconstructed, case_width, case_connected = render(
                paths, resolution, actual, crop=True)
            if not np.array_equal(saved, reconstructed):
                fail(failures, f"{name} {key}: case reconstruction mismatch")
            else:
                reconstructed_cases += 1
            _, _, _, border_pixels = gen3.render_case(paths, resolution, actual,
                                                      crop=False)
            if border_pixels:
                clipped_cases += 1
                fail(failures, f"{name} {key}: uncropped border")
            if connected_components(saved) == 1:
                connected_cases += 1
            else:
                fail(failures, f"{name} {key}: case not connected")
            if not case_connected or not case_additions_ok(structure, paths):
                fail(failures, f"{name} {key}: case topology")
            if len(paths) != k + n:
                fail(failures, f"{name} {key}: case stroke count")
            for initial in structure.initials:
                if initial.parent < 0:
                    continue
                parent_point = gen3.point_at_fraction(
                    paths[initial.parent], initial.attach_frac)[0]
                distance = math.dist(parent_point, paths[initial.index][0])
                if abs(distance - initial.attach_offset) > 1e-9:
                    fail(failures, f"{name} {key}: initial attachment offset")
            for branch in structure.branches:
                parent_point = gen3.point_at_fraction(
                    paths[branch.parent], branch.attach_frac)[0]
                distance = math.dist(parent_point, paths[k + branch.index][0])
                if abs(distance - branch.attach_offset) > 1e-9:
                    fail(failures, f"{name} {key}: branch attachment offset")
            case_digest = v1.digest(saved)
            if case_digest in case_digests:
                if case_digests[case_digest] != name:
                    cross_case_duplicates += 1
                    fail(failures, f"{name} {key}: cross-structure duplicate")
                else:
                    within_case_duplicates += 1
            case_digests[case_digest] = name

            if resolution == 32:
                case_fitted = fit_paths(paths, actual, 32, 2)
                masks = [v1.draw_mask([stroke]) < 128 for stroke in case_fitted]
                case_key = (name, group)
                for addition_index in range(1, k + n):
                    is_initial = addition_index < k
                    prior = np.zeros_like(masks[addition_index])
                    for prior_index in range(addition_index):
                        prior |= masks[prior_index]
                    shared = masks[addition_index] & prior
                    shared_list = (initial_overlap_shared if is_initial
                                   else case_overlap_shared)
                    distance_list = (initial_overlap_distances if is_initial
                                     else case_overlap_distances)
                    arc_list = (initial_overlap_arcs if is_initial
                                else case_overlap_arcs)
                    case_max = (initial_overlap_case_max if is_initial
                                else case_overlap_case_max)
                    shared_list.append(int(shared.sum()))
                    if not shared.any():
                        distance_list.append(0.0)
                        arc_list.append(0.0)
                    else:
                        attach = case_fitted[addition_index][0]
                        attach_pixel = (round(attach[0]), round(attach[1]))
                        max_distance = 0.0
                        max_arc = 0.0
                        for y, x in zip(*np.where(shared)):
                            max_distance = max(
                                max_distance,
                                math.hypot(x - attach_pixel[0], y - attach_pixel[1]))
                            _, arc = v1.project((float(x), float(y)),
                                                case_fitted[addition_index])
                            max_arc = max(max_arc, arc)
                        distance_list.append(max_distance)
                        arc_list.append(max_arc)
                        case_max[case_key] = max(
                            case_max.get(case_key, 0.0), max_distance)

    if k_counts.get(2, 0) + k_counts.get(3, 0) != 100 or k_counts.get(2, 0) == 0 or k_counts.get(3, 0) == 0:
        fail(failures, f"k counts {k_counts}")
    if set(n_counts) != {3, 4, 5, 6, 7}:
        fail(failures, f"n values not all represented: {n_counts}")
    if n_counts.get(7, 0) < 10:
        fail(failures, f"n=7 count {n_counts.get(7, 0)} < 10")
    if n_counts.get(3, 0) > 40:
        fail(failures, f"n=3 count {n_counts.get(3, 0)} > 40")
    if connected_templates != 100:
        fail(failures, "not all templates connected")
    if connected_cases != 3600:
        fail(failures, "not all cases connected")
    if clipped_templates or clipped_cases:
        fail(failures, "clipping")
    if nonparent_total or diagonal_outside_total:
        fail(failures, "non-parent or diagonal outside contacts")

    v1_diversity = diversity_stats(V1_CORPUS / "templates")
    v2_diversity = diversity_stats(V2_CORPUS / "templates")
    v3_diversity = diversity_stats(CORPUS / "templates")
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "diversity.json").write_text(json.dumps({
        "v1": v1_diversity, "v2": v2_diversity, "v3": v3_diversity},
        indent=2) + "\n", encoding="utf-8")

    result = {
        "verdict": "PASS" if not failures else "FAIL",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "runtime_sec": round(time.time() - started, 3),
        "corpus": str(CORPUS),
        "counts": {
            "structures": len(names),
            "templates": len(template_files),
            "cases": len(rows),
            "initial_records": len(initial_meta),
            "branch_records": len(branch_meta),
            "contact_sheets": len(contact_files),
            "k_distribution": {str(key): value for key, value in sorted(k_counts.items())},
            "n_distribution": {str(key): value for key, value in sorted(n_counts.items())},
            "initial_kinds": dict(sorted(initial_kind_counts.items())),
            "branch_kinds": dict(sorted(branch_kind_counts.items())),
            "non_nominal_rotations": rotation_retries,
            "reconstructed_cases": reconstructed_cases,
        },
        "strict_isolation": {
            "initials_after_root": strict_initial,
            "branches": strict_branch,
            "nonparent_contacts": nonparent_total,
            "diagonal_outside_2px": diagonal_outside_total,
            "endpoint_neighborhood_px": ENDPOINT_NEIGHBORHOOD_PX,
        },
        "lengths": {
            "initial_span_norm": v1.describe(initial_spans),
            "initial_length_norm": v1.describe(initial_lengths),
            "initial_length_px32": v1.describe(initial_px_lengths),
            "branch_length_norm": v1.describe(branch_lengths),
            "branch_length_px32": v1.describe(branch_px_lengths),
        },
        "case_overlap_32px": {
            "branches": {
                "instances": len(case_overlap_distances),
                "shared_pixels": v1.describe(case_overlap_shared),
                "max_distance_from_attach_px": v1.describe(case_overlap_distances),
                "max_arc_from_attach_px": v1.describe(case_overlap_arcs),
                "cases": len(case_overlap_case_max),
                "cases_over_2px": sum(value > 2.0 for value in case_overlap_case_max.values()),
                "cases_over_4px": sum(value > 4.0 for value in case_overlap_case_max.values()),
                "cases_over_6px": sum(value > 6.0 for value in case_overlap_case_max.values()),
            },
            "non_root_initials": {
                "instances": len(initial_overlap_distances),
                "shared_pixels": v1.describe(initial_overlap_shared),
                "max_distance_from_attach_px": v1.describe(initial_overlap_distances),
                "max_arc_from_attach_px": v1.describe(initial_overlap_arcs),
                "cases": len(initial_overlap_case_max),
                "cases_over_2px": sum(value > 2.0 for value in initial_overlap_case_max.values()),
                "cases_over_4px": sum(value > 4.0 for value in initial_overlap_case_max.values()),
                "cases_over_6px": sum(value > 6.0 for value in initial_overlap_case_max.values()),
            },
        },
        "duplicates_clipping": {
            "template_duplicates": 100 - len(template_digests),
            "cross_structure_case_duplicates": cross_case_duplicates,
            "within_structure_case_duplicates": within_case_duplicates,
            "unique_case_digests": len(case_digests),
            "clipped_templates": clipped_templates,
            "clipped_cases": clipped_cases,
        },
        "diversity": {"v1": v1_diversity, "v2": v2_diversity, "v3": v3_diversity},
        "consistency": {
            "template_pixels_match_structures": not any(
                "template does not match" in message for message in failures),
            "template_hashes_match_structures": not any(
                "template hash mismatch" in message for message in failures),
            "metadata_counts_match": True,
        },
        "failures": failures,
    }
    (CORPUS / "validation.json").write_text(json.dumps(result, indent=2) + "\n",
                                            encoding="utf-8")
    lines = [
        "v3 branch corpus validation",
        f"verdict: {result['verdict']}",
        f"runtime_sec: {result['runtime_sec']}",
        f"structures: {len(names)}",
        f"k distribution: {result['counts']['k_distribution']}",
        f"n distribution: {result['counts']['n_distribution']}",
        f"initial kinds: {result['counts']['initial_kinds']}",
        f"branch kinds: {result['counts']['branch_kinds']}",
        f"strict initials after root: {strict_initial}",
        f"strict branches: {strict_branch}",
        f"non-parent contacts: {nonparent_total}",
        f"diagonal outside 2px: {diagonal_outside_total}",
        f"templates connected: {connected_templates}/100",
        f"cases connected: {connected_cases}/3600",
        f"cross-structure case duplicates: {cross_case_duplicates}",
        f"within-structure case duplicates: {within_case_duplicates}",
        f"clipped templates/cases: {clipped_templates}/{clipped_cases}",
        f"initial span norm: {result['lengths']['initial_span_norm']}",
        f"initial length px32: {result['lengths']['initial_length_px32']}",
        f"branch length norm: {result['lengths']['branch_length_norm']}",
        f"branch length px32: {result['lengths']['branch_length_px32']}",
        f"branch case 32px max overlap: {result['case_overlap_32px']['branches']['max_distance_from_attach_px']}",
        f"branch case 32px over 2/4/6px: {result['case_overlap_32px']['branches']['cases_over_2px']}/"
        f"{result['case_overlap_32px']['branches']['cases_over_4px']}/"
        f"{result['case_overlap_32px']['branches']['cases_over_6px']}",
        f"initial case 32px max overlap: {result['case_overlap_32px']['non_root_initials']['max_distance_from_attach_px']}",
        f"initial case 32px over 2/4/6px: {result['case_overlap_32px']['non_root_initials']['cases_over_2px']}/"
        f"{result['case_overlap_32px']['non_root_initials']['cases_over_4px']}/"
        f"{result['case_overlap_32px']['non_root_initials']['cases_over_6px']}",
        f"v1 diversity: {v1_diversity['iou']}",
        f"v2 diversity: {v2_diversity['iou']}",
        f"v3 diversity: {v3_diversity['iou']}",
        f"v1 NCC: {v1_diversity['ncc']}",
        f"v2 NCC: {v2_diversity['ncc']}",
        f"v3 NCC: {v3_diversity['ncc']}",
        f"failures: {len(failures)}",
    ]
    if failures:
        lines.extend(f"- {message}" for message in failures)
    (CORPUS / "validation.txt").write_text("\n".join(lines) + "\n",
                                           encoding="utf-8")
    print("\n".join(lines))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())

