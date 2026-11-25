#!/usr/bin/env python3
"""Generate a legal corpus from human-authored vector symbol templates.

Training mode accepts only templates tagged train or calibration, and only
resolutions 16/24/32/48. Diagnostic mode explicitly allows holdout/test
templates and 8/12 px cases, writes DIAGNOSTIC_ONLY.json, and marks every
manifest row training_eligible=0. Diagnostic output must never feed training.

Cases reuse the approved case deformation from topo_synthetic_generator.py and
the accepted method B vector rasterizer from topo_vector_raster.py. Optional
edge-length perturbation is topology-preserving and accepted only when the
vector stroke signature is unchanged. No augmentation, GPU, or training is
performed. Templates are JSON vector
metadata only; pixel images are rejected by topo_vector_template.py.

Generation parameters may be stored per template under `generation`. Explicit
template values win over the CLI shared defaults, so special per-template
resolutions, groups, rotations, jitter, and stroke ranges are preserved.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import math
import random
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

from topo_synthetic_generator import (  # noqa: E402
    CASE_CURVE_JITTER, CASE_POSITION_JITTER, CASE_RADIAL_JITTER, Case,
    bezier, case_paths, contact_sheet, fit_cell,
)
from topo_vector_raster import (  # noqa: E402
    COVERAGE_THRESHOLD, MIN_EFFECTIVE_WIDTH_PX, REFERENCE_RESOLUTION,
    border_pixels, connected_components, crop_foreground, region_counts,
)
from topo_length_perturbation import (  # noqa: E402
    LengthPerturbation, perturb_template_lengths, topology_signature,
)
from topo_vector_template import (  # noqa: E402
    CASE_LENGTH_MAX_DEFAULT, CASE_LENGTH_MIN_DEFAULT,
    CASE_LENGTH_SIGMA_DEFAULT, CASE_STROKE_MAX_DEFAULT,
    CASE_STROKE_MIN_DEFAULT, DEFAULT_GENERATION, MAX_CASE_LENGTH_SCALE,
    MAX_CASE_LENGTH_SIGMA, MAX_CASE_STROKE_WIDTH_32, SPLITS,
    TEMPLATE_STROKE_WIDTH_32, TRAIN_SPLITS, TemplateError,
    effective_generation, load_template, render_vector_paths,
    stroke_pixel_width, template_metrics, template_to_structure,
    validate_template,
)

TRAIN_RESOLUTIONS = (16, 24, 32, 48)
DIAGNOSTIC_RESOLUTIONS = (8, 12, 16, 24, 32, 48)
DEFAULT_TEMPLATES = ROOT / "build/topo_vector_templates/user"
DEFAULT_TRAIN_OUT = ROOT / "build/topo_vector_template_cases"
DEFAULT_DIAGNOSTIC_OUT = ROOT / "build/topo_vector_template_cases_diagnostic"
DEFAULT_GROUPS = int(DEFAULT_GENERATION["groups"])
DEFAULT_ROTATIONS = tuple(float(value)
                          for value in DEFAULT_GENERATION["rotations"])
PREPARED_CANVAS = 128
SOURCE = "vector_real_template"
PROTECTED_OUTPUT_PATHS = (
    ROOT / "build/topo_synthetic_raster",
    ROOT / "build/topo_synthetic_expansion_raster",
    ROOT / "build/topo_synthetic_branch_raster_v3",
    ROOT / "build/topo_synthetic_branch_expansion_raster",
    ROOT / "build/topo_synthetic_vector_raster",
    ROOT / "build/topo_synthetic_branch_vector_raster",
    ROOT / "build/topo_synthetic_vector_expanded_raster",
    ROOT / "build/topo_clean_restart",
    ROOT / "build/archive",
    ROOT / "build/topo_real_clean",
    ROOT / "build/topo_real_calibration_split",
)
MANIFEST_FIELDS = [
    "structure", "template", "template_size", "template_stroke_width_32",
    "resolution", "group", "rotation", "nominal_rotation", "source",
    "source_structure", "path", "prepared_sha256", "template_sha256", "symbol",
    "split", "template_id", "seed", "case_seed", "stroke_seed",
    "stroke_width_32", "stroke_min", "stroke_max", "effective_width_px",
    "width", "connected", "border_pixels", "size", "position_jitter",
    "curve_jitter", "radial_jitter", "length_sigma", "length_min",
    "length_max", "length_seed", "length_attempts", "length_ratios",
    "length_topology_preserved", "length_applied", "length_fallback",
    "template_black_regions", "template_white_regions", "case_black_regions",
    "case_white_regions", "cavity_checked", "cavity_ok", "overlap_count",
    "training_eligible", "mode",
]
RENDER_FIELDS = [
    "structure", "template_id", "template_stroke_width_32", "resolution",
    "group", "attempt", "rotation", "nominal_rotation", "rotation_changed",
    "case_seed", "length_seed", "stroke_seed", "stroke_width_32",
    "stroke_min", "stroke_max", "length_sigma", "length_min", "length_max",
    "length_attempts", "length_ratios", "length_topology_preserved",
    "length_applied", "length_fallback", "template_black_regions",
    "template_white_regions", "case_black_regions", "case_white_regions",
    "cavity_checked", "cavity_ok", "effective_width_px", "width",
    "components", "border_pixels", "prepared_sha256", "size",
]


class SplitViolation(RuntimeError):
    """Raised when a training corpus would include holdout/test templates."""


class ResolutionViolation(ValueError):
    """Raised when a training corpus would include 8/12 px cases."""


class OutputViolation(ValueError):
    """Raised when an output path is outside build/ or must not be overwritten."""


def mask_digest(mask: np.ndarray) -> str:
    return hashlib.sha256(
        mask.shape.__repr__().encode("ascii") + mask.tobytes()).hexdigest()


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


def sample_case_stroke(template_seed: int, resolution: int, group: int,
                       stroke_min: float, stroke_max: float):
    seed = (int(template_seed) ^ (resolution * 131) ^ (group * 977)
            ^ 0x5354524F4B45)
    rng = random.Random(seed)
    width = round(rng.uniform(stroke_min, stroke_max), 4)
    return seed, width


def render_case_with_width(paths, angle: float, resolution: int,
                           stroke_width_32: float):
    result = render_vector_paths(paths, angle, resolution, stroke_width_32)
    mask = result.mask
    components = connected_components(mask)
    borders = border_pixels(mask)
    uncropped = mask.shape
    image = crop_foreground(mask)
    return image, {
        "width": result.width_px,
        "method": result.method,
        "reference": result.reference,
        "connected": components == 1,
        "components": components,
        "border_pixels": borders,
        "uncropped": uncropped,
        "stroke_width_32": stroke_width_32,
        "effective_width_px": result.width_px,
    }


def _edge_points_jitter(edge, a, b, rng, curve_jitter: float):
    if edge.kind == "line":
        return [a, b]
    if edge.kind == "square":
        elbow = (b[0], a[1]) if edge.square_bend else (a[0], b[1])
        return [a, elbow, b]
    c1 = (a[0] + edge.c1_rel[0], a[1] + edge.c1_rel[1])
    c2 = (a[0] + edge.c2_rel[0], a[1] + edge.c2_rel[1])
    c1 = (c1[0] + rng.uniform(-curve_jitter, curve_jitter),
          c1[1] + rng.uniform(-curve_jitter, curve_jitter))
    c2 = (c2[0] + rng.uniform(-curve_jitter, curve_jitter),
          c2[1] + rng.uniform(-curve_jitter, curve_jitter))
    return bezier(a, b, c1, c2)


def _primitive_strokes_jitter(primitive, anchor, rng,
                              position_jitter: float, radial_jitter: float):
    if primitive.kind == "line":
        end = primitive.line_end or (anchor[0] + primitive.size, anchor[1])
        end = (end[0] + rng.uniform(-position_jitter, position_jitter),
               end[1] + rng.uniform(-position_jitter, position_jitter))
        return [[anchor, end]]
    if primitive.kind == "circle":
        center = (anchor[0] + primitive.size, anchor[1])
        phase = rng.uniform(0.0, math.tau)
        wobble = rng.uniform(-radial_jitter, radial_jitter)
        points = []
        for index in range(64):
            t = math.tau * index / 63
            radius = primitive.size * (1.0 + wobble * math.sin(3.0 * t + phase))
            points.append((center[0] + math.cos(t) * radius,
                           center[1] + math.sin(t) * radius))
        return [points]
    x0, y0 = anchor
    size = primitive.size
    corners = [(x0, y0), (x0 + size, y0),
               (x0 + size, y0 + size), (x0, y0 + size)]
    corners = [(x + rng.uniform(-position_jitter, position_jitter),
                y + rng.uniform(-position_jitter, position_jitter))
               for x, y in corners]
    return [corners + [corners[0]]]


def case_paths_with_jitter(structure, rng, position_jitter: float,
                           curve_jitter: float, radial_jitter: float):
    if (position_jitter == CASE_POSITION_JITTER
            and curve_jitter == CASE_CURVE_JITTER
            and radial_jitter == CASE_RADIAL_JITTER):
        return case_paths(structure, rng)
    nodes = [(x + rng.uniform(-position_jitter, position_jitter),
              y + rng.uniform(-position_jitter, position_jitter))
             for x, y in structure.nodes]
    paths = []
    for edge in structure.edges:
        paths.append(_edge_points_jitter(
            edge, nodes[edge.a], nodes[edge.b], rng, curve_jitter))
    for primitive in structure.primitives:
        paths.extend(_primitive_strokes_jitter(
            primitive, nodes[primitive.anchor], rng,
            position_jitter, radial_jitter))
    return paths


def ensure_build_output(path: Path) -> Path:
    path = Path(path).resolve()
    build = (ROOT / "build").resolve()
    if path != build and build not in path.parents:
        raise OutputViolation(f"output must be under {build}; got {path}")
    for protected_path in PROTECTED_OUTPUT_PATHS:
        protected = protected_path.resolve()
        if path == protected or protected in path.parents \
                or path in protected.parents:
            raise OutputViolation(
                f"refusing output under protected legal corpus path: "
                f"{protected}")
    return path


def prepare_output(path: Path, overwrite: bool) -> Path:
    path = ensure_build_output(path)
    if path.exists():
        if not overwrite:
            raise OutputViolation(f"refusing to overwrite existing {path}")
        marker = path / "generation.json"
        marker_ok = False
        if marker.is_file():
            try:
                marker_ok = json.loads(
                    marker.read_text(encoding="utf-8")).get(
                        "work_item") in ("WI-30", "WI-31", "WI-34")
            except (OSError, ValueError):
                marker_ok = False
        if not marker_ok:
            raise OutputViolation(
                f"refusing to overwrite non-WI-30/WI-31 output directory "
                f"{path}")
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def parse_resolutions(value: str | None, mode: str) -> tuple[int, ...]:
    if value is None:
        return TRAIN_RESOLUTIONS if mode == "train" else DIAGNOSTIC_RESOLUTIONS
    resolutions = tuple(int(item) for item in value.split(",") if item.strip())
    if not resolutions:
        raise ResolutionViolation("no resolutions selected")
    unsupported = sorted(set(resolutions) - set(DIAGNOSTIC_RESOLUTIONS))
    if unsupported:
        raise ResolutionViolation(
            f"unsupported resolutions {unsupported}; "
            f"allowed {DIAGNOSTIC_RESOLUTIONS}")
    if mode == "train":
        low = sorted(res for res in resolutions if res < 16)
        if low:
            raise ResolutionViolation(
                f"training corpora require resolutions >= 16; got {low}; "
                "8/12 are diagnostic only")
    return resolutions


def template_mode_resolutions(values, mode: str) -> tuple[int, ...]:
    """Validate a template's resolutions and drop <16 for training runs."""
    resolutions = parse_resolutions(
        ",".join(str(item) for item in values), "diagnostic")
    if mode == "train":
        resolutions = tuple(item for item in resolutions if item >= 16)
        if not resolutions:
            raise ResolutionViolation(
                "template generation has no training resolutions >= 16; "
                "8/12 are diagnostic only")
    return resolutions


