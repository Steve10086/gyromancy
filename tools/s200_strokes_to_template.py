#!/usr/bin/env python3
"""Convert S200 parents and edited descendants (dense strokes) into vector templates.

The official S200 case perturbation (perturb_template_lengths + case_paths_with_jitter)
needs a node/edge template. Edited templates only exist as dense strokes, so every
one of the 1600 family members goes through the same conversion:

  * coordinates: one similarity transform per template into [MARGIN, 1 - MARGIN];
  * nodes: stroke endpoints (merged within NODE_TOL), points where an endpoint touches
    another stroke's interior (that stroke is split there), and straight-run corners;
  * edges: straight runs -> line, smooth runs -> cubic Bezier curve fitted with fixed
    endpoints, split recursively until within FIT_TOL (loosest LADDER level that passes);
  * closed strokes: circle-like rings -> circle primitive when the circle fits within
    FIT_TOL, otherwise four arcs; quadrilaterals -> four line edges.

Negative elements (v2): the cut edits (cut_edge_middle, open_closed_outline on a circle)
are not stored as two loose pieces. The uncut stroke is kept and a negative element
removes a fixed arc length `gap` at render time:
  * on an edge stroke the cut centre becomes a node; apply_negatives trims gap/2 from
    every edge path incident to that node, after perturbation;
  * on a circle primitive the cut sits at a fixed arc fraction of the ring.
The negative itself is never perturbed (gap is in template units, so it only follows
rotation and resolution); its position follows the perturbed stroke. Templates where a
later edit modifies a cut piece keep the loose-piece form (`cut_representation`).

The round trip is verified by rendering apply_negatives(template_to_structure(T).paths)
and the recorded strokes with the same rasterizer at 16/24/32/48 px.

    python tools/s200_strokes_to_template.py            # convert + verify all 1600
"""
import json
import math
import time
from pathlib import Path

import numpy as np
from scipy.ndimage import distance_transform_edt, label

import build_s200_local_variants as variants
import s200_local_edits as edit
from topo_vector_template import template_to_structure

OUT = variants.OUT.parent / 's200_family_templates_v2'
MARGIN = .04
NODE_TOL = 1e-4
FIT_TOL = .003
STRAIGHT_TOL = .0015
# Loosest fit first (fewest edges, closest to hand-authored templates); tighten only on failure.
LADDER = ((.003, .0015), (.001, .0005), (.0005, .0003), (.0002, .0001))
SUPPORT_MIN = .98


# ---------------------------------------------------------------- geometry helpers
def normalize(strokes):
    pts = np.concatenate(strokes)
    low, high = pts.min(0), pts.max(0)
    scale = (1 - 2 * MARGIN) / max(float((high - low).max()), 1e-9)
    offset = (1 - (high - low) * scale) / 2
    return [(s - low) * scale + offset for s in strokes], scale


def point_at(points, at):
    arc = edit.lengths(points)
    return np.array([np.interp(at, arc, points[:, k]) for k in (0, 1)])


