"""Drop-in vectorized residual for topo_length_perturbation._solve_lengths.

Same least_squares call, same start, bounds and tolerances; only the residual's Python
loop over edges is replaced by array ops (for 2-D vectors norm == sqrt(x0*x0 + x1*x1)
exactly), so the solver sees the same values. topo_length_perturbation.py is not edited:
`install()` swaps the function in at runtime. `python s200_fast_length.py` checks that
perturb_template_lengths returns identical templates with and without the patch.
"""
import math

import numpy as np
from scipy.optimize import least_squares

import topo_length_perturbation as tlp

_official = tlp._solve_lengths
EXACT_JACOBIAN = False  # True: analytic Jacobian (same objective, not bit-identical)


def _solve_lengths(template, scales, fixed):
    raw_points, index = tlp._node_indices(template)
    points = np.asarray(raw_points, dtype=np.float64)
    edges = [(index[edge["a"]], index[edge["b"]]) for edge in template["edges"]]
    if not edges:
        return points, np.asarray([], dtype=np.float64), 0.0
    a = np.asarray([e[0] for e in edges])
    b = np.asarray([e[1] for e in edges])
    rest = np.asarray([np.linalg.norm(points[first] - points[second]) for first, second in edges])
    if np.any(rest <= 1e-12):
        return points, rest, math.inf
    fixed_set = set(fixed)
    free = [i for i in range(len(points)) if i not in fixed_set]
    if not free:
        return points, rest, math.inf
    target = rest * scales
    start = points[free]

    def unpack(values):
        moved = points.copy()
        moved[free] = values.reshape(-1, 2)
        return moved

    def residual(values):
        moved = unpack(values)
        d = moved[a] - moved[b]
        return np.concatenate((np.sqrt(d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1]) - target,
                               tlp.LENGTH_REGULARIZATION * (moved[free] - start).ravel()))

    jac = '2-point'
    if EXACT_JACOBIAN:
        col = np.full(len(points), -1)
        col[free] = np.arange(len(free))
        rows_e = np.arange(len(edges))
        sides = [(sign, rows_e[col[nodes] >= 0], col[nodes][col[nodes] >= 0]) for sign, nodes in ((1., a), (-1., b))]
        reg = np.eye(2 * len(free)) * tlp.LENGTH_REGULARIZATION

        def jac(values):
            moved = unpack(values)
            d = moved[a] - moved[b]
            u = d / np.maximum(np.sqrt((d * d).sum(1)), 1e-12)[:, None]
            J = np.zeros((len(edges), 2 * len(free)))
            for sign, e, c in sides:  # a != b, so the two sides never write the same cell
                J[e, 2 * c] = sign * u[e, 0]
                J[e, 2 * c + 1] = sign * u[e, 1]
            return np.vstack((J, reg))
    result = least_squares(residual, start.ravel(), jac=jac, bounds=(0.0, 1.0), max_nfev=200,
                           ftol=1e-12, xtol=1e-12, gtol=1e-12)
    moved = unpack(result.x)
    d = moved[a] - moved[b]
    edge_error = float(np.abs(np.sqrt(d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1]) - target).max())
    return moved, rest, edge_error


def install():
    tlp._solve_lengths = _solve_lengths


if __name__ == '__main__':
    import json, random, time
    from pathlib import Path
    T = json.loads((Path(__file__).resolve().parent.parent / 'build/topo_vector_calibration_round11/s200_family_templates_v2/templates.json').read_text(encoding='utf8'))
    names = [n for n in sorted(T)[::40] if T[n]['edges']]
    timing = {}
    outs = {}
    for label, fn in (('official', _official), ('fast', _solve_lengths)):
        tlp._solve_lengths = fn
        t0 = time.time()
        outs[label] = [tlp.perturb_template_lengths(T[n], random.Random(g), .35, .6, 1.6) for n in names for g in range(3)]
        timing[label] = round(time.time() - t0, 1)
    same = sum(x.template == y.template and x.attempts == y.attempts and x.applied == y.applied
               for x, y in zip(outs['official'], outs['fast']))
    print({'samples': len(outs['fast']), 'identical': same, 'seconds': timing})
    assert same == len(outs['fast'])
