#!/usr/bin/env python3
"""Symbolic pretraining templates: a new, parallel template source.

Purpose
-------
The old synthetic graph family (``s``; ``topo_synthetic_generator.make_structure``)
places 4-7 nodes uniformly in [0.15, 0.85]^2, joins them with a random spanning
tree and attaches 1-2 small primitives.  It cannot produce the structural
regime of the hand-made project templates: layout symmetry, axis/diagonal
strokes, large centred frame circles/squares, parallel repeated strokes, long
line-primitive strokes and primitive-only glyphs.

Method: donor-recipe bootstrap
------------------------------
Every round7 manual *train* template (non-validation symbols) is a recipe
donor.  A recipe is the joint tuple (symmetry group, frame primitives and
their sizes, edge count, edge-kind multiset, edge lengths, curve bulges,
line-primitive count and lengths, small circles, coordinate-grid usage,
stroke-direction mix, parallel repetition).  Each donor is used
ceil/floor(COUNT / donors) times in a seeded order.  The *geometry* is always
new: node positions, directions, connectivity and curve sides are sampled at
random under the donor's recipe, then replicated by the donor's symmetry group
and finally scaled uniformly into the canvas.  A rejected candidate is retried
with the same donor, so template filters cannot distort the recipe mix.

Isolation guarantees
--------------------
* Old generators, old structures and every existing corpus are only read.
* Output schema is the schema of
  ``build/topo_synthetic_vector_raster/structures.json`` so the unchanged
  ``topo_bq_sync_pretrain_corpus.generate_structure`` consumes it through its
  existing graph (``s``-prefixed) route.  Names are ``sy000``..``sy199``.
* Recipes come only from manual train templates whose symbol is not a
  validation symbol.  Validation and test templates are read solely by the
  leakage filter, which can only reject candidates.

Acceptance (template level only; the downstream case filter is not touched)
-------------------------------------------------------------------------
1. ``validate_template`` with the editor's non-strict overlap rule;
2. the synchronized corpus template audit (1 px, 32 px render connected and
   not touching the border);
3. structural support caps taken from the manual train maxima;
4. leakage: tolerance F-score to every manual template (train, validation and
   test; 24 rotations x mirror) must stay below the median manual-to-manual
   nearest-neighbour score (other symbols); the same rule removes
   near-duplicates among generated templates.

Everything is deterministic for a given SEED; GENERATION.json records the
recipes, source hashes, rejection counts and the design log.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'build/topo_research/p4/pretrain_length'))
import build_32px_cavity_corpus as old  # noqa: E402  (read-only helpers)
import topo_bq_fast_raster as raster  # noqa: E402
from topo_vector_template import (template_to_structure,  # noqa: E402
                                  validate_template)

MANUAL = ROOT / 'build/topo_vector_calibration_round7/corpus_train/templates.json'
MANUAL_SPLIT = ROOT / 'build/topo_vector_calibration_round7/split.json'
MANUAL_TEST = ROOT / 'build/topo_vector_calibration_round7/templates_test'
OLD_S = ROOT / 'build/topo_synthetic_vector_raster/structures.json'
OUT = ROOT / 'build/topo_vector_calibration_round11/pretrain_templates_symbolic_v1'
SEED = 9127
COUNT = 200
PREFIX = 'sy'
CENTER = (0.5, 0.5)
GRID = (0.0, 0.25, 0.5, 0.75, 1.0)
MARGIN = 0.02
ATTEMPTS_PER_SLOT = 400
BIG_CIRCLE = 0.28
BIG_SQUARE = 0.35
DESIGN_LOG = [
    'v1: independent marginal priors; rejected at data stage (KS key descriptors above critical; '
    'skeleton too short, recipe mix distorted by filters: frames under-represented)',
    'v2: + unconstrained growth with final uniform normalisation, + repetition operator with a '
    'calibrated probability; rejected at data stage (sparser still; same selection effect)',
    'v3: donor-recipe bootstrap with per-donor quotas (no calibrated knobs); repetition, frames, '
    'counts, kinds, lengths and bulges taken jointly from the donor; rejected at data stage '
    '(non-frame donors: half the stroke length, no 90-degree symmetry; tree growth from one seed '
    'cannot form the crossing-stroke compositions of the manual templates)',
    'v4: stroke-composition grammar: the donor graph components (edge chains) and line primitives '
    'are independent strokes; each new stroke passes through a point of an already placed stroke '
    'or frame (crossings/T-junctions); repetition joined by a crossbar through stroke midpoints; '
    'repetition spacing in absolute canvas units; rejected at data stage (symmetric donors '
    'systematically unrealizable under a node cap that is representation dependent -> symmetry '
    'under-represented)',
    'v5: support cap on strokes (edges + line primitives, manual max) instead of nodes; the '
    'repetition crossbar counts as one donor stroke; in symmetric groups single straight strokes '
    'may be placed self-symmetrically (centred on the fixed set) so copies coincide; unrealizable '
    'donor slots are substituted within the same (group, frame) stratum; rejected at data stage '
    '(90-degree symmetry still under-represented: the highest-symmetry donors stayed unrealizable: '
    'crossbar duplicated by the group exceeded the cap; long components laid out as one chain did '
    'not fit the canvas)',
    'v6: donor-relative stroke cap (|generated - donor| <= 2 strokes) replaces the global cap; '
    'chains that exceed the canvas are uniformly scaled to fit before placement; the repetition '
    'crossbar is placed on the group fixed set (motif shifted) so its symmetric copy coincides',
]
P_SELF_SYMMETRIC = 0.5


# --------------------------------------------------------------------------
# Manual templates and their recipes
# --------------------------------------------------------------------------

def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def node_map(template):
    return {n.get('id', i): (float(n['x']), float(n['y']))
            for i, n in enumerate(template['nodes'])}


def layout_symmetries(template, tol=0.03):
    points = np.array([(n['x'], n['y']) for n in template['nodes']], dtype=float)
    if len(points) < 2:
        return frozenset()
    centre = (points.min(0) + points.max(0)) / 2
    q = points - centre
    scale = np.abs(q).max() + 1e-9
    ops = {'mx': q * [-1, 1], 'my': q * [1, -1], 'r180': -q, 'r90': q[:, ::-1] * [-1, 1]}
    found = set()
    for key, moved in ops.items():
        err = np.sqrt(((moved[:, None] - q[None]) ** 2).sum(-1)).min(1).max() / scale
        if err < tol:
            found.add(key)
    return frozenset(found)


def symmetry_group(found):
    if 'r90' in found:
        return 'C4'
    if {'mx', 'my'} <= found:
        return 'D2'
    if 'mx' in found:
        return 'mx'
    if 'my' in found:
        return 'my'
    if 'r180' in found:
        return 'r180'
    return 'none'


def load_manual():
    records = json.loads(MANUAL.read_text(encoding='utf8'))
    split = json.loads(MANUAL_SPLIT.read_text(encoding='utf8'))
    validation = set(split['validation_symbols'])
    train = {k: v['template'] for k, v in records.items()
             if v['template']['symbol'] not in validation}
    val = {k: v['template'] for k, v in records.items()
           if v['template']['symbol'] in validation}
    test = {}
    for path in sorted(MANUAL_TEST.glob('*.json')):
        data = json.loads(path.read_text(encoding='utf8'))
        test[path.stem] = data.get('template', data)
    return train, val, test


def line_strokes(template):
    nodes = node_map(template)
    out = [(nodes[e['a']], nodes[e['b']]) for e in template['edges'] if e['kind'] == 'line']
    out += [(nodes[q['anchor']], tuple(q['line_end'])) for q in template['primitives']
            if q['kind'] == 'line' and q.get('line_end') is not None]
    return out


def template_extent(template):
    pts = list(node_map(template).values())
    pts += [tuple(q['line_end']) for q in template['primitives'] if q.get('line_end') is not None]
    arr = np.array(pts, dtype=float)
    return float(max(np.ptp(arr[:, 0]), np.ptp(arr[:, 1]), 1e-6))


def parallel_repetition(template):
    """Largest set of parallel (<4 deg), similar-length (<25 %), laterally offset line strokes,
    plus the lateral spacings (canvas units) within that set."""
    strokes = line_strokes(template)
    extent = template_extent(template)
    best, spacings = 1, []
    for i, (a, b) in enumerate(strokes):
        th = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180
        length = math.dist(a, b)
        d = np.array(b) - np.array(a)
        n = np.array([-d[1], d[0]]) / max(np.linalg.norm(d), 1e-9)
        members, local = 1, []
        for j, (p, q) in enumerate(strokes):
            if j == i:
                continue
            th2 = math.degrees(math.atan2(q[1] - p[1], q[0] - p[0])) % 180
            dth = min(abs(th - th2), 180 - abs(th - th2))
            if dth < 4 and abs(length - math.dist(p, q)) < 0.25 * max(length, math.dist(p, q)):
                lateral = abs(float(np.dot(np.array(p) - np.array(a), n)))
                if lateral > 0.05:
                    members += 1
                    local.append(lateral)
        if members > best:
            best, spacings = members, local
    return best, spacings


def line_direction_class(a, b):
    angle = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 90
    if angle < 3 or angle > 87:
        return 'axis'
    if abs(angle - 45) < 3:
        return 'diagonal'
    return 'free'


def donor_recipe(name, t):
    nodes = node_map(t)
    group = symmetry_group(layout_symmetries(t))
    recipe = {'donor': name, 'group': group, 'frames': [], 'edge_kinds': [], 'edge_lengths': [],
              'curve_bulge': [], 'lineprim_lengths': [], 'small_circles': [],
              'line_dir': Counter(), 'n_edges': len(t['edges'])}
    for q in t['primitives']:
        if q['kind'] == 'circle' and q['size'] >= BIG_CIRCLE:
            recipe['frames'].append(('circle', float(q['size'])))
        elif q['kind'] == 'square' and q['size'] >= BIG_SQUARE:
            recipe['frames'].append(('square', float(q['size'])))
        elif q['kind'] in ('circle', 'square'):
            recipe['small_circles'].append(float(q['size']))
        elif q['kind'] == 'line' and q.get('line_end') is not None:
            a = nodes[q['anchor']]
            recipe['lineprim_lengths'].append(math.dist(a, q['line_end']))
            recipe['line_dir'][line_direction_class(a, q['line_end'])] += 1
    recipe['n_lineprims'] = len(recipe['lineprim_lengths'])
    for e in t['edges']:
        a, b = np.array(nodes[e['a']]), np.array(nodes[e['b']])
        length = float(np.linalg.norm(b - a))
        recipe['edge_kinds'].append(e['kind'])
        recipe['edge_lengths'].append(length)
        if e['kind'] == 'line':
            recipe['line_dir'][line_direction_class(a, b)] += 1
        if e['kind'] == 'curve' and length > 1e-9:
            d = (b - a) / length
            n = np.array([-d[1], d[0]])
            off = max(abs(np.dot(np.array(e['c1']) - a, n)), abs(np.dot(np.array(e['c2']) - a, n)))
            recipe['curve_bulge'].append(float(off / length))
    # Independent strokes: connected components of the donor edge graph
    # (each a chain of edges) plus every line primitive.
    parent = {k: k for k in nodes}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for e in t['edges']:
        parent[find(e['a'])] = find(e['b'])
    components = {}
    for e in t['edges']:
        a, b = np.array(nodes[e['a']]), np.array(nodes[e['b']])
        components.setdefault(find(e['a']), []).append((e['kind'], float(np.linalg.norm(b - a))))
    recipe['strokes'] = [{'type': 'chain', 'edges': edges} for _, edges in sorted(components.items(), key=lambda kv: str(kv[0]))]
    recipe['strokes'] += [{'type': 'lineprim', 'edges': [('line', length)]} for length in recipe['lineprim_lengths']]
    coords = [v for p in nodes.values() for v in p]
    recipe['p_grid'] = sum(min(abs(v - g) for g in GRID) < 0.01 for v in coords) / max(len(coords), 1)
    count, spacings = parallel_repetition(t)
    # Parallel strokes already explained by a mirror group are produced by
    # the group itself; only otherwise is the repetition operator used.
    recipe['repeat'] = min(3, count) if count >= 2 and group in ('none', 'r180') else 1
    recipe['repeat_spacing'] = min(spacings) if spacings else None
    return recipe


def estimate_priors(train):
    """Donor recipes plus pooled fallbacks (used only where a donor lacks a value)."""
    recipes = [donor_recipe(k, t) for k, t in sorted(train.items())]
    pooled = {'edge_lengths': [], 'curve_bulge': [], 'lineprim_lengths': [], 'repeat_spacing': [],
              'line_dir': Counter()}
    for r in recipes:
        pooled['edge_lengths'] += r['edge_lengths']
        pooled['curve_bulge'] += r['curve_bulge']
        pooled['lineprim_lengths'] += r['lineprim_lengths']
        pooled['line_dir'].update(r['line_dir'])
        if r['repeat_spacing'] is not None:
            pooled['repeat_spacing'].append(r['repeat_spacing'])
    templates = list(train.values())
    caps = {'stroke_rule': '|generated edges+line primitives - donor edges+line primitives| <= 2',
            'max_primitives': max(len(t['primitives']) for t in templates),
            'max_nodes': 64}  # schema limit; node count is representation dependent
    return {'recipes': recipes, 'pooled': pooled, 'caps': caps}


def serializable(value):
    if isinstance(value, Counter):
        return dict(sorted(value.items()))
    if isinstance(value, dict):
        return {k: serializable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [serializable(v) for v in value]
    if isinstance(value, float):
        return round(value, 6)
    return value


# --------------------------------------------------------------------------
# Symmetry operations about the canvas centre
# --------------------------------------------------------------------------

GROUP_OPS = {
    'none': ('I',), 'mx': ('I', 'MX'), 'my': ('I', 'MY'), 'r180': ('I', 'R180'),
    'D2': ('I', 'MX', 'MY', 'R180'), 'C4': ('I', 'R90', 'R180', 'R270'),
}
LINEAR = {
    'I': ((1, 0), (0, 1)), 'MX': ((-1, 0), (0, 1)), 'MY': ((1, 0), (0, -1)),
    'R180': ((-1, 0), (0, -1)), 'R90': ((0, -1), (1, 0)), 'R270': ((0, 1), (-1, 0)),
}


def apply_linear(op, v):
    (a, b), (c, d) = LINEAR[op]
    return (a * v[0] + b * v[1], c * v[0] + d * v[1])


def apply_point(op, p):
    x, y = apply_linear(op, (p[0] - CENTER[0], p[1] - CENTER[1]))
    return (x + CENTER[0], y + CENTER[1])


# --------------------------------------------------------------------------
# Geometry sampling under a donor recipe
# --------------------------------------------------------------------------

def pick(rng, values, fallback):
    return rng.choice(values) if values else rng.choice(fallback)


def coordinate(rng, p_grid, low=0.0, high=1.0):
    if rng.random() < p_grid:
        options = [g for g in GRID if low - 1e-9 <= g <= high + 1e-9]
        if options:
            return rng.choice(options)
    return rng.uniform(low, high)


def direction(rng, mix):
    total = sum(mix.values())
    u = rng.random() * total
    if u < mix.get('axis', 0):
        angle = rng.choice((0, 90, 180, 270))
    elif u < mix.get('axis', 0) + mix.get('diagonal', 0):
        angle = rng.choice((45, 135, 225, 315))
    else:
        angle = rng.uniform(0, 360)
    return math.cos(math.radians(angle)), math.sin(math.radians(angle))


def inside(p, frame):
    if not (-0.5 <= p[0] <= 1.5 and -0.5 <= p[1] <= 1.5):
        return False
    if frame and frame[0] == 'circle':
        return math.dist(p, CENTER) <= frame[1] + 1e-9
    if frame and frame[0] == 'square':
        half = frame[1] / 2
        return abs(p[0] - CENTER[0]) <= half + 1e-9 and abs(p[1] - CENTER[1]) <= half + 1e-9
    return True


def frame_point(rng, frame):
    if frame[0] == 'circle':
        theta = math.radians(rng.choice((0, 45, 90, 135, 180, 225, 270, 315))
                             if rng.random() < 0.5 else rng.uniform(0, 360))
        return (CENTER[0] + frame[1] * math.cos(theta), CENTER[1] + frame[1] * math.sin(theta))
    half = frame[1] / 2
    t = rng.choice(GRID) if rng.random() < 0.5 else rng.uniform(0.0, 1.0)
    v = -half + 2 * half * t
    return [(CENTER[0] + v, CENTER[1] - half), (CENTER[0] + half, CENTER[1] + v),
            (CENTER[0] + v, CENTER[1] + half), (CENTER[0] - half, CENTER[1] + v)][rng.randrange(4)]


def seed_point(rng, group, p_grid, frame):
    """A point on the fixed set of the group, so orbit copies stay connected."""
    if group in ('r180', 'D2', 'C4') and rng.random() < 0.5:
        return CENTER
    if group in ('mx', 'D2') and rng.random() < 0.7:
        return (0.5, coordinate(rng, p_grid, 0.05, 0.95))
    if group == 'my' and rng.random() < 0.7:
        return (coordinate(rng, p_grid, 0.05, 0.95), 0.5)
    for _ in range(100):
        p = (coordinate(rng, p_grid), coordinate(rng, p_grid))
        if inside(p, frame):
            return p
    return CENTER


def point_on(polyline, t):
    """Point at arc-length fraction t along a polyline."""
    lengths = [math.dist(a, b) for a, b in zip(polyline, polyline[1:])]
    total = sum(lengths)
    if total <= 0:
        return polyline[0]
    target = t * total
    for (a, b), length in zip(zip(polyline, polyline[1:]), lengths):
        if target <= length or length == lengths[-1]:
            f = 0.0 if length == 0 else min(1.0, target / length)
            return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
        target -= length
    return polyline[-1]


def curve_controls(rng, a, b, bulge_fraction):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = max(1e-6, math.hypot(dx, dy))
    nx, ny = -dy / length, dx / length
    bulge = bulge_fraction * length
    s1 = rng.choice((-1, 1))
    s2 = s1 if rng.random() < 0.7 else -s1
    return ((dx / 3 + nx * s1 * bulge, dy / 3 + ny * s1 * bulge),
            (2 * dx / 3 + nx * s2 * bulge, 2 * dy / 3 + ny * s2 * bulge))


def edge_polyline(a, b, kind, c1, c2):
    if kind == 'square':
        return [a, (a[0], b[1]), b]
    if kind == 'curve':
        p1 = (a[0] + c1[0], a[1] + c1[1])
        p2 = (a[0] + c2[0], a[1] + c2[1])
        return [((1 - t) ** 3 * a[0] + 3 * (1 - t) ** 2 * t * p1[0] + 3 * (1 - t) * t ** 2 * p2[0] + t ** 3 * b[0],
                 (1 - t) ** 3 * a[1] + 3 * (1 - t) ** 2 * t * p1[1] + 3 * (1 - t) * t ** 2 * p2[1] + t ** 3 * b[1])
                for t in np.linspace(0, 1, 16)]
    return [a, b]


def frame_polyline(frame):
    if frame[0] == 'circle':
        return [(CENTER[0] + frame[1] * math.cos(t), CENTER[1] + frame[1] * math.sin(t))
                for t in np.linspace(0, 2 * math.pi, 64)]
    h = frame[1] / 2
    c = [(CENTER[0] - h, CENTER[1] - h), (CENTER[0] + h, CENTER[1] - h),
         (CENTER[0] + h, CENTER[1] + h), (CENTER[0] - h, CENTER[1] + h)]
    return c + [c[0]]


def in_canvas(p):
    return 0.0 <= p[0] <= 1.0 and 0.0 <= p[1] <= 1.0


def sample_candidate(rng, recipe, pooled):
    group = recipe['group']
    ops = GROUP_OPS[group]
    order = len(ops)
    frames = list(recipe['frames'])
    frame = max(frames, key=lambda f: f[1]) if frames else None
    repeat = recipe['repeat']
    mix = recipe['line_dir'] if sum(recipe['line_dir'].values()) else pooled['line_dir']
    p_grid = recipe['p_grid']

    specs = recipe['strokes']
    if specs:
        count = max(1, round((len(specs) - (1 if repeat > 1 else 0)) / (order * repeat)))
        chosen = rng.sample(specs, count) if count <= len(specs) else [rng.choice(specs) for _ in range(count)]
    else:
        chosen = []
    domain_small = math.ceil(len(recipe['small_circles']) / order) if recipe['small_circles'] else 0

    nodes, edges, primitives, smalls = [], [], [], []
    placed = [frame_polyline(f) for f in frames]
    anchors_for_small = []
    link = None  # node on a stroke midpoint used to join repeated copies
    for spec in chosen:
        for _attempt in range(80):
            # relative chain geometry starting at the origin
            points = [(0.0, 0.0)]
            geometry = []
            for kind, length in spec['edges']:
                if spec['type'] == 'chain':
                    length = pick(rng, recipe['edge_lengths'], pooled['edge_lengths']) if rng.random() < 0.5 else length
                dx, dy = direction(rng, mix)
                a = points[-1]
                b = (a[0] + dx * length, a[1] + dy * length)
                c1 = c2 = None
                if kind == 'curve':
                    c1, c2 = curve_controls(rng, a, b, pick(rng, recipe['curve_bulge'], pooled['curve_bulge']))
                geometry.append((kind, c1, c2))
                points.append(b)
            polyline = []
            for (kind, c1, c2), a, b in zip(geometry, points, points[1:]):
                polyline.extend(edge_polyline(a, b, kind, c1, c2)[(1 if polyline else 0):])
            span = max(max(p[0] for p in polyline) - min(p[0] for p in polyline),
                       max(p[1] for p in polyline) - min(p[1] for p in polyline))
            if span > 0.95:
                # uniform scaling keeps the stroke's own proportions
                f = 0.95 / span
                points = [(x * f, y * f) for x, y in points]
                polyline = [(x * f, y * f) for x, y in polyline]
                geometry = [(k, (c1[0] * f, c1[1] * f) if c1 else None, (c2[0] * f, c2[1] * f) if c2 else None)
                            for k, c1, c2 in geometry]
            if (group != 'none' and len(spec['edges']) == 1 and spec['edges'][0][0] == 'line'
                    and rng.random() < P_SELF_SYMMETRIC):
                # Centre a straight stroke on the group's fixed set with an
                # invariant direction, so its image under the group coincides.
                length = points[1][0] ** 2 + points[1][1] ** 2
                length = math.sqrt(length)
                if group in ('mx', 'D2'):
                    centre = CENTER if group == 'D2' else (0.5, coordinate(rng, p_grid, 0.1, 0.9))
                    u = rng.choice(((1.0, 0.0), (0.0, 1.0)))
                elif group == 'my':
                    centre = (coordinate(rng, p_grid, 0.1, 0.9), 0.5)
                    u = rng.choice(((1.0, 0.0), (0.0, 1.0)))
                else:  # r180 any direction through the centre; C4 cannot fix a segment, use r180 rule
                    centre = CENTER
                    u = direction(rng, mix)
                a = (centre[0] - u[0] * length / 2, centre[1] - u[1] * length / 2)
                b = (centre[0] + u[0] * length / 2, centre[1] + u[1] * length / 2)
                moved, moved_line = [a, b], [a, b]
                geometry = [('line', None, None)]
                if all(in_canvas(p) for p in moved_line):
                    break
                continue
            # pass-through point: on a placed stroke (crossing / touching) or a free anchor
            if placed:
                target = point_on(rng.choice(placed), rng.random())
            else:
                target = (coordinate(rng, p_grid), coordinate(rng, p_grid))
            here = point_on(polyline, rng.choice((0.0, 1.0)) if rng.random() < 0.3 else rng.random())
            shift = (target[0] - here[0], target[1] - here[1])
            moved = [(x + shift[0], y + shift[1]) for x, y in points]
            moved_line = [(x + shift[0], y + shift[1]) for x, y in polyline]
            if all(in_canvas(p) for p in moved_line) and math.dist(moved[0], moved[-1]) > 0.05:
                break
        else:
            raise ValueError('stroke does not fit the canvas')
        base = len(nodes)
        nodes.extend(moved[:1] if spec['type'] == 'lineprim' else moved)
        if spec['type'] == 'lineprim':
            primitives.append({'kind': 'line', 'anchor': base, 'size': 0.12, 'line_end': moved[1]})
        else:
            for i, (kind, c1, c2) in enumerate(geometry):
                edges.append({'a': base + i, 'b': base + i + 1, 'kind': kind, 'square_bend': False,
                              'c1_rel': c1, 'c2_rel': c2})
        placed.append(moved_line)
        anchors_for_small.extend(range(base, len(nodes)))
        if link is None:
            mid = point_on(moved_line, 0.5)
            nodes.append(mid)
            link = len(nodes) - 1
    for size in (rng.sample(recipe['small_circles'], domain_small) if domain_small else []):
        if anchors_for_small:
            smalls.append({'kind': 'circle', 'anchor': rng.choice(anchors_for_small), 'size': size, 'line_end': None})
        else:
            nodes.append((coordinate(rng, p_grid, 0.2, 0.8), coordinate(rng, p_grid, 0.2, 0.8)))
            smalls.append({'kind': 'circle', 'anchor': len(nodes) - 1, 'size': size, 'line_end': None})

    # ---- translational repetition (parallel copies joined by a crossbar) ---
    if repeat > 1 and nodes and link is not None and group != 'none':
        lx, ly = nodes[link]
        if group == 'mx':
            dx, dy = 0.5 - lx, 0.0
        elif group == 'my':
            dx, dy = 0.0, 0.5 - ly
        else:  # r180, D2, C4: the crossbar's centre must be the group centre
            dx, dy = CENTER[0] - lx, CENTER[1] - ly
        nodes = [(x + dx, y + dy) for x, y in nodes]
        primitives = [{**q, 'line_end': (q['line_end'][0] + dx, q['line_end'][1] + dy)} for q in primitives]
    if repeat > 1 and nodes:
        if group in ('mx', 'D2'):
            axis = (0.0, 1.0)
        elif group == 'my':
            axis = (1.0, 0.0)
        else:
            axis = direction(rng, mix)
        spacing = recipe['repeat_spacing'] or rng.choice(pooled['repeat_spacing'])
        offsets = [((j - (repeat - 1) / 2) * spacing * axis[0], (j - (repeat - 1) / 2) * spacing * axis[1])
                   for j in range(repeat)]
        base_nodes, base_edges, base_prims, base_smalls = nodes, edges, primitives, smalls
        nodes, edges, primitives, smalls, copies = [], [], [], [], []
        for ox, oy in offsets:
            shift = len(nodes)
            nodes.extend((x + ox, y + oy) for x, y in base_nodes)
            edges.extend({**e, 'a': e['a'] + shift, 'b': e['b'] + shift} for e in base_edges)
            primitives.extend({**q, 'anchor': q['anchor'] + shift,
                               'line_end': (q['line_end'][0] + ox, q['line_end'][1] + oy)} for q in base_prims)
            smalls.extend({**q, 'anchor': q['anchor'] + shift} for q in base_smalls)
            copies.append(shift)
        if link is not None:
            edges.append({'a': copies[0] + link, 'b': copies[-1] + link, 'kind': 'line', 'square_bend': False,
                          'c1_rel': None, 'c2_rel': None})

    # ---- replicate the fundamental motif under the group -------------------
    out_nodes = []

    def node_id(p):
        for i, q in enumerate(out_nodes):
            if math.dist(p, q) < 1e-6:
                return i
        out_nodes.append(p)
        return len(out_nodes) - 1

    out_edges, out_prims = [], []
    for op in ops:
        mapped = [node_id(apply_point(op, p)) for p in nodes]
        for e in edges:
            a, b = mapped[e['a']], mapped[e['b']]
            if a == b or any({x['a'], x['b']} == {a, b} for x in out_edges):
                continue
            row = {'a': a, 'b': b, 'kind': e['kind'], 'square_bend': False, 'c1_rel': None, 'c2_rel': None}
            if e['kind'] == 'curve':
                row['c1_rel'] = apply_linear(op, e['c1_rel'])
                row['c2_rel'] = apply_linear(op, e['c2_rel'])
            if e['kind'] == 'square':
                pa, pb = nodes[e['a']], nodes[e['b']]
                elbow = (pb[0], pa[1]) if e['square_bend'] else (pa[0], pb[1])
                image = apply_point(op, elbow)
                qa, qb = out_nodes[a], out_nodes[b]
                row['square_bend'] = math.dist(image, (qb[0], qa[1])) < 1e-6
            out_edges.append(row)
        for q in primitives:
            end = apply_point(op, q['line_end'])
            row = {'kind': 'line', 'anchor': mapped[q['anchor']], 'size': 0.12, 'line_end': end}
            if not any(r['kind'] == 'line' and r['anchor'] == row['anchor'] and math.dist(r['line_end'], end) < 1e-6
                       for r in out_prims):
                out_prims.append(row)
        for q in smalls:
            anchor = nodes[q['anchor']]
            centre = apply_point(op, (anchor[0] + q['size'], anchor[1]))
            left = node_id((centre[0] - q['size'], centre[1]))
            if not any(r['kind'] == 'circle' and r['anchor'] == left and r['size'] == q['size'] for r in out_prims):
                out_prims.append({'kind': 'circle', 'anchor': left, 'size': q['size'], 'line_end': None})
    for kind, size in frames:
        if kind == 'circle':
            anchor = node_id((CENTER[0] - size, CENTER[1]))
        else:
            anchor = node_id((CENTER[0] - size / 2, CENTER[1] - size / 2))
        out_prims.append({'kind': kind, 'anchor': anchor, 'size': size, 'line_end': None})
    return normalise(out_nodes, out_edges, out_prims)


def normalise(nodes, edges, prims):
    """Uniform scale + translation of the whole template into [MARGIN, 1-MARGIN]^2.

    A similarity transform preserves every symmetry and every length ratio;
    curve control offsets and primitive sizes scale with the geometry.
    """
    xs, ys = [p[0] for p in nodes], [p[1] for p in nodes]
    for e in edges:
        if e['kind'] == 'curve':
            a = nodes[e['a']]
            for c in (e['c1_rel'], e['c2_rel']):
                xs.append(a[0] + c[0])
                ys.append(a[1] + c[1])
    for q in prims:
        a = nodes[q['anchor']]
        if q['kind'] == 'line':
            xs.append(q['line_end'][0])
            ys.append(q['line_end'][1])
        elif q['kind'] == 'circle':
            xs += [a[0], a[0] + 2 * q['size']]
            ys += [a[1] - q['size'], a[1] + q['size']]
        else:
            xs += [a[0], a[0] + q['size']]
            ys += [a[1], a[1] + q['size']]
    lo_x, hi_x, lo_y, hi_y = min(xs), max(xs), min(ys), max(ys)
    span = max(hi_x - lo_x, hi_y - lo_y, 1e-6)
    scale = (1.0 - 2 * MARGIN) / span
    cx, cy = (lo_x + hi_x) / 2, (lo_y + hi_y) / 2

    def move(p):
        return (0.5 + (p[0] - cx) * scale, 0.5 + (p[1] - cy) * scale)

    new_edges = []
    for e in edges:
        row = dict(e)
        if e['kind'] == 'curve':
            row['c1_rel'] = (e['c1_rel'][0] * scale, e['c1_rel'][1] * scale)
            row['c2_rel'] = (e['c2_rel'][0] * scale, e['c2_rel'][1] * scale)
        new_edges.append(row)
    new_prims = []
    for q in prims:
        row = dict(q)
        if q['kind'] == 'line':
            row['line_end'] = move(q['line_end'])
        else:
            row['size'] = q['size'] * scale
        new_prims.append(row)
    return [move(p) for p in nodes], new_edges, new_prims


# --------------------------------------------------------------------------
# Schema conversion (old ``s`` family schema) and template checks
# --------------------------------------------------------------------------

def r6(v):
    return round(float(v), 6)


def to_structure(index, seed, nodes, edges, prims):
    data = {'index': index, 'name': f'{PREFIX}{index:03d}', 'seed': seed,
            'nodes': [[r6(x), r6(y)] for x, y in nodes],
            'edges': [{'a': e['a'], 'b': e['b'], 'kind': e['kind'], 'square_bend': bool(e['square_bend']),
                       'c1_rel': [r6(v) for v in e['c1_rel']] if e['c1_rel'] is not None else None,
                       'c2_rel': [r6(v) for v in e['c2_rel']] if e['c2_rel'] is not None else None}
                      for e in edges],
            'primitives': [{'kind': p['kind'], 'anchor': p['anchor'], 'size': r6(p['size']),
                            'line_end': [r6(v) for v in p['line_end']] if p['line_end'] is not None else None}
                           for p in prims]}
    template = old.old_template(data)
    data['paths'] = [[[float(x), float(y)] for x, y in stroke]
                     for stroke in template_to_structure(template).paths]
    data['loops'] = max(0, len(data['edges']) - len(data['nodes']) + 1) + sum(
        1 for p in data['primitives'] if p['kind'] in ('circle', 'square'))
    return data, template


def template_mask(paths, angle=0.0):
    return raster.render(paths, angle, 32, 1.0)


def resize32_aspect(mask01):
    """Same arithmetic as topo_pm45_aspect_preserved.resize32_aspect."""
    ys, xs = np.where(mask01 > 0)
    crop = mask01[ys.min():ys.max() + 1, xs.min():xs.max() + 1].astype(np.uint8)
    h, w = crop.shape
    scale = 32.0 / max(h, w)
    tw = max(1, min(32, int(w * scale + 0.5)))
    th = max(1, min(32, int(h * scale + 0.5)))
    if (w, h) != (tw, th):
        method = Image.Resampling.BOX if scale < 1.0 else Image.Resampling.BICUBIC
        crop = (np.asarray(Image.fromarray(crop * 255).resize((tw, th), method)) > 127).astype(np.uint8)
    frame = np.zeros((32, 32), dtype=np.uint8)
    top, left = (32 - crop.shape[0]) // 2, (32 - crop.shape[1]) // 2
    frame[top:top + crop.shape[0], left:left + crop.shape[1]] = crop
    return frame


def normalized_mask(paths, angle=0.0, mirror=False):
    if mirror:
        paths = [[(1.0 - x, y) for x, y in stroke] for stroke in paths]
    image, _ = template_mask(paths, angle)
    return resize32_aspect((image < 128).astype(np.uint8))


class LeakageIndex:
    """Tolerance F-score (1 px) against rotated/mirrored references."""

    ANGLES = tuple(range(0, 360, 15))

    def __init__(self):
        self.masks, self.distances, self.owners = [], [], []

    def add(self, owner, paths, variants=True):
        configs = [(a, m) for m in (False, True) for a in self.ANGLES] if variants else [(0.0, False)]
        for angle, mirror in configs:
            mask = normalized_mask(paths, angle, mirror).astype(bool)
            self.masks.append(mask)
            self.distances.append(ndimage.distance_transform_edt(~mask))
            self.owners.append(owner)

    def freeze(self):
        self.mask_array = np.stack(self.masks)
        self.dist_array = np.stack(self.distances)
        self.ink = self.mask_array.sum((1, 2))

    def scores(self, mask):
        mask = mask.astype(bool)
        own = ndimage.distance_transform_edt(~mask)
        precision = (self.dist_array[:, mask] <= 1.0).mean(1)
        recall = ((own[None] <= 1.0) & self.mask_array).sum((1, 2)) / np.maximum(self.ink, 1)
        f = 2 * precision * recall / np.maximum(precision + recall, 1e-9)
        best = {}
        for owner, value in zip(self.owners, f):
            best[owner] = max(best.get(owner, 0.0), float(value))
        return best


def manual_paths(template):
    return template_to_structure(template).paths


def leakage_threshold(train, val, test):
    """Median nearest-neighbour score between manual templates of different symbols."""
    everything = {**train, **val, **test}
    index = LeakageIndex()
    for key, t in everything.items():
        index.add(key, manual_paths(t))
    index.freeze()
    symbol = {k: t['symbol'] for k, t in everything.items()}
    nearest = {}
    for key, t in everything.items():
        scores = index.scores(normalized_mask(manual_paths(t)))
        nearest[key] = max(v for other, v in scores.items() if symbol[other] != symbol[key])
    return float(np.median(list(nearest.values()))), index, {k: round(v, 4) for k, v in sorted(nearest.items())}


# --------------------------------------------------------------------------
# Driver
# --------------------------------------------------------------------------

def donor_schedule(recipes, count, rng):
    order = []
    while len(order) < count:
        block = list(range(len(recipes)))
        rng.shuffle(block)
        order.extend(block)
    return order[:count]


def generate(count=COUNT, seed=SEED, out=OUT, write=True):
    started = time.monotonic()
    train, val, test = load_manual()
    priors = estimate_priors(train)
    recipes, pooled, caps = priors['recipes'], priors['pooled'], priors['caps']
    threshold, manual_index, manual_nn = leakage_threshold(train, val, test)
    rng = random.Random(seed)
    schedule = donor_schedule(recipes, count, rng)
    accepted, per_template = [], {}
    accepted_index = LeakageIndex()
    reasons, unrealizable, substitutes = Counter(), [], []
    attempts = 0
    slot = 0
    while len(accepted) < count:
        recipe = recipes[schedule[slot]]
        done = False
        for _ in range(ATTEMPTS_PER_SLOT):
            attempts += 1
            candidate_seed = rng.randrange(2 ** 31)
            local = random.Random(candidate_seed)
            try:
                nodes, edges, prims = sample_candidate(local, recipe, pooled)
            except ValueError as error:
                reasons[f'sampling:{error}'] += 1
                continue
            lines = sum(1 for p in prims if p['kind'] == 'line')
            donor_strokes = recipe['n_edges'] + recipe['n_lineprims']
            if (abs(len(edges) + lines - donor_strokes) > 2 or len(nodes) > caps['max_nodes']
                    or len(prims) > caps['max_primitives']):
                reasons['outside_manual_support'] += 1
                continue
            index = len(accepted)
            data, template = to_structure(index, candidate_seed, nodes, edges, prims)
            report = validate_template(template, render_check=True, strict_overlap=False)
            if not report['valid']:
                reasons['validate_template'] += 1
                continue
            _, meta = template_mask(data['paths'])
            if not meta['connected'] or meta['border_pixels']:
                reasons['sync_template_audit'] += 1
                continue
            mask = normalized_mask(data['paths'])
            nearest = max(manual_index.scores(mask).items(), key=lambda kv: kv[1])
            if nearest[1] >= threshold:
                reasons['leakage_manual'] += 1
                continue
            if accepted:
                accepted_index.freeze()
                if max(accepted_index.scores(mask).values()) >= threshold:
                    reasons['duplicate_generated'] += 1
                    continue
            accepted_index.add(data['name'], data['paths'])
            accepted.append(data)
            per_template[data['name']] = {'donor': recipe['donor'], 'group': recipe['group'],
                                          'frames': [f[0] for f in recipe['frames']], 'repeat': recipe['repeat'],
                                          'nearest_manual': nearest[0], 'nearest_score': round(nearest[1], 4),
                                          'overlap_count': report['overlap_count']}
            done = True
            break
        if not done:
            unrealizable.append(recipe['donor'])
            # Keep the population size and the recipe mix: substitute a donor
            # of the same (group, has-frame) stratum that has not failed.
            stratum = (recipe['group'], bool(recipe['frames']))
            failed = set(unrealizable)
            same = [i for i, r in enumerate(recipes)
                    if (r['group'], bool(r['frames'])) == stratum and r['donor'] not in failed]
            substitutes.append({'failed': recipe['donor'], 'stratum': list(stratum),
                                'substitute': recipes[rng.choice(same)]['donor'] if same else None})
            schedule.append(recipes.index(next(r for r in recipes if r['donor'] == substitutes[-1]['substitute']))
                            if same else schedule[(slot + 1) % len(schedule)])
        slot += 1
        if len(accepted) < count and slot >= len(schedule):
            raise RuntimeError('donor schedule exhausted')
    structures = {d['name']: d for d in accepted}
    payload = json.dumps(structures, indent=1)
    donors_used = Counter(v['donor'] for v in per_template.values())
    generation = {
        'generator': 'topo_pretrain_symbolic_templates.py', 'method': 'donor-recipe bootstrap',
        'design_log': DESIGN_LOG, 'seed': seed, 'count': count, 'prefix': PREFIX,
        'schema': 'identical to build/topo_synthetic_vector_raster/structures.json',
        'sources_sha256': {'manual_templates': sha256(MANUAL), 'manual_split': sha256(MANUAL_SPLIT),
                           'manual_test': {p.name: sha256(p) for p in sorted(MANUAL_TEST.glob('*.json'))},
                           'old_s_structures_read_only': sha256(OLD_S)},
        'recipe_population': {'manual_train_donors': sorted(train), 'excluded_validation_templates': sorted(val),
                              'test_templates_used_for_recipes': []},
        'recipes': serializable(recipes), 'pooled_fallbacks': serializable(pooled), 'support_caps': caps,
        'leakage': {'metric': '1px tolerance F-score, 32px resize32_aspect masks, 24 rotations x mirror',
                    'threshold_rule': 'median nearest-neighbour score between manual templates of different symbols',
                    'threshold': round(threshold, 6), 'manual_nearest_neighbour': manual_nn},
        'attempts': attempts, 'rejections': dict(sorted(reasons.items())),
        'unrealizable_donor_slots': unrealizable, 'stratified_substitutions': substitutes, 'donor_usage': dict(sorted(donors_used.items())),
        'per_template': per_template,
        'structures_sha256': hashlib.sha256(payload.encode('utf8')).hexdigest(),
        'seconds': round(time.monotonic() - started, 1),
    }
    if write:
        if out.exists() and any(out.iterdir()):
            raise FileExistsError(f'refusing to overwrite {out}')
        out.mkdir(parents=True, exist_ok=True)
        (out / 'structures.json').write_text(payload, encoding='utf8')
        (out / 'GENERATION.json').write_text(json.dumps(generation, indent=2), encoding='utf8')
    return structures, generation


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--count', type=int, default=COUNT)
    parser.add_argument('--seed', type=int, default=SEED)
    parser.add_argument('--out', default=str(OUT))
    parser.add_argument('--dry-run', action='store_true', help='generate and report without writing')
    args = parser.parse_args()
    _, generation = generate(args.count, args.seed, Path(args.out), write=not args.dry_run)
    print(json.dumps({k: generation[k] for k in ('attempts', 'rejections', 'unrealizable_donor_slots',
                                                 'structures_sha256', 'seconds')}, indent=1))
    print(json.dumps({'leakage_threshold': generation['leakage']['threshold']}))


if __name__ == '__main__':
    main()
