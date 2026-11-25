"""Local edits on immutable parent geometry, independent of the S200 rasterizer."""

from dataclasses import dataclass
from hashlib import blake2b
from itertools import combinations

import numpy as np


@dataclass(frozen=True)
class Stroke:
    id: str
    points: np.ndarray


def lengths(points):
    return np.r_[0., np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]


def stroke_slice(points, arc, low, high):
    def at(t):
        return [np.interp(t, arc, points[:, axis]) for axis in (0, 1)]

    return np.vstack((at(low), points[(arc > low) & (arc < high)], at(high)))


def closed(points):
    return len(points) >= 4 and np.linalg.norm(points[0] - points[-1]) <= 1e-7


def clean(points):
    points = np.asarray(points, dtype=np.float64)
    keep = np.r_[True, np.linalg.norm(np.diff(points, axis=0), axis=1) > 1e-8]
    result = points[keep]
    return result if len(result) > 1 else None


def straight_edges(points, tolerance):
    """Find actual straight runs without treating tessellated curves as short edges."""
    delta = np.diff(points, axis=0)
    sizes = np.linalg.norm(delta, axis=1)
    if not len(delta):
        return []
    result = []
    start = 0
    for i in range(1, len(delta) + 1):
        same_line = False
        if i < len(delta):
            base = delta[start] / sizes[start]
            u = delta[i] / sizes[i]
            run = points[start + 1:i + 2] - points[start]
            lateral = np.abs(run[:, 0] * base[1] - run[:, 1] * base[0])
            same_line = base @ u > .996 and lateral.max() <= tolerance
        if not same_line:
            # A lone small segment in a sampled curve is a tessellation step.
            if len(points) <= 7 or i - start >= 3 or sizes[start:i].sum() >= 6 * tolerance:
                result.append((start, i))
            start = i
    return result


def segments(strokes):
    return tuple(np.concatenate([s.points[start:stop] for s in strokes]) for start, stop in ((0, -1), (1, None)))


def distance_to_ink(points, first, second):
    u = second - first
    rel = points[:, None] - first[None]
    t = ((rel * u).sum(-1) / (u * u).sum(-1).clip(1e-12)).clip(0., 1.)
    return np.linalg.norm(rel - t[..., None] * u, axis=-1).min(1)


def preserve_outside(points, arc, low, high):
    limits = ((0., low), (high, float(arc[-1])))
    return [stroke_slice(points, arc, start, end) for start, end in limits if end - start > 1e-7]


def short_choices(strokes, scale):
    for index, stroke in enumerate(strokes):
        p = stroke.points
        arc = lengths(p)
        if not closed(p) and .035 * scale <= arc[-1] < .25 * scale:
            yield (index, 0., float(arc[-1]))
        elif not closed(p):
            for i, j in straight_edges(p, .005 * scale):
                if .035 * scale <= arc[j] - arc[i] < .25 * scale:
                    yield (index, float(arc[i]), float(arc[j]))


def remove_short(strokes, scale, rng):
    choices = list(short_choices(strokes, scale))
    if not choices:
        return None
    index, low, high = choices[rng.integers(len(choices))]
    points = strokes[index].points
    keep = preserve_outside(points, lengths(points), low, high)
    return [index], keep, {'removed_arc_length': high - low}


def connect_nearby(strokes, scale, rng):
    points = [(i, end, s.points[end]) for i, s in enumerate(strokes) if not closed(s.points) for end in (0, -1)]
    first, second = segments(strokes)
    choices = []
    for (i, a, p), (j, b, q) in combinations(points, 2):
        distance = np.linalg.norm(q - p)
        if not .045 * scale <= distance < .25 * scale:
            continue
        if np.count_nonzero(distance_to_ink(np.linspace(p, q, 9)[1:-1], first, second) > .023 * scale) >= 2:
            choices.append((i, a, p, j, b, q, distance))
    if not choices:
        return None
    i, a, p, j, b, q, distance = choices[rng.integers(len(choices))]
    return [], [np.vstack((p, q))], {'endpoints': [[strokes[i].id, a], [strokes[j].id, b]], 'distance': float(distance)}


