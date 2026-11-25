"""Learn edge correspondence costs from synthetic raster graphs and vector identities."""
import argparse
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import linear_sum_assignment
import torch
from torch import nn
from torch.nn import functional as F


ROOT = Path(__file__).resolve().parents[1]
ROUND = ROOT / 'build/topo_vector_calibration_round11'
CORPUS = ROUND / 'corpus_pretrain_postrules_symbolic_S200'
LABELS = ROUND / 'bq_s200_edge_refiner_150/EDGE_LABELS.npz'
OUTPUT = ROUND / 'skeleton_learned_edge_cost_v1'
RESOLUTIONS = (16, 24, 32, 48)
SEED = 27173
NPOINTS = 33
CHAIN_CHANNELS = 8
CONTEXT_CHANNELS = 23


def manifest():
    source = CORPUS / 'manifest.tsv'
    with source.open(encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f, delimiter='\t')), hashlib.sha256(source.read_bytes()).hexdigest()


def prepare(output):
    rows, digest = manifest()
    with np.load(LABELS, allow_pickle=False) as labels:
        if labels['source_sha256'].item() != digest:
            raise ValueError('synthetic vector labels do not match the raster manifest')
    partition = json.loads((CORPUS / 'split.json').read_text(encoding='utf-8'))
    rng = np.random.default_rng(SEED)
    dev = set(rng.choice(sorted(partition['train']), size=32, replace=False))
    splits = {'train': sorted(set(partition['train']) - dev), 'dev': sorted(dev),
              'test': sorted(partition['val'])}
    groups = defaultdict(lambda: defaultdict(list))
    for i, r in enumerate(rows):
        groups[r['structure'], int(r['resolution'])][r['source_case']].append(i)
    requests = []
    indices = {}
    for split, names in splits.items():
        indices[split] = []
        for name in names:
            for resolution in RESOLUTIONS:
                cases = groups[name, resolution]
                for group in rng.choice(sorted(cases), size=4, replace=False):
                    i = int(rng.choice(cases[str(group)]))
                    row = rows[i]
                    template = (CORPUS / row['template_path']).resolve(strict=True)
                    image = (CORPUS / row['image_path']).resolve(strict=True)
                    requests.append(f'{i}\t{template}\t{image}')
                    indices[split].append(i)
    output.mkdir(parents=True, exist_ok=True)
    (output / 'REQUESTS.tsv').write_text('\n'.join(requests) + '\n', encoding='utf-8')
    (output / 'SPLIT.json').write_text(json.dumps({'manifest_sha256': digest, 'structures': splits,
                                                  'indices': indices}, indent=2), encoding='utf-8')
    print(json.dumps({'requested_cases': len(requests), 'structures': {k: len(v) for k, v in splits.items()}}))


def prepare_live(output):
    rows, digest = manifest()
    original = json.loads((output / 'SPLIT.json').read_text(encoding='utf8'))
    if original['manifest_sha256'] != digest:
        raise ValueError('prepared split and corpus differ')
    names = set(original['structures']['test'])
    existing = set(original['indices']['test'])
    grouped = defaultdict(list)
    for i, row in enumerate(rows):
        if row['structure'] in names and i not in existing:
            grouped[row['structure'], int(row['resolution'])].append(i)
    rng = np.random.default_rng(SEED + 2)
    indices = sorted(existing | {int(i) for group in grouped.values()
                                 for i in rng.choice(group, 8, replace=False)})
    directory = output / 'production_validation'
    directory.mkdir(exist_ok=True)
    requests = []
    for i in indices:
        row = rows[i]
        t = (CORPUS / row['template_path']).resolve(strict=True)
        q = (CORPUS / row['image_path']).resolve(strict=True)
        requests.append(f'{i}\t{t}\t{q}')
    (directory / 'REQUESTS.tsv').write_text('\n'.join(requests) + '\n', encoding='utf-8')
    (directory / 'SPLIT.json').write_text(json.dumps({'manifest_sha256': digest, 'indices': {'test': indices}},
                                                      indent=2), encoding='utf-8')
    print(json.dumps({'heldout_rasters': len(indices), 'additional_rasters': len(indices) - len(existing)}))


