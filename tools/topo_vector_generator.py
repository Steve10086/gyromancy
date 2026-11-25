#!/usr/bin/env python3
"""Generate WI-25 vector-master synthetic rasters.

The approved structure/case logic is replayed without changing geometry,
deformation, rotations, or seeds. Only the vector-to-raster conversion is
replaced by the selected scale-consistent method (default B, see
build/topo_clean_restart/VECTOR_METHOD_PREREGISTRATION.md).

Old system:
    seeds 13 and 1301, prefixes s and sA, 100 structures each.
Graph-branch v3 system:
    source corpora seeds 16 and 1314, prefixes b and bA, 100 each.

CPU only; no GPU, training, production Java, or shared data-path changes.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import random
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from topo_synthetic_generator import (  # noqa: E402
    Case, RESOLUTIONS, ROTATIONS, case_paths, fit_cell, fit_paths,
    make_structure, render as old_render,
)
from topo_branch_generator import (  # noqa: E402
    Branch, draw_mask as old_draw_mask, render_case as old_branch_render,
)
from topo_branch_generator_v3 import (  # noqa: E402
    InitialShape, StructureV2, case_paths_v2, case_topology_ok_v2,
    contact_sheet as branch_contact_sheet,
    structure_json as branch_structure_json,
)
from topo_synthetic_generator import contact_sheet as old_contact_sheet  # noqa: E402
from topo_vector_raster import (  # noqa: E402
    COVERAGE_THRESHOLD, MIN_EFFECTIVE_WIDTH_PX, REFERENCE_RESOLUTION,
    REFERENCE_WIDTH, effective_stroke_width, render_case, render_method_b,
)

DEFAULT_OLD_OUT = ROOT / "build/topo_synthetic_vector_raster"
DEFAULT_BRANCH_OUT = ROOT / "build/topo_synthetic_branch_vector_raster"
OLD_BASE = ROOT / "build/topo_synthetic_raster"
OLD_EXPANSION = ROOT / "build/topo_synthetic_expansion_raster"
BRANCH_BASE = ROOT / "build/topo_synthetic_branch_raster_v3"
BRANCH_EXPANSION = ROOT / "build/topo_synthetic_branch_expansion_raster"
OLD_SEEDS = ((13, "s", OLD_BASE), (1301, "sA", OLD_EXPANSION))
BRANCH_SEEDS = ((16, "b", BRANCH_BASE), (1314, "bA", BRANCH_EXPANSION))
GROUPS = tuple(range(1, 7))
METHOD = "B"
PREPARED_CANVAS = 128
OLD_MANIFEST_FIELDS = [
    "structure", "template", "template_connected", "template_size",
    "resolution", "group", "rotation", "nodes", "edges", "edge_kinds",
    "primitives", "loops", "width", "position_jitter", "curve_jitter",
    "radial_jitter", "connected", "size", "path",
]
RENDER_FIELDS = [
    "structure", "resolution", "group", "approved_attempt", "final_attempt",
    "rotation", "rotation_changed", "case_seed", "width", "components",
    "border_pixels", "prepared_sha256",
]


class NamedStructure:
    def __init__(self, inner, name: str):
        object.__setattr__(self, "inner", inner)
        object.__setattr__(self, "name", name)

    def __getattr__(self, item):
        return getattr(self.inner, item)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def mask_digest(mask: np.ndarray) -> bytes:
    return hashlib.sha256(
        mask.shape.__repr__().encode("ascii") + mask.tobytes()).digest()


def prepared_hash(mask: np.ndarray) -> str:
    foreground = mask < 128
    ys, xs = np.where(foreground)
    if not len(xs):
        raise ValueError("empty raster")
    cropped = foreground[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    height, width = cropped.shape
    canvas = np.zeros((PREPARED_CANVAS, PREPARED_CANVAS), dtype=np.float32)
    top = (PREPARED_CANVAS - height) // 2
    left = (PREPARED_CANVAS - width) // 2
    canvas[top:top + height, left:left + width] = cropped.astype(np.float32)
    return hashlib.sha256((canvas > 0.5).astype("uint8").tobytes()).hexdigest()


def nominal_rotation(group: int) -> float:
    return ROTATIONS[(group - 1) % len(ROTATIONS)]


def attempt_from_rotation(rotation: float, group: int,
                          max_attempts: int) -> int:
    offset = (rotation - nominal_rotation(group)) / 0.25
    attempt = int(round(offset))
    if abs(offset - attempt) > 1e-6 or not 0 <= attempt < max_attempts:
        raise ValueError(f"unexpected rotation {rotation} for group {group}")
    return attempt


def case_overlap_ok(structure: StructureV2, paths, angle: float,
                    limit: float = 2.3) -> bool:
    fitted = fit_paths(paths, angle, 32, 2)
    masks = [old_draw_mask([stroke], 32) < 128 for stroke in fitted]
    for index in range(1, len(paths)):
        prior = np.zeros_like(masks[index])
        for prior_index in range(index):
            prior |= masks[prior_index]
        shared = masks[index] & prior
        if not shared.any():
            continue
        attach = fitted[index][0]
        attach_pixel = (round(attach[0]), round(attach[1]))
        max_distance = max(
            math.hypot(x - attach_pixel[0], y - attach_pixel[1])
            for y, x in zip(*np.where(shared)))
        if max_distance > limit:
            return False
    return True


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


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


def replay_old(seed: int, count: int):
    rng = random.Random(seed)
    template_hashes = set()
    case_hashes = {}
    result = []
    for index in range(count):
        accepted = None
        for _structure_attempt in range(256):
            candidate = make_structure(index, rng)
            template, _width, connected = old_render(
                candidate.paths, 32, 0.0, crop=False)
            template_digest = mask_digest(template)
            if not connected or template_digest in template_hashes:
                continue
            local = []
            valid = True
            for resolution in RESOLUTIONS:
                for group in GROUPS:
                    placement = None
                    for attempt in range(128):
                        angle = nominal_rotation(group) + attempt * 0.25
                        case_seed = (candidate.seed ^ (resolution * 131)
                                     ^ (group * 977) ^ (attempt * 104729))
                        paths = case_paths(candidate, random.Random(case_seed))
                        image, _width, is_connected = old_render(
                            paths, resolution, angle, crop=True)
                        case_digest = mask_digest(image)
                        owner = case_hashes.get(case_digest)
                        if not is_connected or (
                                owner is not None and owner != candidate.name):
                            continue
                        placement = (resolution, group, angle, case_seed,
                                     attempt, paths, case_digest)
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
            raise RuntimeError(f"old replay failed at structure {index}")
        candidate, template, template_digest, local = accepted
        template_hashes.add(template_digest)
        for _resolution, _group, _angle, _seed, _attempt, _paths, case_digest in local:
            case_hashes.setdefault(case_digest, candidate.name)
        result.append((candidate, template, local))
    return result


def case_candidates_old(candidate, resolution: int, group: int,
                        approved_attempt: int):
    attempts = ([approved_attempt]
                + list(range(approved_attempt + 1, 128))
                + list(range(0, approved_attempt)))
    for attempt in attempts:
        angle = nominal_rotation(group) + attempt * 0.25
        case_seed = (candidate.seed ^ (resolution * 131) ^ (group * 977)
                     ^ (attempt * 104729))
        yield attempt, angle, case_seed, case_paths(
            candidate, random.Random(case_seed))


def case_candidates_branch(structure: StructureV2, resolution: int, group: int,
                           approved_attempt: int):
    attempts = ([approved_attempt]
                + list(range(approved_attempt + 1, 800))
                + list(range(0, approved_attempt)))
    for attempt in attempts:
        angle = nominal_rotation(group) + attempt * 0.25
        case_seed = (structure.seed ^ (resolution * 131) ^ (group * 977)
                     ^ (attempt * 104729))
        paths = case_paths_v2(structure, random.Random(case_seed))
        if not case_topology_ok_v2(structure, paths):
            continue
        if attempt != approved_attempt and not case_overlap_ok(
                structure, paths, angle, 2.3):
            continue
        yield attempt, angle, case_seed, paths


def choose_case(name: str, resolution: int, group: int, approved_attempt: int,
                candidates, new_hashes: dict, stats: dict):
    for attempt, angle, case_seed, paths in candidates:
        image, meta = render_case(paths, angle, resolution, method=METHOD)
        if not meta["connected"]:
            continue
        if meta["border_pixels"]:
            continue
        digest = prepared_hash(image)
        if resolution >= 16:
            owner = new_hashes.get(digest)
            if owner is not None and owner != name:
                continue
        stats["retries"] += int(attempt != approved_attempt)
        stats["rotation_changes"] += int(attempt != approved_attempt)
        stats["max_attempt_offset"] = max(
            stats["max_attempt_offset"], abs(attempt - approved_attempt))
        return {
            "attempt": attempt,
            "angle": angle,
            "case_seed": case_seed,
            "paths": paths,
            "image": image,
            "meta": meta,
            "digest": digest,
        }
    raise RuntimeError(f"no connected render for {name} {resolution} g{group}")


def write_templates_overview(templates: dict[str, np.ndarray], out_dir: Path):
    names = sorted(templates)
    columns = 20 if len(names) > 100 else 10
    rows = math.ceil(len(names) / columns)
    cell = 92
    label_h = 18
    margin = 10
    width = margin + columns * cell + margin
    height = margin + rows * (cell + label_h) + margin
    sheet = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    for index, name in enumerate(names):
        column = index % columns
        row = index // columns
        x = margin + column * cell
        y = margin + row * (cell + label_h)
        sheet.paste(fit_cell(templates[name], cell).convert("RGB"), (x, y))
        draw.rectangle((x, y, x + cell - 1, y + cell - 1), outline="#999999")
        text_width = draw.textlength(name, font=font)
        draw.text((x + (cell - text_width) / 2.0, y + cell + 1), name,
                  fill="black", font=font)
    sheet.save(out_dir / "templates_overview.png")


def save_template_output(inner, name: str, template: np.ndarray,
                         template_dir: Path) -> Path:
    path = template_dir / f"{name}_template.png"
    Image.fromarray(template).save(path)
    return path


def generate_old(out_dir: Path, count_per_seed: int = 100):
    started = time.time()
    template_dir = out_dir / "templates"
    case_dir = out_dir / "cases"
    template_dir.mkdir(parents=True)
    case_dir.mkdir(parents=True)
    manifest_rows = []
    render_rows = []
    templates = {}
    structures_json = {}
    new_hashes = {}
    stats = {
        "retries": 0,
        "rotation_changes": 0,
        "max_attempt_offset": 0,
        "within_structure_duplicate_cases": 0,
        "template_source_matches": 0,
        "template_source_mismatches": 0,
    }
    timings = {"replay": 0.0, "cases": 0.0, "io": 0.0}
    for seed, prefix, source in OLD_SEEDS:
        replay_started = time.time()
        data = replay_old(seed, count_per_seed)
        timings["replay"] += time.time() - replay_started
        source_hashes = {}
        for source_name in sorted({candidate.name for candidate, _, _ in data}):
            approved = np.asarray(Image.open(
                source / "templates" / f"{source_name}_template.png").convert("L"))
            source_hashes[source_name] = approved
        for index, (candidate, old_template, local) in enumerate(data):
            name = f"{prefix}{index:03d}"
            inner = candidate
            wrapped = NamedStructure(inner, name)
            template = old_template
            if np.array_equal(template, source_hashes[inner.name]):
                stats["template_source_matches"] += 1
            else:
                stats["template_source_mismatches"] += 1
            template_path = save_template_output(
                inner, name, template, template_dir)
            templates[name] = template
            structures_json[name] = {
                "index": inner.index,
                "name": name,
                "seed": inner.seed,
                "nodes": [list(point) for point in inner.nodes],
                "edges": [
                    {
                        "a": edge.a,
                        "b": edge.b,
                        "kind": edge.kind,
                        "square_bend": edge.square_bend,
                        "c1_rel": list(edge.c1_rel) if edge.c1_rel else None,
                        "c2_rel": list(edge.c2_rel) if edge.c2_rel else None,
                    }
                    for edge in inner.edges
                ],
                "primitives": [
                    {
                        "kind": primitive.kind,
                        "anchor": primitive.anchor,
                        "size": primitive.size,
                        "line_end": list(primitive.line_end)
                        if primitive.line_end else None,
                    }
                    for primitive in inner.primitives
                ],
                "paths": [[list(point) for point in stroke]
                          for stroke in inner.paths],
                "loops": inner.loops,
            }
            cases = []
            local_hashes = {}
            cases_started = time.time()
            for (resolution, group, _angle, _seed, approved_attempt,
                 _paths, _digest) in local:
                chosen = choose_case(
                    name, resolution, group, approved_attempt,
                    case_candidates_old(inner, resolution, group,
                                        approved_attempt),
                    new_hashes, stats)
                timings["cases"] += time.time() - cases_started
                cases_started = time.time()
                case_path = (case_dir
                             / f"{name}_{resolution:03d}_g{group:02d}.png")
                Image.fromarray(chosen["image"]).save(case_path)
                if resolution >= 16:
                    new_hashes[chosen["digest"]] = name
                if chosen["digest"] in local_hashes:
                    stats["within_structure_duplicate_cases"] += 1
                local_hashes[chosen["digest"]] = True
                image = chosen["image"]
                meta = chosen["meta"]
                case = Case(wrapped, resolution, group, chosen["angle"], image,
                            case_path, meta["width"], True)
                cases.append(case)
                manifest_rows.append({
                    "structure": name,
                    "template": str(template_path.relative_to(out_dir)),
                    "template_connected": 1,
                    "template_size": 32,
                    "resolution": resolution,
                    "group": group,
                    "rotation": chosen["angle"],
                    "nodes": len(inner.nodes),
                    "edges": len(inner.edges),
                    "edge_kinds": ",".join(edge.kind for edge in inner.edges),
                    "primitives": ",".join(
                        primitive.kind for primitive in inner.primitives),
                    "loops": inner.loops,
                    "width": f"{meta['width']:.2f}",
                    "position_jitter": "0.018",
                    "curve_jitter": "0.12",
                    "radial_jitter": "0.12",
                    "connected": 1,
                    "size": f"{image.shape[1]}x{image.shape[0]}",
                    "path": str(case_path.relative_to(out_dir)),
                })
                render_rows.append({
                    "structure": name,
                    "resolution": resolution,
                    "group": group,
                    "approved_attempt": approved_attempt,
                    "final_attempt": chosen["attempt"],
                    "rotation": chosen["angle"],
                    "rotation_changed": int(
                        chosen["attempt"] != approved_attempt),
                    "case_seed": chosen["case_seed"],
                    "width": f"{meta['width']:.2f}",
                    "components": meta["components"],
                    "border_pixels": meta["border_pixels"],
                    "prepared_sha256": chosen["digest"],
                })
            contact_started = time.time()
            old_contact_sheet(wrapped, template, cases, RESOLUTIONS, GROUPS,
                              ROTATIONS, out_dir)
            timings["io"] += time.time() - contact_started
            if (index + 1) % 20 == 0 or index + 1 == len(data):
                print(f"{prefix}: structure {index + 1}/{len(data)} "
                      f"{name}", flush=True)
    with (out_dir / "manifest.tsv").open("w", encoding="utf-8",
                                         newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=OLD_MANIFEST_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(manifest_rows)
    with (out_dir / "render_metadata.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=RENDER_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(render_rows)
    atomic_json(out_dir / "structures.json", structures_json)
    write_templates_overview(templates, out_dir)
    timing = {
        "replay_sec": round(timings["replay"], 3),
        "cases_sec": round(timings["cases"], 3),
        "io_sec": round(timings["io"], 3),
        "total_sec": round(time.time() - started, 3),
    }
    atomic_json(out_dir / "timing.json", timing)
    generation = {
        "status": "complete",
        "work_item": "WI-25",
        "system": "old",
        "method": METHOD,
        "method_description": (
            "direct distance-field coverage at target resolution with "
            "scale-consistent width and 32 px reference stage"),
        "reference_resolution": REFERENCE_RESOLUTION,
        "reference_width_px": REFERENCE_WIDTH,
        "coverage_threshold": COVERAGE_THRESHOLD,
        "min_effective_width_px": MIN_EFFECTIVE_WIDTH_PX,
        "resolutions": list(RESOLUTIONS),
        "rotations": list(ROTATIONS),
        "groups": list(GROUPS),
        "seeds": [{"seed": seed, "prefix": prefix,
                   "approved_source": str(source)}
                  for seed, prefix, source in OLD_SEEDS],
        "structures": len(structures_json),
        "cases": len(manifest_rows),
        "templates": len(templates),
        "retries": stats["retries"],
        "rotation_changes": stats["rotation_changes"],
        "max_attempt_offset": stats["max_attempt_offset"],
        "within_structure_duplicate_cases": stats[
            "within_structure_duplicate_cases"],
        "template_source_matches": stats["template_source_matches"],
        "template_source_mismatches": stats["template_source_mismatches"],
        "timing": timing,
        "generator_sha256": sha256_file(Path(__file__)),
        "vector_raster_sha256": sha256_file(
            ROOT / "tools/topo_vector_raster.py"),
        "augmentation": "none",
    }
    atomic_json(out_dir / "generation.json", generation)
    print(json.dumps(generation, indent=2))
    return generation


def branch_source_rows(source: Path):
    structures = json.loads(
        (source / "structures.json").read_text(encoding="utf-8"))
    rows = list(csv.DictReader(
        (source / "manifest.tsv").open(encoding="utf-8"), delimiter="\t"))
    return structures, rows


def generate_branch(out_dir: Path, count_per_seed: int = 100):
    started = time.time()
    template_dir = out_dir / "templates"
    case_dir = out_dir / "cases"
    template_dir.mkdir(parents=True)
    case_dir.mkdir(parents=True)
    manifest_fields = list(csv.DictReader(
        (BRANCH_BASE / "manifest.tsv").open(encoding="utf-8"),
        delimiter="\t").fieldnames)
    manifest_rows = []
    render_rows = []
    initial_rows = []
    branch_rows = []
    templates = {}
    structures_output = {}
    new_hashes = {}
    stats = {
        "retries": 0,
        "rotation_changes": 0,
        "max_attempt_offset": 0,
        "within_structure_duplicate_cases": 0,
        "template_source_matches": 0,
        "template_source_mismatches": 0,
    }
    timings = {"source_load": 0.0, "cases": 0.0, "io": 0.0}
    for seed, prefix, source in BRANCH_SEEDS:
        load_started = time.time()
        source_structures, source_rows = branch_source_rows(source)
        source_initial_rows = list(csv.DictReader(
            (source / "initial_metadata.tsv").open(encoding="utf-8"),
            delimiter="\t"))
        source_branch_rows = list(csv.DictReader(
            (source / "branch_metadata.tsv").open(encoding="utf-8"),
            delimiter="\t"))
        rows_by_structure = {}
        for row in source_rows:
            rows_by_structure.setdefault(row["structure"], []).append(row)
        initials_by_structure = {}
        for row in source_initial_rows:
            initials_by_structure.setdefault(row["structure"], []).append(row)
        branches_by_structure = {}
        for row in source_branch_rows:
            branches_by_structure.setdefault(row["structure"], []).append(row)
        timings["source_load"] += time.time() - load_started
        names = sorted(source_structures)[:count_per_seed]
        for index, source_name in enumerate(names):
            name = f"{prefix}{index:03d}"
            inner = load_branch_structure(source_structures[source_name])
            wrapped = NamedStructure(inner, name)
            template = render_method_b(
                inner.strokes, 0.0, 32).mask
            source_template = np.asarray(Image.open(
                source / "templates"
                / f"{source_name}_template.png").convert("L"))
            if np.array_equal(template, source_template):
                stats["template_source_matches"] += 1
            else:
                stats["template_source_mismatches"] += 1
            template_path = save_template_output(
                inner, name, template, template_dir)
            templates[name] = template
            structures_output[name] = branch_structure_json(
                inner, hashlib.sha256(
                    template.shape.__repr__().encode("ascii")
                    + template.tobytes()).hexdigest())
            structures_output[name]["name"] = name
            for row in initials_by_structure.get(source_name, []):
                row = dict(row)
                row["structure"] = name
                initial_rows.append(row)
            for row in branches_by_structure.get(source_name, []):
                row = dict(row)
                row["structure"] = name
                branch_rows.append(row)
            cases = []
            local_hashes = {}
            source_case_rows = rows_by_structure[source_name]
            cases_started = time.time()
            for row in source_case_rows:
                resolution = int(row["resolution"])
                group = int(row["group"])
                approved_attempt = attempt_from_rotation(
                    float(row["rotation"]), group, 800)
                approved_seed = (inner.seed ^ (resolution * 131)
                                 ^ (group * 977)
                                 ^ (approved_attempt * 104729))
                if int(row["case_seed"]) != approved_seed:
                    raise RuntimeError(
                        f"case seed mismatch {source_name} {resolution} {group}")
                chosen = choose_case(
                    name, resolution, group, approved_attempt,
                    case_candidates_branch(inner, resolution, group,
                                           approved_attempt),
                    new_hashes, stats)
                timings["cases"] += time.time() - cases_started
                cases_started = time.time()
                case_path = (case_dir
                             / f"{name}_{resolution:03d}_g{group:02d}.png")
                Image.fromarray(chosen["image"]).save(case_path)
                if resolution >= 16:
                    new_hashes[chosen["digest"]] = name
                if chosen["digest"] in local_hashes:
                    stats["within_structure_duplicate_cases"] += 1
                local_hashes[chosen["digest"]] = True
                image = chosen["image"]
                meta = chosen["meta"]
                case = Case(wrapped, resolution, group, chosen["angle"], image,
                            case_path, meta["width"], True)
                cases.append(case)
                manifest_row = {field: row.get(field, "")
                                for field in manifest_fields}
                manifest_row.update({
                    "structure": name,
                    "template": str(template_path.relative_to(out_dir)),
                    "template_connected": 1,
                    "template_size": 32,
                    "resolution": resolution,
                    "group": group,
                    "rotation": chosen["angle"],
                    "width": f"{meta['width']:.2f}",
                    "connected": 1,
                    "size": f"{image.shape[1]}x{image.shape[0]}",
                    "path": str(case_path.relative_to(out_dir)),
                    "uncropped_border_px": meta["border_pixels"],
                    "case_seed": chosen["case_seed"],
                })
                manifest_rows.append(manifest_row)
                render_rows.append({
                    "structure": name,
                    "resolution": resolution,
                    "group": group,
                    "approved_attempt": approved_attempt,
                    "final_attempt": chosen["attempt"],
                    "rotation": chosen["angle"],
                    "rotation_changed": int(
                        chosen["attempt"] != approved_attempt),
                    "case_seed": chosen["case_seed"],
                    "width": f"{meta['width']:.2f}",
                    "components": meta["components"],
                    "border_pixels": meta["border_pixels"],
                    "prepared_sha256": chosen["digest"],
                })
            contact_started = time.time()
            branch_contact_sheet(wrapped, template, cases, RESOLUTIONS,
                                 GROUPS, out_dir)
            timings["io"] += time.time() - contact_started
            if (index + 1) % 20 == 0 or index + 1 == len(names):
                print(f"{prefix}: structure {index + 1}/{len(names)} "
                      f"{name}", flush=True)
    with (out_dir / "manifest.tsv").open("w", encoding="utf-8",
                                         newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=manifest_fields,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(manifest_rows)
    with (out_dir / "render_metadata.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=RENDER_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(render_rows)
    with (out_dir / "initial_metadata.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=list(initial_rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(initial_rows)
    with (out_dir / "branch_metadata.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=list(branch_rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(branch_rows)
    atomic_json(out_dir / "structures.json", structures_output)
    write_templates_overview(templates, out_dir)
    timing = {
        "source_load_sec": round(timings["source_load"], 3),
        "cases_sec": round(timings["cases"], 3),
        "io_sec": round(timings["io"], 3),
        "total_sec": round(time.time() - started, 3),
    }
    atomic_json(out_dir / "timing.json", timing)
    generation = {
        "status": "complete",
        "work_item": "WI-25",
        "system": "branch_v3",
        "method": METHOD,
        "method_description": (
            "direct distance-field coverage at target resolution with "
            "scale-consistent width and 32 px reference stage"),
        "reference_resolution": REFERENCE_RESOLUTION,
        "reference_width_px": REFERENCE_WIDTH,
        "coverage_threshold": COVERAGE_THRESHOLD,
        "min_effective_width_px": MIN_EFFECTIVE_WIDTH_PX,
        "resolutions": list(RESOLUTIONS),
        "rotations": list(ROTATIONS),
        "groups": list(GROUPS),
        "seeds": [{"seed": seed, "prefix": prefix,
                   "approved_source": str(source)}
                  for seed, prefix, source in BRANCH_SEEDS],
        "structures": len(structures_output),
        "cases": len(manifest_rows),
        "templates": len(templates),
        "initial_records": len(initial_rows),
        "branch_records": len(branch_rows),
        "retries": stats["retries"],
        "rotation_changes": stats["rotation_changes"],
        "max_attempt_offset": stats["max_attempt_offset"],
        "within_structure_duplicate_cases": stats[
            "within_structure_duplicate_cases"],
        "template_source_matches": stats["template_source_matches"],
        "template_source_mismatches": stats["template_source_mismatches"],
        "timing": timing,
        "generator_sha256": sha256_file(Path(__file__)),
        "vector_raster_sha256": sha256_file(
            ROOT / "tools/topo_vector_raster.py"),
        "augmentation": "none",
    }
    atomic_json(out_dir / "generation.json", generation)
    print(json.dumps(generation, indent=2))
    return generation


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--system", choices=("old", "branch"), required=True)
    parser.add_argument("--out", default=None)
    parser.add_argument("--structures-per-seed", type=int, default=100)
    args = parser.parse_args()
    default_out = DEFAULT_OLD_OUT if args.system == "old" else DEFAULT_BRANCH_OUT
    out_dir = Path(args.out) if args.out else default_out
    if out_dir.exists():
        raise SystemExit(f"refusing to overwrite existing {out_dir}")
    out_dir.mkdir(parents=True)
    if args.system == "old":
        generate_old(out_dir, args.structures_per_seed)
    else:
        generate_branch(out_dir, args.structures_per_seed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
