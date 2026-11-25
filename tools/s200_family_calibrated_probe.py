#!/usr/bin/env python3
"""Per-case calibrated topology probe: can inputs of different family templates be told apart?

Inputs come from the official S200 case perturbation applied to the converted templates
(s200_family_templates_v1): perturb_template_lengths(.35, .6, 1.6) + case_paths_with_jitter
(.018, .12, .12), width ~ U(1, 3) per family and resolution, one angle per 15-degree sector
shared by the family. Legality follows the official checks generalised to multi-component
glyphs: same 8-connected component count as the canonical render at that view, no border
pixels, and at 32 px the official structural counts. Up to 24 jitter retries, then the
canonical paths (as the official fallback).

For each view, every member gets one observed input (g=0) and K calibration inputs.
Per ink cell of a reference input R the probe records (unmatched, share of significant
geodesic changes, share of reachability changes) against another input X, using up to
LANDMARKS geodesic sources. Thresholds are per cell: the max over R's own K variants.
The exceed-count threshold C is the max leave-one-out exceed count among those variants.
Another member B is distinguishable from A at that view if, with A or B as reference,
the other's observed input exceeds more cells than C.

    python tools/s200_family_calibrated_probe.py [--families N] [--workers 16] [--k 12]
"""
import argparse
import json
import math
import random
import time
from collections import defaultdict
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from scipy.ndimage import distance_transform_edt, label
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

import topo_bq_fast_raster as raster
import topo_round7_angle360_corpus as post
from topo_length_perturbation import perturb_template_lengths, topology_signature
from topo_vector_template import template_to_structure
from topo_vector_template_corpus import case_paths_with_jitter
from s200_strokes_to_template import apply_negatives

R11 = Path(__file__).resolve().parents[1] / 'build/topo_vector_calibration_round11'
TEMPLATES = R11 / 's200_family_templates_v2'
OUT = R11 / 's200_family_calibrated_probe_v1'
RESOLUTIONS = (16, 24, 32, 48)
SECTORS = 6
SEED = 5521
LANDMARKS = 160
MATCH = math.sqrt(2) + 1e-6
RELATIVE = .20
SHIFT = 2
EIGHT = np.ones((3, 3))
STATE = {}


def rng_for(*parts):
    return random.Random('|'.join(map(str, (SEED, *parts))))


# ------------------------------------------------------------------ rendering
def components(mask):
    return int(label(mask, EIGHT)[1])


def canonical_view(template, angle, resolution, width):
    image, meta = raster.render(apply_negatives(template_to_structure(template).paths, template), angle, resolution, width)
    mask = image < 128
    return mask, components(mask), (post.structural_counts(image) if resolution == 32 else None)


def legal(image, meta, ref_components, ref_counts, resolution):
    """'' when legal, otherwise the first failed check."""
    mask = image < 128
    if meta['border_pixels']:
        return 'border'
    if components(mask) != ref_components:
        return 'components'
    if resolution == 32 and post.structural_counts(image) != ref_counts:
        return 'cavity'
    return ''


def official_inputs(name, template, resolution, width, angles, count):
    """count perturbed geometries, each rendered at every sector angle."""
    baseline = topology_signature(template) if template['edges'] else None
    refs = [canonical_view(template, a, resolution, width) for a in angles]
    out = [[None] * len(angles) for _ in range(count)]
    stats = defaultdict(int)
    for g in range(count):
        lrng = rng_for(name, resolution, g, 'length')
        outcome = perturb_template_lengths(template, lrng, .35, .6, 1.6, baseline=baseline)
        content = template_to_structure(outcome.template if outcome.applied else template)
        stats['geometries'] += 1
        stats['length_applied'] += int(outcome.applied)
        stats['length_attempts'] += int(outcome.attempts)
        for s, angle in enumerate(angles):
            stats['views'] += 1
            for attempt in range(24):
                paths = case_paths_with_jitter(content, rng_for(name, resolution, g, s, attempt), .018, .12, .12)
                image, meta = raster.render(apply_negatives(paths, template), angle, resolution, width)
                stats['renders'] += 1
                reason = legal(image, meta, refs[s][1], refs[s][2], resolution)
                if not reason:
                    break
                stats['reject_' + reason] += 1
            else:
                stats['canonical_fallback'] += 1
                image = np.where(refs[s][0], 0, 255).astype(np.uint8)
            out[g][s] = image < 128
    return out, dict(stats)


