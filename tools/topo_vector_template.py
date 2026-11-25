#!/usr/bin/env python3
"""Vector-only symbol template schema, loader, validator, and converter.

A template is JSON metadata made of normalized graph nodes, edges, Bezier
controls, and attached primitives. Pixel fields and pixel files are rejected.

Schema (schema_version 1, all coordinates normalized to [0, 1]):

    {
      "schema_version": 1,
      "id": "sample_primitive_curve",
      "name": "Primitive plus curve",
      "symbol": "gyromancy:sample_primitive_curve",
      "split": "train",
      "seed": 101,
      "stroke_width_32": 1.0,
      "nodes": [
        {"id": 0, "x": 0.28, "y": 0.32},
        {"id": 1, "x": 0.72, "y": 0.68}
      ],
      "edges": [
        {"a": 0, "b": 1, "kind": "curve",
         "c1": [0.38, 0.20], "c2": [0.62, 0.82]}
      ],
      "primitives": [
        {"kind": "circle", "anchor": 0, "size": 0.10}
      ]
    }

Top-level fields:
  schema_version  integer, must be 1.
  id              filename-safe identifier, unique in a library.
  name            human-readable template name.
  symbol          symbol label carried into the corpus manifest.
  split           one of train / calibration / holdout / test.
  seed            non-negative integer used by the approved case deformation.
  stroke_width_32 canonical TEMPLATE stroke width, fixed at 1.0 px at the
                  32 px reference frame. The field is read-only; other values
                  are rejected. Cases sample their own widths.
  nodes           at least one unique node with id, x, y.
  edges           optional list; kinds line, curve, square. Curve edges require
                  absolute normalized c1 and c2 Bezier controls. Square edges
                  accept an optional square_bend boolean.
  primitives      optional list; kinds circle, square, line. The anchor is a
                  node id. circle anchors at its leftmost point, square at its
                  top-left corner, and line at its start point. Line primitives
                  accept line_end [x, y] or angle (radians); the resolved
                  line_end is stored.
  generation      optional per-template case-generation defaults:
                  resolutions, groups, rotations, position_jitter,
                  curve_jitter, radial_jitter, length_sigma, length_min,
                  length_max, stroke_min, stroke_max. Missing fields use the
                  shared default set. Explicit values are stored with the
                  template and override CLI/server defaults for that template.
                  Unknown keys are preserved.
  shape           at least one edge or one primitive is required. Templates
                  may be primitive-only, curve/line-edge-only, or mixed.

Validation rules:
  * JSON only; .png/.jpg/.gif/.bmp/.webp files and raster magic are rejected.
  * No raster/image/pixel/base64 fields or data:image strings are accepted.
  * All node, control, and primitive geometry stays inside [0, 1].
  * Edges/primitive anchors reference nodes; edge graphs must be connected.
  * At least one drawable shape (edge or primitive) is required. A template
    does not need both a primitive and a curve edge.
  * Strokes are converted to polylines and analyzed for geometry overlaps
    (interior crossings, collinear overlapping segments, and contained
    strokes). These findings are non-blocking warnings by default because
    human-authored symbol templates may intentionally overlap. Pass
    strict_overlap=True (CLI --strict-overlap) to treat them as errors for
    tests only.
  * Canonical template renders use method B coverage with a fixed 1 px stroke
    at 32 px, scaled as max(1 * resolution / 32, 1) px. The 32 px validation
    render must be one 8-connected component with zero border pixels.
  * Cases sample stroke_width_32 from the generation range and use
    max(stroke_width_32 * resolution / 32, 1) px with the same method B
    coverage. No dilation or geometry repair is performed.
  * `generation` is optional and independent per template. Explicit values
    override shared CLI/server defaults; missing fields inherit the shared
    defaults, and unknown generation keys are preserved in the JSON.

The converter returns the existing Structure/Edge/Primitive shape from
topo_synthetic_generator.py, including canonical vector paths, so the approved
case deformation and vector rasterizer can be reused unchanged.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import random
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

from topo_synthetic_generator import (  # noqa: E402
    CASE_CURVE_JITTER, CASE_POSITION_JITTER, CASE_RADIAL_JITTER,
    Edge, Primitive, Structure, edge_points, fit_paths, primitive_strokes,
)
from topo_vector_raster import (  # noqa: E402
    RenderResult, border_pixels, connected_components,
)

SCHEMA_VERSION = 1
SPLITS = ("train", "calibration", "holdout", "test")
TRAIN_SPLITS = ("train", "calibration")
DIAGNOSTIC_SPLITS = ("holdout", "test")
EDGE_KINDS = ("line", "curve", "square")
PRIMITIVE_KINDS = ("circle", "square", "line")
MAX_NODES = 64
MAX_EDGES = 128
MAX_PRIMITIVES = 64
MIN_PRIMITIVE_SIZE = 0.001
TEMPLATE_STROKE_WIDTH_32 = 1.0
CASE_STROKE_MIN_DEFAULT = 1.0
CASE_STROKE_MAX_DEFAULT = 3.0
MAX_CASE_STROKE_WIDTH_32 = 8.0
CASE_LENGTH_SIGMA_DEFAULT = 0.0
CASE_LENGTH_MIN_DEFAULT = 0.6
CASE_LENGTH_MAX_DEFAULT = 1.6
MAX_CASE_LENGTH_SIGMA = 1.0
MAX_CASE_LENGTH_SCALE = 3.0
GENERATION_RESOLUTIONS = (8, 12, 16, 24, 32, 48)
MAX_GENERATION_GROUPS = 24
DEFAULT_GENERATION = {
    "resolutions": [16, 24, 32, 48],
    "groups": 6,
    "rotations": [0.0, 10.0, 20.0, 30.0, 45.0, 60.0],
    "position_jitter": float(CASE_POSITION_JITTER),
    "curve_jitter": float(CASE_CURVE_JITTER),
    "radial_jitter": float(CASE_RADIAL_JITTER),
    "length_sigma": CASE_LENGTH_SIGMA_DEFAULT,
    "length_min": CASE_LENGTH_MIN_DEFAULT,
    "length_max": CASE_LENGTH_MAX_DEFAULT,
    "stroke_min": CASE_STROKE_MIN_DEFAULT,
    "stroke_max": CASE_STROKE_MAX_DEFAULT,
}
GENERATION_FIELDS = tuple(DEFAULT_GENERATION)
COVERAGE_THRESHOLD = 0.5
GEOMETRY_EPS = 1e-9
INTERSECTION_EPS = 1e-9
COLLINEAR_EPS = 1e-6
ATTACH_RADIUS = 0.08
ENDPOINT_TOL = 0.01
MIN_OVERLAP_LENGTH = 0.01
ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
SYMBOL_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
RASTER_KEYS = frozenset({
    "image", "images", "img", "png", "jpeg", "jpg", "gif", "bmp", "webp",
    "raster", "raster_data", "pixels", "pixel_data", "bitmap", "base64",
    "data_url", "dataurl", "thumbnail", "screenshot", "canvas_image",
    "image_data", "raw_pixels", "png_bytes",
})
RASTER_MAGIC = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"BM",
    b"RIFF",
)


class TemplateError(ValueError):
    """Raised when a template is not legal vector metadata."""


@dataclass
class TemplateStructure(Structure):
    template_id: str = "template"

    @property
    def name(self) -> str:
        return self.template_id


def _reject_raster_fields(value, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = str(key).strip().lower()
            if lowered in RASTER_KEYS or "base64" in lowered \
                    or lowered.startswith("raster"):
                raise TemplateError(
                    f"raster field {path}.{key} is not allowed; "
                    "templates accept vector metadata only")
            _reject_raster_fields(item, f"{path}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _reject_raster_fields(item, f"{path}[{index}]")
        return
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered.startswith("data:image") \
                or lowered.startswith("ivborw0kggo") \
                or lowered.startswith("/9j/"):
            raise TemplateError(
                f"embedded raster data at {path} is not allowed; "
                "templates accept vector metadata only")


def reject_raster_file(path: Path) -> str:
    path = Path(path)
    if path.suffix.lower() != ".json":
        raise TemplateError(
            f"refusing {path.name!r}: templates must be .json vector metadata; "
            "pixel image inputs are not accepted")
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise TemplateError(f"cannot read {path}: {error}") from error
    for magic in RASTER_MAGIC:
        if raw.startswith(magic):
            raise TemplateError(
                f"refusing {path.name!r}: raster/image content is not accepted")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise TemplateError(f"{path.name!r} is not UTF-8 JSON") from error
    if "data:image/" in text.lower():
        raise TemplateError(
            f"refusing {path.name!r}: embedded image data is not accepted")
    return text


def _number(value, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TemplateError(f"{what} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise TemplateError(f"{what} must be finite")
    return number


def _coord(value, what: str) -> float:
    number = _number(value, what)
    if number < -GEOMETRY_EPS or number > 1.0 + GEOMETRY_EPS:
        raise TemplateError(f"{what} must be inside normalized [0, 1]")
    return min(1.0, max(0.0, number))


def _point(value, what: str) -> tuple[float, float]:
    if isinstance(value, dict):
        if "x" not in value or "y" not in value:
            raise TemplateError(f"{what} must contain x and y")
        return (_coord(value["x"], f"{what}.x"),
                _coord(value["y"], f"{what}.y"))
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return _coord(value[0], f"{what}[0]"), _coord(value[1], f"{what}[1]")
    raise TemplateError(f"{what} must be [x, y] or {{'x': x, 'y': y}}")


def _check_keys(row: dict, allowed: set[str], what: str) -> None:
    extra = set(row) - allowed
    if extra:
        raise TemplateError(f"{what} has unknown fields: {sorted(extra)}")


def _generation_resolutions(value, what: str) -> list[int]:
    if not isinstance(value, (list, tuple)) or not value:
        raise TemplateError(f"{what} must be a non-empty list of resolutions")
    resolutions = []
    for index, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, int):
            raise TemplateError(f"{what}[{index}] must be an integer")
        if item not in GENERATION_RESOLUTIONS:
            raise TemplateError(
                f"{what}[{index}] must be one of "
                f"{', '.join(str(res) for res in GENERATION_RESOLUTIONS)}")
        if item in resolutions:
            raise TemplateError(f"{what}[{index}] duplicates {item}")
        resolutions.append(item)
    return resolutions


def _generation_groups(value, what: str) -> int:
    if isinstance(value, bool):
        raise TemplateError(f"{what} must be a positive integer")
    if isinstance(value, int):
        groups = value
    elif isinstance(value, (list, tuple)):
        numbers = []
        for index, item in enumerate(value):
            if isinstance(item, bool) or not isinstance(item, int):
                raise TemplateError(f"{what}[{index}] must be an integer")
            numbers.append(item)
        if sorted(numbers) != list(range(1, len(numbers) + 1)):
            raise TemplateError(
                f"{what} list must be the contiguous range 1..N")
        groups = len(numbers)
    else:
        raise TemplateError(f"{what} must be an integer or a 1..N list")
    if not 1 <= groups <= MAX_GENERATION_GROUPS:
        raise TemplateError(
            f"{what} must be in [1, {MAX_GENERATION_GROUPS}]")
    return groups


def _generation_rotations(value, what: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or not value:
        raise TemplateError(f"{what} must be a non-empty list of angles")
    rotations = []
    for index, item in enumerate(value):
        rotations.append(_number(item, f"{what}[{index}]"))
    return rotations


def normalize_generation(data, fill_defaults: bool = False) -> dict:
    """Validate a per-template generation block.

    By default only explicitly supplied fields are returned so a partial
    template override can inherit shared CLI/server defaults. Pass
    fill_defaults=True to expand the block to a complete effective set.
    """
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise TemplateError("generation must be an object")
    generation = copy.deepcopy(DEFAULT_GENERATION) if fill_defaults else {}
    if "resolutions" in data:
        generation["resolutions"] = _generation_resolutions(
            data["resolutions"], "generation.resolutions")
    if "groups" in data:
        generation["groups"] = _generation_groups(
            data["groups"], "generation.groups")
    if "rotations" in data:
        generation["rotations"] = _generation_rotations(
            data["rotations"], "generation.rotations")
    for key, limit in (("position_jitter", 0.5),
                       ("curve_jitter", 0.5),
                       ("radial_jitter", 0.5)):
        if key in data:
            value = _number(data[key], f"generation.{key}")
            if not 0.0 <= value <= limit:
                raise TemplateError(
                    f"generation.{key} must be in [0, {limit}]")
            generation[key] = value
    for key in ("stroke_min", "stroke_max"):
        if key in data:
            value = _number(data[key], f"generation.{key}")
            if not 0.1 <= value <= MAX_CASE_STROKE_WIDTH_32:
                raise TemplateError(
                    f"generation.{key} must be in "
                    f"[0.1, {MAX_CASE_STROKE_WIDTH_32}]")
            generation[key] = value
    if "length_sigma" in data:
        value = _number(data["length_sigma"], "generation.length_sigma")
        if not 0.0 <= value <= MAX_CASE_LENGTH_SIGMA:
            raise TemplateError(
                "generation.length_sigma must be in "
                f"[0, {MAX_CASE_LENGTH_SIGMA}]")
        generation["length_sigma"] = value
    for key in ("length_min", "length_max"):
        if key in data:
            value = _number(data[key], f"generation.{key}")
            if not 0.1 <= value <= MAX_CASE_LENGTH_SCALE:
                raise TemplateError(
                    f"generation.{key} must be in "
                    f"[0.1, {MAX_CASE_LENGTH_SCALE}]")
            generation[key] = value
    if "stroke_min" in generation and "stroke_max" in generation \
            and generation["stroke_min"] > generation["stroke_max"]:
        raise TemplateError(
            "generation.stroke_min must be <= generation.stroke_max")
    if "length_min" in generation and "length_max" in generation \
            and generation["length_min"] > generation["length_max"]:
        raise TemplateError(
            "generation.length_min must be <= generation.length_max")
    for key, value in data.items():
        if key not in GENERATION_FIELDS:
            generation[key] = copy.deepcopy(value)
    return generation


def effective_generation(template: dict, *, resolutions=None, groups=None,
                         rotations=None, position_jitter=None,
                         curve_jitter=None, radial_jitter=None,
                         length_sigma=None, length_min=None, length_max=None,
                         stroke_min=None, stroke_max=None) -> dict:
    """Merge shared fallback defaults with explicit template generation.

    Precedence: built-in defaults < caller fallbacks < template generation.
    Explicit per-template values always win so special settings are preserved.
    """
    generation = copy.deepcopy(DEFAULT_GENERATION)
    fallbacks = {
        "resolutions": resolutions,
        "groups": groups,
        "rotations": rotations,
        "position_jitter": position_jitter,
        "curve_jitter": curve_jitter,
        "radial_jitter": radial_jitter,
        "length_sigma": length_sigma,
        "length_min": length_min,
        "length_max": length_max,
        "stroke_min": stroke_min,
        "stroke_max": stroke_max,
    }
    for key, value in fallbacks.items():
        if value is not None:
            generation[key] = value
    explicit = template.get("generation")
    if isinstance(explicit, dict):
        generation.update(explicit)
    return normalize_generation(generation, fill_defaults=True)


def _display_generation(template: dict) -> dict:
    """Fill defaults without rejecting a partial min/max against fallbacks."""
    try:
        return effective_generation(template)
    except TemplateError:
        generation = copy.deepcopy(DEFAULT_GENERATION)
        explicit = template.get("generation")
        if isinstance(explicit, dict):
            generation.update(copy.deepcopy(explicit))
        return generation


def _node_key(value) -> str:
    return f"{type(value).__name__}:{value}"


def _inside_extent(x0: float, y0: float, x1: float, y1: float,
                   what: str) -> None:
    if x0 < -GEOMETRY_EPS or y0 < -GEOMETRY_EPS \
            or x1 > 1.0 + GEOMETRY_EPS or y1 > 1.0 + GEOMETRY_EPS:
        raise TemplateError(f"{what} would be clipped by the normalized canvas")
    if x1 - x0 <= GEOMETRY_EPS or y1 - y0 <= GEOMETRY_EPS:
        raise TemplateError(f"{what} has zero extent")


def normalize_template(data) -> dict:
    if not isinstance(data, dict):
        raise TemplateError("template must be a JSON object")
    _reject_raster_fields(data)
    allowed = {"schema_version", "id", "name", "symbol", "split", "seed",
               "stroke_width_32", "nodes", "edges", "primitives",
               "generation", "description"}
    _check_keys(data, allowed, "template")
    version = data.get("schema_version", SCHEMA_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) \
            or version != SCHEMA_VERSION:
        raise TemplateError(f"schema_version must be {SCHEMA_VERSION}")

    template_id = data.get("id")
    if not isinstance(template_id, str) or not ID_PATTERN.fullmatch(template_id):
        raise TemplateError(
            "id must be 1-64 characters of A-Z, a-z, 0-9, _ or -")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise TemplateError("name must be a non-empty string of at most 80 chars")
    symbol = data.get("symbol")
    if not isinstance(symbol, str) or not SYMBOL_PATTERN.fullmatch(symbol):
        raise TemplateError(
            "symbol must be 1-64 chars of A-Z, a-z, 0-9, _, ., : or -")
    split = data.get("split")
    if split not in SPLITS:
        raise TemplateError(f"split must be one of {', '.join(SPLITS)}")
    seed = data.get("seed")
    if isinstance(seed, bool) or not isinstance(seed, int) \
            or not 0 <= seed < 2 ** 31:
        raise TemplateError("seed must be an integer in [0, 2^31)")
    stroke_width = data.get("stroke_width_32", TEMPLATE_STROKE_WIDTH_32)
    if isinstance(stroke_width, bool) \
            or not isinstance(stroke_width, (int, float)) \
            or not math.isclose(float(stroke_width),
                                TEMPLATE_STROKE_WIDTH_32,
                                rel_tol=0.0, abs_tol=1e-9):
        raise TemplateError(
            "stroke_width_32 is fixed at 1.0 at the 32 px reference frame")
    generation = data.get("generation")
    if generation is not None:
        generation = normalize_generation(generation)
    description = data.get("description", "")
    if description is not None and (
            not isinstance(description, str) or len(description) > 500):
        raise TemplateError("description must be a string of at most 500 chars")

    raw_nodes = data.get("nodes")
    if not isinstance(raw_nodes, list) or not 1 <= len(raw_nodes) <= MAX_NODES:
        raise TemplateError(f"nodes must be a list of 1-{MAX_NODES} objects")
    nodes = []
    seen_nodes: dict[str, int] = {}
    for index, row in enumerate(raw_nodes):
        if not isinstance(row, dict):
            raise TemplateError(f"nodes[{index}] must be an object")
        _check_keys(row, {"id", "x", "y"}, f"nodes[{index}]")
        node_id = row.get("id", index)
        if isinstance(node_id, bool) or not isinstance(node_id, (str, int)):
            raise TemplateError(f"nodes[{index}].id must be a string or integer")
        if isinstance(node_id, str) and not node_id.strip():
            raise TemplateError(f"nodes[{index}].id must not be empty")
        key = _node_key(node_id)
        if key in seen_nodes:
            raise TemplateError(f"duplicate node id {node_id!r}")
        seen_nodes[key] = index
        x = _coord(row.get("x"), f"nodes[{index}].x")
        y = _coord(row.get("y"), f"nodes[{index}].y")
        nodes.append({"id": node_id, "x": x, "y": y})

    raw_edges = data.get("edges")
    if not isinstance(raw_edges, list) or not 0 <= len(raw_edges) <= MAX_EDGES:
        raise TemplateError(f"edges must be a list of 0-{MAX_EDGES} objects")
    edges = []
    seen_pairs = set()
    for index, row in enumerate(raw_edges):
        if not isinstance(row, dict):
            raise TemplateError(f"edges[{index}] must be an object")
        _check_keys(row, {"a", "b", "kind", "c1", "c2", "square_bend"},
                    f"edges[{index}]")
        a = row.get("a")
        b = row.get("b")
        if _node_key(a) not in seen_nodes:
            raise TemplateError(f"edges[{index}].a references unknown node {a!r}")
        if _node_key(b) not in seen_nodes:
            raise TemplateError(f"edges[{index}].b references unknown node {b!r}")
        if _node_key(a) == _node_key(b):
            raise TemplateError(f"edges[{index}] is a self-loop")
        pair = tuple(sorted((seen_nodes[_node_key(a)],
                             seen_nodes[_node_key(b)])))
        if pair in seen_pairs:
            raise TemplateError(f"edges[{index}] duplicates an existing pair")
        seen_pairs.add(pair)
        kind = row.get("kind")
        if kind not in EDGE_KINDS:
            raise TemplateError(
                f"edges[{index}].kind must be one of {', '.join(EDGE_KINDS)}")
        c1 = c2 = None
        if kind == "curve":
            if row.get("c1") is None or row.get("c2") is None:
                raise TemplateError(
                    f"edges[{index}] curve requires c1 and c2 controls")
            c1 = list(_point(row["c1"], f"edges[{index}].c1"))
            c2 = list(_point(row["c2"], f"edges[{index}].c2"))
        else:
            if row.get("c1") is not None or row.get("c2") is not None:
                raise TemplateError(
                    f"edges[{index}] only curve edges accept c1/c2")
        bend = row.get("square_bend", False)
        if not isinstance(bend, bool):
            raise TemplateError(f"edges[{index}].square_bend must be boolean")
        edges.append({"a": a, "b": b, "kind": kind, "c1": c1, "c2": c2,
                      "square_bend": bend})

    raw_primitives = data.get("primitives")
    if not isinstance(raw_primitives, list) \
            or not 0 <= len(raw_primitives) <= MAX_PRIMITIVES:
        raise TemplateError(
            f"primitives must be a list of 0-{MAX_PRIMITIVES} objects")
    primitives = []
    for index, row in enumerate(raw_primitives):
        if not isinstance(row, dict):
            raise TemplateError(f"primitives[{index}] must be an object")
        _check_keys(row, {"kind", "anchor", "size", "line_end", "angle"},
                    f"primitives[{index}]")
        kind = row.get("kind")
        if kind not in PRIMITIVE_KINDS:
            raise TemplateError(
                f"primitives[{index}].kind must be one of "
                f"{', '.join(PRIMITIVE_KINDS)}")
        anchor = row.get("anchor")
        if _node_key(anchor) not in seen_nodes:
            raise TemplateError(
                f"primitives[{index}].anchor references unknown node {anchor!r}")
        node_index = seen_nodes[_node_key(anchor)]
        anchor_point = nodes[node_index]
        size = _number(row.get("size"), f"primitives[{index}].size")
        if size < MIN_PRIMITIVE_SIZE:
            raise TemplateError(
                f"primitives[{index}].size must be at least "
                f"{MIN_PRIMITIVE_SIZE}")
        line_end = None
        if kind == "line":
            if row.get("line_end") is not None:
                line_end = list(_point(row["line_end"],
                                       f"primitives[{index}].line_end"))
            else:
                angle = _number(row.get("angle", 0.0),
                                f"primitives[{index}].angle")
                reach = size * 1.8
                line_end = [
                    _coord(anchor_point["x"] + math.cos(angle) * reach,
                           f"primitives[{index}].line_end.x"),
                    _coord(anchor_point["y"] + math.sin(angle) * reach,
                           f"primitives[{index}].line_end.y"),
                ]
            if math.dist((anchor_point["x"], anchor_point["y"]), line_end) \
                    <= GEOMETRY_EPS:
                raise TemplateError(
                    f"primitives[{index}] line has zero length")
        else:
            if row.get("line_end") is not None:
                raise TemplateError(
                    f"primitives[{index}] only line primitives accept line_end")
            if row.get("angle") is not None:
                raise TemplateError(
                    f"primitives[{index}] only line primitives accept angle")
            x0 = anchor_point["x"]
            y0 = anchor_point["y"]
            if kind == "circle":
                x1 = x0 + 2.0 * size
                y1 = y0 + size
                y0 = y0 - size
            else:
                x1 = x0 + size
                y1 = y0 + size
            _inside_extent(x0, y0, x1, y1, f"primitives[{index}]")
        primitives.append({"kind": kind, "anchor": anchor, "size": size,
                           "line_end": line_end})

    if not edges and not primitives:
        raise TemplateError(
            "at least one drawable shape (edge or primitive) is required")

    template = {
        "schema_version": SCHEMA_VERSION,
        "id": template_id,
        "name": name.strip(),
        "symbol": symbol,
        "split": split,
        "seed": seed,
        "stroke_width_32": TEMPLATE_STROKE_WIDTH_32,
        "nodes": nodes,
        "edges": edges,
        "primitives": primitives,
    }
    if generation is not None:
        template["generation"] = generation
    if description:
        template["description"] = description
    return template


def template_to_structure(template: dict) -> TemplateStructure:
    nodes = [(float(node["x"]), float(node["y"]))
             for node in template["nodes"]]
    index_by_key = {_node_key(node["id"]): index
                    for index, node in enumerate(template["nodes"])}
    edges = []
    for row in template["edges"]:
        first = index_by_key[_node_key(row["a"])]
        second = index_by_key[_node_key(row["b"])]
        c1_rel = c2_rel = None
        if row["kind"] == "curve":
            c1_rel = (float(row["c1"][0]) - nodes[first][0],
                      float(row["c1"][1]) - nodes[first][1])
            c2_rel = (float(row["c2"][0]) - nodes[first][0],
                      float(row["c2"][1]) - nodes[first][1])
        edges.append(Edge(first, second, row["kind"],
                          bool(row.get("square_bend", False)), c1_rel, c2_rel))
    primitives = []
    for row in template["primitives"]:
        anchor = index_by_key[_node_key(row["anchor"])]
        line_end = (tuple(row["line_end"])
                    if row.get("line_end") is not None else None)
        primitives.append(Primitive(row["kind"], anchor, float(row["size"]),
                                    line_end))
    rng = random.Random(int(template["seed"]))
    paths = []
    for edge in edges:
        paths.append(edge_points(edge, nodes[edge.a], nodes[edge.b], rng,
                                 deform=False))
    for primitive in primitives:
        paths.extend(primitive_strokes(
            primitive, nodes[primitive.anchor], rng, deform=False))
    index = int(hashlib.sha256(
        str(template["id"]).encode("utf-8")).hexdigest()[:8], 16)
    return TemplateStructure(index=index, nodes=nodes, edges=edges,
                             primitives=primitives, seed=int(template["seed"]),
                             paths=paths, template_id=str(template["id"]))


@dataclass
class _StrokeShape:
    label: str
    node_ids: frozenset[int]
    points: list[tuple[float, float]]
    closed: bool


def _stroke_shapes(template: dict) -> list[_StrokeShape]:
    structure = template_to_structure(template)
    nodes = structure.nodes
    rng = random.Random(0)
    shapes = []
    for index, edge in enumerate(structure.edges):
        points = edge_points(edge, nodes[edge.a], nodes[edge.b], rng,
                             deform=False)
        shapes.append(_StrokeShape(
            f"edge[{index}] ({edge.kind})",
            frozenset((edge.a, edge.b)),
            [(float(x), float(y)) for x, y in points],
            False))
    for index, primitive in enumerate(structure.primitives):
        strokes = primitive_strokes(
            primitive, nodes[primitive.anchor], rng, deform=False)
        for stroke_index, points in enumerate(strokes):
            label = f"primitive[{index}] ({primitive.kind})"
            if len(strokes) > 1:
                label += f" stroke {stroke_index}"
            shapes.append(_StrokeShape(
                label,
                frozenset((primitive.anchor,)),
                [(float(x), float(y)) for x, y in points],
                primitive.kind in ("circle", "square")))
    return shapes


def _shape_bounds(shape: _StrokeShape) -> tuple[float, float, float, float]:
    xs = [point[0] for point in shape.points]
    ys = [point[1] for point in shape.points]
    return min(xs), min(ys), max(xs), max(ys)


def _bounds_overlap(first, second, pad: float = 0.0) -> bool:
    return not (first[2] + pad < second[0]
                or second[2] + pad < first[0]
                or first[3] + pad < second[1]
                or second[3] + pad < first[1])


def _segment_contact(first, second):
    """Return (kind, point, length, start, end) or None for two segments."""
    p0, p1 = first
    q0, q1 = second
    rx, ry = p1[0] - p0[0], p1[1] - p0[1]
    sx, sy = q1[0] - q0[0], q1[1] - q0[1]
    r2 = rx * rx + ry * ry
    s2 = sx * sx + sy * sy
    if r2 <= GEOMETRY_EPS * GEOMETRY_EPS \
            or s2 <= GEOMETRY_EPS * GEOMETRY_EPS:
        return None
    qpx, qpy = q0[0] - p0[0], q0[1] - p0[1]
    denominator = rx * sy - ry * sx
    scale = math.sqrt(r2 * s2)
    if abs(denominator) <= COLLINEAR_EPS * scale:
        rlen = math.sqrt(r2)
        if abs(qpx * ry - qpy * rx) / rlen > COLLINEAR_EPS:
            return None
        t0 = (qpx * rx + qpy * ry) / r2
        t1 = ((q1[0] - p0[0]) * rx + (q1[1] - p0[1]) * ry) / r2
        low = max(0.0, min(t0, t1))
        high = min(1.0, max(t0, t1))
        if high < low - INTERSECTION_EPS:
            return None
        if high - low <= INTERSECTION_EPS:
            t = min(1.0, max(0.0, (low + high) / 2.0))
            point = (p0[0] + t * rx, p0[1] + t * ry)
            return ("crossing", point, 0.0, point, point)
        start = (p0[0] + low * rx, p0[1] + low * ry)
        end = (p0[0] + high * rx, p0[1] + high * ry)
        return ("overlap", ((start[0] + end[0]) / 2.0,
                            (start[1] + end[1]) / 2.0),
                (high - low) * rlen, start, end)
    t = (qpx * sy - qpy * sx) / denominator
    u = (qpx * ry - qpy * rx) / denominator
    if t < -INTERSECTION_EPS or t > 1.0 + INTERSECTION_EPS \
            or u < -INTERSECTION_EPS or u > 1.0 + INTERSECTION_EPS:
        return None
    t = min(1.0, max(0.0, t))
    point = (p0[0] + t * rx, p0[1] + t * ry)
    return ("crossing", point, 0.0, point, point)


def _at_endpoint(point, shape: _StrokeShape) -> bool:
    if shape.closed or len(shape.points) < 2:
        return False
    return (
        math.dist(point, shape.points[0]) <= ENDPOINT_TOL
        or math.dist(point, shape.points[-1]) <= ENDPOINT_TOL
    )


def _near_shared_node(point, first: _StrokeShape, second: _StrokeShape,
                      nodes) -> bool:
    for node_index in first.node_ids & second.node_ids:
        x, y = nodes[node_index]
        if math.hypot(point[0] - x, point[1] - y) <= ATTACH_RADIUS:
            return True
    return False


def _is_primitive_shape(shape: _StrokeShape) -> bool:
    return shape.label.startswith("primitive[")


def _attached_primitive_contact(first: _StrokeShape,
                                second: _StrokeShape, nodes) -> bool:
    """An attached primitive may touch its parent stroke anywhere."""
    if _is_primitive_shape(first) == _is_primitive_shape(second):
        return False
    primitive = first if _is_primitive_shape(first) else second
    parent = second if primitive is first else first
    if not primitive.closed:
        return False
    shared = primitive.node_ids & parent.node_ids
    if not shared:
        return False
    for node_index in shared:
        x, y = nodes[node_index]
        if math.dist(parent.points[0], (x, y)) <= ENDPOINT_TOL \
                or math.dist(parent.points[-1], (x, y)) <= ENDPOINT_TOL:
            return True
    return False


def _intended_contact(point, first: _StrokeShape, second: _StrokeShape,
                      nodes) -> bool:
    return (_at_endpoint(point, first)
            or _at_endpoint(point, second)
            or _near_shared_node(point, first, second, nodes)
            or _attached_primitive_contact(first, second, nodes))


def _point_in_polygon(point, polygon) -> bool:
    x, y = point
    inside = False
    previous = polygon[-1]
    for current in polygon:
        x1, y1 = previous
        x2, y2 = current
        if (y1 > y) != (y2 > y):
            crossing_x = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < crossing_x:
                inside = not inside
        previous = current
    return inside


def _boundary_distance(point, polygon) -> float:
    best = math.inf
    for first, second in zip(polygon, polygon[1:]):
        best = min(best, _segment_distance(
            point[0], point[1], first[0], first[1], second[0], second[1]))
    return best


def _containment_finding(first: _StrokeShape, second: _StrokeShape,
                         nodes) -> dict | None:
    if first.closed == second.closed:
        return None
    closed = first if first.closed else second
    open_shape = second if first.closed else first
    if closed.node_ids & open_shape.node_ids:
        return None
    for endpoint in (open_shape.points[0], open_shape.points[-1]):
        if _point_in_polygon(endpoint, closed.points) \
                and _boundary_distance(endpoint, closed.points) > ENDPOINT_TOL:
            return {
                "kind": "contained",
                "first": open_shape.label,
                "second": closed.label,
                "point": [endpoint[0], endpoint[1]],
                "length": 0.0,
                "message": (
                    f"overlapping strokes: {open_shape.label} lies inside "
                    f"{closed.label} without a junction; move the stroke or "
                    f"add an attachment"),
            }
    return None


def _pair_overlap_finding(first: _StrokeShape, second: _StrokeShape,
                          nodes) -> dict | None:
    for p0, p1 in zip(first.points, first.points[1:]):
        for q0, q1 in zip(second.points, second.points[1:]):
            contact = _segment_contact((p0, p1), (q0, q1))
            if contact is None:
                continue
            kind, point, length, start, end = contact
            if kind == "overlap":
                if length <= MIN_OVERLAP_LENGTH:
                    continue
                starts_at_node = _near_shared_node(
                    start, first, second, nodes)
                ends_at_node = _near_shared_node(end, first, second, nodes)
                if starts_at_node and ends_at_node \
                        and length <= 2.0 * ATTACH_RADIUS + INTERSECTION_EPS:
                    continue
                return {
                    "kind": "overlap",
                    "first": first.label,
                    "second": second.label,
                    "point": [point[0], point[1]],
                    "length": length,
                    "message": (
                        f"overlapping strokes: {first.label} and "
                        f"{second.label} share a collinear segment of length "
                        f"{length:.3f} near ({point[0]:.3f}, "
                        f"{point[1]:.3f}); separate or shorten the strokes"),
                }
            if _intended_contact(point, first, second, nodes):
                continue
            return {
                "kind": "crossing",
                "first": first.label,
                "second": second.label,
                "point": [point[0], point[1]],
                "length": 0.0,
                "message": (
                    f"crossing strokes: {first.label} and {second.label} "
                    f"intersect at ({point[0]:.3f}, {point[1]:.3f}) away "
                    f"from a shared node or stroke endpoint; add a junction "
                    f"node or move the stroke"),
            }
    return _containment_finding(first, second, nodes)


def _stroke_overlap_findings(template: dict) -> list[dict]:
    shapes = _stroke_shapes(template)
    bounds = [_shape_bounds(shape) for shape in shapes]
    nodes = template_to_structure(template).nodes
    findings = []
    for first_index in range(len(shapes)):
        for second_index in range(first_index + 1, len(shapes)):
            if not _bounds_overlap(bounds[first_index], bounds[second_index]):
                continue
            finding = _pair_overlap_finding(
                shapes[first_index], shapes[second_index], nodes)
            if finding:
                findings.append(finding)
    return findings


def stroke_overlap_findings(template: dict) -> list[dict]:
    """Public non-blocking overlap analysis for metadata/manifest use."""
    return _stroke_overlap_findings(template)


def canonical_paths(template: dict) -> list[list[tuple[float, float]]]:
    return template_to_structure(template).paths


def stroke_pixel_width(stroke_width_32: float, resolution: int) -> float:
    width = float(stroke_width_32)
    if not math.isfinite(width) or width <= 0.0:
        raise ValueError("stroke_width_32 must be a positive finite number")
    if resolution < 1:
        raise ValueError("resolution must be positive")
    return max(width * resolution / 32.0, 1.0)


def _stroke_margin(width_px: float) -> int:
    return max(2, int(math.ceil(width_px / 2.0)) + 1)


def _segment_distance(x: float, y: float, ax: float, ay: float,
                      bx: float, by: float) -> float:
    vx, vy = bx - ax, by - ay
    wx, wy = x - ax, y - ay
    denominator = vx * vx + vy * vy
    if denominator == 0.0:
        return math.hypot(wx, wy)
    t = max(0.0, min(1.0, (wx * vx + wy * vy) / denominator))
    return math.hypot(x - (ax + t * vx), y - (ay + t * vy))


def render_vector_paths(paths, angle: float, resolution: int,
                        stroke_width_32: float,
                        threshold: float = COVERAGE_THRESHOLD) -> RenderResult:
    width_px = stroke_pixel_width(stroke_width_32, resolution)
    fitted = fit_paths(paths, angle, resolution, _stroke_margin(width_px))
    segments = []
    for stroke in fitted:
        for first, second in zip(stroke, stroke[1:]):
            segments.append((first[0], first[1], second[0], second[1]))
    radius = width_px / 2.0
    coverage = np.zeros((resolution, resolution), dtype=np.float32)
    if segments:
        for y in range(resolution):
            for x in range(resolution):
                distance = min(
                    _segment_distance(x + 0.5, y + 0.5, *segment)
                    for segment in segments)
                coverage[y, x] = max(0.0, min(1.0, radius + 0.5 - distance))
    mask = np.where(coverage >= threshold, 0, 255).astype(np.uint8)
    reference = resolution == 32 and math.isclose(
        float(stroke_width_32), TEMPLATE_STROKE_WIDTH_32,
        rel_tol=0.0, abs_tol=1e-9)
    return RenderResult(mask, coverage, width_px, "B", reference)


def template_metrics(template: dict) -> dict:
    structure = template_to_structure(template)
    xs = [point[0] for stroke in structure.paths for point in stroke]
    ys = [point[1] for stroke in structure.paths for point in stroke]
    return {
        "id": template["id"],
        "name": template["name"],
        "symbol": template["symbol"],
        "split": template["split"],
        "seed": template["seed"],
        "stroke_width_32": template.get(
            "stroke_width_32", TEMPLATE_STROKE_WIDTH_32),
        "generation": _display_generation(template),
        "nodes": len(template["nodes"]),
        "edges": len(template["edges"]),
        "curve_edges": sum(1 for edge in template["edges"]
                           if edge["kind"] == "curve"),
        "primitives": len(template["primitives"]),
        "loops": structure.loops,
        "path_strokes": len(structure.paths),
        "bounds": [min(xs), min(ys), max(xs), max(ys)],
        "span": [max(xs) - min(xs), max(ys) - min(ys)],
        "training_allowed": template["split"] in TRAIN_SPLITS,
    }


def render_template(template: dict, resolution: int = 32,
                    angle: float = 0.0) -> RenderResult:
    return render_vector_paths(
        canonical_paths(template), angle, resolution,
        TEMPLATE_STROKE_WIDTH_32)


def validate_template(data, render_check: bool = True,
                      strict_overlap: bool = False) -> dict:
    report = {
        "valid": False,
        "errors": [],
        "warnings": [],
        "metrics": None,
        "overlap_warnings": [],
        "overlap_pairs": [],
        "overlap_points": [],
        "overlap_count": 0,
        "overlap_strict": bool(strict_overlap),
    }
    try:
        template = normalize_template(data)
    except (TemplateError, TypeError, ValueError) as error:
        report["errors"].append(str(error))
        return report
    report["template"] = template
    try:
        metrics = template_metrics(template)
    except (TemplateError, TypeError, ValueError, KeyError) as error:
        report["errors"].append(f"conversion failed: {error}")
        return report
    try:
        findings = _stroke_overlap_findings(template)
    except (TemplateError, TypeError, ValueError, KeyError) as error:
        findings = []
        report["warnings"].append(f"overlap analysis skipped: {error}")
    messages = [finding["message"] for finding in findings]
    report["overlap_count"] = len(findings)
    report["overlap_pairs"] = [
        {
            "kind": finding["kind"],
            "first": finding["first"],
            "second": finding["second"],
            "point": list(finding["point"]),
            "length": finding["length"],
        }
        for finding in findings
    ]
    report["overlap_points"] = [list(finding["point"]) for finding in findings]
    report["overlap_warnings"] = messages
    if strict_overlap:
        report["errors"].extend(messages)
    else:
        report["warnings"].extend(messages)
    if template["split"] in DIAGNOSTIC_SPLITS:
        report["warnings"].append(
            f"split={template['split']} is diagnostic/holdout/test only; "
            "training corpora may use train/calibration only")
    low_x, low_y, high_x, high_y = metrics["bounds"]
    if low_x < 0.02 or low_y < 0.02 or high_x > 0.98 or high_y > 0.98:
        report["warnings"].append(
            "geometry is within 0.02 of the canvas edge")
    if render_check:
        result = render_template(template, 32)
        components = connected_components(result.mask)
        borders = border_pixels(result.mask)
        metrics["render_32"] = {
            "connected": components == 1,
            "components": components,
            "border_pixels": borders,
            "width_px": result.width_px,
            "method": result.method,
            "reference": result.reference,
        }
        if components != 1:
            report["errors"].append(
                f"32 px render is not one 8-connected component "
                f"(components={components})")
        if borders:
            report["errors"].append(
                f"32 px render touches the canvas border "
                f"(border_pixels={borders})")
    report["metrics"] = metrics
    report["valid"] = not report["errors"]
    return report


def require_valid_template(data, render_check: bool = True,
                           strict_overlap: bool = False) -> dict:
    report = validate_template(
        data, render_check=render_check, strict_overlap=strict_overlap)
    if not report["valid"]:
        raise TemplateError("; ".join(report["errors"]))
    return report["template"]


def load_template(path: Path, render_check: bool = False,
                  strict_overlap: bool = False) -> dict:
    text = reject_raster_file(Path(path))
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise TemplateError(
            f"{Path(path).name!r} is not valid JSON: {error}") from error
    return require_valid_template(
        data, render_check=render_check, strict_overlap=strict_overlap)


def template_json(template: dict) -> str:
    return json.dumps(template, indent=2, ensure_ascii=False) + "\n"


def write_template(path: Path, data, overwrite: bool = False,
                   strict_overlap: bool = False) -> dict:
    path = Path(path)
    if path.suffix.lower() != ".json":
        raise TemplateError("template output must use a .json suffix")
    template = require_valid_template(
        data, render_check=True, strict_overlap=strict_overlap)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not overwrite:
        raise TemplateError(f"refusing to overwrite existing {path}")
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(template_json(template), encoding="utf-8")
    temporary.replace(path)
    return template


def _template_files(value: str) -> list[Path]:
    path = Path(value)
    if path.is_dir():
        return sorted(path.glob("*.json"))
    if path.is_file():
        return [path]
    raise FileNotFoundError(f"template path not found: {value}")


def _cmd_validate(value: str, render_check: bool,
                  strict_overlap: bool = False) -> int:
    files = _template_files(value)
    if not files:
        print(json.dumps({"error": f"no JSON templates found in {value}"}))
        return 1
    reports = []
    failed = False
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
        failed = failed or not report["valid"]
    print(json.dumps({"templates": len(reports), "all_valid": not failed,
                      "reports": reports}, indent=2, ensure_ascii=False))
    return 1 if failed else 0


def _cmd_convert(value: str, strict_overlap: bool = False) -> int:
    files = _template_files(value)
    output = {}
    for path in files:
        template = load_template(
            path, render_check=False, strict_overlap=strict_overlap)
        structure = template_to_structure(template)
        output[template["id"]] = {
            "metrics": template_metrics(template),
            "nodes": [list(point) for point in structure.nodes],
            "edges": [
                {"a": edge.a, "b": edge.b, "kind": edge.kind,
                 "square_bend": edge.square_bend,
                 "c1_rel": edge.c1_rel, "c2_rel": edge.c2_rel}
                for edge in structure.edges
            ],
            "primitives": [
                {"kind": primitive.kind, "anchor": primitive.anchor,
                 "size": primitive.size, "line_end": primitive.line_end}
                for primitive in structure.primitives
            ],
            "paths": [[list(point) for point in stroke]
                      for stroke in structure.paths],
        }
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0


def _cmd_render(value: str, out_dir: Path,
                strict_overlap: bool = False) -> int:
    from PIL import Image

    files = _template_files(value)
    out_dir.mkdir(parents=True, exist_ok=True)
    index = {}
    for path in files:
        template = load_template(
            path, render_check=True, strict_overlap=strict_overlap)
        entry = template_metrics(template)
        for resolution in (32, 128):
            result = render_template(template, resolution)
            target = out_dir / f"{template['id']}_{resolution:03d}.png"
            Image.fromarray(result.mask).save(target)
            entry[f"preview_{resolution}"] = {
                "path": str(target),
                "width": int(result.mask.shape[1]),
                "height": int(result.mask.shape[0]),
                "width_px": result.width_px,
                "method": result.method,
                "reference": result.reference,
            }
        index[template["id"]] = entry
    (out_dir / "index.json").write_text(
        json.dumps(index, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    print(json.dumps({"out": str(out_dir), "templates": len(index)}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", metavar="PATH",
                        help="validate a template JSON file or directory")
    parser.add_argument("--convert", metavar="PATH",
                        help="print canonical Structure/path conversion")
    parser.add_argument("--render", metavar="PATH",
                        help="render 32 px and 128 px previews")
    parser.add_argument("--out", default=str(ROOT / "build/topo_vector_editor/previews"),
                        help="preview output directory for --render")
    parser.add_argument("--no-render-check", action="store_true",
                        help="skip the 32 px connectivity/clipping check")
    parser.add_argument("--strict-overlap", action="store_true",
                        help="treat stroke overlap findings as errors "
                             "(off by default; tests only)")
    args = parser.parse_args()
    try:
        if args.validate:
            return _cmd_validate(
                args.validate, not args.no_render_check,
                strict_overlap=args.strict_overlap)
        if args.convert:
            return _cmd_convert(
                args.convert, strict_overlap=args.strict_overlap)
        if args.render:
            return _cmd_render(
                args.render, Path(args.out),
                strict_overlap=args.strict_overlap)
    except (TemplateError, FileNotFoundError, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