# ---------------------------------------------------------------- negative elements
def replay(parent_strokes, record):
    """((positive strokes, cuts [(stroke index, centre arc, gap)]), None) or (None, reason)."""
    current = {s.id: np.asarray(s.points, float) for s in parent_strokes}
    order = list(current)
    cuts, pieces, cut_ends = {}, set(), set()
    for e in record['edits']:
        op = e['operation']
        if set(e['removed']) & pieces:
            return None, 'later edit replaces a cut piece: ' + op
        if op == 'connect_nearby_endpoints' and any((i, a) in cut_ends for i, a in map(tuple, e['endpoints'])):
            return None, 'connector attaches to a cut end'
        circle_cut = op == 'open_closed_outline' and e.get('loop_type') == 'circle'
        if op == 'cut_edge_middle' or circle_cut:
            sid, = e['removed']
            stroke = current[sid]
            total = float(edit.lengths(stroke)[-1])
            added = [np.asarray(q, float) for q in e['added_paths']]
            if op == 'cut_edge_middle':
                if np.linalg.norm(added[0][0] - stroke[0]) > 1e-6 or np.linalg.norm(added[1][-1] - stroke[-1]) > 1e-6:
                    return None, 'cut pieces do not match the source stroke'
                left = float(edit.lengths(added[0])[-1])
                right = total - float(edit.lengths(added[1])[-1])
                centre, gap = (left + right) / 2, right - left
                cut_ends |= {(e['added'][0], -1), (e['added'][1], 0)}
            else:
                gap = float(e['removed_arc_length'])
                seg = stroke[1:] - stroke[:-1]
                rel = added[0][0] - stroke[:-1]
                t = ((rel * seg).sum(1) / (seg * seg).sum(1).clip(1e-12)).clip(0, 1)
                k = int(np.linalg.norm(rel - t[:, None] * seg, axis=1).argmin())
                high = float(edit.lengths(stroke)[k] + t[k] * np.linalg.norm(seg[k]))
                centre = (high - gap / 2) % total
                cut_ends |= {(e['added'][0], 0), (e['added'][0], -1)}
            if sid in cuts:
                return None, 'two cuts on one stroke'
            cuts[sid] = (centre, gap)
            pieces |= set(e['added'])
            continue
        for sid in e['removed']:
            del current[sid]
            order.remove(sid)
        for sid, q in zip(e['added'], e['added_paths']):
            current[sid] = np.asarray(q, float)
            order.append(sid)
    return ([current[sid] for sid in order], [(order.index(sid), c, g) for sid, (c, g) in cuts.items()]), None


def trim(points, from_start, length):
    """Remove `length` of arc from the start or the end of a polyline (None if nothing is left)."""
    p = np.asarray(points, float)
    if not from_start:
        r = trim(p[::-1], True, length)
        return None if r is None else r[::-1]
    arc = edit.lengths(p)
    if length >= arc[-1] - 1e-9:
        return None
    return edit.stroke_slice(p, arc, length, float(arc[-1]))


def apply_negatives(paths, template, min_gap=0.):
    """Apply the template's negative elements to (possibly perturbed) template paths.

    min_gap (template units) is a render-time floor on every gap, used to keep cuts open
    at low resolution; 0 reproduces the stored gaps."""
    negatives = template.get('negatives') or []
    if not negatives:
        return paths
    paths = [np.asarray(q, float) for q in paths]
    edges = template['edges']
    for neg in negatives:
        half = max(neg['gap'], min_gap) / 2
        if neg['kind'] == 'node':
            degree = {}
            for e in edges:
                degree[e['a']] = degree.get(e['a'], 0) + 1
                degree[e['b']] = degree.get(e['b'], 0) + 1
            for first in [k for k, e in enumerate(edges) if neg['node'] in (e['a'], e['b'])]:
                # walk away from the cut node, consuming `half` across degree-2 nodes
                k, at, left = first, neg['node'], half
                while k is not None and paths[k] is not None:
                    e = edges[k]
                    from_start = e['a'] == at
                    length = float(edit.lengths(paths[k])[-1])
                    paths[k] = trim(paths[k], from_start, left)
                    if paths[k] is not None:
                        break
                    left -= length
                    at = e['b'] if from_start else e['a']
                    nxt = [j for j, f in enumerate(edges) if j != k and at in (f['a'], f['b']) and paths[j] is not None]
                    k = nxt[0] if degree.get(at) == 2 and len(nxt) == 1 and left > 0 else None
        else:
            k = len(edges) + neg['primitive']
            ring = paths[k]
            total = float(edit.lengths(ring)[-1])
            doubled = np.vstack((ring, ring[1:]))
            start = (neg['fraction'] * total + half) % total
            paths[k] = edit.stroke_slice(doubled, edit.lengths(doubled), start, start + total - 2 * half)
    return [q for q in paths if q is not None]


def bezier(a, b, c1, c2, n=64):
    t = np.linspace(0., 1., n)[:, None]
    u = 1 - t
    return u ** 3 * a + 3 * u * u * t * c1 + 3 * u * t * t * c2 + t ** 3 * b


def polyline_distance(points, curve):
    """Max distance from each point to the dense curve polyline."""
    a, b = curve[:-1], curve[1:]
    d = b - a
    rel = points[:, None] - a[None]
    t = ((rel * d).sum(-1) / (d * d).sum(-1).clip(1e-12)).clip(0., 1.)
    return np.linalg.norm(rel - t[..., None] * d, axis=-1).min(1)