# ------------------------------------------------------------------ probe
class Ink:
    def __init__(self, mask):
        ys, xs = np.nonzero(mask)
        self.mask = mask
        self.cells = np.stack([ys, xs], 1)
        index = np.full(mask.shape, -1, np.int32)
        index[ys, xs] = np.arange(len(ys))
        self.index = index
        starts, ends, weights = [], [], []
        for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
            nb = self.cells + (dy, dx)
            inside = np.all((nb >= 0) & (nb < mask.shape), axis=1)
            src = np.flatnonzero(inside)
            dst = index[tuple(nb[inside].T)]
            ok = dst >= 0
            starts.append(src[ok]); ends.append(dst[ok]); weights.append(np.full(ok.sum(), math.hypot(dy, dx)))
        n = len(ys)
        self.graph = coo_matrix((np.concatenate(weights), (np.concatenate(starts), np.concatenate(ends))),
                                shape=(n, n)).tocsr()
        step = max(1, int(math.ceil(n / LANDMARKS)))
        self.landmarks = np.arange(0, n, step)
        self.from_landmarks = dijkstra(self.graph, directed=False, indices=self.landmarks)


def place(mask, side, offset):
    canvas = np.zeros((side, side), bool)
    h, w = mask.shape
    y, x = (side - h) // 2 + offset[0], (side - w) // 2 + offset[1]
    canvas[y:y + h, x:x + w] = mask
    return canvas, (y, x)


def register(ref, other):
    side = max(*ref.shape, *other.shape) + 2 * SHIFT + 2
    r, _ = place(ref, side, (0, 0))
    best, best_off = -1, (0, 0)
    for dy in range(-SHIFT, SHIFT + 1):
        for dx in range(-SHIFT, SHIFT + 1):
            o, _ = place(other, side, (dy, dx))
            score = (r & o).sum() * 100 - (dy * dy + dx * dx)
            if score > best:
                best, best_off = score, (dy, dx)
    return side, best_off


def cell_state(ref, other):
    """(unmatched, geodesic change share, reachability change share) per ref cell."""
    side, off = register(ref.mask, other.mask)
    _, (ry, rx) = place(ref.mask, side, (0, 0))
    canvas, (oy, ox) = place(other.mask, side, off)
    dist, nearest = distance_transform_edt(~canvas, return_indices=True)
    py, px = ref.cells[:, 0] + ry, ref.cells[:, 1] + rx
    matched = dist[py, px] <= MATCH
    corr = np.full(len(ref.cells), -1)
    ny, nx = nearest[0][py[matched], px[matched]] - oy, nearest[1][py[matched], px[matched]] - ox
    corr[matched] = other.index[ny, nx]
    lm_ok = matched[ref.landmarks]
    unmatched = (~matched).astype(np.float32)
    geo = np.zeros(len(ref.cells), np.float32)
    reach = np.zeros(len(ref.cells), np.float32)
    if lm_ok.sum() >= 2:
        sources = corr[ref.landmarks[lm_ok]]
        d_other = dijkstra(other.graph, directed=False, indices=sources)[:, corr[matched]]
        d_ref = ref.from_landmarks[lm_ok][:, matched]
        fin_r, fin_o = np.isfinite(d_ref), np.isfinite(d_other)
        changed_reach = fin_r != fin_o
        both = fin_r & fin_o
        rel = np.zeros_like(d_ref)
        rel[both] = np.abs(d_ref[both] - d_other[both]) / np.maximum(np.maximum(d_ref[both], d_other[both]), 4.)
        significant = changed_reach | (rel >= RELATIVE)
        geo[matched] = significant.mean(0)
        reach[matched] = changed_reach.mean(0)
    return np.stack([unmatched, geo, reach], 1)


def exceed(state, threshold):
    return int((state > threshold + 1e-9).any(1).sum())


def calibrate(ref, variants):
    states = np.stack([cell_state(ref, v) for v in variants])  # K x N x 3
    threshold = states.max(0)
    loo = []
    for k in range(len(states)):
        rest = np.delete(states, k, 0).max(0)
        loo.append(exceed(states[k], rest))
    return threshold, max(loo), loo


# ------------------------------------------------------------------ family job
def init(templates, k):
    STATE['templates'] = templates
    STATE['k'] = k


