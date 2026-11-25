"""Compare shortest paths between corresponding cells on native ink masks."""

from dataclasses import dataclass
from math import sqrt

import numpy as np
from scipy.ndimage import distance_transform_edt
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra


@dataclass
class InkDistances:
    """Distances are in native pixels. Disconnected cells have infinite distance."""

    mask: np.ndarray
    cells: np.ndarray
    indices: np.ndarray
    paths: np.ndarray

    @classmethod
    def from_mask(cls, mask):
        mask = np.asarray(mask, dtype=bool)
        if mask.ndim != 2 or not mask.any():
            raise ValueError('Ink distances require a nonempty 2-D mask')
        cells = np.argwhere(mask)
        indices = np.full(mask.shape, -1, dtype=np.int32)
        indices[mask] = np.arange(len(cells))
        starts, ends, weights = [], [], []
        for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
            neighbor = cells + (dy, dx)
            inside = np.all((neighbor >= 0) & (neighbor < mask.shape), axis=1)
            sources = np.flatnonzero(inside)
            destinations = indices[tuple(neighbor[inside].T)]
            linked = destinations >= 0
            starts.append(sources[linked])
            ends.append(destinations[linked])
            weights.append(np.full(linked.sum(), sqrt(dy * dy + dx * dx)))
        graph = coo_matrix((np.concatenate(weights), (np.concatenate(starts), np.concatenate(ends))),
                           shape=(len(cells), len(cells))).tocsr()
        return cls(mask, cells, indices, dijkstra(graph, directed=False))


def centered_masks(first, second):
    """Center the two ink bounds on a shared grid without resampling the ink."""
    crops = []
    for mask in (first, second):
        cells = np.argwhere(mask)
        if not len(cells):
            raise ValueError('Cannot align an empty ink mask')
        (y0, x0), (y1, x1) = cells.min(0), cells.max(0)
        crops.append(mask[y0:y1 + 1, x0:x1 + 1])
    side = max(max(mask.shape) for mask in crops)
    aligned = []
    for crop in crops:
        canvas = np.zeros((side, side), dtype=bool)
        height, width = crop.shape
        y, x = (side - height) // 2, (side - width) // 2
        canvas[y:y + height, x:x + width] = crop
        aligned.append(canvas)
    return aligned


def directed_change(source, target, match_radius, relative_change):
    distance, closest = distance_transform_edt(~target.mask, return_indices=True)
    y, x = source.cells.T
    matched = distance[y, x] <= match_radius
    corresponding = target.indices[tuple(closest[:, y[matched], x[matched]])]
    result = {'matched_ink': float(matched.mean()), 'reachable_changed': None,
              'distance_changed': None, 'local_distance_changed_p95': None, 'mean_relative_change': None}
    if len(corresponding) < 2:
        return result
    actual = source.paths[np.ix_(matched, matched)]
    reference = target.paths[np.ix_(corresponding, corresponding)]
    finite_source, finite_target = np.isfinite(actual), np.isfinite(reference)
    both_finite = finite_source & finite_target
    reachable_changed = finite_source != finite_target
    delta = reachable_changed.astype(float)
    a, b = actual[both_finite], reference[both_finite]
    # The four-pixel denominator floor keeps tiny distances from dominating.
    delta[both_finite] = np.abs(a - b) / np.maximum(np.maximum(a, b), 4.)
    upper = np.triu_indices(len(corresponding), 1)
    significant = delta >= relative_change
    by_endpoint = significant.sum(axis=1) / (len(corresponding) - 1)
    return result | {'reachable_changed': float(reachable_changed[upper].mean()),
                     'distance_changed': float(significant[upper].mean()),
                     'local_distance_changed_p95': float(np.quantile(by_endpoint, .95)),
                     'mean_relative_change': float(delta[upper].mean())}


def compare(first, second, *, match_radius=sqrt(2) + 1e-6, relative_change=.20):
    """Compare a registered pair. The quantities describe change before any whitelist cut."""
    a, b = map(InkDistances.from_mask, centered_masks(first, second))
    forward = directed_change(a, b, match_radius, relative_change)
    backward = directed_change(b, a, match_radius, relative_change)
    return {k: None if value is None or backward[k] is None else (value + backward[k]) / 2
            for k, value in forward.items()}
