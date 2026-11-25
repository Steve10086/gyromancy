#!/usr/bin/env python3
"""Generate connected synthetic topology cases at native resolution.

Templates are clean canonical renders. Every case keeps the same graph topology
and primitive set, but resamples the line/endpoint positions and curve
curvature within the approved ranges, then applies a global rotation and is
fitted into the target resolution with a margin. Cases do not change graph
edges or primitive kinds. Rotation is performed before fitting so content is
never clipped. The
manifest `loops` value is abstract graph metadata, not a raster hole count. No
random pixel noise is added. Every template and case must be one 8-connected
component; disconnected renders are rejected, and exact duplicates are rejected
across different structures. Quantization can still produce exact duplicates
within one low-resolution structure; the manifest records the actual rotation.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import math
import random
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "build/topo_synthetic_raster"
RESOLUTIONS = (8, 12, 16, 24, 32, 48)
ROTATIONS = (0, 10, 20, 30, 45, 60)
EDGE_KINDS = ("line", "line", "curve", "square")
CASE_POSITION_JITTER = 0.018
CASE_CURVE_JITTER = 0.12
CASE_RADIAL_JITTER = 0.12
PRIMITIVE_KINDS = ("circle", "square", "line")


@dataclass
class Edge:
    a: int
    b: int
    kind: str
    square_bend: bool = False
    c1_rel: tuple[float, float] | None = None
    c2_rel: tuple[float, float] | None = None


@dataclass
class Primitive:
    kind: str
    anchor: int
    size: float
    line_end: tuple[float, float] | None


@dataclass
class Structure:
    index: int
    nodes: list[tuple[float, float]]
    edges: list[Edge]
    primitives: list[Primitive]
    seed: int
    paths: list[list[tuple[float, float]]]

    @property
    def name(self) -> str:
        return f"s{self.index:03d}"

    @property
    def loops(self) -> int:
        return max(0, len(self.edges) - len(self.nodes) + 1) + sum(
            1 for primitive in self.primitives if primitive.kind in ("circle", "square"))


@dataclass
class Case:
    structure: Structure
    resolution: int
    group: int
    rotation: float
    image: np.ndarray
    path: Path
    width: int
    connected: bool


def make_structure(index: int, rng: random.Random) -> Structure:
    count = rng.randint(4, 7)
    nodes = []
    for _ in range(count):
        for _attempt in range(40):
            point = (rng.uniform(0.15, 0.85), rng.uniform(0.15, 0.85))
            if all(math.dist(point, existing) > 0.16 for existing in nodes):
                nodes.append(point)
                break
        else:
            nodes.append((rng.uniform(0.15, 0.85), rng.uniform(0.15, 0.85)))
    edges = []
    connected = {0}
    remaining = set(range(1, len(nodes)))
    while remaining:
        target = rng.choice(sorted(remaining))
        source = rng.choice(sorted(connected))
        kind = rng.choice(EDGE_KINDS)
        edges.append(Edge(source, target, kind, rng.random() < 0.5))
        connected.add(target)
        remaining.remove(target)
    candidates = [(a, b) for a in range(len(nodes)) for b in range(a + 1, len(nodes))
                  if not any({e.a, e.b} == {a, b} for e in edges)]
    rng.shuffle(candidates)
    for a, b in candidates[:rng.randint(0, min(2, len(candidates)))]:
        kind = rng.choice(EDGE_KINDS)
        edges.append(Edge(a, b, kind, rng.random() < 0.5))
    for edge in edges:
        if edge.kind != "curve":
            continue
        a, b = nodes[edge.a], nodes[edge.b]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = max(0.05, math.hypot(dx, dy))
        nx, ny = -dy / length, dx / length
        edge.c1_rel = (dx / 3 + nx * rng.uniform(-CASE_CURVE_JITTER, CASE_CURVE_JITTER),
                       dy / 3 + ny * rng.uniform(-CASE_CURVE_JITTER, CASE_CURVE_JITTER))
        edge.c2_rel = (2 * dx / 3 + nx * rng.uniform(-CASE_CURVE_JITTER, CASE_CURVE_JITTER),
                       2 * dy / 3 + ny * rng.uniform(-CASE_CURVE_JITTER, CASE_CURVE_JITTER))
    primitives = []
    for _ in range(rng.randint(1, 2)):
        kind = rng.choice(PRIMITIVE_KINDS)
        anchor = rng.randrange(len(nodes))
        size = rng.uniform(0.12, 0.24)
        line_end = None
        if kind == "line":
            angle = rng.uniform(0, math.tau)
            line_end = (min(0.92, max(0.08, nodes[anchor][0] + math.cos(angle) * size * 1.8)),
                        min(0.92, max(0.08, nodes[anchor][1] + math.sin(angle) * size * 1.8)))
        primitives.append(Primitive(kind, anchor, size, line_end))
    path_rng = random.Random(rng.randrange(2**31))
    paths = []
    for edge in edges:
        paths.append(edge_points(edge, nodes[edge.a], nodes[edge.b], path_rng,
                                 deform=False))
    for primitive in primitives:
        paths.extend(primitive_strokes(
            primitive, nodes[primitive.anchor], path_rng, deform=False))
    return Structure(index, nodes, edges, primitives, rng.randrange(2**31), paths)


def rotate(points, angle, center=(0.5, 0.5)):
    radians = math.radians(angle)
    co, si = math.cos(radians), math.sin(radians)
    result = []
    for x, y in points:
        dx, dy = x - center[0], y - center[1]
        result.append((center[0] + dx * co - dy * si,
                       center[1] + dx * si + dy * co))
    return result


def bezier(a, b, c1, c2):
    points = []
    for i in range(40):
        t = i / 39
        u = 1 - t
        points.append((
            u ** 3 * a[0] + 3 * u ** 2 * t * c1[0] + 3 * u * t ** 2 * c2[0] + t ** 3 * b[0],
            u ** 3 * a[1] + 3 * u ** 2 * t * c1[1] + 3 * u * t ** 2 * c2[1] + t ** 3 * b[1],
        ))
    return points


def edge_points(edge: Edge, a, b, rng, deform: bool = False):
    if edge.kind == "line":
        return [a, b]
    if edge.kind == "square":
        # The elbow orientation is canonical per edge. Cases may jitter its
        # elbow position, but must not flip the elbow.
        elbow = (b[0], a[1]) if edge.square_bend else (a[0], b[1])
        return [a, elbow, b]
    c1 = (a[0] + edge.c1_rel[0], a[1] + edge.c1_rel[1])
    c2 = (a[0] + edge.c2_rel[0], a[1] + edge.c2_rel[1])
    if deform:
        c1 = (c1[0] + rng.uniform(-CASE_CURVE_JITTER, CASE_CURVE_JITTER),
              c1[1] + rng.uniform(-CASE_CURVE_JITTER, CASE_CURVE_JITTER))
        c2 = (c2[0] + rng.uniform(-CASE_CURVE_JITTER, CASE_CURVE_JITTER),
              c2[1] + rng.uniform(-CASE_CURVE_JITTER, CASE_CURVE_JITTER))
    return bezier(a, b, c1, c2)


def primitive_strokes(primitive: Primitive, anchor, rng, deform: bool = False):
    if primitive.kind == "line":
        end = primitive.line_end or (anchor[0] + primitive.size, anchor[1])
        if deform:
            end = (end[0] + rng.uniform(-CASE_POSITION_JITTER, CASE_POSITION_JITTER),
                   end[1] + rng.uniform(-CASE_POSITION_JITTER, CASE_POSITION_JITTER))
        return [[anchor, end]]
    if primitive.kind == "circle":
        # The circle's leftmost point is the anchor, so the primitive touches
        # the graph without a post-render bridge.
        center = (anchor[0] + primitive.size, anchor[1])
        phase = rng.uniform(0.0, math.tau) if deform else 0.0
        wobble = rng.uniform(-CASE_RADIAL_JITTER, CASE_RADIAL_JITTER) if deform else 0.0
        points = []
        for i in range(64):
            t = math.tau * i / 63
            radius = primitive.size * (1.0 + wobble * math.sin(3.0 * t + phase))
            points.append((center[0] + math.cos(t) * radius,
                           center[1] + math.sin(t) * radius))
        return [points]
    # A square whose left edge touches the anchor node.
    x0, y0 = anchor
    size = primitive.size
    corners = [(x0, y0), (x0 + size, y0),
               (x0 + size, y0 + size), (x0, y0 + size)]
    if deform:
        corners = [(x + rng.uniform(-CASE_POSITION_JITTER, CASE_POSITION_JITTER),
                    y + rng.uniform(-CASE_POSITION_JITTER, CASE_POSITION_JITTER))
                   for x, y in corners]
    return [corners + [corners[0]]]


def connected_components(array: np.ndarray) -> int:
    foreground = array < 128
    visited = np.zeros(foreground.shape, dtype=bool)
    components = 0
    for y, x in zip(*np.where(foreground)):
        if visited[y, x]:
            continue
        components += 1
        visited[y, x] = True
        queue = deque([(y, x)])
        while queue:
            cy, cx = queue.popleft()
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    ny, nx = cy + dy, cx + dx
                    if 0 <= ny < array.shape[0] and 0 <= nx < array.shape[1] \
                            and foreground[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        queue.append((ny, nx))
    return components

def case_paths(structure: Structure, rng: random.Random):
    """Resample only edge endpoints and curvature for one case."""
    nodes = [(x + rng.uniform(-CASE_POSITION_JITTER, CASE_POSITION_JITTER),
              y + rng.uniform(-CASE_POSITION_JITTER, CASE_POSITION_JITTER))
             for x, y in structure.nodes]
    paths = []
    for edge in structure.edges:
        paths.append(edge_points(edge, nodes[edge.a], nodes[edge.b], rng,
                                 deform=True))
    for primitive in structure.primitives:
        paths.extend(primitive_strokes(
            primitive, nodes[primitive.anchor], rng, deform=True))
    return paths


def fit_paths(paths, angle: float, resolution: int, margin: int = 2):
    """Rotate canonical paths, then fit their full bounds into the canvas."""
    rotated = [rotate(stroke, angle) for stroke in paths]
    xs = [x for stroke in rotated for x, _ in stroke]
    ys = [y for stroke in rotated for _, y in stroke]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max(1e-6, max_x - min_x)
    span_y = max(1e-6, max_y - min_y)
    usable = max(1, resolution - 1 - 2 * margin)
    scale = min(usable / span_x, usable / span_y)
    offset_x = margin + (usable - span_x * scale) / 2.0 - min_x * scale
    offset_y = margin + (usable - span_y * scale) / 2.0 - min_y * scale
    return [[(x * scale + offset_x, y * scale + offset_y) for x, y in stroke]
            for stroke in rotated]


def render(paths, resolution: int, angle: float, crop: bool):
    # Fixed stroke width, not a per-case escalation. The accepted 8px end
    # needs a thicker fixed stroke to keep the case topology connected.
    width = 2
    paths = fit_paths(paths, angle, resolution)
    image = Image.new("L", (resolution, resolution), 255)
    draw = ImageDraw.Draw(image)
    for stroke in paths:
        pixels = [(round(x), round(y)) for x, y in stroke]
        if len(pixels) >= 2:
            draw.line(pixels, fill=0, width=width, joint="curve")
    array = np.asarray(image).copy()
    components = connected_components(array)
    if crop:
        ys, xs = np.where(array < 128)
        if len(xs):
            array = array[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    return array, width, components == 1

def fit_cell(image: np.ndarray, size: int = 92) -> Image.Image:
    source = Image.fromarray(image)
    scale = min((size - 8) / max(1, source.width), (size - 8) / max(1, source.height))
    width = max(1, round(source.width * scale))
    height = max(1, round(source.height * scale))
    source = source.resize((width, height), Image.Resampling.NEAREST)
    cell = Image.new("L", (size, size), 255)
    cell.paste(source, ((size - width) // 2, (size - height) // 2))
    return cell


def contact_sheet(structure: Structure, template: np.ndarray, cases: list[Case],
                  resolutions, groups, rotations, out_dir: Path):
    cell = 92
    label_h = 18
    footer_h = 20
    margin = 10
    width = margin + cell + len(groups) * cell + margin
    height = margin + label_h + len(resolutions) * (cell + label_h) + footer_h + margin
    sheet = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    draw.text((margin, 3), "template", fill="black", font=font)
    draw.text((margin, height - footer_h + 2),
              f"{structure.name} nodes={len(structure.nodes)} edges={len(structure.edges)} "
              f"loops={structure.loops} primitives={','.join(p.kind for p in structure.primitives)}",
              fill="black", font=font)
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
    path = out_dir / f"{structure.name}_contact.png"
    sheet.save(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--structures", type=int, default=6)
    parser.add_argument("--template-size", type=int, default=32)
    parser.add_argument("--groups", type=int, default=6)
    parser.add_argument("--seed", type=int, default=13)
    parser.add_argument("--resolutions", default=",".join(map(str, RESOLUTIONS)))
    parser.add_argument("--rotations", default=",".join(map(str, ROTATIONS)))
    args = parser.parse_args()
    rng = random.Random(args.seed)
    out_dir = Path(args.out)
    if out_dir.exists():
        for path in sorted(out_dir.rglob("*"), reverse=True):
            if path.is_file():
                path.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)
    resolutions = tuple(int(v) for v in args.resolutions.split(",") if v)
    rotations = tuple(int(v) for v in args.rotations.split(",") if v)
    groups = tuple(range(1, args.groups + 1))
    manifest = []
    template_hashes = set()
    case_hashes = {}
    for index in range(args.structures):
        accepted = None
        for _structure_attempt in range(256):
            candidate = make_structure(index, rng)
            template, _, template_connected = render(
                candidate.paths, args.template_size, 0.0, crop=False)
            template_digest = hashlib.sha256(
                template.shape.__repr__().encode("ascii") + template.tobytes()).digest()
            if not template_connected or template_digest in template_hashes:
                continue

            local_cases = []
            valid_structure = True
            for resolution in resolutions:
                for group in groups:
                    placement = None
                    for attempt in range(128):
                        angle = rotations[(group - 1) % len(rotations)] + attempt * 0.25
                        case_paths_for_case = case_paths(
                            candidate, random.Random(
                                candidate.seed ^ (resolution * 131) ^ (group * 977)
                                ^ (attempt * 104729)))
                        case_image, width, connected = render(
                            case_paths_for_case, resolution, angle, crop=True)
                        digest = hashlib.sha256(
                            case_image.shape.__repr__().encode("ascii") + case_image.tobytes()).digest()
                        owner = case_hashes.get(digest)
                        if not connected or (owner is not None and owner != candidate.name):
                            continue
                        placement = (resolution, group, angle, case_image, width, digest)
                        break
                    if placement is None:
                        valid_structure = False
                        break
                    local_cases.append(placement)
                if not valid_structure:
                    break
            if not valid_structure:
                continue
            accepted = (candidate, template, template_digest, local_cases)
            break

        if accepted is None:
            raise RuntimeError(f"could not create a complete connected structure for {index}")
        candidate, template, template_digest, local_cases = accepted
        template_hashes.add(template_digest)
        template_dir = out_dir / "templates"
        template_dir.mkdir(exist_ok=True)
        template_path = template_dir / f"{candidate.name}_template.png"
        Image.fromarray(template).save(template_path)

        cases = []
        for resolution, group, angle, case_image, width, digest in local_cases:
            case_dir = out_dir / "cases"
            case_dir.mkdir(exist_ok=True)
            case_path = case_dir / f"{candidate.name}_{resolution:03d}_g{group:02d}.png"
            Image.fromarray(case_image).save(case_path)
            case_hashes.setdefault(digest, candidate.name)
            case = Case(candidate, resolution, group, angle,
                        case_image, case_path, width, True)
            cases.append(case)
            manifest.append({
                "structure": candidate.name,
                "template": str(template_path.relative_to(out_dir)),
                "template_connected": 1,
                "template_size": args.template_size,
                "resolution": resolution,
                "group": group,
                "rotation": case.rotation,
                "nodes": len(candidate.nodes),
                "edges": len(candidate.edges),
                "edge_kinds": ",".join(edge.kind for edge in candidate.edges),
                "primitives": ",".join(p.kind for p in candidate.primitives),
                "loops": candidate.loops,
                "width": width,
                "position_jitter": CASE_POSITION_JITTER,
                "curve_jitter": CASE_CURVE_JITTER,
                "radial_jitter": CASE_RADIAL_JITTER,
                "connected": 1,
                "size": f"{case_image.shape[1]}x{case_image.shape[0]}",
                "path": str(case_path.relative_to(out_dir)),
            })
        contact_sheet(candidate, template, cases, resolutions, groups, rotations, out_dir)
    with (out_dir / "manifest.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(manifest[0]), delimiter="\t")
        writer.writeheader(); writer.writerows(manifest)
    print("output", out_dir)
    print("structures", args.structures, "cases", len(manifest),
          "resolutions", len(resolutions), "groups", len(groups), "rotations", rotations)


if __name__ == "__main__":
    main()
