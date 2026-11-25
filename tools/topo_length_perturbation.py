"""Topology-preserving edge-length deformation for vector templates.

The deformation changes sampled edge chord lengths, then moves the remaining
graph nodes with a least-squares solve while keeping one anchor per edge
component fixed. Curve controls follow the same similarity transform as their
edge endpoints. A candidate is accepted only when the vector stroke topology
(crossing/overlap/containment stroke pairs) is identical to the canonical
template. Raster images are not modified.
"""
from __future__ import annotations

import copy
import math
import random
from dataclasses import dataclass

import numpy as np
from scipy.optimize import least_squares

from topo_vector_template import stroke_overlap_findings

LENGTH_REGULARIZATION = 0.01
LENGTH_EDGE_TOLERANCE = 1e-4
LENGTH_MAX_ATTEMPTS_DEFAULT = 32


@dataclass
class LengthPerturbation:
    template: dict
    scales: list[float]
    ratios: list[float]
    edge_error: float
    attempts: int
    topology_preserved: bool
    applied: bool
    fallback: bool


def topology_signature(template: dict) -> frozenset[tuple[str, str, str]]:
    """Return the exact stroke-topology signature used for acceptance."""
    return frozenset(
        (finding["kind"], finding["first"], finding["second"])
        for finding in stroke_overlap_findings(template))


def _node_indices(template: dict) -> tuple[list[tuple[float, float]], dict]:
    points = [(float(node["x"]), float(node["y"]))
              for node in template["nodes"]]
    index = {node["id"]: position
             for position, node in enumerate(template["nodes"])}
    return points, index


def _fixed_node_indices(template: dict) -> list[int]:
    """Fix one anchor per edge component and all non-edge nodes."""
    points, index = _node_indices(template)
    used = set()
    parent = list(range(len(points)))

    def find(value: int) -> int:
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    def union(first: int, second: int) -> None:
        first_root = find(first)
        second_root = find(second)
        if first_root != second_root:
            parent[second_root] = first_root

    for edge in template["edges"]:
        first = index[edge["a"]]
        second = index[edge["b"]]
        used.add(first)
        used.add(second)
        union(first, second)
    components: dict[int, list[int]] = {}
    for node_index in used:
        components.setdefault(find(node_index), []).append(node_index)
    fixed = {min(members) for members in components.values()}
    fixed.update(set(range(len(points))) - used)
    return sorted(fixed)


def _solve_lengths(template: dict, scales: np.ndarray,
                   fixed: list[int]):
    raw_points, index = _node_indices(template)
    points = np.asarray(raw_points, dtype=np.float64)
    edges = [(index[edge["a"]], index[edge["b"]])
             for edge in template["edges"]]
    if not edges:
        return points, np.asarray([], dtype=np.float64), 0.0
    rest = np.asarray([np.linalg.norm(points[first] - points[second])
                       for first, second in edges])
    if np.any(rest <= 1e-12):
        return points, rest, math.inf
    free = [node_index for node_index in range(len(points))
            if node_index not in set(fixed)]
    if not free:
        return points, rest, math.inf

    def unpack(values):
        moved = points.copy()
        moved[free] = values.reshape(-1, 2)
        return moved

    def residual(values):
        moved = unpack(values)
        parts = [np.linalg.norm(moved[first] - moved[second])
                 - rest[position] * scales[position]
                 for position, (first, second) in enumerate(edges)]
        parts.extend(LENGTH_REGULARIZATION
                     * (moved[free] - points[free]).ravel())
        return np.asarray(parts, dtype=np.float64)

    result = least_squares(
        residual, points[free].ravel(), bounds=(0.0, 1.0), max_nfev=200,
        ftol=1e-12, xtol=1e-12, gtol=1e-12)
    moved = unpack(result.x)
    edge_error = max(
        abs(np.linalg.norm(moved[first] - moved[second])
            - rest[position] * scales[position])
        for position, (first, second) in enumerate(edges))
    return moved, rest, float(edge_error)