def fit_cubic(points):
    a, b = points[0], points[-1]
    arc = edit.lengths(points)
    t = arc / max(arc[-1], 1e-12)
    for _ in range(3):
        u = 1 - t
        b1, b2 = 3 * u * u * t, 3 * u * t * t
        rhs = points - (u ** 3)[:, None] * a - (t ** 3)[:, None] * b
        m = np.stack([b1, b2], 1)
        sol, *_ = np.linalg.lstsq(m, rhs, rcond=None)
        c1, c2 = sol
        dense = bezier(a, b, c1, c2, 256)
        # reparameterize to the nearest dense sample
        near = np.linalg.norm(points[:, None] - dense[None], axis=-1).argmin(1)
        t = np.maximum.accumulate(near / 255.)
        t[0], t[-1] = 0., 1.
    err = max(polyline_distance(points, bezier(a, b, c1, c2, 256)).max(),
              polyline_distance(bezier(a, b, c1, c2, 64), points).max())
    return c1, c2, float(err)


def is_straight(points):
    a, b = points[0], points[-1]
    return polyline_distance(points, np.stack([a, b])).max() <= STRAIGHT_TOL


def piece_edges(points, depth=0):
    """Return a list of ('line', a, b) / ('curve', a, b, c1, c2) for one open run."""
    if len(points) == 2 or is_straight(points):
        return [('line', points[0], points[-1])]
    if len(points) <= 7:  # tessellation-free polyline: keep its corners
        return [('line', p, q) for p, q in zip(points, points[1:])]
    c1, c2, err = fit_cubic(points)
    if err <= FIT_TOL or depth >= 5:
        return [('curve', points[0], points[-1], c1, c2)]
    arc = edit.lengths(points)
    cut = int(np.searchsorted(arc, arc[-1] / 2))
    cut = min(max(cut, 1), len(points) - 2)
    return piece_edges(points[:cut + 1], depth + 1) + piece_edges(points[cut:], depth + 1)


def circle_fit(points):
    ring = edit.sample_points(points, 64)[:-1]
    center = ring.mean(0)
    radius = np.linalg.norm(ring - center, axis=1)
    if radius.max() - radius.min() > 2 * FIT_TOL:
        return None
    return center, float(radius.mean())


# ---------------------------------------------------------------- conversion
def split_at_contacts(strokes):
    """Split strokes where another stroke's endpoint touches their interior."""
    ends = [p for s in strokes if not edit.closed(s) for p in (s[0], s[-1])]
    result = []
    for s in strokes:
        if edit.closed(s):
            result.append(s); continue
        arc = edit.lengths(s)
        cuts = []
        for p in ends:
            seg_a, seg_b = s[:-1], s[1:]
            d = seg_b - seg_a
            t = (((p - seg_a) * d).sum(1) / (d * d).sum(1).clip(1e-12)).clip(0, 1)
            proj = seg_a + t[:, None] * d
            dist = np.linalg.norm(proj - p, axis=1)
            k = int(dist.argmin())
            if dist[k] <= NODE_TOL:
                at = arc[k] + t[k] * np.linalg.norm(d[k])
                if NODE_TOL < at < arc[-1] - NODE_TOL:
                    cuts.append(at)
        cuts = sorted(set(round(c, 9) for c in cuts))
        bounds = [0., *cuts, float(arc[-1])]
        for lo, hi in zip(bounds, bounds[1:]):
            if hi - lo > 1e-9:
                result.append(edit.stroke_slice(s, arc, lo, hi))
    return result


