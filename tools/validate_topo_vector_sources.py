#!/usr/bin/env python3
"""Validate the WI-25 vector-master source corpora.

Read-only checks: counts, 8-connectivity, clipping metadata, density/stroke
width, cross-resolution topology/IoU, prepared-canvas duplicates, template
duplicates, 32 px equality against the approved references, rotation changes,
geometry-parameter equality, and graph-branch strict endpoint isolation on the
new 32 px rasters.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from topo_raster_data import prepare  # noqa: E402
from topo_synthetic_generator import fit_paths  # noqa: E402
import topo_branch_generator_v3 as v3  # noqa: E402
from topo_vector_generator import load_branch_structure  # noqa: E402
from topo_vector_raster import render_reference_fitted  # noqa: E402

CLEAN = ROOT / "build/topo_clean_restart"
OLD_NEW = ROOT / "build/topo_synthetic_vector_raster"
BRANCH_NEW = ROOT / "build/topo_synthetic_branch_vector_raster"
SOURCES = {
    "s": ROOT / "build/topo_synthetic_raster",
    "sA": ROOT / "build/topo_synthetic_expansion_raster",
    "b": ROOT / "build/topo_synthetic_branch_raster_v3",
    "bA": ROOT / "build/topo_synthetic_branch_expansion_raster",
}
RESOLUTIONS = (8, 12, 16, 24, 32, 48)
GEOMETRY_FIELDS_COMMON = (
    "nodes", "edges", "edge_kinds", "primitives", "loops", "template_size",
    "position_jitter", "curve_jitter", "radial_jitter")
BRANCH_GEOMETRY_FIELDS = (
    "initial_count", "initial_kinds", "initial_span_min", "initial_span_max",
    "initial_length_min", "initial_length_max", "branches", "branch_kinds",
    "branch_length_min", "branch_length_max", "initial_attach_info",
    "branch_attach_info")


def read_rows(corpus: Path):
    return list(csv.DictReader((corpus / "manifest.tsv").open(
        encoding="utf-8"), delimiter="\t"))


def read_tsv(corpus: Path, name: str):
    path = corpus / name
    if not path.exists():
        return []
    return list(csv.DictReader(path.open(encoding="utf-8"), delimiter="\t"))


def source_name(name: str) -> str:
    if len(name) > 1 and name[1] == "A":
        return name[0] + name[2:]
    return name


def source_corpus(name: str) -> Path:
    return SOURCES[name[0] + ("A" if len(name) > 1 and name[1] == "A" else "")]


def prepared_sha(path: Path) -> str:
    canvas, _, _, _ = prepare(path)
    return hashlib.sha256(
        (canvas > 0.5).astype("uint8").tobytes()).hexdigest()


def components(mask: np.ndarray) -> int:
    _, count = ndimage.label(mask, structure=np.ones((3, 3), dtype=np.uint8))
    return int(count)


def holes(mask: np.ndarray) -> int:
    labels, count = ndimage.label(~mask)
    if count == 0:
        return 0
    border = set(labels[0, :]) | set(labels[-1, :])
    border |= set(labels[:, 0]) | set(labels[:, -1])
    return sum(1 for label in range(1, count + 1) if label not in border)


def crop(mask: np.ndarray) -> np.ndarray:
    ys, xs = np.where(mask)
    return mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def normalized(mask: np.ndarray) -> np.ndarray:
    cropped = crop(mask)
    resized = Image.fromarray(
        np.where(cropped, 255, 0).astype(np.uint8)).resize(
            (32, 32), Image.Resampling.NEAREST)
    return np.asarray(resized) > 127


def iou(first: np.ndarray, second: np.ndarray) -> float:
    union = np.logical_or(first, second).sum()
    if union == 0:
        return 1.0
    return float(np.logical_and(first, second).sum()) / float(union)


def case_metrics(image: np.ndarray, resolution: int) -> dict:
    mask = image < 128
    count = components(mask)
    cropped = crop(mask)
    distance = ndimage.distance_transform_edt(cropped)
    widths = 2.0 * distance[cropped]
    return {
        "components": count,
        "pixels": int(mask.sum()),
        "density": float(mask.sum()) / float(resolution * resolution),
        "width_mean": float(widths.mean()) if len(widths) else 0.0,
        "width_max": float(widths.max()) if len(widths) else 0.0,
        "holes": holes(cropped),
    }


def summarize_metrics(rows: list[dict]) -> dict:
    result = {}
    for resolution in RESOLUTIONS:
        subset = [row for row in rows if row["resolution"] == resolution]
        if not subset:
            continue
        result[str(resolution)] = {
            "cases": len(subset),
            "connected": sum(1 for row in subset if row["components"] == 1),
            "mean_density": float(np.mean([row["density"] for row in subset])),
            "mean_width": float(np.mean([row["width_mean"] for row in subset])),
            "mean_max_width": float(np.mean(
                [row["width_max"] for row in subset])),
            "clipped": sum(1 for row in subset if row.get("border", 0)),
        }
    return result


def source_rows(rows: list[dict]):
    cache = {}
    result = {}
    for row in rows:
        corpus = source_corpus(row["structure"])
        if corpus not in cache:
            cache[corpus] = {
                (source_name(item["structure"]), int(item["resolution"]),
                 int(item["group"])): item
                for item in read_rows(corpus)}
        key = (row["structure"], int(row["resolution"]), int(row["group"]))
        source_key = (source_name(row["structure"]), int(row["resolution"]),
                      int(row["group"]))
        result[key] = cache[corpus][source_key]
    return result


def validate_old(corpus: Path):
    started = time.time()
    rows = read_rows(corpus)
    render_rows = {
        (row["structure"], int(row["resolution"]), int(row["group"])): row
        for row in read_tsv(corpus, "render_metadata.tsv")}
    approved = source_rows(rows)
    case_metrics_rows = []
    old_metrics_rows = []
    iou_rows = defaultdict(list)
    topology_rows = defaultdict(lambda: [0, 0])
    component_rows = defaultdict(lambda: [0, 0])
    old_iou_rows = defaultdict(list)
    old_topology_rows = defaultdict(lambda: [0, 0])
    old_component_rows = defaultdict(lambda: [0, 0])
    equality = {"templates_equal": 0, "templates_total": 0,
                "cases_32_equal": 0, "cases_32_total": 0}
    rotations_changed = 0
    rotation_max_offset = 0.0
    geometry_mismatches = []
    hashes = defaultdict(list)
    template_hashes = defaultdict(list)
    images32 = {}
    old_images32 = {}
    for row in rows:
        resolution = int(row["resolution"])
        group = int(row["group"])
        name = row["structure"]
        path = corpus / row["path"]
        image = np.asarray(Image.open(path).convert("L"))
        metric = case_metrics(image, resolution)
        metric["border"] = int(render_rows[
            (name, resolution, group)]["border_pixels"])
        metric.update({"structure": name, "resolution": resolution,
                       "group": group})
        case_metrics_rows.append(metric)
        digest = prepared_sha(path)
        hashes[digest].append(row)
        source_row = approved[(name, resolution, group)]
        source_image = np.asarray(Image.open(
            SOURCES[name[0] + ("A" if name[1] == "A" else "")]
            / source_row["path"]).convert("L"))
        old_metric = case_metrics(source_image, resolution)
        old_metric.update({"structure": name, "resolution": resolution,
                           "group": group})
        old_metrics_rows.append(old_metric)
        if resolution == 32:
            equality["cases_32_total"] += 1
            equality["cases_32_equal"] += int(np.array_equal(
                image, source_image))
        rotation = float(row["rotation"])
        source_rotation = float(source_row["rotation"])
        if abs(rotation - source_rotation) > 1e-9:
            rotations_changed += 1
            rotation_max_offset = max(
                rotation_max_offset, abs(rotation - source_rotation))
        for field in GEOMETRY_FIELDS_COMMON:
            if row.get(field, "") != source_row.get(field, ""):
                geometry_mismatches.append(
                    (name, resolution, group, field, row.get(field),
                     source_row.get(field)))
        if resolution == 32:
            images32[(name, group)] = image
            old_images32[(name, group)] = source_image
        if resolution != 32:
            reference = images32.get((name, group))
            if reference is None:
                reference = np.asarray(Image.open(
                    corpus / "cases"
                    / f"{name}_032_g{group:02d}.png").convert("L"))
            new_norm = normalized(image < 128)
            ref_norm = normalized(reference < 128)
            iou_rows[str(resolution)].append(iou(new_norm, ref_norm))
            metrics32 = case_metrics(reference, 32)
            topology_rows[str(resolution)][1] += 1
            component_rows[str(resolution)][1] += 1
            component_rows[str(resolution)][0] += int(
                metric["components"] == metrics32["components"])
            topology_rows[str(resolution)][0] += int(
                metric["components"] == metrics32["components"]
                and metric["holes"] == metrics32["holes"])
            old_reference = old_images32.get((name, group))
            if old_reference is None:
                old_reference = np.asarray(Image.open(
                    source_corpus(name)
                    / approved[(name, 32, group)]["path"]).convert("L"))
                old_images32[(name, group)] = old_reference
            old_iou_rows[str(resolution)].append(iou(
                normalized(source_image < 128),
                normalized(old_reference < 128)))
            old_metrics32 = case_metrics(old_reference, 32)
            old_metric = case_metrics(source_image, resolution)
            old_topology_rows[str(resolution)][1] += 1
            old_component_rows[str(resolution)][1] += 1
            old_component_rows[str(resolution)][0] += int(
                old_metric["components"] == old_metrics32["components"])
            old_topology_rows[str(resolution)][0] += int(
                old_metric["components"] == old_metrics32["components"]
                and old_metric["holes"] == old_metrics32["holes"])
    templates = {}
    for row in rows:
        name = row["structure"]
        if name in templates:
            continue
        new = np.asarray(Image.open(corpus / row["template"]).convert("L"))
        source_row = approved[(name, 32, 1)]
        old = np.asarray(Image.open(
            source_corpus(name) / source_row["template"]).convert("L"))
        equality["templates_total"] += 1
        equality["templates_equal"] += int(np.array_equal(new, old))
        template_hashes[hashlib.sha256(new.tobytes()).hexdigest()].append(name)
        templates[name] = True
    duplicate_groups = [group for group in hashes.values() if len(group) > 1]
    cross = [group for group in duplicate_groups
             if len({row["structure"] for row in group}) > 1]
    same_extra = sum(len(group) - 1 for group in duplicate_groups
                     if len({row["structure"] for row in group}) == 1)
    rows16 = [row for row in rows if int(row["resolution"]) >= 16]
    hashes16 = defaultdict(list)
    for row in rows16:
        hashes16[prepared_sha(corpus / row["path"])].append(row)
    duplicate16 = [group for group in hashes16.values() if len(group) > 1]
    cross16 = [group for group in duplicate16
               if len({row["structure"] for row in group}) > 1]
    same16 = sum(len(group) - 1 for group in duplicate16
                 if len({row["structure"] for row in group}) == 1)
    result = {
        "corpus": str(corpus),
        "system": "old",
        "structures": len({row["structure"] for row in rows}),
        "cases": len(rows),
        "templates": len(templates),
        "new_metrics": summarize_metrics(case_metrics_rows),
        "old_metrics": summarize_metrics(old_metrics_rows),
        "cross_resolution": {
            resolution: {
                "cases": len(values),
                "mean_iou_vs_32": float(np.mean(values)),
                "median_iou_vs_32": float(np.median(values)),
                "component_match_32": component_rows[resolution][0],
                "topology_match_32": topology_rows[resolution][0],
                "topology_total": topology_rows[resolution][1],
            }
            for resolution, values in iou_rows.items()
        },
        "old_cross_resolution": {
            resolution: {
                "cases": len(values),
                "mean_iou_vs_32": float(np.mean(values)),
                "median_iou_vs_32": float(np.median(values)),
                "component_match_32": old_component_rows[resolution][0],
                "topology_match_32": old_topology_rows[resolution][0],
                "topology_total": old_topology_rows[resolution][1],
            }
            for resolution, values in old_iou_rows.items()
        },
        "duplicates": {
            "prepared_hash_groups": len(hashes),
            "duplicate_groups": len(duplicate_groups),
            "duplicate_cases": sum(len(group) - 1 for group in duplicate_groups),
            "cross_structure_groups": len(cross),
            "same_structure_duplicate_cases": same_extra,
            "duplicate_groups_ge16": len(duplicate16),
            "cross_structure_groups_ge16": len(cross16),
            "same_structure_duplicate_cases_ge16": same16,
        },
        "template_duplicate_groups": sum(
            1 for group in template_hashes.values() if len(group) > 1),
        "reference_equality": equality,
        "rotations_changed": rotations_changed,
        "rotation_max_offset_deg": rotation_max_offset,
        "geometry_mismatches": len(geometry_mismatches),
        "geometry_mismatch_examples": geometry_mismatches[:10],
        "runtime_sec": round(time.time() - started, 3),
    }
    return result


def strict_isolation_check(corpus: Path):
    structures = json.loads(
        (corpus / "structures.json").read_text(encoding="utf-8"))
    original_draw = v3.draw_mask
    v3.draw_mask = lambda fitted, resolution: render_reference_fitted(
        fitted, resolution)
    initials_total = 0
    initials_pass = 0
    branches_total = 0
    branches_pass = 0
    nonparent = 0
    parent_violations = 0
    max_distance = 0.0
    max_arc = 0.0
    failures = []
    try:
        for name in sorted(structures):
            structure = load_branch_structure(structures[name])
            fitted = fit_paths(structure.strokes, 0.0, 32, 2)
            for initial in structure.initials:
                if initial.parent < 0:
                    continue
                initials_total += 1
                metrics = v3.strict_addition_metrics(
                    fitted, initial.index, initial.parent, initial.closed)
                passed = metrics["strict_ok"]
                if not initial.closed and v3.self_intersection(
                        fitted[initial.index]):
                    passed = False
                if v3.centerline_crossing(
                        fitted[initial.index], fitted[:initial.index],
                        fitted[initial.index][0]):
                    passed = False
                initials_pass += int(passed)
                nonparent += metrics["nonparent_contacts"]
                parent_violations += metrics["parent_violations"]
                max_distance = max(max_distance,
                                   metrics["parent_max_distance"])
                max_arc = max(max_arc, metrics["parent_max_arc"])
                if not passed:
                    failures.append((name, "initial", initial.index, metrics))
            for branch in structure.branches:
                index = structure.initial_count + branch.index
                branches_total += 1
                metrics = v3.strict_addition_metrics(
                    fitted, index, branch.parent, False)
                passed = metrics["strict_ok"]
                if v3.self_intersection(fitted[index]):
                    passed = False
                if v3.centerline_crossing(
                        fitted[index], fitted[:index], fitted[index][0]):
                    passed = False
                branches_pass += int(passed)
                nonparent += metrics["nonparent_contacts"]
                parent_violations += metrics["parent_violations"]
                max_distance = max(max_distance,
                                   metrics["parent_max_distance"])
                max_arc = max(max_arc, metrics["parent_max_arc"])
                if not passed:
                    failures.append((name, "branch", branch.index, metrics))
    finally:
        v3.draw_mask = original_draw
    return {
        "initials_total": initials_total,
        "initials_pass": initials_pass,
        "branches_total": branches_total,
        "branches_pass": branches_pass,
        "nonparent_contacts": nonparent,
        "parent_violations": parent_violations,
        "max_parent_distance_px": max_distance,
        "max_parent_arc_px": max_arc,
        "failures": len(failures),
        "failure_examples": failures[:5],
        "verdict": "PASS" if (
            initials_pass == initials_total
            and branches_pass == branches_total
            and nonparent == 0
            and parent_violations == 0) else "FAIL",
    }


def validate_branch(corpus: Path):
    started = time.time()
    rows = read_rows(corpus)
    approved = source_rows(rows)
    case_metrics_rows = []
    old_metrics_rows = []
    iou_rows = defaultdict(list)
    topology_rows = defaultdict(lambda: [0, 0])
    component_rows = defaultdict(lambda: [0, 0])
    old_iou_rows = defaultdict(list)
    old_topology_rows = defaultdict(lambda: [0, 0])
    old_component_rows = defaultdict(lambda: [0, 0])
    equality = {"templates_equal": 0, "templates_total": 0,
                "cases_32_equal": 0, "cases_32_total": 0}
    rotations_changed = 0
    rotation_max_offset = 0.0
    case_seeds_changed = 0
    geometry_mismatches = []
    hashes = defaultdict(list)
    template_hashes = defaultdict(list)
    images32 = {}
    old_images32 = {}
    for row in rows:
        resolution = int(row["resolution"])
        group = int(row["group"])
        name = row["structure"]
        path = corpus / row["path"]
        image = np.asarray(Image.open(path).convert("L"))
        metric = case_metrics(image, resolution)
        metric["border"] = int(row.get("uncropped_border_px", 0))
        metric.update({"structure": name, "resolution": resolution,
                       "group": group})
        case_metrics_rows.append(metric)
        digest = prepared_sha(path)
        hashes[digest].append(row)
        source_row = approved[(name, resolution, group)]
        source_image = np.asarray(Image.open(
            source_corpus(name) / source_row["path"]).convert("L"))
        old_metric = case_metrics(source_image, resolution)
        old_metric.update({"structure": name, "resolution": resolution,
                           "group": group})
        old_metrics_rows.append(old_metric)
        if resolution == 32:
            equality["cases_32_total"] += 1
            equality["cases_32_equal"] += int(np.array_equal(
                image, source_image))
        rotation = float(row["rotation"])
        source_rotation = float(source_row["rotation"])
        if abs(rotation - source_rotation) > 1e-9:
            rotations_changed += 1
            rotation_max_offset = max(
                rotation_max_offset, abs(rotation - source_rotation))
        if int(row["case_seed"]) != int(source_row["case_seed"]):
            case_seeds_changed += 1
        for field in GEOMETRY_FIELDS_COMMON + BRANCH_GEOMETRY_FIELDS:
            if row.get(field, "") != source_row.get(field, ""):
                geometry_mismatches.append(
                    (name, resolution, group, field, row.get(field),
                     source_row.get(field)))
        if resolution == 32:
            images32[(name, group)] = image
            old_images32[(name, group)] = source_image
        if resolution != 32:
            reference = images32.get((name, group))
            if reference is None:
                reference = np.asarray(Image.open(
                    corpus / "cases"
                    / f"{name}_032_g{group:02d}.png").convert("L"))
            new_norm = normalized(image < 128)
            ref_norm = normalized(reference < 128)
            iou_rows[str(resolution)].append(iou(new_norm, ref_norm))
            metrics32 = case_metrics(reference, 32)
            topology_rows[str(resolution)][1] += 1
            component_rows[str(resolution)][1] += 1
            component_rows[str(resolution)][0] += int(
                metric["components"] == metrics32["components"])
            topology_rows[str(resolution)][0] += int(
                metric["components"] == metrics32["components"]
                and metric["holes"] == metrics32["holes"])
            old_reference = old_images32.get((name, group))
            if old_reference is None:
                old_reference = np.asarray(Image.open(
                    source_corpus(name)
                    / approved[(name, 32, group)]["path"]).convert("L"))
                old_images32[(name, group)] = old_reference
            old_iou_rows[str(resolution)].append(iou(
                normalized(source_image < 128),
                normalized(old_reference < 128)))
            old_metrics32 = case_metrics(old_reference, 32)
            old_metric = case_metrics(source_image, resolution)
            old_topology_rows[str(resolution)][1] += 1
            old_component_rows[str(resolution)][1] += 1
            old_component_rows[str(resolution)][0] += int(
                old_metric["components"] == old_metrics32["components"])
            old_topology_rows[str(resolution)][0] += int(
                old_metric["components"] == old_metrics32["components"]
                and old_metric["holes"] == old_metrics32["holes"])
    templates = {}
    for row in rows:
        name = row["structure"]
        if name in templates:
            continue
        new = np.asarray(Image.open(corpus / row["template"]).convert("L"))
        source_row = approved[(name, 32, 1)]
        old = np.asarray(Image.open(
            source_corpus(name) / source_row["template"]).convert("L"))
        equality["templates_total"] += 1
        equality["templates_equal"] += int(np.array_equal(new, old))
        template_hashes[hashlib.sha256(new.tobytes()).hexdigest()].append(name)
        templates[name] = True
    duplicate_groups = [group for group in hashes.values() if len(group) > 1]
    cross = [group for group in duplicate_groups
             if len({row["structure"] for row in group}) > 1]
    same_extra = sum(len(group) - 1 for group in duplicate_groups
                     if len({row["structure"] for row in group}) == 1)
    rows16 = [row for row in rows if int(row["resolution"]) >= 16]
    hashes16 = defaultdict(list)
    for row in rows16:
        hashes16[prepared_sha(corpus / row["path"])].append(row)
    duplicate16 = [group for group in hashes16.values() if len(group) > 1]
    cross16 = [group for group in duplicate16
               if len({row["structure"] for row in group}) > 1]
    same16 = sum(len(group) - 1 for group in duplicate16
                 if len({row["structure"] for row in group}) == 1)
    result = {
        "corpus": str(corpus),
        "system": "branch_v3",
        "structures": len({row["structure"] for row in rows}),
        "cases": len(rows),
        "templates": len(templates),
        "initial_records": len(read_tsv(corpus, "initial_metadata.tsv")),
        "branch_records": len(read_tsv(corpus, "branch_metadata.tsv")),
        "new_metrics": summarize_metrics(case_metrics_rows),
        "old_metrics": summarize_metrics(old_metrics_rows),
        "cross_resolution": {
            resolution: {
                "cases": len(values),
                "mean_iou_vs_32": float(np.mean(values)),
                "median_iou_vs_32": float(np.median(values)),
                "component_match_32": component_rows[resolution][0],
                "topology_match_32": topology_rows[resolution][0],
                "topology_total": topology_rows[resolution][1],
            }
            for resolution, values in iou_rows.items()
        },
        "old_cross_resolution": {
            resolution: {
                "cases": len(values),
                "mean_iou_vs_32": float(np.mean(values)),
                "median_iou_vs_32": float(np.median(values)),
                "component_match_32": old_component_rows[resolution][0],
                "topology_match_32": old_topology_rows[resolution][0],
                "topology_total": old_topology_rows[resolution][1],
            }
            for resolution, values in old_iou_rows.items()
        },
        "duplicates": {
            "prepared_hash_groups": len(hashes),
            "duplicate_groups": len(duplicate_groups),
            "duplicate_cases": sum(len(group) - 1 for group in duplicate_groups),
            "cross_structure_groups": len(cross),
            "same_structure_duplicate_cases": same_extra,
            "duplicate_groups_ge16": len(duplicate16),
            "cross_structure_groups_ge16": len(cross16),
            "same_structure_duplicate_cases_ge16": same16,
        },
        "template_duplicate_groups": sum(
            1 for group in template_hashes.values() if len(group) > 1),
        "reference_equality": equality,
        "rotations_changed": rotations_changed,
        "rotation_max_offset_deg": rotation_max_offset,
        "case_seeds_changed": case_seeds_changed,
        "geometry_mismatches": len(geometry_mismatches),
        "geometry_mismatch_examples": geometry_mismatches[:10],
        "strict_isolation": strict_isolation_check(corpus),
        "runtime_sec": round(time.time() - started, 3),
    }
    return result


def write_text_summary(result: dict, path: Path):
    lines = [
        f"WI-25 vector source validation: {result['system']}",
        f"corpus: {result['corpus']}",
        f"structures: {result['structures']}",
        f"cases: {result['cases']}",
        f"templates: {result['templates']}",
        f"duplicates: {result['duplicates']}",
        f"template_duplicate_groups: {result['template_duplicate_groups']}",
        f"reference_equality: {result['reference_equality']}",
        f"rotations_changed: {result['rotations_changed']} "
        f"max_offset_deg: {result['rotation_max_offset_deg']}",
        f"geometry_mismatches: {result['geometry_mismatches']}",
    ]
    if "strict_isolation" in result:
        lines.append(f"strict_isolation: {result['strict_isolation']['verdict']} "
                     f"initials {result['strict_isolation']['initials_pass']}/"
                     f"{result['strict_isolation']['initials_total']} "
                     f"branches {result['strict_isolation']['branches_pass']}/"
                     f"{result['strict_isolation']['branches_total']}")
    for resolution in RESOLUTIONS:
        new = result["new_metrics"][str(resolution)]
        old = result["old_metrics"][str(resolution)]
        line = (f"{resolution}px new density {new['mean_density']:.4f} "
                f"width {new['mean_width']:.3f} connected "
                f"{new['connected']}/{new['cases']} clipped {new['clipped']}")
        line += (f" | old density {old['mean_density']:.4f} "
                 f"width {old['mean_width']:.3f}")
        lines.append(line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    started = time.time()
    CLEAN.mkdir(parents=True, exist_ok=True)
    old_result = validate_old(OLD_NEW)
    branch_result = validate_branch(BRANCH_NEW)
    payload = {
        "status": "complete",
        "work_item": "WI-25",
        "old": old_result,
        "branch": branch_result,
        "runtime_sec": round(time.time() - started, 3),
    }
    (CLEAN / "vector_source_validation.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    for result, corpus in ((old_result, OLD_NEW), (branch_result, BRANCH_NEW)):
        (corpus / "validation.json").write_text(
            json.dumps(result, indent=2) + "\n", encoding="utf-8")
        write_text_summary(result, corpus / "validation.txt")
    print(json.dumps({
        "old": {
            "structures": old_result["structures"],
            "cases": old_result["cases"],
            "duplicates": old_result["duplicates"],
            "reference_equality": old_result["reference_equality"],
            "rotations_changed": old_result["rotations_changed"],
            "geometry_mismatches": old_result["geometry_mismatches"],
            "new_metrics": old_result["new_metrics"],
            "old_metrics": old_result["old_metrics"],
        },
        "branch": {
            "structures": branch_result["structures"],
            "cases": branch_result["cases"],
            "duplicates": branch_result["duplicates"],
            "reference_equality": branch_result["reference_equality"],
            "rotations_changed": branch_result["rotations_changed"],
            "geometry_mismatches": branch_result["geometry_mismatches"],
            "strict_isolation": branch_result["strict_isolation"],
            "new_metrics": branch_result["new_metrics"],
            "old_metrics": branch_result["old_metrics"],
        },
        "runtime_sec": payload["runtime_sec"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
