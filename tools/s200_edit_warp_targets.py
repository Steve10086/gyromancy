"""Recover local output supervision from real S200 family edits and stroke labels."""

from collections import Counter, defaultdict
from functools import lru_cache
import json

import numpy as np
from PIL import Image
from scipy.ndimage import map_coordinates
from scipy.spatial import cKDTree
import torch
from torch.nn import functional as F

import s200_family_train_labels as replay
import s200_strokes_to_template as conversion
import train_bq_integrated_s200 as original
from build_s200_local_variants import resize32_aspect
from topo_vector_template import _stroke_margin, stroke_pixel_width


MAX_POINTS = 24


def bounds(paths):
    points = np.concatenate(paths)
    return points.min(0), points.max(0)


def sample(mask, xy):
    return map_coordinates(mask.astype(np.float32, copy=False), xy[:, ::-1].T - .5,
                           order=1, mode='constant', cval=0.)


class EditAtlas:
    def __init__(self):
        self.paths, self.metadata = conversion.family_strokes()
        path = replay.corpus.TEMPLATES / 'templates.json'
        self.templates = json.loads(path.read_text(encoding='utf8'))

    @lru_cache(maxsize=None)
    def frame(self, name):
        """Compose the vector conversion, canonical fit, and model crop/resize."""
        raw = self.paths[name]
        template = self.templates[name]
        if template['cut_representation'] == 'negative':
            meta = self.metadata[name]
            reconstructed, _ = conversion.replay(meta['source'], meta['record'])
            raw, _ = reconstructed
        low, high = bounds(raw)
        first = (1 - 2 * conversion.MARGIN) / max(high - low)
        offset = .5 - (low + high) * (.5 * first)
        canonical = replay.template_to_structure(template).paths
        lo, hi = bounds(replay.cut(canonical, template, 0., 32, 1.))
        margin = _stroke_margin(stroke_pixel_width(1., 32))
        fitted = (31 - 2 * margin) / max(hi - lo)
        offset = offset * fitted + 15.5 - (lo + hi) * (.5 * fitted)
        path = replay.corpus.OUT / 'templates' / f'{name}_template.png'
        with Image.open(path) as image:
            mask = np.asarray(image.convert('L')) < 128
        lo, hi = replay.edges.bounds(np.where(mask, 0, 255))
        span = hi - lo
        size = np.floor(span * (32 / max(span)) + .5).clip(1, 32)
        resize = size / span
        offset = (offset - lo) * resize + (32 - size) // 2
        model_mask = resize32_aspect(mask)
        # The atlas uses dense segment samples to remove apparent changes caused only by raster fit.
        step = 0.20 / max(first * fitted * resize)
        dense = []
        for stroke in self.paths[name]:
            for a, b in zip(stroke[:-1], stroke[1:]):
                dense.append(np.linspace(a, b, max(2, 1 + int(np.ceil(np.linalg.norm(b - a) / step)))))
        return first * fitted * resize, offset, model_mask, cKDTree(np.concatenate(dense))

    @lru_cache(maxsize=3000)
    def pair(self, positive, rival):
        if self.templates[positive]['family_parent'] != self.templates[rival]['family_parent']:
            return None
        a, b = self.metadata[positive]['record'], self.metadata[rival]['record']
        if (a is None) == (b is None):
            return None
        record = a if a is not None else b
        gain, offset, mask, ink = self.frame(positive)
        other_gain, other_offset, other_mask, other_ink = self.frame(rival)
        y, x = np.mgrid[:32, :32]
        xy = np.stack((x, y), -1).reshape(-1, 2) + .5
        raw = (xy - offset) / gain
        pos = mask.reshape(-1).astype(bool)
        other_alpha = sample(other_mask, raw * other_gain + other_offset)
        other = other_alpha > .75
        known = (other_alpha < .25) | other
        d1, d2 = [tree.query(raw)[0] * gain.mean() for tree in (ink, other_ink)]
        # Preserve only signed changes independently supported by the actual vector edit.
        changed = known & (((pos & ~other) & (d1 < .8) & (d2 > 1.0)) |
                           ((~pos & other) & (d2 < .8) & (d1 > 1.0)))
        if changed.sum() < 2:
            return None
        near = cKDTree(xy[changed]).query(xy)[0] <= 3.5
        anchors = near & known & pos & other
        if not anchors.any():
            return None
        selected = changed | anchors
        return (xy[selected] / 16 - 1, np.stack((pos[selected], other[selected])), changed[selected],
                tuple(sorted({r['operation'] for r in record['edits']})))