def convert(name, raw_strokes, seed=0, cuts=()):
    strokes, scale = normalize([np.asarray(s, float) for s in raw_strokes])
    nodes = []
    # cut strokes: open ones are split at the cut centre so that point becomes a node
    cut_of = {i: (c * scale, g * scale) for i, c, g in cuts}
    node_cuts, ring_cuts, split = [], {}, []
    for i, s in enumerate(strokes):
        if i in cut_of and not edit.closed(s):
            c, g = cut_of[i]
            arc = edit.lengths(s)
            split += [edit.stroke_slice(s, arc, 0., c), edit.stroke_slice(s, arc, c, float(arc[-1]))]
            node_cuts.append((point_at(s, c), g))
            continue
        if i in cut_of:
            ring_cuts[len(split)] = cut_of[i]
        split.append(s)
    strokes = split

    def node(p):
        for i, q in enumerate(nodes):
            if np.linalg.norm(q - p) <= NODE_TOL:
                return i
        nodes.append(np.asarray(p, float))
        return len(nodes) - 1

    edges, primitives, counts = [], [], {'circle': 0, 'loop_arcs': 0, 'quad': 0}
    open_runs, prim_negatives = [], []
    for idx, s in enumerate(strokes):
        if not edit.closed(s):
            open_runs.append(s); continue
        kind = edit.loop_kind(s, 1.)
        fit = circle_fit(s) if kind == 'circle' else None
        if fit is not None:
            center, radius = fit
            primitives.append(('circle', node(center - (radius, 0.)), radius))
            counts['circle'] += 1
            if idx in ring_cuts:
                c, g = ring_cuts[idx]
                p = point_at(s, c) - center
                # the canonical ring starts at angle 0 and runs with increasing angle
                prim_negatives.append({'kind': 'primitive', 'primitive': len(primitives) - 1,
                                       'fraction': round((math.atan2(p[1], p[0]) % math.tau) / math.tau, 6),
                                       'gap': round(g, 6)})
            continue
        if idx in ring_cuts:  # non-circle ring: start the arcs at the cut centre
            c, g = ring_cuts[idx]
            arc = edit.lengths(s)
            s = np.vstack((edit.stroke_slice(s, arc, c, float(arc[-1])), edit.stroke_slice(s, arc, 0., c)[1:]))
            node_cuts.append((s[0].copy(), g))
        if kind == 'quadrilateral':
            counts['quad'] += 1
            open_runs.extend([s[i:i + 2] for i in range(len(s) - 1)])
            continue
        counts['loop_arcs'] += 1
        arc = edit.lengths(s)
        q = arc[-1] / 4
        open_runs.extend(edit.stroke_slice(s, arc, k * q, (k + 1) * q) for k in range(4))
    for run in split_at_contacts(open_runs):
        for e in piece_edges(run):
            a, b = node(e[1]), node(e[2])
            if a == b:  # degenerate piece shorter than the node tolerance
                continue
            edges.append((e[0], a, b, *e[3:]))
    negatives = [{'kind': 'node', 'node': node(p), 'gap': round(g, 6)} for p, g in node_cuts] + prim_negatives
    coord = lambda v: [round(float(min(max(x, 0.), 1.)), 6) for x in v]
    template = {
        'schema_version': 1, 'id': name, 'name': name, 'symbol': f'gyromancy:{name}', 'split': 'train',
        'seed': seed, 'stroke_width_32': 1.0,
        'nodes': [{'id': i, 'x': coord(p)[0], 'y': coord(p)[1]} for i, p in enumerate(nodes)],
        'edges': [({'a': a, 'b': b, 'kind': 'curve', 'c1': coord(c1), 'c2': coord(c2)} if k == 'curve'
                   else {'a': a, 'b': b, 'kind': 'line'}) for k, a, b, *rest in edges
                  for c1, c2 in [rest or (None, None)]],
        'primitives': [{'kind': 'circle', 'anchor': a, 'size': round(r, 6), 'line_end': None}
                       for _, a, r in primitives],
        'negatives': negatives,
    }
    return template, counts


# ---------------------------------------------------------------- verification
def support(a, b):
    """Fraction of a's ink within 1 px of b's ink."""
    return float((distance_transform_edt(~b)[a] <= 1.0001).mean())


def holes(mask):
    return int(label(~np.pad(mask, 1))[1] - 1)


