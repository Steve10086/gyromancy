#!/usr/bin/env python3
"""Pre-registered WI-25 candidate comparison on a small approved sample.

Compares the approved fixed-2 px rasterization, candidate A (supersampled
master + area downsampling), and candidate B (direct distance coverage) at
8/12/16/24/32/48. Same vector paths, case seeds, and rotations as the approved
corpora. CPU only; writes JSON and a comparison sheet.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from topo_synthetic_generator import (  # noqa: E402
    Case, RESOLUTIONS, ROTATIONS, case_paths, fit_cell, make_structure, render,
)
from topo_branch_generator import Branch, render_case as old_branch_render  # noqa: E402
from topo_branch_generator_v3 import (  # noqa: E402
    InitialShape, StructureV2, case_paths_v2, case_topology_ok_v2,
)
from topo_vector_raster import (  # noqa: E402
    border_pixels, connected_components, render_case,
)

CLEAN = ROOT / "build/topo_clean_restart"
OLD_CORPUS = ROOT / "build/topo_synthetic_raster"
BRANCH_CORPUS = ROOT / "build/topo_synthetic_branch_raster_v3"
METHODS = ("old", "A", "B")
SAMPLE_COUNT = 8
GROUPS = tuple(range(1, 7))
NOMINAL = {group: ROTATIONS[(group - 1) % len(ROTATIONS)] for group in GROUPS}


def digest(array: np.ndarray) -> bytes:
    return hashlib.sha256(
        array.shape.__repr__().encode("ascii") + array.tobytes()).digest()


def replay_old(seed: int, count: int):
    rng = random.Random(seed)
    template_hashes = set()
    case_hashes = {}
    result = []
    for index in range(count):
        accepted = None
        for _attempt in range(256):
            candidate = make_structure(index, rng)
            template, _width, connected = render(
                candidate.paths, 32, 0.0, crop=False)
            template_digest = digest(template)
            if not connected or template_digest in template_hashes:
                continue
            local = []
            valid = True
            for resolution in RESOLUTIONS:
                for group in GROUPS:
                    placement = None
                    for attempt in range(128):
                        angle = NOMINAL[group] + attempt * 0.25
                        case_seed = (candidate.seed ^ (resolution * 131)
                                     ^ (group * 977) ^ (attempt * 104729))
                        paths = case_paths(candidate, random.Random(case_seed))
                        image, width, is_connected = render(
                            paths, resolution, angle, crop=True)
                        case_digest = digest(image)
                        owner = case_hashes.get(case_digest)
                        if not is_connected or (
                                owner is not None and owner != candidate.name):
                            continue
                        placement = (resolution, group, angle, case_seed,
                                     paths, case_digest)
                        break
                    if placement is None:
                        valid = False
                        break
                    local.append(placement)
                if not valid:
                    break
            if not valid:
                continue
            accepted = (candidate, template, template_digest, local)
            break
        if accepted is None:
            raise RuntimeError(f"old replay failed at {index}")
        candidate, template, template_digest, local = accepted
        template_hashes.add(template_digest)
        for _resolution, _group, _angle, _seed, _paths, case_digest in local:
            case_hashes.setdefault(case_digest, candidate.name)
        result.append((candidate, template, local))
    return result


def load_branch_structure(data: dict) -> StructureV2:
    initials = []
    for row in data["initials"]:
        initials.append(InitialShape(
            row["index"], row["kind"], row["parent"], row["attach_frac"],
            row["attach_offset"],
            tuple(row["parent_point"]) if row["parent_point"] is not None else None,
            tuple(row["anchor"]), row["angle"], row["attach_angle"],
            [tuple(point) for point in row["local_stroke"]],
            [tuple(point) for point in row["stroke"]],
            row["params"], row["closed"], row["length"], row["span"],
            tuple(row["root_center"]) if row["root_center"] is not None else None,
        ))
    branches = []
    for row in data["branches"]:
        branches.append(Branch(
            row["index"], row["parent"], row["attach_frac"], row["kind"],
            row["length"], tuple(row["parent_point"]), row["attach_offset"],
            tuple(row["attach"]), tuple(row["end"]),
            tuple(row["c1"]) if row["c1"] is not None else None,
            tuple(row["c2"]) if row["c2"] is not None else None,
            [tuple(point) for point in row["stroke"]],
        ))
    return StructureV2(data["index"], initials, branches, data["seed"])


def branch_sample():
    structures = json.loads(
        (BRANCH_CORPUS / "structures.json").read_text(encoding="utf-8"))
    rows = list(csv.DictReader(
        (BRANCH_CORPUS / "manifest.tsv").open(encoding="utf-8"), delimiter="\t"))
    result = []
    for name in sorted(structures)[:SAMPLE_COUNT]:
        structure = load_branch_structure(structures[name])
        local = []
        for row in rows:
            if row["structure"] != name:
                continue
            resolution = int(row["resolution"])
            group = int(row["group"])
            angle = float(row["rotation"])
            case_seed = int(row["case_seed"])
            paths = case_paths_v2(structure, random.Random(case_seed))
            if not case_topology_ok_v2(structure, paths):
                raise RuntimeError(f"branch topology failed for {name}")
            local.append((resolution, group, angle, case_seed, paths, None))
        result.append((structure, None, local))
    return result


def old_sample():
    return replay_old(13, SAMPLE_COUNT)


def holes(mask: np.ndarray) -> int:
    foreground = mask < 128
    background = ~foreground
    labels, count = ndimage.label(background)
    if count == 0:
        return 0
    border = set(labels[0, :]) | set(labels[-1, :])
    border |= set(labels[:, 0]) | set(labels[:, -1])
    return sum(1 for label in range(1, count + 1) if label not in border)


def metrics(image: np.ndarray, resolution: int) -> dict:
    foreground = image < 128
    count = connected_components(image)
    if not foreground.any():
        return {
            "components": count, "connected": False, "pixels": 0,
            "density": 0.0, "width_mean": 0.0, "width_max": 0.0,
            "holes": 0, "border_pixels": border_pixels(image),
        }
    cropped = image[
        np.where(foreground)[0].min():np.where(foreground)[0].max() + 1,
        np.where(foreground)[1].min():np.where(foreground)[1].max() + 1]
    distance = ndimage.distance_transform_edt(cropped < 128)
    width = 2.0 * distance[cropped < 128]
    return {
        "components": count,
        "connected": count == 1,
        "pixels": int(foreground.sum()),
        "density": float(foreground.sum()) / float(resolution * resolution),
        "width_mean": float(width.mean()),
        "width_max": float(width.max()),
        "holes": holes(cropped),
        "border_pixels": border_pixels(image),
    }


def norm32(image: np.ndarray) -> np.ndarray:
    foreground = image < 128
    ys, xs = np.where(foreground)
    cropped = image[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    resized = Image.fromarray(cropped).resize((32, 32), Image.Resampling.NEAREST)
    return np.asarray(resized) < 128


def iou(first: np.ndarray, second: np.ndarray) -> float:
    union = np.logical_or(first, second).sum()
    if union == 0:
        return 1.0
    return float(np.logical_and(first, second).sum()) / float(union)


def summarize(records: dict) -> dict:
    summary = {}
    for method in METHODS:
        summary[method] = {}
        for resolution in RESOLUTIONS:
            rows = [row for row in records[method] if row["resolution"] == resolution]
            summary[method][str(resolution)] = {
                "cases": len(rows),
                "connected": sum(1 for row in rows if row["components"] == 1),
                "connected_rate": sum(
                    1 for row in rows if row["components"] == 1) / len(rows),
                "mean_components": float(np.mean(
                    [row["components"] for row in rows])),
                "mean_density": float(np.mean([row["density"] for row in rows])),
                "mean_width": float(np.mean([row["width_mean"] for row in rows])),
                "max_width": float(np.mean([row["width_max"] for row in rows])),
                "clipped": sum(1 for row in rows if row["border_pixels"]),
                "topology_matches_32": sum(
                    1 for row in rows if row["topology_matches_32"]),
                "topology_match_rate_32": sum(
                    1 for row in rows if row["topology_matches_32"]) / len(rows),
                "iou_vs_32": float(np.mean([row["iou_vs_32"] for row in rows])),
                "iou_vs_old_same_res": float(np.mean(
                    [row["iou_vs_old_same_res"] for row in rows])),
            }
    return summary


def sample_sheet(pairs, out_path: Path, method: str):
    selected = [
        ("branch", "b000", 1),
        ("old", "s000", 1),
        ("branch", "b003", 3),
        ("old", "s001", 1),
    ]
    by_key = {}
    for system, structure, local in pairs:
        for case in local:
            by_key[(system, structure.name, case[0], case[1])] = (
                structure, case)
    cell = 90
    label_width = 160
    header = 30
    row_height = cell + 20
    columns = [(8, "old"), (8, "A"), (8, "B"),
               (12, "old"), (12, "A"), (12, "B"),
               (32, "old"), (32, "A"), (32, "B")]
    sheet = Image.new(
        "RGB", (label_width + len(columns) * cell + 20,
                header + len(selected) * row_height + 20), "white")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    draw.text((10, 8),
              "WI-25 method comparison: old fixed 2 px / A master / B distance",
              fill="black", font=font)
    for column, (resolution, arm) in enumerate(columns):
        draw.text((label_width + column * cell + 4, 8),
                  f"{arm} {resolution}", fill="black", font=font)
    for row, (system, name, group) in enumerate(selected):
        y = header + row * row_height
        draw.text((10, y + cell // 2), f"{name} g{group}", fill="black",
                  font=font)
        for column, (resolution, arm) in enumerate(columns):
            structure, case = by_key[(system, name, resolution, group)]
            _res, _group, angle, _seed, paths, _digest = case
            if arm == "old":
                source = OLD_CORPUS if system == "old" else BRANCH_CORPUS
                path = (source / "cases"
                        / f"{name}_{resolution:03d}_g{group:02d}.png")
                image = np.asarray(Image.open(path).convert("L"))
            else:
                image, _meta = render_case(
                    paths, angle, resolution, method=arm)
            scale = 8 if resolution == 8 else (5 if resolution == 12 else 2)
            nearest = Image.fromarray(image).resize(
                (image.shape[1] * scale, image.shape[0] * scale),
                Image.Resampling.NEAREST).convert("RGB")
            x = label_width + column * cell + (cell - nearest.width) // 2
            yy = y + (cell - nearest.height) // 2
            sheet.paste(nearest, (x, yy))
            draw.rectangle((label_width + column * cell, y,
                            label_width + column * cell + cell - 1,
                            y + cell - 1), outline="#999999")
    sheet.save(out_path)


def main() -> int:
    started = time.time()
    CLEAN.mkdir(parents=True, exist_ok=True)
    pairs = []
    for _candidate, _template, local in old_sample():
        pairs.append(("old", _candidate, local))
    for _structure, _template, local in branch_sample():
        pairs.append(("branch", _structure, local))
    records = {method: [] for method in METHODS}
    for system, structure, local in pairs:
        source = OLD_CORPUS if system == "old" else BRANCH_CORPUS
        for resolution, group, angle, case_seed, paths, _digest in local:
            old_path = (source / "cases"
                        / f"{structure.name}_{resolution:03d}_g{group:02d}.png")
            old_image = np.asarray(Image.open(old_path).convert("L"))
            new_images = {"old": old_image}
            render_meta = {"old": {"border_pixels": 0}}
            for method in ("A", "B"):
                new_images[method], render_meta[method] = render_case(
                    paths, angle, resolution, method=method)
            reference = {"old": None, "A": None, "B": None}
            for method in METHODS:
                reference[method] = norm32(new_images[method])
            old_norm = reference["old"]
            old32_path = (source / "cases"
                          / f"{structure.name}_032_g{group:02d}.png")
            old32_image = np.asarray(Image.open(old32_path).convert("L"))
            old32_metrics = metrics(old32_image, 32)
            for method in METHODS:
                row = metrics(new_images[method], resolution)
                row["border_pixels"] = render_meta[method]["border_pixels"]
                if method == "old":
                    new32_image = old32_image
                else:
                    new32_image, _ = render_case(
                        paths, angle, 32, method=method)
                new32_metrics = metrics(new32_image, 32)
                row["topology_matches_32"] = (
                    row["components"] == new32_metrics["components"]
                    and row["holes"] == new32_metrics["holes"])
                row["iou_vs_32"] = iou(reference[method], norm32(new32_image))
                row["iou_vs_old_same_res"] = iou(reference[method], old_norm)
                row.update({
                    "system": system,
                    "structure": structure.name,
                    "resolution": resolution,
                    "group": group,
                    "angle": angle,
                    "case_seed": case_seed,
                })
                records[method].append(row)
    summary = summarize(records)
    gates = {}
    for method in ("A", "B"):
        method_summary = summary[method]
        gates[method] = {
            "connected_8_12_32": all(
                method_summary[str(resolution)]["connected_rate"] == 1.0
                for resolution in (8, 12, 32)),
            "no_clipping": all(
                method_summary[str(resolution)]["clipped"] == 0
                for resolution in RESOLUTIONS),
            "reference_32_iou_ge_0.99": min(
                method_summary["32"]["iou_vs_old_same_res"], 1.0) >= 0.99,
            "low_res_below_old_density": (
                method_summary["8"]["mean_density"]
                < summary["old"]["8"]["mean_density"]
                and method_summary["12"]["mean_density"]
                < summary["old"]["12"]["mean_density"]),
            "low_res_below_old_width": (
                method_summary["8"]["mean_width"]
                < summary["old"]["8"]["mean_width"]
                and method_summary["12"]["mean_width"]
                < summary["old"]["12"]["mean_width"]),
            "topology_ge_old_24_32": all(
                method_summary[str(resolution)]["topology_match_rate_32"]
                >= summary["old"][str(resolution)]["topology_match_rate_32"]
                for resolution in (24, 32)),
            "wall_seconds": None,
        }
    timings = {}
    for method in ("A", "B"):
        start = time.perf_counter()
        for _system, _structure, local in pairs:
            for resolution, _group, angle, _seed, paths, _digest in local:
                render_case(paths, angle, resolution, method=method)
        timings[method] = round(time.perf_counter() - start, 3)
        gates[method]["wall_seconds"] = timings[method]
    payload = {
        "sample": {
            "systems": ["old", "branch"],
            "structures": [f"s{index:03d}" for index in range(SAMPLE_COUNT)]
                           + [f"b{index:03d}" for index in range(SAMPLE_COUNT)],
            "cases": len(records["old"]),
            "resolutions": list(RESOLUTIONS),
        },
        "methods": {
            "old": "approved fixed 2 px rasterization",
            "A": "supersampled vector master + area downsampling + coverage binarization",
            "B": "direct distance-field coverage at target resolution",
        },
        "summary": summary,
        "gates": gates,
        "timings": timings,
        "runtime_sec": round(time.time() - started, 3),
    }
    (CLEAN / "vector_method_comparison.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    sample_sheet(pairs, CLEAN / "vector_method_comparison.png", "A")
    print(json.dumps({
        "summary": summary,
        "gates": gates,
        "timings": timings,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