def summarize_run_generations(values: list[dict]) -> tuple[dict, bool]:
    """Return a descriptive run summary and whether settings are mixed."""
    first = copy.deepcopy(values[0])
    if all(value == first for value in values[1:]):
        return first, False
    summary = copy.deepcopy(first)
    summary["resolutions"] = sorted({
        int(resolution)
        for value in values for resolution in value["resolutions"]})
    summary["groups"] = max(int(value["groups"]) for value in values)
    rotations = []
    for value in values:
        for rotation in value["rotations"]:
            if rotation not in rotations:
                rotations.append(float(rotation))
    summary["rotations"] = rotations
    summary["stroke_min"] = min(
        float(value["stroke_min"]) for value in values)
    summary["stroke_max"] = max(
        float(value["stroke_max"]) for value in values)
    for key in ("position_jitter", "curve_jitter", "radial_jitter",
                "length_sigma"):
        distinct = {float(value[key]) for value in values}
        summary[key] = (next(iter(distinct)) if len(distinct) == 1
                        else max(distinct))
    summary["length_min"] = min(float(value["length_min"])
                                for value in values)
    summary["length_max"] = max(float(value["length_max"])
                                for value in values)
    return summary, True


def parse_rotations(value: str | None) -> tuple[float, ...]:
    if value is None:
        return DEFAULT_ROTATIONS
    rotations = tuple(float(item) for item in value.split(",") if item.strip())
    if not rotations:
        raise ValueError("no rotations selected")
    return rotations


