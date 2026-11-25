#!/usr/bin/env python3
"""Final WI-25 validation, display sheet, and atomic completion marker."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from topo_raster_data import prepare  # noqa: E402
from topo_synthetic_generator import fit_cell  # noqa: E402

CLEAN = ROOT / "build/topo_clean_restart"
MERGED = ROOT / "build/topo_synthetic_vector_expanded_raster"
OLD_EXPANDED = ROOT / "build/topo_synthetic_expanded_raster"
SOURCES = {
    "s": ROOT / "build/topo_synthetic_raster",
    "sA": ROOT / "build/topo_synthetic_expansion_raster",
    "b": ROOT / "build/topo_synthetic_branch_raster_v3",
    "bA": ROOT / "build/topo_synthetic_branch_expansion_raster",
}
NEW_SOURCES = {
    "s": ROOT / "build/topo_synthetic_vector_raster",
    "sA": ROOT / "build/topo_synthetic_vector_raster",
    "b": ROOT / "build/topo_synthetic_branch_vector_raster",
    "bA": ROOT / "build/topo_synthetic_branch_vector_raster",
}
RESOLUTIONS = (8, 12, 16, 24, 32, 48)
MERGE_RESOLUTIONS = (16, 24, 32, 48)
MARKER_PATH = CLEAN / "VECTOR_PIPELINE_COMPLETE.json"
VALIDATION_PATH = CLEAN / "vector_expanded_validation.json"
SHEET_PATH = CLEAN / "vector_old_vs_new_samples.png"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def read_rows(path: Path):
    return list(csv.DictReader(path.open(encoding="utf-8"), delimiter="\t"))


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def crop(mask: np.ndarray) -> np.ndarray:
    ys, xs = np.where(mask)
    return mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def normalized(mask: np.ndarray) -> np.ndarray:
    cropped = crop(mask)
    resized = Image.fromarray(
        np.where(cropped, 255, 0).astype(np.uint8)).resize(
            (32, 32), Image.Resampling.NEAREST)
    return np.asarray(resized) > 127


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


def iou(first: np.ndarray, second: np.ndarray) -> float:
    union = np.logical_or(first, second).sum()
    if union == 0:
        return 1.0
    return float(np.logical_and(first, second).sum()) / float(union)


def metrics(image: np.ndarray, resolution: int) -> dict:
    mask = image < 128
    cropped = crop(mask)
    distance = ndimage.distance_transform_edt(cropped)
    widths = 2.0 * distance[cropped]
    return {
        "components": components(mask),
        "pixels": int(mask.sum()),
        "density": float(mask.sum()) / float(resolution * resolution),
        "width_mean": float(widths.mean()) if len(widths) else 0.0,
        "width_max": float(widths.max()) if len(widths) else 0.0,
        "holes": holes(cropped),
    }


def summarize(rows: list[dict]) -> dict:
    result = {}
    for resolution in MERGE_RESOLUTIONS:
        subset = [row for row in rows if row["resolution"] == resolution]
        result[str(resolution)] = {
            "cases": len(subset),
            "connected": sum(1 for row in subset if row["components"] == 1),
            "mean_density": float(np.mean([row["density"] for row in subset])),
            "mean_width": float(np.mean([row["width_mean"] for row in subset])),
            "mean_max_width": float(np.mean(
                [row["width_max"] for row in subset])),
            "clipped": sum(1 for row in subset if row["clipped"]),
        }
    return result


def make_sample_sheet():
    cases = [
        ("s", "s000", 1),
        ("sA", "sA000", 3),
        ("b", "b000", 1),
        ("bA", "bA000", 6),
    ]
    cell = 140
    label_width = 150
    header = 28
    row_height = cell + 22
    columns = [(8, "old"), (8, "new"), (12, "old"), (12, "new"),
               (32, "old"), (32, "new")]
    width = label_width + len(columns) * cell + 20
    height = header + len(cases) * row_height + 20
    sheet = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    draw.text((10, 8), "WI-25 old fixed-2px vs new scale-consistent vector raster",
              fill="black", font=font)
    for column, (resolution, arm) in enumerate(columns):
        draw.text((label_width + column * cell + 4, 8),
                  f"{arm} {resolution}px", fill="black", font=font)
    for row, (group, name, group_id) in enumerate(cases):
        y = header + row * row_height
        draw.text((10, y + cell // 2),
                  f"{name}\ng{group_id}", fill="black", font=font)
        for column, (resolution, arm) in enumerate(columns):
            x = label_width + column * cell
            if arm == "old":
                old_name = name[0] + name[2:] if group in ("sA", "bA") else name
                path = (SOURCES[group] / "cases"
                        / f"{old_name}_{resolution:03d}_g{group_id:02d}.png")
            else:
                path = (NEW_SOURCES[group] / "cases"
                        / f"{name}_{resolution:03d}_g{group_id:02d}.png")
            image = np.asarray(Image.open(path).convert("L"))
            sheet.paste(fit_cell(image, cell).convert("RGB"), (x, y))
            draw.rectangle((x, y, x + cell - 1, y + cell - 1),
                           outline="#999999")
    sheet.save(SHEET_PATH)
    return SHEET_PATH


def main() -> int:
    started = time.time()
    build = json.loads(
        (CLEAN / "vector_expanded_build.json").read_text(encoding="utf-8"))
    source_validation = json.loads(
        (CLEAN / "vector_source_validation.json").read_text(encoding="utf-8"))
    method_comparison = json.loads(
        (CLEAN / "vector_method_comparison.json").read_text(encoding="utf-8"))
    split = json.loads(
        (CLEAN / "vector_expanded_split.json").read_text(encoding="utf-8"))
    audit = json.loads(
        (CLEAN / "vector_expanded_split_audit.json").read_text(encoding="utf-8"))
    rows = read_rows(MERGED / "manifest.tsv")
    old_rows = {
        (row["structure"], int(row["resolution"]), int(row["group"])): row
        for row in read_rows(OLD_EXPANDED / "manifest.tsv")}
    border_map = {}
    for corpus in (ROOT / "build/topo_synthetic_vector_raster",
                   ROOT / "build/topo_synthetic_branch_vector_raster"):
        for row in read_rows(corpus / "render_metadata.tsv"):
            border_map[(row["structure"], int(row["resolution"]),
                        int(row["group"]))] = int(row["border_pixels"])
    metric_rows = []
    iou_rows = defaultdict(list)
    topology_rows = defaultdict(lambda: [0, 0])
    images32 = {}
    equality32 = {"cases_equal": 0, "cases_total": 0,
                  "templates_equal": 0, "templates_total": 0,
                  "iou_sum": 0.0}
    hashes = defaultdict(list)
    template_hashes = defaultdict(list)
    for row in rows:
        resolution = int(row["resolution"])
        group = int(row["group"])
        name = row["structure"]
        image = np.asarray(Image.open(MERGED / row["path"]).convert("L"))
        item = metrics(image, resolution)
        item["clipped"] = border_map.get((name, resolution, group), 0)
        item.update({"structure": name, "resolution": resolution,
                     "group": group})
        metric_rows.append(item)
        hashes[row["prepared_sha256"]].append(row)
        if resolution == 32:
            old_image = np.asarray(Image.open(
                OLD_EXPANDED / old_rows[(name, 32, group)]["path"]).convert("L"))
            equality32["cases_total"] += 1
            equality32["cases_equal"] += int(np.array_equal(image, old_image))
            equality32["iou_sum"] += iou(image < 128, old_image < 128)
            images32[(name, group)] = image
        else:
            reference = images32.get((name, group))
            if reference is None:
                reference = np.asarray(Image.open(
                    MERGED / "cases" / f"{name}_032_g{group:02d}.png").convert(
                        "L"))
            iou_rows[str(resolution)].append(iou(
                normalized(image < 128), normalized(reference < 128)))
            ref_metrics = metrics(reference, 32)
            topology_rows[str(resolution)][1] += 1
            topology_rows[str(resolution)][0] += int(
                item["components"] == ref_metrics["components"]
                and item["holes"] == ref_metrics["holes"])
    for name in sorted({row["structure"] for row in rows}):
        template_row = next(row for row in rows if row["structure"] == name)
        new_image = np.asarray(Image.open(
            MERGED / template_row["template"]).convert("L"))
        old_image = np.asarray(Image.open(
            OLD_EXPANDED / old_rows[(name, 16, 1)]["template"]).convert("L"))
        equality32["templates_total"] += 1
        equality32["templates_equal"] += int(np.array_equal(new_image, old_image))
        template_hashes[template_row["template_sha256"]].append(name)
    duplicate_groups = [group for group in hashes.values() if len(group) > 1]
    cross = [group for group in duplicate_groups
             if len({row["structure"] for row in group}) > 1]
    merged_validation = {
        "corpus": str(MERGED),
        "structures": len({row["structure"] for row in rows}),
        "cases": len(rows),
        "templates": len(template_hashes),
        "metrics": summarize(metric_rows),
        "cross_resolution": {
            resolution: {
                "cases": len(values),
                "mean_iou_vs_32": float(np.mean(values)),
                "median_iou_vs_32": float(np.median(values)),
                "topology_match_32": topology_rows[resolution][0],
                "topology_total": topology_rows[resolution][1],
            }
            for resolution, values in iou_rows.items()
        },
        "reference_32": {
            "cases_equal": equality32["cases_equal"],
            "cases_total": equality32["cases_total"],
            "templates_equal": equality32["templates_equal"],
            "templates_total": equality32["templates_total"],
            "mean_pixel_iou": equality32["iou_sum"] / max(
                1, equality32["cases_total"]),
        },
        "duplicates": {
            "unique_case_hash_groups": len(hashes),
            "duplicate_case_groups": len(duplicate_groups),
            "duplicate_case_count": sum(
                len(group) - 1 for group in duplicate_groups),
            "cross_structure_ambiguous_groups": len(cross),
            "template_duplicate_groups": sum(
                1 for group in template_hashes.values() if len(group) > 1),
        },
        "split": {
            "seed": split["seed"],
            "train_structures": len(split["train"]),
            "val_structures": len(split["val"]),
            "train_cases": split["counts"]["train_cases"],
            "val_cases": split["counts"]["val_cases"],
            "structure_overlap": audit["structure_overlap"],
            "case_hash_overlap": audit["case_hash_overlap"],
            "template_hash_overlap": audit["template_hash_overlap"],
        },
        "runtime_sec": round(time.time() - started, 3),
    }
    (CLEAN / "vector_expanded_validation.json").write_text(
        json.dumps(merged_validation, indent=2) + "\n", encoding="utf-8")
    sheet = make_sample_sheet()
    import shutil
    shutil.copy2(sheet, MERGED / "old_vs_new_samples.png")
    shutil.copy2(CLEAN / "vector_method_comparison.png",
                 MERGED / "method_comparison.png")
    marker = {
        "status": "complete",
        "work_item": "WI-25",
        "completed_utc": datetime.now(timezone.utc).isoformat(),
        "runtime_sec": round(time.time() - started, 3),
        "chosen_method": {
            "id": "B",
            "description": (
                "direct vector coverage/distance-field rasterization at "
                "target resolution with scale-consistent stroke width, "
                "coverage-aware binarization, and an exact 32 px reference "
                "stage"),
            "stroke_width_rule": "max(2/32 * resolution, 1.0) px",
            "reference_32px": "approved 2 px native rasterization preserved",
            "selection": (
                "both candidates passed the pre-registered gates; B had lower "
                "8/12 px density and fewer same-angle disconnections, at "
                "higher CPU cost"),
        },
        "method_comparison": {
            "path": str(CLEAN / "vector_method_comparison.json"),
            "summary": method_comparison["summary"],
            "gates": method_comparison["gates"],
            "timings": method_comparison["timings"],
        },
        "paths": {
            "old_source": str(ROOT / "build/topo_synthetic_vector_raster"),
            "branch_source": str(
                ROOT / "build/topo_synthetic_branch_vector_raster"),
            "expanded_corpus": str(MERGED),
            "manifest": str(MERGED / "manifest.tsv"),
            "split": str(CLEAN / "vector_expanded_split.json"),
            "split_audit": str(CLEAN / "vector_expanded_split_audit.json"),
            "source_validation": str(
                CLEAN / "vector_source_validation.json"),
            "expanded_validation": str(VALIDATION_PATH),
            "old_vs_new_sheet": str(sheet),
            "method_comparison_sheet": str(
                CLEAN / "vector_method_comparison.png"),
            "templates_overview": str(MERGED / "templates_overview.png"),
            "report": str(CLEAN / "VECTOR_PIPELINE_REPORT.md"),
        },
        "counts": {
            "source_structures": 400,
            "source_cases": 14400,
            "expanded_structures": merged_validation["structures"],
            "expanded_cases": merged_validation["cases"],
            "templates": merged_validation["templates"],
            "train_structures": len(split["train"]),
            "val_structures": len(split["val"]),
            "train_cases": split["counts"]["train_cases"],
            "val_cases": split["counts"]["val_cases"],
        },
        "metrics": {
            "merged": merged_validation,
            "old_source": source_validation["old"],
            "branch_source": source_validation["branch"],
        },
        "strict_isolation": source_validation["branch"]["strict_isolation"],
        "geometry": {
            "old_rotations_changed": source_validation["old"][
                "rotations_changed"],
            "branch_rotations_changed": source_validation["branch"][
                "rotations_changed"],
            "branch_rotation_change_detail": "b012 16px g5 45.0 -> 45.25 deg",
            "old_geometry_mismatches": source_validation["old"][
                "geometry_mismatches"],
            "branch_geometry_mismatches": source_validation["branch"][
                "geometry_mismatches"],
        },
        "sha256s": {
            "manifest": build["sha256s"]["manifest"],
            "split": build["sha256s"]["split"],
            "split_audit": build["sha256s"]["split_audit"],
            "old_source_manifest": sha256_file(
                ROOT / "build/topo_synthetic_vector_raster" / "manifest.tsv"),
            "branch_source_manifest": sha256_file(
                ROOT / "build/topo_synthetic_branch_vector_raster"
                / "manifest.tsv"),
            "old_vs_new_sheet": sha256_file(sheet),
            "templates_overview": sha256_file(
                MERGED / "templates_overview.png"),
            "report": sha256_file(CLEAN / "VECTOR_PIPELINE_REPORT.md"),
        },
        "commands": [
            r".\venv\Scripts\python.exe tools\eval_topo_vector_methods.py",
            r".\venv\Scripts\python.exe tools\topo_vector_generator.py --system old --out build\topo_synthetic_vector_raster",
            r".\venv\Scripts\python.exe tools\topo_vector_generator.py --system branch --out build\topo_synthetic_branch_vector_raster",
            r".\venv\Scripts\python.exe tools\validate_topo_vector_sources.py",
            r".\venv\Scripts\python.exe tools\build_topo_vector_expanded.py",
            r".\venv\Scripts\python.exe tools\finalize_topo_vector_pipeline.py",
        ],
        "limitations": [
            "8/12 px low-resolution quantization still produces some within- "
            "and cross-structure prepared-canvas duplicates in the unfiltered "
            "source corpora; all are below the >=16 training filter and zero "
            "remain in the merged legal corpus.",
            "One graph-branch case (b012, 16 px, group 5) retried from 45.0 to "
            "45.25 degrees because the unchanged vector was disconnected at "
            "45.0 under the new conversion; geometry was not edited.",
            "At 8/12 px the one-pixel minimum effective width is wider than "
            "the exact 2/32 scaling (0.5/0.75 px); this is the anti-aliased "
            "coverage floor required for 8-connectivity, not a fixed 2 px "
            "stroke.",
            "The 48 px render uses margin 3 instead of margin 2 so the 3 px "
            "stroke does not clip; vector geometry and case parameters are "
            "unchanged.",
            "Method B is roughly 30x slower than method A on the sample; the "
            "full CPU-only source generation took about 209 s (old) and 294 s "
            "(branch).",
            "No training, P1, real data, production Java, or ONNX work was "
            "performed. P1 remains blocked pending review.",
        ],
        "augmentation": "none",
        "p1_status": "blocked pending review",
    }
    atomic_json(MARKER_PATH, marker)
    print(json.dumps({
        "marker": str(MARKER_PATH),
        "merged": merged_validation,
        "sheet": str(sheet),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