def source_intervals(graph, labels):
    """Transfer source identity to edges whose raster geometry makes the label clear."""
    if not graph['reliableFrame']:
        return [None] * len(graph['edges'])
    w, h = graph['width'], graph['height']
    side = max(32, w, h)
    vectors = (labels + 1) * (side * .5) - np.array([(side - w) // 2, (side - h) // 2])
    start = vectors[:, :-1]
    step = vectors[:, 1:] - start
    norm = np.maximum((step ** 2).sum(-1), 1e-8)
    labels_out = []
    for edge in graph['edges']:
        path = np.array(edge['path'], dtype=np.float32)
        xy = path[4:-4]
        delta = xy[:, None, None] - start[None]
        progress = ((delta * step[None]).sum(-1) / norm).clip(0, 1)
        distances = ((delta - progress[..., None] * step[None]) ** 2).sum(-1)
        nearest_part = distances.argmin(-1)
        to_stroke = distances.min(-1)
        nearest_stroke = to_stroke.argmin(-1)
        stroke = int(np.bincount(nearest_stroke, minlength=len(vectors)).argmax())
        close = to_stroke[:, stroke] <= 1.65 ** 2
        best = nearest_stroke == stroke
        if len(vectors) > 1:
            other = np.delete(to_stroke, stroke, axis=1).min(-1)
            unambiguous = np.sqrt(other) - np.sqrt(to_stroke[:, stroke]) >= .45
        else:
            unambiguous = best
        if (close & best).mean() < .80 or (close & best & unambiguous).mean() < .56:
            labels_out.append(None)
            continue
        sample = np.arange(len(xy))
        part = nearest_part[:, stroke]
        u = (part + progress[sample, stroke, part]) / (vectors.shape[1] - 1)
        u = u[close & best]
        p0, p1 = float(np.median(u[:4])), float(np.median(u[-4:]))
        # A wraparound on a closed source path has no unique linear interval.
        if abs(p0 - p1) < .10 or abs(p0 - p1) < .62 * np.ptp(u):
            labels_out.append(None)
        else:
            labels_out.append((stroke, min(p0, p1), max(p0, p1), p0 < p1))
    return labels_out


def match_intervals(template, query):
    overlap = np.zeros((len(template), len(query)), dtype=np.float32)
    for i, t in enumerate(template):
        if t is None:
            continue
        for j, q in enumerate(query):
            if q is not None and t[0] == q[0]:
                intersection = max(0., min(t[2], q[2]) - max(t[1], q[1]))
                union = max(t[2], q[2]) - min(t[1], q[1])
                overlap[i, j] = intersection / union
    mates = np.full(len(template), -1, dtype=np.int64)
    reverse = np.full(len(query), -1, dtype=np.int64)
    flips = np.full(len(template), -1, dtype=np.int64)
    if not overlap.size:
        return mates, reverse, flips
    by_row = overlap.argmax(1)
    by_col = overlap.argmax(0)
    for i, j in enumerate(by_row):
        v = overlap[i, j]
        if by_col[j] != i or v < .54:
            continue
        if max(np.delete(overlap[i], j).max(initial=0), np.delete(overlap[:, j], i).max(initial=0)) > v - .16:
            continue
        mates[i] = j
        reverse[j] = i
        flips[i] = int(template[i][3] != query[j][3])
    return mates, reverse, flips


def unit(vector):
    return vector / np.maximum(np.linalg.norm(vector, axis=-1, keepdims=True), 1e-5)


def features(graph):
    edges = graph['edges']
    paths = np.array([e['path'] for e in edges], dtype=np.float32)
    smoothed = gaussian_filter1d(paths, .85, axis=1, mode='nearest')
    lengths = np.linalg.norm(np.diff(smoothed, axis=1), axis=-1).sum(-1).clip(1e-4)
    center = np.average(smoothed.mean(1), weights=lengths, axis=0)
    span = max(1., 3 * float(np.mean(((smoothed - center) ** 2).sum(-1))) ** .5)
    incidents = defaultdict(list)
    for i, edge in enumerate(edges):
        for end, key in enumerate(('from', 'to')):
            path = smoothed[i] if end == 0 else smoothed[i, ::-1]
            incidents[edge[key]].append((i, unit(path[5] - path[0]), lengths[i]))
    chains, contexts = [], []
    points = np.arange(NPOINTS)
    bins = np.arange(8) * (np.pi / 4)
    for i, edge in enumerate(edges):
        chain, context = [], []
        for rev in (0, 1):
            path = smoothed[i] if rev == 0 else smoothed[i, ::-1]
            chord = path[-1] - path[0]
            axis = unit(chord if np.linalg.norm(chord) > .2 * lengths[i] else path[6] - path[0])
            basis = np.stack([axis, [-axis[1], axis[0]]], -1)
            local = (path - path[0]) @ basis / lengths[i]
            thin = unit(path[(points + 2).clip(0, 32)] - path[(points - 2).clip(0, 32)]) @ basis
            broad = unit(path[(points + 5).clip(0, 32)] - path[(points - 5).clip(0, 32)]) @ basis
            before, after = thin[(points - 2).clip(0, 32)], thin[(points + 2).clip(0, 32)]
            signed = before[:, 0] * after[:, 1] - before[:, 1] * after[:, 0]
            bends = np.column_stack((signed, (before * after).sum(-1)))
            chain.append(np.concatenate((local, thin, broad, bends), -1).T)
            endpoint_ids = [edge['from'], edge['to']][::-1] if rev else [edge['from'], edge['to']]
            positions = ((center - path.mean(0)) @ basis) / span
            info = [float(lengths[i] / span), float(np.linalg.norm(chord) / lengths[i]),
                    float(edge['from'] == edge['to']), *(min(5, len(incidents[n])) / 5 for n in endpoint_ids),
                    *positions]
            for n, tangent in zip(endpoint_ids, (path[5] - path[0], path[-6] - path[-1])):
                along = unit(tangent)
                normal = np.array([-along[1], along[0]])
                histogram = np.zeros(8)
                for neighbor, direction, length in incidents[n]:
                    if neighbor == i:
                        continue
                    angle = np.arctan2(direction @ normal, direction @ along)
                    histogram += np.maximum(np.cos(bins - angle), 0.) ** 6 * min(2., length / lengths[i])
                info.extend(np.log1p(histogram))
            context.append(info)
        chains.append(chain)
        contexts.append(context)
    return np.array(chains, dtype=np.float32), np.array(contexts, dtype=np.float32)


def read_examples(output, *, after_edits=False):
    rows, digest = manifest()
    split = json.loads((output / 'SPLIT.json').read_text(encoding='utf8'))
    if split['manifest_sha256'] != digest:
        raise ValueError('prepared split and corpus differ')
    index = {i: k for k, ids in split['indices'].items() for i in ids}
    result = defaultdict(list)
    audit = defaultdict(lambda: defaultdict(int))
    cache = {}
    with np.load(LABELS, allow_pickle=False) as data:
        if data['source_sha256'].item() != digest:
            raise ValueError('label corpus changed')
        lookup = {name: i for i, name in enumerate(data['names'])}
        targets, queries, counts = data['target'], data['query'], data['edges']
    seen = set()
    with (output / 'GRAPH_ROWS.jsonl').open(encoding='utf8') as stream:
        for line in stream:
            graph = json.loads(line)
            i = graph['index']
            seen.add(i)
            k, tst = index[i], audit[index[i]]
            tst['rasters'] += 1
            name = rows[i]['structure']
            t, q = graph['template'], graph['input']
            if graph['hardPass']:
                tst['passes_hard_gate'] += 1
            if after_edits and not graph['hardPass']:
                continue
            ti_keep = graph['liveTemplate'] if after_edits else list(range(len(t['edges'])))
            qi_keep = graph['liveInput'] if after_edits else list(range(len(q['edges'])))
            if min(len(ti_keep), len(qi_keep)) < 2:
                tst['fewer_than_two_extracted_edges'] += 1
                continue
            label = lookup[name]
            count = counts[label]
            if name not in cache:
                cache[name] = (features(t), source_intervals(t, targets[label, :count]))
            t_features, ti = cache[name]
            qi = source_intervals(q, queries[i, :count])
            mates, reverse, flips = match_intervals([ti[i] for i in ti_keep], [qi[i] for i in qi_keep])
            if (mates >= 0).sum() < 2:
                tst['fewer_than_two_verified_matches'] += 1
                continue
            tst['labelled_cases'] += 1
            tst['paired_edges'] += int((mates >= 0).sum())
            tst['template_edges_in_labelled_cases'] += len(mates)
            admissible = graph['hardPass'] and not graph['edited']
            tst['main_admissible_without_edits'] += int(admissible)
            before = np.array(graph['oldCost'], dtype=np.float64)[np.ix_(ti_keep, qi_keep)]
            exact = np.asarray(graph['liveBaseline'][:len(ti_keep)]) if after_edits else None
            result[k].append({'index': i, 'template': name, 't': tuple(x[ti_keep] for x in t_features),
                              'q': tuple(x[qi_keep] for x in features(q)),
                              'mates': mates, 'reverse': reverse, 'flips': flips,
                              'old': before, 'exact_baseline': exact, 'main': admissible,
                              'resolution': int(rows[i]['resolution'])})
    if seen != set(index):
        raise ValueError('the extracted cases do not cover the prepared split')
    print(json.dumps({'label_audit': audit}), flush=True)
    return result, audit


class EdgeCost(nn.Module):
    """Encode each directed edge and predict a cost for each pair and orientation."""
    def __init__(self):
        super().__init__()
        self.path = nn.Sequential(nn.Conv1d(CHAIN_CHANNELS, 40, 5, padding=2), nn.GELU(),
                                  nn.Conv1d(40, 48, 5, dilation=2, padding=4), nn.GELU(),
                                  nn.Conv1d(48, 48, 3, padding=1), nn.GELU(),
                                  nn.AdaptiveAvgPool1d(4), nn.Flatten(), nn.Linear(192, 72))
        self.context = nn.Sequential(nn.Linear(CONTEXT_CHANNELS, 40), nn.GELU(), nn.Linear(40, 32))
        self.encoder = nn.Sequential(nn.LayerNorm(104), nn.Linear(104, 80), nn.GELU())
        self.compare = nn.Sequential(nn.Linear(160, 80), nn.LayerNorm(80), nn.GELU(),
                                     nn.Linear(80, 40), nn.GELU(), nn.Linear(40, 1))

    def encode(self, paths, context):
        shape = paths.shape[:3]
        a = self.path(paths.flatten(0, 2))
        b = self.context(context.flatten(0, 2))
        return self.encoder(torch.cat((a, b), -1)).reshape(*shape, -1)

    def pairs(self, a, b):
        a, b = a[:, :, None], b[:, None, :]
        return self.compare(torch.cat(((a - b).abs(), a * b), -1)).squeeze(-1)

    def compare_encoded(self, a, b):
        same = .5 * (self.pairs(a[:, :, 0], b[:, :, 0]) + self.pairs(a[:, :, 1], b[:, :, 1]))
        opposite = .5 * (self.pairs(a[:, :, 0], b[:, :, 1]) + self.pairs(a[:, :, 1], b[:, :, 0]))
        return torch.stack((same, opposite), -1)

    def forward(self, t_paths, t_context, q_paths, q_context):
        return self.compare_encoded(self.encode(t_paths, t_context), self.encode(q_paths, q_context))


def pack(rows, device):
    ends = [max(len(r[k]) for r in rows) for k in ('mates', 'reverse')]
    source = []
    for arm, e in zip(('t', 'q'), ends):
        path = np.zeros((len(rows), e, 2, CHAIN_CHANNELS, NPOINTS), dtype=np.float32)
        ctx = np.zeros((len(rows), e, 2, CONTEXT_CHANNELS), dtype=np.float32)
        for i, r in enumerate(rows):
            v, c = r[arm]
            path[i, :len(v)], ctx[i, :len(c)] = v, c
        source.extend((path, ctx))
    for key, width in (('mates', ends[0]), ('reverse', ends[1]), ('flips', ends[0])):
        v = np.full((len(rows), width), -1, dtype=np.int64)
        for i, r in enumerate(rows):
            v[i, :len(r[key])] = r[key]
        source.append(v)
    return [torch.from_numpy(value).to(device) for value in source]


def loss(model, batch):
    *features, mates, reverse, flips = batch
    scores = model(*features)
    similarity = scores.logsumexp(-1)
    row_mask, col_mask = mates >= 0, reverse >= 0
    row = F.cross_entropy(similarity.masked_fill(~col_mask[:, None, :], -1e4)[row_mask], mates[row_mask])
    col = F.cross_entropy(similarity.transpose(1, 2).masked_fill(~row_mask[:, None, :], -1e4)[col_mask], reverse[col_mask])
    target = scores.gather(2, mates.clamp_min(0)[:, :, None, None].expand(-1, -1, 1, 2)).squeeze(2)
    direction = F.cross_entropy(target[row_mask], flips[row_mask])
    return .5 * (row + col) + .25 * direction


def assignment(cost):
    n, m = cost.shape
    size = max(n, m)
    padded = np.full((size, size), 10.)
    padded[:n, :m] = cost
    src, dst = linear_sum_assignment(padded)
    return np.where(dst[:n] < m, dst[:n], -1)


def fixed_geometry_cost(template, query):
    """Hand-built control using the same path and graph inputs as the network."""
    t, tc = template
    q, qc = query
    def directed(a, ca, b, cb):
        delta = np.abs(a[:, None] - b[None])
        info = np.abs(ca[:, None] - cb[None])
        position = (4 * delta[:, :, :2].mean((2, 3))).clip(0, 1)
        tangent = (.5 * delta[:, :, 4:6].mean((2, 3))).clip(0, 1)
        bend = (.5 * delta[:, :, 6:].mean((2, 3))).clip(0, 1)
        degree = info[:, :, 3:5].mean(-1)
        junction = info[:, :, 7:].mean(-1).clip(0, 1)
        layout = (2 * info[:, :, 5:7].mean(-1)).clip(0, 1)
        scale = np.abs(np.log((ca[:, None, 0] + .03) / (cb[None, :, 0] + .03))).clip(0, 1)
        return (.23 * position + .12 * tangent + .12 * bend + .16 * degree + .15 * junction
                + .15 * layout + .07 * scale)
    direct = .5 * (directed(t[:, 0], tc[:, 0], q[:, 0], qc[:, 0])
                   + directed(t[:, 1], tc[:, 1], q[:, 1], qc[:, 1]))
    reverse = .5 * (directed(t[:, 0], tc[:, 0], q[:, 1], qc[:, 1])
                    + directed(t[:, 1], tc[:, 1], q[:, 0], qc[:, 0]))
    return np.minimum(direct, reverse)


@torch.inference_mode()
def assess(model, rows, device, *, include_rows):
    model.eval()
    results = []
    for start in range(0, len(rows), 48):
        examples = rows[start:start + 48]
        values = model(*pack(examples, device)[:4])
        costs = (1 - values.amax(-1).sigmoid()).cpu().numpy()
        orientations = values.argmax(-1).cpu().numpy()
        for example, cost, orientation in zip(examples, costs, orientations):
            old = example['old']
            n, m = old.shape
            targets = example['mates']
            known = targets >= 0
            exact = example['exact_baseline']
            previous = assignment(old) if exact is None else np.where(exact < m, exact, -1)
            proposed = assignment(cost[:n, :m])
            a, b = previous[known] == targets[known], proposed[known] == targets[known]
            edge_rows = np.flatnonzero(known)
            direction = orientation[edge_rows, targets[known]] == example['flips'][known]
            row = {'index': example['index'], 'template': example['template'], 'resolution': example['resolution'],
                   'main': example['main'], 'edges': int(known.sum()), 'old': int(a.sum()), 'learned': int(b.sum()),
                   'learned_with_direction': int((b & direction).sum()),
                   'repaired': int((~a & b).sum()), 'regressed': int((a & ~b).sum())}
            if include_rows:
                fixed = assignment(fixed_geometry_cost(example['t'], example['q']))
                row['fixed_geometry'] = int((fixed[known] == targets[known]).sum())
            results.append(row)
    def summarize(subset):
        keys = ['edges', 'old', 'learned', 'learned_with_direction', 'repaired', 'regressed']
        if include_rows:
            keys.append('fixed_geometry')
        return {'cases': len(subset), **{k: sum(r[k] for r in subset) for k in keys},
                'old_all_correct': sum(r['edges'] == r['old'] for r in subset),
                'learned_all_correct': sum(r['edges'] == r['learned'] for r in subset)}
    report = {'all': summarize(results), 'main_admissible_no_edits': summarize([r for r in results if r['main']]),
              'by_resolution': {str(n): summarize([r for r in results if r['resolution'] == n]) for n in RESOLUTIONS}}
    if include_rows:
        report['rows'] = results
    return report


def train(output, steps):
    data, audit = read_examples(output)
    for split in ('train', 'dev', 'test'):
        if not data[split]:
            raise ValueError(f'No usable synthetic graph pairs for {split}')
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    torch.set_num_threads(3)
    torch.manual_seed(SEED)
    rng = np.random.default_rng(SEED + 1)
    model = EdgeCost().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=.001, weight_decay=1e-4)
    best, history = None, []
    for step in range(1, steps + 1):
        model.train()
        optimizer.zero_grad(set_to_none=True)
        examples = [data['train'][i] for i in rng.choice(len(data['train']), 48, replace=False)]
        cost = loss(model, pack(examples, device))
        cost.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 4., error_if_nonfinite=True)
        optimizer.step()
        if step == 1 or step % 80 == 0 or step == steps:
            dev = assess(model, data['dev'], device, include_rows=False)
            stats = {'step': step, 'loss': float(cost.detach()), 'dev': dev['all']}
            history.append(stats)
            print(json.dumps(stats), flush=True)
            key = (dev['all']['learned'], dev['all']['learned_all_correct'])
            if best is None or key > best:
                best = key
                torch.save({'model': model.state_dict(), 'step': step}, output / 'BEST.pt')
    state = torch.load(output / 'BEST.pt', map_location=device, weights_only=True)
    model.load_state_dict(state['model'])
    report = {'protocol': {'steps': steps, 'batch': 48, 'parameters': sum(p.numel() for p in model.parameters()),
                           'best_step': state['step'], 'source': str(CORPUS), 'device': str(device),
                           'test': 'original S200 held-out template structures',
                           'semantics': 'only stroke assignment, verified source matches; original cost and same Hungarian solver'},
              'label_audit': audit, 'history': history,
              'test': assess(model, data['test'], device, include_rows=True)}
    print(json.dumps({k: v for k, v in report['test'].items() if k != 'rows'}), flush=True)
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf8')


def validate_live(output):
    data, audit = read_examples(output / 'production_validation', after_edits=True)
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    state = torch.load(output / 'BEST.pt', map_location=device, weights_only=True)
    model = EdgeCost().to(device)
    model.load_state_dict(state['model'])
    scores = assess(model, data['test'], device, include_rows=True)
    scores['audit'] = audit
    scores['step'] = state['step']
    print(json.dumps({k: v for k, v in scores.items() if k != 'rows'}), flush=True)
    (output / 'PRODUCTION_GRAPH_VALIDATION.json').write_text(json.dumps(scores, indent=2), encoding='utf8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'train', 'prepare-live', 'validate-live'))
    parser.add_argument('--out', type=Path, default=OUTPUT)
    parser.add_argument('--steps', type=int, default=400)
    args = parser.parse_args()
    if args.phase == 'prepare':
        prepare(args.out)
    elif args.phase == 'train':
        train(args.out, args.steps)
    elif args.phase == 'prepare-live':
        prepare_live(args.out)
    else:
        validate_live(args.out)