def cut_middle(strokes, scale, rng):
    eligible = [(i, lengths(s.points)) for i, s in enumerate(strokes) if not closed(s.points)
                and lengths(s.points)[-1] >= .20 * scale]
    if not eligible:
        return None
    i, arc = eligible[rng.integers(len(eligible))]
    middle = rng.uniform(.43, .57) * arc[-1]
    gap = min(rng.uniform(.08, .14) * scale, .39 * arc[-1])
    left, right = middle - gap / 2, middle + gap / 2
    return [i], preserve_outside(strokes[i].points, arc, left, right), {'cut_arc_length': float(gap)}


def add_parallel(strokes, scale, rng):
    choices = [(s, i, j) for s in strokes for i, j in straight_edges(s.points, .006 * scale)
               if np.linalg.norm(s.points[j] - s.points[i]) >= .22 * scale]
    a, b = segments(strokes)
    for index in rng.permutation(len(choices))[:24]:
        s, i, j = choices[index]
        start, end = s.points[[i, j]]
        delta = end - start
        unit = delta / np.linalg.norm(delta)
        normal = np.array([-unit[1], unit[0]])
        offset = scale * rng.uniform(.085, .115) * rng.choice((-1., 1.))
        start = start + rng.uniform(.02, .16) * delta
        end = end - rng.uniform(.02, .16) * delta
        added = np.stack((start, end)) + offset * normal
        fresh = distance_to_ink(np.linspace(*added, 11), a, b) > .032 * scale
        if fresh.sum() >= 6:
            return [], [added], {'from': s.id, 'source_vertices': [i, j], 'offset': abs(float(offset))}
    return None


def loop_kind(points, scale):
    if not closed(points):
        return None
    corners = straight_edges(points, .006 * scale)
    if len(points) <= 7 and len(corners) == 4:
        return 'quadrilateral'
    if len(points) < 20:
        return None
    sampled = sample_points(points, 48)[:-1]
    center = (sampled.max(0) + sampled.min(0)) / 2
    radius = np.linalg.norm(sampled - center, axis=1)
    turn = np.cross(np.diff(sampled, axis=0)[:-1], np.diff(sampled, axis=0)[1:])
    # A compact convex sampled ring is the circle/ellipse primitive family.
    if radius.min() > .76 * radius.max() and max((turn > 0).mean(), (turn < 0).mean()) > .88:
        return 'circle'
    return None


def sample_points(points, n):
    arc = lengths(points)
    along = np.linspace(0., arc[-1], n)
    return np.stack([np.interp(along, arc, points[:, axis]) for axis in (0, 1)], axis=1)


def open_loop(strokes, scale, rng):
    choices = [(i, kind) for i, s in enumerate(strokes) if (kind := loop_kind(s.points, scale)) is not None]
    if not choices:
        return None
    i, kind = choices[rng.integers(len(choices))]
    p = strokes[i].points
    arc = lengths(p)
    if kind == 'quadrilateral':
        a, b = straight_edges(p, .006 * scale)[rng.integers(4)]
        low, high = float(arc[a]), float(arc[b])
    else:
        gap = min(rng.uniform(.095, .17) * scale, .26 * arc[-1])
        middle = rng.uniform(.19, .81) * arc[-1]
        low, high = middle - gap / 2, middle + gap / 2
    tail = stroke_slice(p, arc, high, arc[-1]) if high < arc[-1] else p[-1:]
    head = stroke_slice(p, arc, 0., low) if low > 0. else p[:1]
    return [i], [np.vstack((tail, head[1:]))], {'loop_type': kind, 'removed_arc_length': high - low}


