"""Learn local split, junction-merge, and terminal-branch decisions on traced skeletons."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.ndimage import map_coordinates
import torch
from torch import nn
from torch.nn import functional as F

import train_skeleton_edge_cost as source


OUTPUT = source.ROUND / 'learned_skeleton_edits_v1'
OPERATIONS = ('keep_branch', 'merge_junctions', 'split_path')
PATCH_SIZE = 13
GRID = (np.arange(PATCH_SIZE) - PATCH_SIZE // 2) * .55
SEED = 7151


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def lines(path):
    with path.open(encoding='utf8') as f:
        yield from map(json.loads, f)


def write_lines(path, rows):
    with path.open('w', encoding='utf8') as f:
        for row in rows:
            f.write(json.dumps(row, separators=(',', ':')) + '\n')


def prepare(output):
    manifest, digest = source.manifest()
    split = read(source.OUTPUT / 'SPLIT.json')
    held = read(source.OUTPUT / 'production_validation/SPLIT.json')
    assert digest == split['manifest_sha256'] == held['manifest_sha256']
    indices = {'dev': split['indices']['dev'], 'test': held['indices']['test']}
    indices['train'] = sorted(map(int, np.random.default_rng(1727).choice(split['indices']['train'],
                                                                        size=2304, replace=False)))
    inputs, templates = {}, {}
    for partition, group in indices.items():
        for i in group:
            row = manifest[i]
            name = row['structure']
            inputs[i] = dict(path=str((source.CORPUS / row['image_path']).resolve(strict=True)), name=name,
                             resolution=int(row['resolution']), split=partition, kind='query')
            templates[name] = str((source.CORPUS / row['template_path']).resolve(strict=True))
    split_of = {name: partition for partition, group in split['structures'].items() for name in group}
    for i, (name, path) in enumerate(sorted(templates.items()), 1):
        inputs[-i] = dict(path=path, name=name, resolution=32, split=split_of[name], kind='template')
    probe = read(source.OUTPUT / 'template_ranking/rejection_probe/DATA.json')
    for row in probe['cases']:
        if row['truth'] is None:
            inputs[len(manifest) + row['id']] = dict(path=row['path'], name=row['parent'],
                                                    resolution=row['resolution'], split='test', kind='edited')
    output.mkdir(parents=True, exist_ok=True)
    (output / 'INPUTS.tsv').write_text(''.join(f'{i}\t{x["path"]}\n' for i, x in inputs.items()), encoding='utf8')
    (output / 'METADATA.json').write_text(json.dumps(dict(manifest_sha256=digest, rows=inputs), indent=2),
                                         encoding='utf8')
    print(f'Staged {len(inputs)} inputs in {output}', flush=True)


def unit(v):
    return v / max(np.linalg.norm(v), 1e-6)


def distance(p, points):
    if len(points) == 0:
        return np.empty(0)
    return np.linalg.norm(points - p, axis=-1)


def point_to_segments(point, start, step):
    delta = point - start
    u = (delta * step).sum(-1) / np.maximum((step * step).sum(-1), 1e-8)
    return np.linalg.norm(delta - u.clip(0, 1)[..., None] * step, axis=-1)


def reference(paths):
    """Use raster-aligned latent vectors to label clear endpoints, joins and corners."""
    starts = paths[:, :-1]
    steps = paths[:, 1:] - starts
    ends, joins, bends = [], [], []
    for s, path in enumerate(paths):
        other = np.arange(len(paths)) != s
        if np.linalg.norm(path[0] - path[-1]) > .18:
            for p in (path[0], path[-1]):
                attached = point_to_segments(p, starts[other], steps[other]).min(initial=np.inf) < .30
                (joins if attached else ends).append(p)
        left, right = path[1:-1] - path[:-2], path[2:] - path[1:-1]
        cosine = (left * right).sum(-1) / np.maximum(np.linalg.norm(left, axis=-1) * np.linalg.norm(right, axis=-1), 1e-8)
        for p in path[1:-1][cosine < np.cos(np.deg2rad(49))]:
            if point_to_segments(p, starts[other], steps[other]).min(initial=np.inf) > .35:
                bends.append(p)
    unique_joins = []
    for p in joins:
        if distance(p, unique_joins).min(initial=np.inf) > .38:
            unique_joins.append(p)
    return np.asarray(ends), np.asarray(unique_joins), np.asarray(bends), starts, steps


def observed_labels(kind, a, b, ref):
    if ref is None:
        return -1
    ends, joins, corners, starts, steps = ref
    if kind == 0:
        nearest = distance(a, ends).min(initial=np.inf)
        if nearest <= .85:
            return 1
        on_stroke = point_to_segments(a, starts, steps).min(initial=np.inf) < 1.1
        return 0 if nearest >= 1.75 and on_stroke else -1
    if kind == 1:
        da, db = distance(a, joins), distance(b, joins)
        if not len(da):
            return -1
        ia, ib = da.argmin(), db.argmin()
        if ia != ib and max(da[ia], db[ib]) <= .95:
            return 0
        if ia == ib and max(da[ia], db[ib]) <= 1.15 and (
                len(da) == 1 or min(np.sort(da)[1] - da[ia], np.sort(db)[1] - db[ib]) >= .43):
            return 1
        return -1
    near = distance(a, corners).min(initial=np.inf)
    if near <= .75:
        return 1
    on_line = point_to_segments(a, starts, steps).min(initial=np.inf) <= 1.0
    return 0 if near >= 1.5 and on_line and distance(a, joins).min(initial=np.inf) > 1.25 else -1


def arc(path):
    lengths = np.linalg.norm(np.diff(path, axis=0), axis=1)
    return np.r_[0, np.cumsum(lengths)]


def interp(path, s, at):
    return np.array([np.interp(at, s, path[:, axis]) for axis in (0, 1)])


def proposals(row, meta, labels, *, branches_only=False):
    if not row['reliableFrame']:
        return
    k = row['scale']
    origin = np.array([row['x0'], row['y0']]) + .5
    nodes = row['nodes']
    locations = (np.array([[n['x'], n['y']] for n in nodes]).reshape(-1, 2) + origin) / k
    raw_edges = row['edges']
    main_edges = row['mainEdges']
    incident = Counter(node for e in raw_edges for node in (e['from'], e['to']))
    with Image.open(meta['path']) as im:
        ink = (np.asarray(im.convert('L')) < 128).astype(np.float32)
    if labels is not None:
        h, w = ink.shape
        side = max(w, h, 32)
        labels = (labels + 1) * (side / 2) - np.array([(side - w) // 2, (side - h) // 2])
    ref = reference(labels) if labels is not None else None
    trace = np.zeros((ink.shape[0] * k, ink.shape[1] * k), dtype=np.float32)
    for e in raw_edges:
        raw = np.asarray(e['path']) + origin.astype(int)
        if len(raw):
            valid = (raw >= 0).all(1) & (raw[:, 0] < trace.shape[1]) & (raw[:, 1] < trace.shape[0])
            trace[raw[valid, 1], raw[valid, 0]] = 1.
    cuts = (np.array([[c['x'], c['y']] for c in row['mainCuts']]).reshape(-1, 2) + origin) / k

    def encode(kind, edge_id, pos_id, a, b, center, span, defaults, da, db, fraction=0., curvature=(0., 0., 0.)):
        u = unit(b - a)
        if not np.any(u):
            u = np.array([1., 0.])
        v = np.array([-u[1], u[0]])
        xy = center[:, None, None] + u[:, None, None] * GRID[None, :] + v[:, None, None] * GRID[:, None]
        ink_patch = map_coordinates(ink, (xy[1] - .5, xy[0] - .5), order=1, prefilter=False)
        skeleton = map_coordinates(trace, (xy[1] * k - .5, xy[0] * k - .5), order=1, prefilter=False)
        patches = (np.stack([ink_patch, skeleton]) * 255).round().astype(np.uint8)
        features = np.array([span / 12, np.linalg.norm(b - a) / 12, da / 6, db / 6,
                             max(ink.shape) / 48, min(center[0], ink.shape[1] - center[0]) / 15,
                             min(center[1], ink.shape[0] - center[1]) / 15, fraction, *curvature], dtype=np.float32)
        y = observed_labels(kind, a if kind < 2 else center, b, ref)
        return (row['id'], kind, edge_id, pos_id, y, bool(defaults)), features, patches

    for edge_id, e in enumerate(raw_edges):
        a, b = e['from'], e['to']
        na, nb = nodes[a], nodes[b]
        if a == b:
            continue
        span = len(e['path']) / k
        if na['isEndpoint'] != nb['isEndpoint'] and span <= 4.5:
            leaf, join = (a, b) if na['isEndpoint'] else (b, a)
            x, y = locations[[leaf, join]]
            yield encode(0, edge_id, leaf, x, y, (x + 2*y) / 3, span, span >= 2., incident[leaf], incident[join])
        if not branches_only and not na['isEndpoint'] and not nb['isEndpoint'] and span <= 3.0:
            x, y = locations[[a, b]]
            yield encode(1, edge_id, 0, x, y, (x + y) / 2, span, False, incident[a], incident[b])

    if branches_only:
        return
    for edge_id, e in enumerate(main_edges):
        if len(e['path']) < 4:
            continue
        path = (np.asarray(e['path']) + origin) / k
        s = arc(path)
        span = s[-1]
        if span < 2.0:
            continue
        pick = np.unique(np.searchsorted(s, np.arange(.8, span - .72, .85))).tolist()
        for cut in cuts:
            hit = distance(cut, path)
            if hit.min() < .001 and 0 < hit.argmin() < len(path) - 1:
                pick.append(int(hit.argmin()))
        for j in sorted(set(pick)):
            at = s[j]
            p = path[j]
            curvature = []
            for radius in (.8, 1.5, 2.8):
                before, after = interp(path, s, at - radius), interp(path, s, at + radius)
                cosine = np.dot(unit(p - before), unit(after - p))
                curvature.append((1 - cosine) / 2)
            prior = distance(p, cuts).min(initial=np.inf) < .001
            yield encode(2, edge_id, j, interp(path, s, at-1.5), interp(path, s, at+1.5), p,
                         span, prior, 0, 0, min(at, span-at) / span, tuple(curvature))


def cache(output):
    d = read(output / 'METADATA.json')
    meta = {int(i): row for i, row in d['rows'].items()}
    with np.load(source.LABELS) as label_file:
        assert label_file['source_sha256'].item() == d['manifest_sha256']
        names = {n: i for i, n in enumerate(label_file['names'])}
        query, target, count = (label_file[k] for k in ('query', 'target', 'edges'))
    rows, shape, patches = [], [], []
    for row in lines(output / 'GRAPHS.jsonl'):
        m = meta[row['id']]
        template = names[m['name']]
        latent = None
        if m['kind'] == 'query':
            latent = query[row['id'], :count[template]]
        elif m['kind'] == 'template':
            latent = target[template, :count[template]]
        for key, vector, patch in proposals(row, m, latent):
            rows.append(key)
            shape.append(vector)
            patches.append(patch)
        if len(rows) % 20000 < 70:
            print('proposals', len(rows), flush=True)
    np.savez(output / 'PROPOSALS.npz', keys=np.asarray(rows), shape=np.asarray(shape), patches=np.asarray(patches))
    print('cached', len(rows), 'proposals', flush=True)


class EditVerifier(nn.Module):
    def __init__(self):
        super().__init__()
        self.patch = nn.Sequential(nn.Conv2d(2, 12, 3, padding=1), nn.GELU(),
                                   nn.Conv2d(12, 16, 3, stride=2, padding=1), nn.GELU(),
                                   nn.AdaptiveAvgPool2d((2, 2)), nn.Flatten())
        self.fuse = nn.Sequential(nn.Linear(78, 48), nn.LayerNorm(48), nn.GELU(), nn.Linear(48, 3))

    def forward(self, patch, geometry, kind):
        features = torch.cat((self.patch(patch.float() / 255), geometry, F.one_hot(kind, 3).float()), 1)
        return self.fuse(features).gather(1, kind[:, None]).flatten()


def confusion(x, y):
    return {'n': len(y), 'positives': int(y.sum()), 'tp': int((x & y).sum()),
            'fp': int((x & ~y).sum()), 'fn': int((~x & y).sum())}


def policy(kind, scores, prior, low, high):
    if kind == 2:
        return scores >= high
    return np.where(scores >= high, True, np.where(scores <= low, False, prior))


def decide(output):
    meta = {int(i): r for i, r in read(output / 'METADATA.json')['rows'].items()}
    with np.load(output / 'PROPOSALS.npz') as d:
        data = {key: d[key] for key in d.files}
    keys = data['keys']
    ids, kinds, edge_ids, position, labels, defaults = keys.T
    # Read dimensions from the raster at inference as well as when generating the cache.
    dimensions = {}
    for i, row in meta.items():
        with Image.open(row['path']) as im:
            dimensions[i] = im.size
    data['shape'][:, 4] = np.array([max(dimensions[i]) / 48 for i in ids])
    splits = np.array([meta[i]['split'] for i in ids])
    train = np.flatnonzero((labels >= 0) & (splits == 'train'))
    val = (labels >= 0) & (splits == 'dev')
    test = (labels >= 0) & (splits == 'test')
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    torch.set_num_threads(2)
    torch.manual_seed(SEED)
    rng = np.random.default_rng(SEED)
    model = EditVerifier().to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=.002)
    patch = torch.from_numpy(data['patches']).to(device)
    x = torch.from_numpy(data['shape']).to(device)
    heads = torch.tensor(kinds, device=device)
    y = torch.tensor(labels, dtype=torch.float32, device=device)
    samples = [train[kinds[train] == k] for k in range(3)]
    for i, idx in enumerate(samples):
        counts = np.bincount(labels[idx], minlength=2)
        if min(counts) == 0:
            raise ValueError(f'missing labels for {OPERATIONS[i]}: {counts}')
        print(OPERATIONS[i], 'training labels', counts.tolist(), flush=True)
    for epoch in range(14):
        for _ in range(72):
            i = np.concatenate([rng.choice(j, 128) for j in samples])
            loss = F.binary_cross_entropy_with_logits(model(patch[i], x[i], heads[i]), y[i])
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
        if epoch % 4 == 0 or epoch == 13:
            print('epoch', epoch+1, 'loss', round(loss.item(), 4), flush=True)
    model.eval()
    with torch.inference_mode():
        probs = np.concatenate([model(p, z, h).sigmoid().cpu().numpy() for p,z,h in
                                zip(patch.split(3072), x.split(3072), heads.split(3072), strict=True)])
    stats = {}
    choices = np.zeros(len(keys), dtype=bool)
    for k, name in enumerate(OPERATIONS):
        v = val & (kinds == k)
        options = []
        for high in np.linspace(.15, .95, 17):
            for low in ([-1.] if k > 0 else [-1., .05, .10, .20, .30, .40]):
                if low >= high:
                    continue
                out = policy(k, probs[v], defaults[v], low, high)
                metrics = confusion(out, labels[v].astype(bool))
                tp, fp, fn = (metrics[p] for p in ('tp','fp','fn'))
                target = 2 * tp / max(2 * tp + fp + fn, 1)
                if k == 1 and fp > tp / 4:
                    continue
                options.append((target, float(high), float(low)))
        _, high, low = max(options, default=(0., 1., -1.))
        where = kinds == k
        choices[where] = policy(k, probs[where], defaults[where], low, high)
        eval_sel = test & where
        stats[name] = {'low': low, 'high': high,
                       'baseline': confusion(defaults[eval_sel].astype(bool), labels[eval_sel].astype(bool)),
                       'learned': confusion(choices[eval_sel], labels[eval_sel].astype(bool))}
    plans = {i: {'id': i, 'branches': [], 'links': [], 'splits': [], 'oracleBranches': [], 'oracleLinks': []}
             for i in meta}
    picked_split = defaultdict(list)
    for j, (i, k, e, loc, truth, prior) in enumerate(keys):
        plan = plans[i]
        if k == 0:
            if choices[j] != prior:
                plan['branches'].append({'leaf': int(loc), 'remove': not bool(choices[j])})
            if truth >= 0 and truth != prior:
                plan['oracleBranches'].append({'leaf': int(loc), 'remove': not bool(truth)})
        elif k == 1:
            if choices[j]:
                plan['links'].append(int(e))
            if truth == 1:
                plan['oracleLinks'].append(int(e))
        elif choices[j]:
            picked_split[int(i), int(e)].append((float(probs[j]), int(loc)))
    for (i, e), candidates in picked_split.items():
        retained = []
        gap = max(2, int(np.ceil(128 / min(dimensions[i]))))
        for _, loc in sorted(candidates, reverse=True):
            if all(abs(other-loc) >= gap for other in retained):
                retained.append(loc)
        plans[i]['splits'].append({'edge': e, 'points': sorted(retained)})
    torch.save(model.state_dict(), output / 'BEST.pt')
    write_lines(output / 'PLANS.jsonl', plans.values())
    (output / 'LOCAL_METRICS.json').write_text(json.dumps(stats, indent=2), encoding='utf8')
    print(json.dumps(stats, indent=2), flush=True)


def report(output):
    meta = {int(i): r for i, r in read(output / 'METADATA.json')['rows'].items()}
    rows = {r['id']: r for r in lines(output / 'OUTCOMES.jsonl')}
    templates = {m['name']: rows[i] for i, m in meta.items() if m['kind'] == 'template' and m['split'] == 'test'}
    methods = ('baseline', 'branches', 'links', 'learned', 'oracle')
    stats = {}
    for method in methods:
        by_resolution = defaultdict(Counter)
        negative = Counter()
        # Use the same frontend on queries and templates in each arm.
        counts = Counter(tuple(r[method]) for r in templates.values())
        total = Counter()
        for i, m in meta.items():
            if m['split'] != 'test' or m['kind'] == 'template':
                continue
            observed = rows[i][method]
            candidates = counts[tuple(observed)]
            if m['kind'] == 'edited':
                negative.update(cases=1, hard_empty=int(candidates == 0), candidates=candidates)
                continue
            before = rows[i]['baseline'] == templates[m['name']]['baseline']
            correct = observed == templates[m['name']][method]
            tally = dict(cases=1, correct_candidate=int(correct), hard_empty=int(candidates == 0), candidates=candidates,
                         gained=int(correct and not before), lost=int(before and not correct))
            total.update(tally)
            by_resolution[m['resolution']].update(tally)
        stats[method] = dict(positives=total, by_resolution=by_resolution, edited=negative)
    test = [rows[i] for i, m in meta.items() if m['split'] == 'test' and m['kind'] == 'query']
    stats['split_replay'] = {k: sum(r[k] for r in test) for k in ('baselineCuts', 'learnedCuts')}
    query_rows = [(rows[i], templates[m['name']]) for i, m in meta.items()
                  if m['split'] == 'test' and m['kind'] == 'query']
    stats['mixed_frontends'] = dict(
        learned_query_only=sum(q['learned'] == t['baseline'] for q, t in query_rows),
        learned_template_only=sum(q['baseline'] == t['learned'] for q, t in query_rows))
    (output / 'TOPOLOGY_RESULTS.json').write_text(json.dumps(stats, indent=2), encoding='utf8')
    print(json.dumps({k: {n: stats[k][n] for n in ('positives', 'edited')} for k in methods}, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'cache', 'train', 'report'))
    parser.add_argument('--out', type=Path, default=OUTPUT)
    args = parser.parse_args()
    {'prepare': prepare, 'cache': cache, 'train': decide, 'report': report}[args.phase](args.out)