def discover_template_files(values: list[str]) -> tuple[list[Path], set[Path]]:
    files: list[Path] = []
    explicit: set[Path] = set()
    for value in values:
        path = Path(value)
        if path.is_dir():
            files.extend(sorted(
                item for item in path.iterdir()
                if item.is_file() and item.suffix.lower() == ".json"))
        elif path.is_file():
            files.append(path)
            explicit.add(path.resolve())
        else:
            raise FileNotFoundError(f"template path not found: {value}")
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in files:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique, explicit


def load_templates(files: list[Path], mode: str,
                   explicit: set[Path],
                   strict_overlap: bool = False) -> tuple[list[dict], list[dict]]:
    loaded = []
    skipped = []
    for path in files:
        try:
            template = load_template(
                path, render_check=False,
                strict_overlap=strict_overlap)
        except TemplateError as error:
            if path.resolve() in explicit:
                raise
            skipped.append({
                "path": str(path),
                "id": path.stem,
                "split": None,
                "reason": "invalid_template",
                "error": str(error),
            })
            continue
        if mode == "train" and template["split"] not in TRAIN_SPLITS:
            entry = {
                "path": str(path),
                "id": template["id"],
                "split": template["split"],
                "reason": "split_not_trainable",
            }
            if path.resolve() in explicit:
                raise SplitViolation(
                    f"refusing training generation for template "
                    f"{template['id']!r} with split={template['split']}; "
                    f"training corpora may use only {', '.join(TRAIN_SPLITS)}")
            skipped.append(entry)
            continue
        loaded.append(template)
    if not loaded:
        raise SplitViolation(
            "no trainable templates selected; training corpora may use only "
            f"{', '.join(TRAIN_SPLITS)}")
    return loaded, skipped


def write_templates_overview(templates: dict[str, np.ndarray],
                             out_dir: Path) -> Path:
    names = sorted(templates)
    columns = min(10, max(1, len(names)))
    rows = math.ceil(len(names) / columns)
    cell = 64
    label_h = 14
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
    target = out_dir / "templates_overview.png"
    sheet.save(target)
    return target