def rounded_three(a, vertex, b, scale, rng):
    length_a, length_b = np.linalg.norm(a - vertex), np.linalg.norm(b - vertex)
    if min(length_a, length_b) < .085 * scale:
        return None
    u, v = (a - vertex) / length_a, (b - vertex) / length_b
    angle = float(np.degrees(np.arccos((u @ v).clip(-1., 1.))))
    if not 38. <= angle <= 145.:
        return None
    inset = min(.45 * min(length_a, length_b), rng.uniform(.09, .155) * scale)
    if inset * np.linalg.norm(u + v) / 4 < .014 * scale:
        return None
    begin, end = vertex + u * inset, vertex + v * inset
    t = np.linspace(0., 1., 13)[:, None]
    return (1 - t) ** 2 * begin + 2 * t * (1 - t) * vertex + t * t * end, inset, angle


def round_corner(strokes, scale, rng):
    corners = []
    for i, stroke in enumerate(strokes):
        p = stroke.points
        runs = straight_edges(p, .004 * scale)
        for (a, vertex), (same, b) in zip(runs, runs[1:]):
            if vertex == same and (len(p) < 8 or a + 1 < vertex or vertex + 1 < b):
                corners.append((i, a, vertex, b))
    for index in rng.permutation(len(corners)):
        i, a, vertex, b = corners[index]
        p = strokes[i].points
        rest = [stroke for j, stroke in enumerate(strokes) if i != j]
        if rest and distance_to_ink(p[vertex:vertex + 1], *segments(rest))[0] < .009 * scale:
            continue
        rounded = rounded_three(*p[[a, vertex, b]], scale, rng)
        if rounded is None:
            continue
        arc, inset, angle = rounded
        return [i], [np.vstack((p[:a + 1], arc, p[b:]))], {'corner': p[vertex].tolist(), 'inset': inset, 'degrees': angle}
    ends = [(i, side, p) for i, s in enumerate(strokes) if not closed(s.points)
            for side, p in ((0, s.points), (-1, s.points[::-1]))
            if len(straight_edges(p, .004 * scale)) == 1]
    joins = [(i, a, p, j, b, q) for (i, a, p), (j, b, q) in combinations(ends, 2) if i != j
             and np.linalg.norm(p[0] - q[0]) < .008 * scale]
    for index in rng.permutation(len(joins)):
        i, a, p, j, b, q = joins[index]
        vertex = (p[0] + q[0]) / 2
        rest = [stroke for k, stroke in enumerate(strokes) if k not in (i, j)]
        if rest and distance_to_ink(vertex[None], *segments(rest))[0] < .009 * scale:
            continue
        rounded = rounded_three(p[-1], vertex, q[-1], scale, rng)
        if rounded is not None:
            arc, inset, angle = rounded
            return [i, j], [np.vstack((p[-1], arc, q[-1]))], {'corner': vertex.tolist(), 'inset': inset, 'degrees': angle}
    return None


OPERATIONS = {
    'remove_short_edge': remove_short,
    'connect_nearby_endpoints': connect_nearby,
    'cut_edge_middle': cut_middle,
    'add_parallel_line': add_parallel,
    'open_closed_outline': open_loop,
    'round_line_corner': round_corner,
}


def line_union(first, second):
    """Remove duplicated collinear ink before taking the linework centroid."""
    delta = second - first
    direction = np.arctan2(delta[:, 1], delta[:, 0]) % np.pi
    direction[np.isclose(direction, np.pi, atol=1e-10, rtol=0.)] = 0.
    unit = np.stack((np.cos(direction), np.sin(direction)), axis=1)
    normals = np.stack((-unit[:, 1], unit[:, 0]), axis=1)
    heights = (first * normals).sum(1)
    groups = {}
    for i, value in enumerate(np.round(np.stack((direction, heights), 1) * 1e8).astype(np.int64)):
        groups.setdefault(tuple(value), []).append(i)
    output = []
    for indices in groups.values():
        index = indices[0]
        if len(indices) == 1:
            output.append((first[index], second[index]))
            continue
        u, v = unit[index], normals[index] * heights[index]
        p, q = first[indices] @ u, second[indices] @ u
        intervals = sorted(zip(np.minimum(p, q), np.maximum(p, q)))
        low, high = intervals[0]
        for start, end in intervals[1:]:
            if start <= high + 1e-8:
                high = max(high, end)
            else:
                output.append((low * u + v, high * u + v))
                low, high = start, end
        output.append((low * u + v, high * u + v))
    return np.asarray(output).transpose(1, 0, 2)