def mapped_points(target, observed, points):
    """Interpolate residuals from nearby stroke labels around a global similarity fit."""
    target, observed = target.reshape(-1, 2), observed.reshape(-1, 2)
    t0, q0 = target.mean(0), observed.mean(0)
    x, y = (target - t0).T
    u, v = (observed - q0).T
    denom = max(1e-7, float(x @ x + y @ y))
    a, b = (x @ u + y @ v) / denom, (x @ v - y @ u) / denom
    matrix = np.array(((a, b), (-b, a)))
    predicted = (target - t0) @ matrix + q0
    distance, near = cKDTree(target).query(points, k=4)
    weights = (distance ** 2 + .025 ** 2) ** -1
    adjustment = ((observed - predicted)[near] * weights[..., None]).sum(1) / weights.sum(1, keepdims=True)
    return (points - t0) @ matrix + q0 + adjustment


def local_target(atlas_pair, target, observed, mask):
    points, expected, diff, operations = atlas_pair
    side = mask.shape[0]
    q = mapped_points(target, observed, points)
    xy = (q + 1) * (side / 2)
    cells = np.floor(xy).astype(int).clip(0, side - 1)
    actual = sample(mask, xy)
    reliable = np.abs(actual - expected[0].astype(float)) <= .30
    reliable &= (np.abs(q) < 1).all(-1)

    def unique_cells(where, cap):
        selected = np.flatnonzero(where)
        _, unique = np.unique(cells[selected], axis=0, return_index=True)
        selected = selected[np.sort(unique)]
        return selected[np.linspace(0, len(selected) - 1, min(cap, len(selected)), dtype=int)]

    changed = unique_cells(reliable & diff, MAX_POINTS // 2)
    anchors = unique_cells(reliable & ~diff, MAX_POINTS // 2)
    if len(changed) < 2 or not len(anchors):
        return None
    chosen = np.r_[changed, anchors]
    weights = np.repeat([.5 / len(changed), .5 / len(anchors)], [len(changed), len(anchors)])
    return q[chosen].astype(np.float32), expected[:, chosen].astype(np.float32), weights.astype(np.float32), len(changed), operations


class OutputSupervision:
    def __init__(self, atlas, data, labels, start, load_mask, indices):
        targets = labels.target.cpu().numpy()
        queries = labels.query[start:].cpu().numpy()
        count = labels.count.cpu().numpy()
        self.records = defaultdict(dict)
        self.stats = Counter()
        names = data['name_index']
        for index in sorted(indices):
            row = data['rows'][index]
            positive = row['structure']
            template = names[positive]
            for rival in row['visible_family_negatives'].split(','):
                if not rival:
                    continue
                pair = atlas.pair(positive[2:], rival[2:])
                if pair is None:
                    continue
                n = count[template]
                local = local_target(pair, targets[template, :n], queries[index - start, :n], load_mask(row['image_path']))
                if local is not None:
                    self.records[index][names[rival]] = local
                    self.stats.update(local[-1])
        self.masks = data['target_masks'].float()

    def batch(self, examples, device):
        # Use at most one verified contrast per case. Zero-padded points have zero weight.
        selected = []
        for j, (case, ids) in enumerate(examples):
            available = self.records.get(case, {})
            for offset, rival in enumerate(ids[1:], 1):
                if rival in available:
                    selected.append((j, offset, ids[0], rival, available[rival]))
                    break
        if not selected:
            return None
        size = len(selected)
        points = np.zeros((size, MAX_POINTS, 2), np.float32)
        expected = np.zeros((size, 2, MAX_POINTS), np.float32)
        weight = np.zeros((size, MAX_POINTS), np.float32)
        for i, (_, _, _, _, (xy, truth, w, _, _)) in enumerate(selected):
            n = len(w)
            points[i, :n], expected[i, :, :n], weight[i, :n] = xy, truth, w
        j, offsets, positive, negative, _ = zip(*selected)
        return (torch.tensor(j, device=device)[:, None], torch.tensor([(0, k) for k in offsets], device=device),
                torch.tensor(list(zip(positive, negative)), device=device),
                *(torch.from_numpy(value).to(device) for value in (points, expected, weight)))

    def loss(self, examples, coarse, residual):
        batch = self.batch(examples, coarse.device)
        if batch is None:
            return coarse.new_zeros(())
        rows, slots, ids, points, expected, weight = batch
        actual = project(self.masks[ids], coarse[rows, slots], residual[rows, slots], points)
        return ((actual - expected).square().mean(1) * weight).sum() / len(examples)


def project(masks, coarse, residual, points):
    grid = points[:, None].expand(-1, 2, -1, -1).flatten(0, 1)[:, :, None]
    grid = original.compose(coarse.flatten(0, 1), residual.flatten(0, 1), grid, inverse=True)
    return F.grid_sample(masks.flatten(0, 1), grid, align_corners=False)[:, 0, :, 0].unflatten(0, (-1, 2))