def roundtrip(template, raw_strokes):
    src = [edit.Stroke(f'p{i}', np.asarray(s, float)) for i, s in enumerate(raw_strokes)]
    out = [edit.Stroke(f'q{i}', np.asarray(p, float))
           for i, p in enumerate(apply_negatives(template_to_structure(template).paths, template))]
    result = {}
    for side in variants.RESOLUTIONS:
        a, b = variants.render(src, side), variants.render(out, side)
        result[side] = {'support_src': support(a, b), 'support_out': support(b, a),
                        'components': [int(label(a, np.ones((3, 3)))[1]), int(label(b, np.ones((3, 3)))[1])],
                        'holes': [holes(a), holes(b)]}
    ok = all(min(r['support_src'], r['support_out']) >= SUPPORT_MIN and r['components'][0] == r['components'][1]
             and r['holes'][0] == r['holes'][1] for r in result.values())
    return ok, result


def family_strokes():
    parents = variants.metadata_table()
    records = json.loads((variants.OUT / 'structures.json').read_text(encoding='utf8'))
    strokes = {n: [s.points for s in p['strokes']] for n, p in parents.items()}
    meta = {n: {'parent': n, 'split': p['split'], 'source': p['strokes'], 'record': None} for n, p in parents.items()}
    for r in records:
        strokes[r['id']] = [np.asarray(s['points']) for s in r['paths']]
        meta[r['id']] = {'parent': r['parent'], 'split': r['split'], 'source': parents[r['parent']]['strokes'], 'record': r}
    return strokes, meta


def main():
    if OUT.exists():
        raise FileExistsError(OUT)
    begin = time.monotonic()
    strokes, meta = family_strokes()
    templates, report, failed = {}, {}, []
    for i, (name, raw) in enumerate(sorted(strokes.items())):
        global FIT_TOL, STRAIGHT_TOL
        record = meta[name]['record']
        positive, cuts, representation = raw, (), 'none'
        if record and any(e['operation'] == 'cut_edge_middle' or e.get('loop_type') == 'circle' for e in record['edits']):
            replayed, reason = replay(meta[name]['source'], record)
            if replayed:
                (positive, cuts), representation = replayed, 'negative'
            else:
                representation = 'pieces: ' + reason
        for level, (FIT_TOL, STRAIGHT_TOL) in enumerate(LADDER):
            template, counts = convert(name, positive, seed=i, cuts=cuts)
            # verify against the recorded final strokes (cuts applied)
            ok, detail = roundtrip(template, raw)
            if ok:
                break
        counts['fit_level'] = level
        counts['cut_representation'] = representation
        templates[name] = template | {'family_parent': meta[name]['parent'], 'family_split': meta[name]['split'],
                                      'cut_representation': representation}
        report[name] = {'ok': ok, 'nodes': len(template['nodes']), 'edges': len(template['edges']),
                        'primitives': len(template['primitives']), **counts, 'raster': detail}
        if not ok:
            failed.append(name)
    OUT.mkdir(parents=True)
    (OUT / 'templates.json').write_text(json.dumps(templates) + '\n', encoding='utf8')
    worst = {side: min(min(r['raster'][side]['support_src'], r['raster'][side]['support_out']) for r in report.values())
             for side in variants.RESOLUTIONS}
    summary = {'templates': len(templates), 'failed': failed, 'worst_support': worst,
               'edges_total': sum(r['edges'] for r in report.values()),
               'circles': sum(r['circle'] for r in report.values()),
               'loops_as_arcs': sum(r['loop_arcs'] for r in report.values()),
               'quads': sum(r['quad'] for r in report.values()),
               'cut_representation': {k: sum(r['cut_representation'] == k for r in report.values())
                                      for k in sorted({r['cut_representation'] for r in report.values()})},
               'failed_by_representation': {k: sum(report[n]['cut_representation'] == k for n in failed)
                                            for k in sorted({report[n]['cut_representation'] for n in failed})},
               'fit_levels': {str(k): sum(r['fit_level'] == k for r in report.values()) for k in range(len(LADDER))},
               'params': {'margin': MARGIN, 'node_tol': NODE_TOL, 'ladder': LADDER, 'support_min': SUPPORT_MIN},
               'seconds': round(time.monotonic() - begin, 1)}
    (OUT / 'ROUNDTRIP.json').write_text(json.dumps({'summary': summary, 'templates': report}, indent=1) + '\n',
                                        encoding='utf8')
    print(json.dumps(summary, indent=1))


if __name__ == '__main__':
    main()