def geometry_key(strokes):
    """Canonical segment union, invariant to order, direction, pose and collinear splits."""
    first, second = segments(strokes)
    size = np.linalg.norm(second - first, axis=1)
    first, second = line_union(first[size > 1e-10], second[size > 1e-10])
    size = np.linalg.norm(second - first, axis=1)
    center = ((first + second) * size[:, None]).sum(0) / (2 * size.sum())
    vertices = np.unique(np.concatenate((first, second)) - center, axis=0)
    radius = np.linalg.norm(vertices, axis=1)
    scale = radius.max()
    a, b = (first - center) / scale, (second - center) / scale
    rotations = vertices[radius >= scale * (1 - 1e-8)] / scale
    candidates = []
    for x, y in rotations:
        basis = np.array([[x, -y], [y, x]])
        p, q = a @ basis, b @ basis
        delta = q - p
        angle = np.arctan2(delta[:, 1], delta[:, 0]) % np.pi
        angle[np.isclose(angle, np.pi, atol=1e-10, rtol=0.)] = 0.
        direction = np.stack((np.cos(angle), np.sin(angle)), -1)
        height = p[:, 0] * (-direction[:, 1]) + p[:, 1] * direction[:, 0]
        endpoints = np.sort(np.stack(((p * direction).sum(1), (q * direction).sum(1)), 1), axis=1)
        encoded = np.round(np.column_stack((angle, height, endpoints)) * 100_000).astype(np.int64)
        # Rounding near pi is canonicalized along with signed line coordinates.
        wrap = encoded[:, 0] == round(np.pi * 100_000)
        encoded[wrap, 0] = 0
        encoded[wrap, 1:] *= -1
        encoded[wrap, 2:] = encoded[wrap, 2:][:, ::-1]
        order = np.lexsort((encoded[:, 3], encoded[:, 2], encoded[:, 1], encoded[:, 0]))
        merged = []
        for theta, off, lo, hi in encoded[order].tolist():
            if merged and merged[-1][:2] == [theta, off] and lo <= merged[-1][3] + 1:
                merged[-1][3] = max(merged[-1][3], hi)
            else:
                merged.append([theta, off, lo, hi])
        candidates.append(np.asarray(merged, dtype='<i8').tobytes())
    return blake2b(min(candidates), digest_size=20).hexdigest()


def mutate(strokes, scale, rng, count):
    current = list(strokes)
    history = []
    recent = set()
    fingerprints = {geometry_key(current)}
    for step in range(count):
        # Prefer a different kind of edit, while allowing several edits of the
        # same kind on parents with fewer eligible primitives.
        order = rng.permutation(list(OPERATIONS)).tolist()
        order.sort(key=lambda name: name in recent)
        for name in order:
            edit = OPERATIONS[name](current, scale, rng)
            if edit is None:
                continue
            removed, raw, detail = edit
            added = [Stroke(f'm{step}_{i}', path) for i, points in enumerate(raw) if (path := clean(points)) is not None]
            remaining = [s for i, s in enumerate(current) if i not in removed]
            if not remaining and not added:
                continue
            updated = remaining + added
            signature = geometry_key(updated)
            if signature in fingerprints:
                continue
            history.append({'operation': name, 'removed': [current[i].id for i in removed],
                            'added': [s.id for s in added], 'added_paths': [s.points.tolist() for s in added], **detail})
            current = updated
            recent.add(name)
            fingerprints.add(signature)
            break
        else:
            return None
    return current, history