def _transform_controls(template: dict, moved: np.ndarray) -> dict:
    points, index = _node_indices(template)
    new_points = {node["id"]: moved[position]
                  for position, node in enumerate(template["nodes"])}
    deformed = copy.deepcopy(template)
    for position, node in enumerate(deformed["nodes"]):
        node["x"] = round(float(moved[position][0]), 6)
        node["y"] = round(float(moved[position][1]), 6)
    for edge in deformed["edges"]:
        if edge["kind"] != "curve":
            continue
        first = edge["a"]
        second = edge["b"]
        first_old = np.asarray(points[index[first]])
        second_old = np.asarray(points[index[second]])
        first_new = np.asarray(new_points[first])
        second_new = np.asarray(new_points[second])
        old_vector = second_old - first_old
        new_vector = second_new - first_new
        scale = np.linalg.norm(new_vector) / max(
            1e-9, np.linalg.norm(old_vector))
        angle = (math.atan2(new_vector[1], new_vector[0])
                 - math.atan2(old_vector[1], old_vector[0]))
        rotation = np.asarray([[math.cos(angle), -math.sin(angle)],
                               [math.sin(angle), math.cos(angle)]])
        for key in ("c1", "c2"):
            control = np.asarray(edge[key], dtype=np.float64)
            transformed = (first_new
                           + rotation @ (control - first_old) * scale)
            edge[key] = [
                round(float(max(0.0, min(1.0, transformed[0]))), 6),
                round(float(max(0.0, min(1.0, transformed[1]))), 6),
            ]
    return deformed


def perturb_template_lengths(
        template: dict,
        rng: random.Random,
        sigma: float,
        scale_min: float,
        scale_max: float,
        *,
        baseline: frozenset | None = None,
        max_attempts: int = LENGTH_MAX_ATTEMPTS_DEFAULT,
) -> LengthPerturbation:
    """Sample and accept a length deformation with identical stroke topology."""
    edge_count = len(template["edges"])
    if edge_count == 0 or sigma <= 0.0:
        return LengthPerturbation(
            template=copy.deepcopy(template),
            scales=[1.0] * edge_count,
            ratios=[1.0] * edge_count,
            edge_error=0.0,
            attempts=0,
            topology_preserved=True,
            applied=False,
            fallback=False,
        )
    if baseline is None:
        baseline = topology_signature(template)
    fixed = _fixed_node_indices(template)
    for attempt in range(max_attempts):
        scales = np.asarray([
            min(scale_max, max(scale_min,
                               math.exp(rng.gauss(0.0, sigma))))
            for _ in range(edge_count)], dtype=np.float64)
        moved, rest, edge_error = _solve_lengths(template, scales, fixed)
        if edge_error >= LENGTH_EDGE_TOLERANCE:
            continue
        deformed = _transform_controls(template, moved)
        if topology_signature(deformed) != baseline:
            continue
        ratios = [
            float(np.linalg.norm(moved[first] - moved[second]) / rest[position])
            for position, (first, second) in enumerate(
                (index_of(edge["a"], template), index_of(edge["b"], template))
                for edge in template["edges"])
        ]
        return LengthPerturbation(
            template=deformed,
            scales=[float(value) for value in scales],
            ratios=ratios,
            edge_error=edge_error,
            attempts=attempt + 1,
            topology_preserved=True,
            applied=True,
            fallback=False,
        )
    return LengthPerturbation(
        template=copy.deepcopy(template),
        scales=[1.0] * edge_count,
        ratios=[1.0] * edge_count,
        edge_error=0.0,
        attempts=max_attempts,
        topology_preserved=True,
        applied=False,
        fallback=True,
    )


def index_of(node_id, template: dict) -> int:
    for position, node in enumerate(template["nodes"]):
        if node["id"] == node_id:
            return position
    raise KeyError(node_id)