def generate_corpus(templates: list[dict], out_dir: Path, *,
                    mode: str = "train",
                    resolutions: tuple[int, ...] = TRAIN_RESOLUTIONS,
                    groups: tuple[int, ...] = tuple(range(1, DEFAULT_GROUPS + 1)),
                    rotations: tuple[float, ...] = DEFAULT_ROTATIONS,
                    overwrite: bool = False,
                    write_previews: bool = True,
                    excluded_templates: list[dict] | None = None,
                    position_jitter: float = CASE_POSITION_JITTER,
                    curve_jitter: float = CASE_CURVE_JITTER,
                    radial_jitter: float = CASE_RADIAL_JITTER,
                    length_sigma: float = CASE_LENGTH_SIGMA_DEFAULT,
                    length_min: float = CASE_LENGTH_MIN_DEFAULT,
                    length_max: float = CASE_LENGTH_MAX_DEFAULT,
                    stroke_min: float = CASE_STROKE_MIN_DEFAULT,
                    stroke_max: float = CASE_STROKE_MAX_DEFAULT,
                    strict_overlap: bool = False) -> dict:
    if mode not in ("train", "diagnostic"):
        raise ValueError("mode must be train or diagnostic")
    if not templates:
        raise ValueError("at least one template is required")
    if not groups or any(group < 1 for group in groups):
        raise ValueError("groups must be positive integers")
    if not rotations:
        raise ValueError("at least one rotation is required")
    for name, value in (("position_jitter", position_jitter),
                        ("curve_jitter", curve_jitter),
                        ("radial_jitter", radial_jitter)):
        if not math.isfinite(value) or not 0.0 <= value <= 0.5:
            raise ValueError(f"{name} must be in [0, 0.5]")
    for name, value in (("length_sigma", length_sigma),):
        if not math.isfinite(value) \
                or not 0.0 <= value <= MAX_CASE_LENGTH_SIGMA:
            raise ValueError(
                f"{name} must be in [0, {MAX_CASE_LENGTH_SIGMA}]")
    for name, value in (("length_min", length_min),
                        ("length_max", length_max)):
        if not math.isfinite(value) \
                or not 0.1 <= value <= MAX_CASE_LENGTH_SCALE:
            raise ValueError(
                f"{name} must be in [0.1, {MAX_CASE_LENGTH_SCALE}]")
    if length_min > length_max:
        raise ValueError("length_min must be <= length_max")
    for name, value in (("stroke_min", stroke_min),
                        ("stroke_max", stroke_max)):
        if not math.isfinite(value) \
                or not 0.1 <= value <= MAX_CASE_STROKE_WIDTH_32:
            raise ValueError(
                f"{name} must be in [0.1, {MAX_CASE_STROKE_WIDTH_32}]")
    if stroke_min > stroke_max:
        raise ValueError("stroke_min must be <= stroke_max")
    resolutions = parse_resolutions(
        ",".join(str(resolution) for resolution in resolutions), mode)
    if mode == "train":
        blocked = [template for template in templates
                   if template.get("split") not in TRAIN_SPLITS]
        if blocked:
            names = ", ".join(
                f"{template.get('id')}({template.get('split')})"
                for template in blocked)
            raise SplitViolation(
                f"refusing training corpus: holdout/test templates are not "
                f"allowed: {names}")

    preflight = []
    for template in templates:
        report = validate_template(
            template, render_check=True, strict_overlap=strict_overlap)
        if not report["valid"]:
            raise TemplateError("; ".join(report["errors"]))
        validated = report["template"]
        generation = effective_generation(
            validated, resolutions=resolutions, groups=groups,
            rotations=rotations, position_jitter=position_jitter,
            curve_jitter=curve_jitter, radial_jitter=radial_jitter,
            length_sigma=length_sigma, length_min=length_min,
            length_max=length_max, stroke_min=stroke_min,
            stroke_max=stroke_max)
        run_resolutions = template_mode_resolutions(
            generation["resolutions"], mode)
        preflight.append((validated, report, generation, run_resolutions))

    started = time.time()
    out_dir = prepare_output(out_dir, overwrite)
    template_dir = out_dir / "templates"
    case_dir = out_dir / "cases"
    preview_dir = out_dir / "previews"
    template_dir.mkdir()
    case_dir.mkdir()
    if write_previews:
        preview_dir.mkdir()

    manifest_rows = []
    render_rows = []
    template_records = {}
    overview_templates = {}
    resolved_generations = {}
    run_generations = {}
    prepared_owners: dict[str, str] = {}
    stats = {
        "retries": 0,
        "rotation_changes": 0,
        "max_attempt_offset": 0,
        "within_template_duplicate_cases": 0,
        "length_cases": 0,
        "length_applied_cases": 0,
        "length_fallback_cases": 0,
        "length_attempts_total": 0,
        "length_attempts_max": 0,
        "length_ratio_min": None,
        "length_ratio_max": None,
        "cavity_checked_cases": 0,
        "cavity_rejections": 0,
        "cavity_failures": 0,
        "cavity_fallbacks": 0,
    }

    for template, report, template_generation, template_resolutions in preflight:
        template_groups = tuple(
            range(1, int(template_generation["groups"]) + 1))
        template_rotations = tuple(template_generation["rotations"])
        template_position_jitter = float(
            template_generation["position_jitter"])
        template_curve_jitter = float(template_generation["curve_jitter"])
        template_radial_jitter = float(template_generation["radial_jitter"])
        template_length_sigma = float(template_generation["length_sigma"])
        template_length_min = float(template_generation["length_min"])
        template_length_max = float(template_generation["length_max"])
        template_stroke_min = float(template_generation["stroke_min"])
        template_stroke_max = float(template_generation["stroke_max"])
        resolved_generations[template["id"]] = template_generation
        run_generation = copy.deepcopy(template_generation)
        run_generation["resolutions"] = list(template_resolutions)
        run_generations[template["id"]] = run_generation
        overlap_count = int(report.get("overlap_count", 0))
        structure = template_to_structure(template)
        baseline_length_signature = (
            topology_signature(template)
            if template_length_sigma > 0.0 and template["edges"] else None)
        template_id = template["id"]
        template_result = render_vector_paths(
            structure.paths, 0.0, 32, TEMPLATE_STROKE_WIDTH_32)
        template_mask = template_result.mask
        if connected_components(template_mask) != 1 \
                or border_pixels(template_mask):
            raise TemplateError(
                f"{template_id}: canonical 32 px template is not one connected, "
                "unclipped component")
        template_sha = mask_digest(template_mask)
        template_regions = region_counts(crop_foreground(template_mask))
        template_region_cache = {}
        template_path = template_dir / f"{template_id}_template.png"
        Image.fromarray(template_mask).save(template_path)
        preview_files = {}
        if write_previews:
            preview_32 = preview_dir / f"{template_id}_032.png"
            preview_128 = preview_dir / f"{template_id}_128.png"
            Image.fromarray(template_mask).save(preview_32)
            result_128 = render_vector_paths(
                structure.paths, 0.0, 128, TEMPLATE_STROKE_WIDTH_32)
            Image.fromarray(result_128.mask).save(preview_128)
            preview_files = {
                "32": str(preview_32.relative_to(out_dir)),
                "128": str(preview_128.relative_to(out_dir)),
            }
        metrics = template_metrics(template)
        metrics["generation"] = template_generation
        template_records[template_id] = {
            "template": template,
            "metrics": metrics,
            "template_sha256": template_sha,
            "template_png": str(template_path.relative_to(out_dir)),
            "template_stroke_width_32": TEMPLATE_STROKE_WIDTH_32,
            "previews": preview_files,
            "overlap_count": overlap_count,
            "overlap_warnings": report.get("overlap_warnings", []),
            "generation": template_generation,
            "run_generation": run_generation,
            "training_eligible": mode == "train"
            and template["split"] in TRAIN_SPLITS,
        }
        overview_templates[template_id] = template_mask
        cases = []
        local_hashes: dict[str, str] = {}
        for resolution in template_resolutions:
            for group in template_groups:
                nominal = template_rotations[
                    (group - 1) % len(template_rotations)]
                stroke_seed, stroke_width_32 = sample_case_stroke(
                    int(template["seed"]), resolution, group,
                    template_stroke_min, template_stroke_max)
                case_base_seed = (int(template["seed"])
                                  ^ (resolution * 131) ^ (group * 977))
                length_seed = case_base_seed ^ 0x4C454E
                if baseline_length_signature is None:
                    length_result = None
                    case_structure = structure
                else:
                    length_result = perturb_template_lengths(
                        template, random.Random(length_seed),
                        template_length_sigma, template_length_min,
                        template_length_max,
                        baseline=baseline_length_signature)
                    case_structure = (
                        template_to_structure(length_result.template)
                        if length_result.applied else structure)
                def place_case(candidate_structure, use_jitter=True):
                    for attempt_index in range(128):
                        angle = nominal + attempt_index * 0.25
                        case_seed_value = (
                            case_base_seed ^ (attempt_index * 104729))
                        paths = (case_paths_with_jitter(
                            candidate_structure,
                            random.Random(case_seed_value),
                            template_position_jitter,
                            template_curve_jitter,
                            template_radial_jitter)
                                 if use_jitter else candidate_structure.paths)
                        image, meta = render_case_with_width(
                            paths, angle, resolution, stroke_width_32)
                        if not meta["connected"] or meta["border_pixels"]:
                            continue
                        if resolution == 32:
                            stats["cavity_checked_cases"] += 1
                            region_key = round(float(stroke_width_32), 4)
                            expected_regions = template_region_cache.get(region_key)
                            if expected_regions is None:
                                canonical_image, _ = render_case_with_width(
                                    structure.paths, 0.0, 32, stroke_width_32)
                                expected_regions = region_counts(canonical_image)
                                template_region_cache[region_key] = expected_regions
                            if region_counts(image) != expected_regions:
                                stats["cavity_rejections"] += 1
                                continue
                        digest = prepared_hash(image)
                        if resolution >= 16:
                            owner = prepared_owners.get(digest)
                            if owner is not None:
                                continue
                        return (attempt_index, angle, case_seed_value,
                                image, meta, digest)
                    return None

                placement = place_case(case_structure)
                if placement is None and length_result is not None \
                        and length_result.applied:
                    attempts_used = length_result.attempts
                    length_result = LengthPerturbation(
                        template=copy.deepcopy(template),
                        scales=[1.0] * len(template["edges"]),
                        ratios=[1.0] * len(template["edges"]),
                        edge_error=0.0,
                        attempts=attempts_used,
                        topology_preserved=True,
                        applied=False,
                        fallback=True,
                    )
                    case_structure = structure
                    placement = place_case(case_structure)
                if placement is None and resolution == 32:
                    # Last resort: canonical template paths (no jitter), still
                    # subject to the cavity/topology checks.
                    case_structure = structure
                    placement = place_case(case_structure, use_jitter=False)
                    if placement is not None:
                        stats["cavity_fallbacks"] += 1
                if placement is None:
                    raise RuntimeError(
                        f"no connected render for {template_id} "
                        f"{resolution}px g{group} "
                        f"stroke_width_32={stroke_width_32}")
                attempt, angle, case_seed, image, meta, digest = placement
                case_regions = region_counts(image)
                cavity_checked = int(resolution == 32)
                case_template_regions = (
                    template_region_cache.get(round(float(stroke_width_32), 4),
                                              template_regions)
                    if cavity_checked else template_regions)
                cavity_ok = int(case_regions == case_template_regions)
                if cavity_checked and not cavity_ok:
                    stats["cavity_failures"] += 1
                if length_result is None:
                    length_attempts = 0
                    length_ratios = []
                    length_topology = 1
                    length_applied = 0
                    length_fallback = 0
                else:
                    length_attempts = length_result.attempts
                    length_ratios = length_result.ratios
                    length_topology = int(length_result.topology_preserved)
                    length_applied = int(length_result.applied)
                    length_fallback = int(length_result.fallback)
                length_ratios_text = ",".join(
                    f"{value:.4f}" for value in length_ratios)
                stats["length_cases"] += 1
                stats["length_applied_cases"] += length_applied
                stats["length_fallback_cases"] += length_fallback
                stats["length_attempts_total"] += length_attempts
                stats["length_attempts_max"] = max(
                    stats["length_attempts_max"], length_attempts)
                if length_applied:
                    for value in length_ratios:
                        if stats["length_ratio_min"] is None:
                            stats["length_ratio_min"] = value
                            stats["length_ratio_max"] = value
                        else:
                            stats["length_ratio_min"] = min(
                                stats["length_ratio_min"], value)
                            stats["length_ratio_max"] = max(
                                stats["length_ratio_max"], value)
                stats["retries"] += int(attempt != 0)
                stats["rotation_changes"] += int(attempt != 0)
                stats["max_attempt_offset"] = max(
                    stats["max_attempt_offset"], attempt)
                if digest in local_hashes:
                    stats["within_template_duplicate_cases"] += 1
                local_hashes[digest] = template_id
                case_path = (case_dir
                             / f"{template_id}_{resolution:03d}_g{group:02d}.png")
                Image.fromarray(image).save(case_path)
                if resolution >= 16:
                    prepared_owners[digest] = template_id
                case = Case(structure, resolution, group, angle, image,
                            case_path, meta["width"], True)
                cases.append(case)
                eligible = int(mode == "train"
                               and template["split"] in TRAIN_SPLITS)
                manifest_rows.append({
                    "structure": template_id,
                    "template": str(template_path.relative_to(out_dir)),
                    "template_size": 32,
                    "template_stroke_width_32": TEMPLATE_STROKE_WIDTH_32,
                    "resolution": resolution,
                    "group": group,
                    "rotation": angle,
                    "nominal_rotation": nominal,
                    "source": SOURCE,
                    "source_structure": template_id,
                    "path": str(case_path.relative_to(out_dir)),
                    "prepared_sha256": digest,
                    "template_sha256": template_sha,
                    "symbol": template["symbol"],
                    "split": template["split"],
                    "template_id": template_id,
                    "seed": template["seed"],
                    "case_seed": case_seed,
                    "length_seed": length_seed,
                    "stroke_seed": stroke_seed,
                    "stroke_width_32": stroke_width_32,
                    "stroke_min": template_stroke_min,
                    "stroke_max": template_stroke_max,
                    "length_sigma": template_length_sigma,
                    "length_min": template_length_min,
                    "length_max": template_length_max,
                    "length_attempts": length_attempts,
                    "length_ratios": length_ratios_text,
                    "length_topology_preserved": length_topology,
                    "length_applied": length_applied,
                    "length_fallback": length_fallback,
                    "template_black_regions": case_template_regions[0],
                    "template_white_regions": case_template_regions[1],
                    "case_black_regions": case_regions[0],
                    "case_white_regions": case_regions[1],
                    "cavity_checked": cavity_checked,
                    "cavity_ok": cavity_ok,
                    "effective_width_px": f"{meta['effective_width_px']:.2f}",
                    "width": f"{meta['width']:.2f}",
                    "connected": 1,
                    "border_pixels": meta["border_pixels"],
                    "size": f"{image.shape[1]}x{image.shape[0]}",
                    "position_jitter": template_position_jitter,
                    "curve_jitter": template_curve_jitter,
                    "radial_jitter": template_radial_jitter,
                    "overlap_count": overlap_count,
                    "training_eligible": eligible,
                    "mode": mode,
                })
                render_rows.append({
                    "structure": template_id,
                    "template_id": template_id,
                    "template_stroke_width_32": TEMPLATE_STROKE_WIDTH_32,
                    "resolution": resolution,
                    "group": group,
                    "attempt": attempt,
                    "rotation": angle,
                    "nominal_rotation": nominal,
                    "rotation_changed": int(attempt != 0),
                    "case_seed": case_seed,
                    "length_seed": length_seed,
                    "stroke_seed": stroke_seed,
                    "stroke_width_32": stroke_width_32,
                    "stroke_min": template_stroke_min,
                    "stroke_max": template_stroke_max,
                    "length_sigma": template_length_sigma,
                    "length_min": template_length_min,
                    "length_max": template_length_max,
                    "length_attempts": length_attempts,
                    "length_ratios": length_ratios_text,
                    "length_topology_preserved": length_topology,
                    "length_applied": length_applied,
                    "length_fallback": length_fallback,
                    "template_black_regions": case_template_regions[0],
                    "template_white_regions": case_template_regions[1],
                    "case_black_regions": case_regions[0],
                    "case_white_regions": case_regions[1],
                    "cavity_checked": cavity_checked,
                    "cavity_ok": cavity_ok,
                    "effective_width_px": f"{meta['effective_width_px']:.2f}",
                    "width": f"{meta['width']:.2f}",
                    "components": meta["components"],
                    "border_pixels": meta["border_pixels"],
                    "prepared_sha256": digest,
                    "size": f"{image.shape[1]}x{image.shape[0]}",
                })
        contact_sheet(structure, template_mask, cases, template_resolutions,
                      template_groups, template_rotations, out_dir)
        template_records[template_id]["contact_sheet"] = \
            f"{template_id}_contact.png"

    with (out_dir / "manifest.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=MANIFEST_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(manifest_rows)
    with (out_dir / "render_metadata.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=RENDER_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(render_rows)
    (out_dir / "templates.json").write_text(
        json.dumps(template_records, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    write_templates_overview(overview_templates, out_dir)

    split_counts = {}
    for row in manifest_rows:
        split_counts[row["split"]] = split_counts.get(row["split"], 0) + 1
    summary_generation, mixed_generation = summarize_run_generations(
        list(run_generations.values()))
    generation = {
        "status": "complete",
        "work_item": "WI-34",
        "per_template_generation": mixed_generation,
        "mixed_generation": mixed_generation,
        "source": SOURCE,
        "mode": mode,
        "training_eligible": mode == "train",
        "diagnostic_only": mode == "diagnostic",
        "device": "cpu",
        "gpu": False,
        "training": False,
        "augmentation": "none",
        "raster_method": "B",
        "reference_resolution": REFERENCE_RESOLUTION,
        "template_stroke_width_32": TEMPLATE_STROKE_WIDTH_32,
        "stroke_width": {
            "template": TEMPLATE_STROKE_WIDTH_32,
            "case_min": summary_generation["stroke_min"],
            "case_max": summary_generation["stroke_max"],
            "effective_rule": "max(stroke_width_32 * resolution / 32, 1)",
        },
        "coverage_threshold": COVERAGE_THRESHOLD,
        "min_effective_width_px": MIN_EFFECTIVE_WIDTH_PX,
        "min_training_resolution": 16,
        "resolutions": list(summary_generation["resolutions"]),
        "groups": list(range(1, int(summary_generation["groups"]) + 1)),
        "rotations": list(summary_generation["rotations"]),
        "jitter": {
            "position": summary_generation["position_jitter"],
            "curve": summary_generation["curve_jitter"],
            "radial": summary_generation["radial_jitter"],
            "approved_defaults": {
                "position": CASE_POSITION_JITTER,
                "curve": CASE_CURVE_JITTER,
                "radial": CASE_RADIAL_JITTER,
            },
        },
        "length": {
            "sigma": summary_generation["length_sigma"],
            "scale_min": summary_generation["length_min"],
            "scale_max": summary_generation["length_max"],
            "approved_defaults": {
                "sigma": CASE_LENGTH_SIGMA_DEFAULT,
                "scale_min": CASE_LENGTH_MIN_DEFAULT,
                "scale_max": CASE_LENGTH_MAX_DEFAULT,
            },
            "topology_policy": "exact stroke-topology signature",
        },
        "cavity": {
            "checked_resolution": 32,
            "black_connectivity": 8,
            "white_connectivity": 4,
            "outer_white_counted": True,
            "policy": "case black/white region counts must equal the template",
            "attempts_checked": stats["cavity_checked_cases"],
            "rejections": stats["cavity_rejections"],
            "canonical_fallbacks": stats["cavity_fallbacks"],
        },
        "template_count": len(templates),
        "overlap_count": sum(
            record.get("overlap_count", 0)
            for record in template_records.values()),
        "cases": len(manifest_rows),
        "templates": [
            {
                "id": record["template"]["id"],
                "name": record["template"]["name"],
                "symbol": record["template"]["symbol"],
                "split": record["template"]["split"],
                "seed": record["template"]["seed"],
                "stroke_width_32": record["template_stroke_width_32"],
                "overlap_count": record.get("overlap_count", 0),
                "generation": record["generation"],
                "run_generation": record["run_generation"],
                "training_eligible": record["training_eligible"],
            }
            for record in template_records.values()
        ],
        "template_generations": resolved_generations,
        "template_run_generations": run_generations,
        "split_counts": split_counts,
        "split_guard": {
            "train_splits": list(TRAIN_SPLITS),
            "all_splits": list(SPLITS),
            "enforced": mode == "train",
            "training_eligible": mode == "train",
            "excluded_templates": excluded_templates or [],
        },
        "stats": stats,
        "files": {
            "manifest": "manifest.tsv",
            "render_metadata": "render_metadata.tsv",
            "templates": "templates.json",
            "templates_overview": "templates_overview.png",
        },
        "runtime_sec": round(time.time() - started, 3),
        "generated_utc": datetime.now(timezone.utc).isoformat(),
    }
    (out_dir / "generation.json").write_text(
        json.dumps(generation, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    if mode == "diagnostic":
        (out_dir / "DIAGNOSTIC_ONLY.json").write_text(json.dumps({
            "warning": (
                "Diagnostic/test cases only. This corpus contains 8/12 px "
                "and/or holdout/test templates and must never feed training."),
            "training_eligible": False,
            "mode": mode,
            "manifest": "manifest.tsv",
            "templates": [
                record["template"]["id"]
                for record in template_records.values()
            ],
        }, indent=2) + "\n", encoding="utf-8")
    return generation


def validate_template_paths(value: str, render_check: bool = True,
                            strict_overlap: bool = False) -> dict:
    files = discover_template_files([value])[0]
    if not files:
        return {"templates": 0, "all_valid": False, "reports": [],
                "error": f"no JSON templates found in {value}"}
    reports = []
    all_valid = True
    for path in files:
        try:
            template = load_template(path, render_check=False)
            report = validate_template(
                template, render_check=render_check,
                strict_overlap=strict_overlap)
        except TemplateError as error:
            report = {"valid": False, "errors": [str(error)],
                      "warnings": [], "metrics": None,
                      "overlap_warnings": [], "overlap_pairs": [],
                      "overlap_points": [], "overlap_count": 0,
                      "overlap_strict": bool(strict_overlap)}
        report["path"] = str(path)
        reports.append(report)
        all_valid = all_valid and report["valid"]
    return {"templates": len(reports), "all_valid": all_valid,
            "reports": reports}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--templates", default=None,
                        help="template directory or JSON file "
                             "(default: build/topo_vector_templates/user when "
                             "no --template is given)")
    parser.add_argument("--template", action="append",
                        help="explicit template JSON file (repeatable)")
    parser.add_argument("--out", default=None,
                        help="output directory under build/")
    parser.add_argument("--mode", choices=("train", "diagnostic"),
                        default="train",
                        help="training mode or explicit diagnostic mode")
    parser.add_argument("--resolutions", default=None,
                        help="comma-separated 8/12/16/24/32/48 shared default; "
                             "explicit template generation wins")
    parser.add_argument("--groups", type=int, default=DEFAULT_GROUPS,
                        help="shared default group count; explicit template "
                             "generation wins")
    parser.add_argument("--rotations", default=None,
                        help="comma-separated nominal rotations shared "
                             "default; explicit template generation wins")
    parser.add_argument("--position-jitter", type=float,
                        default=CASE_POSITION_JITTER,
                        help="approved case position jitter")
    parser.add_argument("--curve-jitter", type=float,
                        default=CASE_CURVE_JITTER,
                        help="approved case curve control jitter")
    parser.add_argument("--radial-jitter", type=float,
                        default=CASE_RADIAL_JITTER,
                        help="approved case circle radial jitter")
    parser.add_argument("--length-sigma", type=float,
                        default=CASE_LENGTH_SIGMA_DEFAULT,
                        help="approved lognormal edge-length sigma")
    parser.add_argument("--length-min", type=float,
                        default=CASE_LENGTH_MIN_DEFAULT,
                        help="minimum sampled edge-length scale")
    parser.add_argument("--length-max", type=float,
                        default=CASE_LENGTH_MAX_DEFAULT,
                        help="maximum sampled edge-length scale")
    parser.add_argument("--stroke-min", type=float,
                        default=CASE_STROKE_MIN_DEFAULT,
                        help="minimum sampled case stroke width at 32 px")
    parser.add_argument("--stroke-max", type=float,
                        default=CASE_STROKE_MAX_DEFAULT,
                        help="maximum sampled case stroke width at 32 px")
    parser.add_argument("--validate", metavar="PATH",
                        help="validate a template JSON file or directory")
    parser.add_argument("--list", action="store_true",
                        help="list discovered templates and splits")
    parser.add_argument("--force", action="store_true",
                        help="replace an existing output directory under build/")
    parser.add_argument("--no-previews", action="store_true",
                        help="skip 32/128 px editor preview PNGs")
    parser.add_argument("--strict-overlap", action="store_true",
                        help="treat stroke overlap findings as errors "
                             "(off by default; tests only)")
    args = parser.parse_args()
    try:
        if args.validate:
            result = validate_template_paths(
                args.validate, strict_overlap=args.strict_overlap)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0 if result["all_valid"] else 1
        values = list(args.template or [])
        if args.templates:
            values.append(args.templates)
        elif not values:
            values.append(str(DEFAULT_TEMPLATES))
        files, explicit = discover_template_files(values)
        if not files:
            raise FileNotFoundError("no JSON templates found")
        if args.list:
            rows = []
            for path in files:
                try:
                    template = load_template(
                        path, render_check=False,
                        strict_overlap=args.strict_overlap)
                except TemplateError as error:
                    rows.append({
                        "path": str(path),
                        "id": path.stem,
                        "split": None,
                        "training_allowed": False,
                        "valid": False,
                        "error": str(error),
                    })
                    continue
                rows.append({
                    "path": str(path),
                    "id": template["id"],
                    "split": template["split"],
                    "training_allowed": template["split"] in TRAIN_SPLITS,
                    "generation": effective_generation(template),
                    "valid": True,
                })
            print(json.dumps({"templates": rows}, indent=2))
            return 0
        templates, skipped = load_templates(
            files, args.mode, explicit,
            strict_overlap=args.strict_overlap)
        resolutions = parse_resolutions(args.resolutions, args.mode)
        rotations = parse_rotations(args.rotations)
        if not 1 <= args.groups <= 24:
            raise ValueError("--groups must be in [1, 24]")
        groups = tuple(range(1, args.groups + 1))
        if args.out:
            out_dir = Path(args.out)
        elif args.mode == "train":
            out_dir = DEFAULT_TRAIN_OUT
        else:
            out_dir = DEFAULT_DIAGNOSTIC_OUT
        if args.mode == "diagnostic":
            resolved_out = ensure_build_output(out_dir)
            resolved_train = ensure_build_output(DEFAULT_TRAIN_OUT)
            if resolved_out == resolved_train \
                    or resolved_train in resolved_out.parents:
                raise OutputViolation(
                    "diagnostic output must not be the training corpus or a "
                    f"subdirectory of it: {DEFAULT_TRAIN_OUT}")
        if skipped:
            print(f"warning: excluded {len(skipped)} non-trainable template(s): "
                  + ", ".join(item["id"] for item in skipped), file=sys.stderr)
        generation = generate_corpus(
            templates, out_dir, mode=args.mode, resolutions=resolutions,
            groups=groups, rotations=rotations, overwrite=args.force,
            write_previews=not args.no_previews,
            excluded_templates=skipped,
            position_jitter=args.position_jitter,
            curve_jitter=args.curve_jitter,
            radial_jitter=args.radial_jitter,
            length_sigma=args.length_sigma,
            length_min=args.length_min,
            length_max=args.length_max,
            stroke_min=args.stroke_min, stroke_max=args.stroke_max,
            strict_overlap=args.strict_overlap)
        generation["output"] = str(out_dir)
        generation["manifest"] = str(out_dir / "manifest.tsv")
        generation["contact_sheets"] = [
            str(out_dir / f"{template['id']}_contact.png")
            for template in templates
        ]
        (out_dir / "generation.json").write_text(
            json.dumps(generation, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        print(json.dumps(generation, indent=2, ensure_ascii=False))
        return 0
    except SplitViolation as error:
        print(f"split enforcement: {error}", file=sys.stderr)
        return 3
    except ResolutionViolation as error:
        print(f"resolution enforcement: {error}", file=sys.stderr)
        return 4
    except (TemplateError, OutputViolation, FileNotFoundError, OSError,
            ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