def family_job(parent):
    templates, k = STATE['templates'], STATE['k']
    members = sorted(n for n, t in templates.items() if t['family_parent'] == parent)
    split = templates[parent]['family_split']
    rows, views = [], []
    stats = defaultdict(int)
    for resolution in RESOLUTIONS:
        vr = rng_for(parent, resolution, 'view')
        width = round(vr.uniform(1., 3.), 4)
        angles = [15 * s + vr.uniform(0., 15.) for s in range(SECTORS)]
        inputs = {}
        for m in members:
            inputs[m], st = official_inputs(m, templates[m], resolution, width, angles, k + 1)
            for key, v in st.items():
                stats[key] += v
        for s in range(SECTORS):
            ink = {m: [Ink(inputs[m][g][s]) for g in range(k + 1)] for m in members}
            calib = {m: calibrate(ink[m][0], ink[m][1:]) for m in members}
            counts = {}
            for a in members:
                threshold, c, loo = calib[a]
                views.append({'parent': parent, 'split': split, 'resolution': resolution, 'sector': s,
                              'member': a, 'cells': len(ink[a][0].cells), 'C': c,
                              'loo_mean': float(np.mean(loo))})
                for b in members:
                    if b != a:
                        counts[a, b] = exceed(cell_state(ink[a][0], ink[b][0]), threshold)
            for i, a in enumerate(members):
                for b in members[i + 1:]:
                    ca, cb = calib[a][1], calib[b][1]
                    rows.append({'parent': parent, 'split': split, 'resolution': resolution, 'sector': s,
                                 'angle': round(angles[s], 3), 'width': width, 'a': a, 'b': b,
                                 'exceed_a_ref': counts[a, b], 'C_a': ca, 'exceed_b_ref': counts[b, a], 'C_b': cb,
                                 'dir_a': int(counts[a, b] > ca), 'dir_b': int(counts[b, a] > cb),
                                 'distinguishable': int(counts[a, b] > ca or counts[b, a] > cb)})
    return rows, views, dict(stats)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--families', type=int, default=0, help='limit (0 = all)')
    p.add_argument('--workers', type=int, default=16)
    p.add_argument('--k', type=int, default=12)
    p.add_argument('--out', default=str(OUT))
    args = p.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    begin = time.monotonic()
    templates = json.loads((TEMPLATES / 'templates.json').read_text(encoding='utf8'))
    failed = set(json.loads((TEMPLATES / 'ROUNDTRIP.json').read_text(encoding='utf8'))['summary']['failed'])
    templates = {n: t for n, t in templates.items() if n not in failed}
    parents = sorted({t['family_parent'] for t in templates.values()})
    if args.families:
        parents = parents[:: max(1, len(parents) // args.families)][:args.families]
    rows, views, stats = [], [], defaultdict(int)
    with Pool(args.workers, initializer=init, initargs=(templates, args.k)) as pool:
        for i, (r, v, st) in enumerate(pool.imap_unordered(family_job, parents), 1):
            rows += r; views += v
            for key, val in st.items():
                stats[key] += val
            if i % 20 == 0 or i == len(parents):
                print(json.dumps({'families': i, 'of': len(parents), 'seconds': round(time.monotonic() - begin, 1)}),
                      flush=True)
    import csv
    for fname, table in (('PAIRS.tsv', rows), ('VIEWS.tsv', views)):
        with open(out / fname, 'w', newline='', encoding='utf8') as f:
            w = csv.DictWriter(f, fieldnames=list(table[0]), delimiter='\t'); w.writeheader(); w.writerows(table)
    summary = {'families': len(parents), 'k': args.k, 'excluded_templates': sorted(failed),
               'render_stats': dict(stats), 'seconds': round(time.monotonic() - begin, 1), 'retention': {}}
    for split in ('train', 'val'):
        for res in RESOLUTIONS:
            sel = [r for r in rows if r['split'] == split and r['resolution'] == res]
            if not sel:
                continue
            kept = defaultdict(set)
            for r in sel:
                if r['distinguishable']:
                    kept[r['parent'], r['sector'], r['a']].add(r['b']); kept[r['parent'], r['sector'], r['b']].add(r['a'])
            n_inputs = len({(r['parent'], r['sector'], m) for r in sel for m in (r['a'], r['b'])})
            summary['retention'][f'{split}_{res}'] = {
                'pairs': len(sel), 'distinguishable_pairs': sum(r['distinguishable'] for r in sel),
                'inputs': n_inputs, 'inputs_with_distinguishable_sibling': len(kept),
                'parents': len({r['parent'] for r in sel}),
                'parents_with_any': len({r['parent'] for r in sel if r['distinguishable']})}
    (out / 'SUMMARY.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf8')
    print(json.dumps(summary['retention'], indent=1))


if __name__ == '__main__':
    main()
