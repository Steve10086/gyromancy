"""Learn line/curve intervals and corner elements, then audit typed path matching."""
import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter1d
import torch
from torch import nn
from torch.nn import functional as F

import bq_s200_edge_labels as replay
import train_skeleton_edge_cost as edge


OUTPUT = edge.ROUND / 'learned_skeleton_elements_v1'
SAMPLES = 49
PARAMETER = np.linspace(0, 1, SAMPLES)
SEED = 2718
LINE, CURVE, CORNER = range(3)


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def unit(x):
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-6)


def at(points, timeline, ln):
    return np.stack([np.interp(ln, timeline, col) for col in points.T], axis=-1)


def source_kinds(names):
    replay.init_worker()
    kinds = {}
    for name in names:
        # The cached vector paths use the same order as these source elements.
        if name.startswith('s'):
            structure, _, _, _ = replay.generator.load_structure(name)
            kinds[name] = [p.kind for p in (*structure.edges, *structure.primitives)]
        else:
            data = replay.generator.STATE['branch_data'][name]
            kinds[name] = [p['kind'] for p in (*data['initials'], *data['branches'])]
    return kinds


class VectorSource:
    def __init__(self, graph, paths, kinds):
        side = max(graph['width'], graph['height'], 32)
        offset = np.array([(side - graph['width']) // 2, (side - graph['height']) // 2])
        self.paths = (paths + 1) * (side / 2) - offset
        self.start = self.paths[:, :-1]
        self.step = self.paths[:, 1:] - self.start
        self.denom = np.maximum((self.step ** 2).sum(-1), 1e-8)
        self.kind = np.array([CURVE if k in ('curve', 'circle') else LINE for k in kinds])
        self.corners = []
        for path, kind in zip(self.paths, kinds, strict=True):
            if kind != 'square':
                self.corners.append(np.empty((0, 2)))
                continue
            closed = np.linalg.norm(path[0] - path[-1]) < .1
            # The generator preserves vertex parameter when caching the 13 samples.
            indices = [0, 3, 6, 9] if closed else [6]
            self.corners.append(path[indices])

    def labels(self, points, span):
        delta = points[:, None, None] - self.start
        progress = ((delta * self.step).sum(-1) / self.denom).clip(0, 1)
        d = np.linalg.norm(delta - progress[..., None] * self.step, axis=-1).min(-1)
        owner = d.argmin(1)
        nearest = d[np.arange(len(points)), owner]
        second = np.partition(d, 1, axis=1)[:, 1] if d.shape[1] > 1 else np.full(len(points), np.inf)
        visible = (nearest <= 1.35) & (second - nearest >= .50)
        kind = np.where(visible, self.kind[owner], -1)
        corner = np.full(len(points), -1)
        # Identify bends only where both arms are represented by this traced edge.
        interior = (PARAMETER * span >= .85) & ((1 - PARAMETER) * span >= .85)
        for i in set(owner[visible]):
            selected = (i == owner) & visible & interior
            if not selected.any():
                continue
            landmarks = self.corners[i]
            if not len(landmarks):
                corner[selected] = 0
                continue
            bend_dist = np.linalg.norm(points[selected, None] - landmarks, axis=-1).min(-1)
            corner[selected] = np.where(bend_dist <= .78, 1, np.where(bend_dist >= 1.48, 0, -1))
        return np.stack((kind, corner))


def path_features(path):
    a = np.array(path, dtype=np.float64)
    original_length = np.r_[0, np.cumsum(np.linalg.norm(np.diff(a, axis=0), axis=1))]
    span = original_length[-1]
    if span < .4:
        return None
    pts = at(a, original_length / span, PARAMETER)
    smoothed = gaussian_filter1d(pts, .75, axis=0, mode='nearest')
    features, turns = [], []
    for radius in (.05, .12, .24):
        before = np.maximum(0, PARAMETER - radius)
        after = np.minimum(1, PARAMETER + radius)
        u, v = at(smoothed, PARAMETER, before), at(smoothed, PARAMETER, after)
        left, right = unit(smoothed - u), unit(v - smoothed)
        sine = left[:, 0] * right[:, 1] - left[:, 1] * right[:, 0]
        cosine = (left * right).sum(-1).clip(-1, 1)
        chord = np.linalg.norm(v - u, axis=-1)
        ratio = chord / ((after - before) * span)
        ratio = ratio.clip(0, 1.1)
        features.extend((sine, (1 - cosine) / 2, ratio))
        turns.append(np.arctan2(sine, cosine))
    features.extend((np.full(SAMPLES, min(span, 120) / 48), np.minimum(PARAMETER, 1 - PARAMETER)))
    return np.asarray(features, dtype=np.float32), span, pts, np.asarray(turns, dtype=np.float32)


def stage(output):
    dev = set(read(edge.OUTPUT / 'SPLIT.json')['indices']['dev'])
    lines = (edge.OUTPUT / 'REQUESTS.tsv').read_text(encoding='utf8').splitlines()
    rows = [line for line in lines if int(line.split('\t', 1)[0]) in dev]
    assert len(rows) == len(dev)
    directory = output / 'development_replay'
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'REQUESTS.tsv').write_text('\n'.join(rows) + '\n', encoding='utf8')


def prepare(output):
    manifest, digest = edge.manifest()
    base = read(edge.OUTPUT / 'SPLIT.json')
    holdout = edge.OUTPUT / 'production_validation'
    live = read(holdout / 'SPLIT.json')
    assert digest == base['manifest_sha256'] == live['manifest_sha256']
    split = {i: part for part in ('train', 'dev') for i in base['indices'][part]}
    split.update({i: 'test' for i in live['indices']['test']})
    with np.load(edge.LABELS) as vectors:
        assert vectors['source_sha256'].item() == digest
        names = {s: i for i, s in enumerate(vectors['names'])}
        queries, targets, counts = (vectors[k] for k in ('query', 'target', 'edges'))
    kinds = source_kinds(names)
    frames, tags, lengths, angles, partitions = [], [], [], [], []
    pair_cases, templates = [], {}
    def encode(graph, paths, name, partition):
        if not graph['reliableFrame']:
            return [-1] * len(graph['edges'])
        vector = VectorSource(graph, paths, kinds[name])
        ids = []
        for path in graph['edges']:
            encoded = path_features(path['path'])
            if encoded is None:
                ids.append(-1)
                continue
            features, span, pts, turn = encoded
            ids.append(len(frames))
            frames.append(features)
            tags.append(vector.labels(pts, span))
            lengths.append(span)
            angles.append(turn)
            partitions.append(partition)
        return ids

    seen = set()
    graphs = {'train': edge.OUTPUT / 'GRAPH_ROWS.jsonl',
              'dev': output / 'development_replay/GRAPH_ROWS.jsonl', 'test': holdout / 'GRAPH_ROWS.jsonl'}
    for partition, path in graphs.items():
        with path.open(encoding='utf8') as file:
            for row in map(json.loads, file):
                i = row['index']
                if split[i] != partition:
                    continue
                assert i not in seen
                seen.add(i)
                name = manifest[i]['structure']
                n = names[name]
                count = counts[n]
                t, q = row['template'], row['input']
                if name not in templates:
                    t_paths = targets[n, :count]
                    templates[name] = (encode(t, t_paths, name, partition), edge.source_intervals(t, t_paths))
                template_ids, ti = templates[name]
                q_paths = queries[i, :count]
                input_ids = encode(q, q_paths, name, partition)
                if partition != 'train' and row['hardPass'] and min(len(template_ids), len(input_ids)) > 1:
                    qi = edge.source_intervals(q, q_paths)
                    a, b = row['liveTemplate'], row['liveInput']
                    mates, _, _ = edge.match_intervals([ti[j] for j in a], [qi[j] for j in b])
                    if (mates >= 0).sum() >= 2:
                        pair_cases.append(dict(id=i, partition=partition, resolution=int(manifest[i]['resolution']),
                                               template=[template_ids[j] for j in a], input=[input_ids[j] for j in b],
                                               before=np.asarray(row['oldCost'])[np.ix_(a, b)].tolist(),
                                               mates=mates.tolist(), baseline=row['liveBaseline'][:len(a)]))
                if len(seen) % 1500 == 0:
                    print('prepared rasters', len(seen), flush=True)
    assert seen == set(split)
    output.mkdir(parents=True, exist_ok=True)
    np.savez(output / 'PATHS.npz', x=np.asarray(frames), y=np.asarray(tags, dtype=np.int8),
             span=np.asarray(lengths), angles=np.asarray(angles), split=np.asarray(partitions))
    (output / 'PAIRS.json').write_text(json.dumps(pair_cases, separators=(',', ':')), encoding='utf8')
    print('traced paths', len(frames), 'verified assignment cases', len(pair_cases), flush=True)


class ElementReader(nn.Module):
    def __init__(self):
        super().__init__()
        self.local = nn.Sequential(nn.Conv1d(11, 32, 5, padding=2), nn.GELU(),
                                   nn.Conv1d(32, 32, 5, padding=4, dilation=2), nn.GELU())
        self.readout = nn.Sequential(nn.Conv1d(64, 32, 3, padding=1), nn.GELU(), nn.Conv1d(32, 2, 1))

    def forward(self, x):
        local = self.local(x)
        global_features = local.mean(dim=-1, keepdim=True).expand_as(local)
        return self.readout(torch.cat((local, global_features), dim=1))


def f1(a, b):
    a, b = np.asarray(a, dtype=bool), np.asarray(b, dtype=bool)
    tp = (a & b).sum()
    return float(2 * tp / max(a.sum() + b.sum(), 1))


def classification(predict, truth):
    selected, found = int(predict.sum()), int((predict & truth).sum())
    return dict(labeled=len(truth), positives=int(truth.sum()), selected=selected, found=found,
                precision=found / max(selected, 1), recall=found / max(int(truth.sum()), 1), f1=f1(predict, truth))


@dataclass(frozen=True)
class Element:
    kind: int
    start: float
    end: float
    turn: tuple[float, ...]

    def reversed(self):
        return Element(self.kind, 1 - self.end, 1 - self.start, tuple(-x for x in reversed(self.turn)))


def decode(probabilities, angles, span, thresholds, *, corners=True):
    curve, peak = probabilities
    categories = (curve >= thresholds[0]).astype(int)
    # Bridge one-bin flicker before producing typed intervals.
    repeat = categories[:-2] == categories[2:]
    categories[1:-1][repeat] = categories[:-2][repeat]
    is_peak = (peak[1:-1] >= thresholds[1]) & (peak[1:-1] >= peak[:-2]) & (peak[1:-1] >= peak[2:])
    points = np.flatnonzero(is_peak) + 1 if corners else []
    chosen = []
    parts = []
    for i in sorted(points, key=lambda j: peak[j], reverse=True):
        if min(PARAMETER[i], 1 - PARAMETER[i]) * span < .85:
            continue
        if all(abs(PARAMETER[i] - PARAMETER[j]) * span >= 1.6 for j in chosen):
            chosen.append(i)
            loc = PARAMETER[i]
            parts.append(Element(CORNER, loc, loc, (float(angles[1, i]),)))
    # A corner separates its two straight arms while staying a distinct element.
    jumps = np.flatnonzero(categories[1:] != categories[:-1]) + 1
    jumps = np.unique(np.r_[jumps, [i for i in chosen if categories[i] == LINE]].astype(int))
    for a, b in zip(np.r_[0, jumps], np.r_[jumps, SAMPLES], strict=True):
        start, end = a / SAMPLES, b / SAMPLES
        if (end - start) * span < .95:
            continue
        kind = categories[a]
        # Preserve the direction changes inside an arc. Opposite bends can cancel in a single mean.
        profile = np.interp((.15, .50, .85), np.linspace(0., 1., b-a), angles[1, a:b]) if kind == CURVE else (0.,)
        parts.append(Element(kind, start, end, tuple(map(float, profile))))
    return sorted(parts, key=lambda token: (token.start + token.end) * .5)


def match_directed(template, query):
    """Ordered matching with a gap cost. Each matched pair has the same element kind."""
    gap = .48
    rows = np.arange(len(query) + 1) * gap
    for i, a in enumerate(template, 1):
        row = np.empty_like(rows)
        row[0] = i * gap
        for j, b in enumerate(query, 1):
            match = np.inf
            if a.kind == b.kind:
                center_gap = abs(a.start + a.end - b.start - b.end) * .5
                length_gap = abs((a.end - a.start) - (b.end - b.start))
                turning_gap = min(1., sum(abs(x-y) for x, y in zip(a.turn, b.turn, strict=True)) / (len(a.turn) * np.pi))
                match = rows[j-1] + .60 * center_gap + .45 * length_gap + .65 * turning_gap
            row[j] = min(match, rows[j] + gap, row[j-1] + gap)
        rows = row
    return rows[-1] / max(len(template), len(query), 1)


def match_elements(template, query):
    if not template or not query:
        return match_directed(template, query)
    return min(match_directed(template, query), match_directed(template, [t.reversed() for t in reversed(query)]))


def audit_matching(cases, tokens, enable):
    by_partition = {'dev': [], 'test': []}
    for case in cases:
        t, q = case['template'], case['input']
        typed = np.array([[match_elements(tokens[a], tokens[b]) if a >= 0 and b >= 0 else 0. for b in q] for a in t])
        baseline = np.array(case['baseline'])
        old = np.array(case['before'])
        # Start from the exact Java assignment, including its tie-breaking.
        baseline = np.where(baseline < len(q), baseline, -1)
        known = np.flatnonzero(np.array(case['mates']) >= 0)
        by_partition[case['partition']].append((old, typed, known, np.array(case['mates']), baseline, t))
    candidates = (0., .10, .25, .50, 1.)
    def score(matrix, assignment):
        real = np.flatnonzero(assignment >= 0)
        return matrix[real, assignment[real]].sum()

    def summarize(rows, scale):
        counts = Counter()
        for old, typed, known, truth, baseline, paths in rows:
            proposed = baseline
            if scale:
                costs = old + scale * typed
                candidate = edge.assignment(costs)
                if score(costs, candidate) < score(costs, baseline) - 1e-9:
                    proposed = candidate
            for i in known:
                before, after = baseline[i] == truth[i], proposed[i] == truth[i]
                with_special = paths[i] >= 0 and any(t.kind in enable for t in tokens[paths[i]])
                counts['verified_edges'] += 1
                counts['baseline'] += before
                counts['matched'] += after
                counts['gained'] += after and not before
                counts['lost'] += before and not after
                if with_special:
                    counts['with_special'] += 1
                    counts['special_baseline'] += before
                    counts['special_matched'] += after
        return dict(cases=len(rows), **{k: int(v) for k, v in counts.items()})

    development = {str(s): summarize(by_partition['dev'], s) for s in candidates}
    selected = max(candidates, key=lambda s: (development[str(s)]['matched'], -s))
    return dict(dev=development, selected_scale=selected, test=summarize(by_partition['test'], selected),
                typed_test_probe=summarize(by_partition['test'], .25))


def train(output, *, checkpoint=False):
    with np.load(output / 'PATHS.npz') as cache:
        arrays = {k: cache[k] for k in cache.files}
    truth, split = arrays['y'], arrays['split']
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    torch.set_num_threads(2)
    torch.manual_seed(SEED)
    rng = np.random.default_rng(SEED)
    model = ElementReader().to(device)
    x = torch.from_numpy(arrays['x']).to(device)
    signs = torch.ones(1, 11, 1, device=device)
    signs[:, [0, 3, 6]] = -1
    if checkpoint:
        model.load_state_dict(torch.load(output / 'BEST.pt', map_location=device, weights_only=True))
    else:
        y = torch.from_numpy(truth).to(device)
        train_model(model, x, y, split, signs, rng)
        torch.save(model.state_dict(), output / 'BEST.pt')
    report(output, model, x, signs, arrays)


def train_model(model, x, y, split, signs, rng):
    opt = torch.optim.AdamW(model.parameters(), lr=.002)
    truth = y.cpu().numpy()
    train_ids = np.flatnonzero((split == 'train') & (truth >= 0).any((1, 2)))
    corner_ids = train_ids[(truth[train_ids, 1] == 1).any(1)]
    for step in range(650):
        idx = np.r_[rng.choice(train_ids, 112), rng.choice(corner_ids, 16)]
        batch_x, batch_y = x[idx], y[idx]
        if rng.random() > .5:
            batch_x, batch_y = batch_x.flip(-1) * signs, batch_y.flip(-1)
        outputs = model(batch_x)
        losses = []
        for head, positive_weight in enumerate((1.15, 8.0)):
            visible = batch_y[:, head] >= 0
            losses.append(F.binary_cross_entropy_with_logits(outputs[:, head][visible],
                          batch_y[:, head][visible].float(), pos_weight=outputs.new_tensor(positive_weight)))
        loss = losses[0] + .75 * losses[1]
        opt.zero_grad(set_to_none=True)
        loss.backward()
        opt.step()
        if (step + 1) % 130 == 0:
            print('step', step+1, 'loss', round(loss.item(), 4), flush=True)


def report(output, model, x, signs, arrays):
    truth, split = arrays['y'], arrays['split']
    model.eval()
    with torch.inference_mode():
        prob = np.concatenate([((model(batch) + model(batch.flip(-1) * signs).flip(-1)) / 2).sigmoid().cpu().numpy()
                               for batch in x.split(1024)])
    overview, thresholds = {}, []
    for h, name in enumerate(('curve_vs_line', 'corner')):
        val = (split[:, None] == 'dev') & (truth[:, h] >= 0)
        fit = [(f1(prob[:, h][val] >= v, truth[:, h][val] == 1), float(v)) for v in np.linspace(.15, .90, 16)]
        thresholds.append(max(fit)[1])
        test = (split[:, None] == 'test') & (truth[:, h] >= 0)
        overview[name] = classification(prob[:, h][test] >= thresholds[h], truth[:, h][test] == 1)
    elements = [decode(p, a, s, thresholds) for p, a, s in zip(prob, arrays['angles'], arrays['span'], strict=True)]
    curves_only = [decode(p, a, s, thresholds, corners=False) for p, a, s in
                   zip(prob, arrays['angles'], arrays['span'], strict=True)]
    corners_only = [[t for t in path if t.kind == CORNER] for path in elements]
    decisions = Counter(t.kind for i, path in enumerate(elements) if split[i] == 'test' for t in path)
    pairs = read(output / 'PAIRS.json')
    matching = {'all': audit_matching(pairs, elements, (CURVE, CORNER)),
                'curves_vs_lines': audit_matching(pairs, curves_only, (CURVE,)),
                'corners': audit_matching(pairs, corners_only, (CORNER,))}
    report = dict(thresholds=thresholds, labelled_point_metrics=overview,
                  emitted_elements={k: decisions[i] for i, k in enumerate(('line', 'curve', 'corner'))},
                  matching=matching)
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('stage', 'prepare', 'train', 'evaluate'))
    parser.add_argument('--out', type=Path, default=OUTPUT)
    args = parser.parse_args()
    if args.phase in ('train', 'evaluate'):
        train(args.out, checkpoint=args.phase == 'evaluate')
    else:
        {'stage': stage, 'prepare': prepare}[args.phase](args.out)
