"""Learn which raw skeleton pixels to keep before Java graph extraction."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.ndimage import convolve, map_coordinates, maximum_filter
import torch
from torch import nn
from torch.nn import functional as F

import train_skeleton_edits as previous


SOURCE = previous.source
OUT = SOURCE.ROUND / 'learned_raw_thin_pixels_v1_aligned'
PATCH = 13
GRID = (np.arange(PATCH) - PATCH // 2) * .32
SEED = 2413
NEIGHBORS = np.array([(dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx])
KERNEL = np.ones((3, 3), dtype=np.int8)
KERNEL[1, 1] = 0


def read_thin(row, path):
    shape = (row['height'], row['width'])
    thin = np.zeros(shape, dtype=bool)
    thin.flat[row['pixels']] = True
    with Image.open(path) as image:
        native = np.asarray(image.convert('L')) < 128
    k = row['scale']
    origin = np.array([row['y0'], row['x0']])
    y, x = ((np.arange(extent) + start) // k for extent, start in zip(shape, origin, strict=True))
    aligned = native[y.clip(0, len(native)-1)[:, None], x.clip(0, native.shape[1]-1)]
    degree = convolve(thin.astype(np.int8), KERNEL, mode='constant', cval=0)
    candidates = np.argwhere(thin & (degree < 3))
    return thin, native, aligned, candidates, degree


def raw_origin(row):
    return (np.array([row['y0'], row['x0']]) + .5) / row['scale']


def patches(thin, native, candidates, degree, row):
    k = row['scale']
    centers = candidates / k + raw_origin(row)
    y = centers[:, 0, None, None] + GRID[None, :, None]
    x = centers[:, 1, None, None] + GRID[None, None, :]
    y, x = np.broadcast_arrays(y, x)
    ink = map_coordinates(native.astype(np.float32), (y-.5, x-.5), order=1, prefilter=False)
    raw = maximum_filter(thin, size=max(1, 1+2*(k//5)))
    traced = map_coordinates(raw.astype(np.float32), ((y-raw_origin(row)[0])*k, (x-raw_origin(row)[1])*k),
                             order=1, prefilter=False)
    flags = np.column_stack((degree[candidates[:, 0], candidates[:, 1]] / 2, np.full(len(candidates), k/16)))
    return (np.stack((ink, traced), axis=1) * 255).round().astype(np.uint8), flags.astype(np.float32)


def support_targets(vectors, candidates, native, row):
    yy, xx = np.nonzero(native)
    if not len(xx) or not len(candidates):
        return np.full(len(candidates), -1, dtype=np.int8)
    h, w = int(np.ptp(yy)) + 1, int(np.ptp(xx)) + 1
    side = max(32, h, w)
    crop_origin = np.array([xx.min() - (side-w)//2, yy.min() - (side-h)//2])
    path = ((vectors + 1) * (side / 2) + crop_origin)[..., ::-1]
    start = path[:, :-1].reshape(-1, 2)
    step = np.diff(path, axis=1).reshape(-1, 2)
    position = candidates / row['scale'] + raw_origin(row)
    delta = position[:, None] - start[None]
    t = ((delta * step).sum(-1) / np.maximum((step * step).sum(-1), 1e-8)).clip(0, 1)
    distance = np.linalg.norm(delta - t[..., None] * step, axis=-1).min(axis=1)
    # Near-medial-axis uncertainty is excluded from supervision.
    return np.where(distance >= 1.30, 1, np.where(distance <= .58, 0, -1)).astype(np.int8)


def metadata():
    m = previous.read(previous.OUTPUT / 'METADATA.json')
    return m['manifest_sha256'], {int(i): v for i,v in m['rows'].items()}


def cache(out):
    digest, meta = metadata()
    rng = np.random.default_rng(SEED)
    with np.load(SOURCE.LABELS) as z:
        assert z['source_sha256'].item() == digest
        lookup = {k: i for i, k in enumerate(z['names'])}
        case, template, counts = (z[n] for n in ('query', 'target', 'edges'))
    all_x, all_f, all_y, all_s = [], [], [], []
    for j, row in enumerate(previous.lines(out / 'THIN.jsonl'), 1):
        i = row['id']
        m = meta[i]
        if not row['reliableFrame'] or m['kind'] == 'edited':
            continue
        n = lookup[m['name']]
        vector = case[i, :counts[n]] if m['kind'] == 'query' else template[n, :counts[n]]
        thin, native, _, candidates, degree = read_thin(row, m['path'])
        targets = support_targets(vector, candidates, native, row)
        groups = [np.flatnonzero((targets == truth) & extent) for truth in (0, 1)
                  for extent in (degree[tuple(candidates.T)] < 2, degree[tuple(candidates.T)] == 2)]
        idx = np.concatenate([rng.choice(ids, min(len(ids), cap), replace=False)
                              for ids, cap in zip(groups, (18, 72, 24, 88), strict=True)])
        if not len(idx):
            continue
        x, f = patches(thin, native, candidates[idx], degree, row)
        all_x.append(x)
        all_f.append(f)
        all_y.append(targets[idx])
        all_s.append(np.full(len(idx), ('train', 'dev', 'test').index(m['split']), dtype=np.int8))
        if j % 1500 == 0:
            print('processed', j, 'raw thin images', flush=True)
    np.savez(out / 'POINTS.npz', x=np.concatenate(all_x), f=np.concatenate(all_f),
             y=np.concatenate(all_y), split=np.concatenate(all_s))


class PixelVerifier(nn.Module):
    def __init__(self):
        super().__init__()
        self.spatial = nn.Sequential(nn.Conv2d(2, 12, 3, padding=1), nn.SiLU(),
                                     nn.Conv2d(12, 20, 3, padding=1), nn.SiLU(),
                                     nn.AdaptiveAvgPool2d((3, 3)), nn.Flatten())
        self.score = nn.Sequential(nn.Linear(182, 40), nn.LayerNorm(40), nn.SiLU(), nn.Linear(40, 1))

    def forward(self, x, f):
        spatial = self.spatial(x.float() / 255)
        return self.score(torch.cat((spatial, f), dim=1)).flatten()


def confusion(y, p):
    return {k:int(n) for k,n in dict(target_delete=y.sum(), selected_delete=p.sum(), correct_delete=(y&p).sum(),
                                     labeled=len(y)).items()}


@torch.inference_mode()
def infer(model, x, f):
    return np.concatenate([model(a, b).sigmoid().cpu().numpy() for a,b in
                           zip(x.split(2048), f.split(2048), strict=True)]) if len(x) else np.array([])


def train(out, device):
    rng = np.random.default_rng(SEED)
    torch.manual_seed(SEED)
    with np.load(out / 'POINTS.npz') as arrays:
        x, f = (torch.from_numpy(arrays[k]).to(device) for k in ('x', 'f'))
        actual, split = arrays['y'], arrays['split']
    model = PixelVerifier().to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=.002)
    y = torch.from_numpy(actual).to(device=device, dtype=torch.float32)
    group = [np.flatnonzero((actual == k) & (split == 0)) for k in (0, 1)]
    print('distinct supervised keep/delete training pixels', list(map(len, group)), flush=True)
    for step in range(500):
        ids = np.concatenate([rng.choice(ix, n) for ix, n in zip(group, (320, 192), strict=True)])
        X = x[ids]
        if rng.random() < .5:
            X = X.flip(-1)
        if rng.random() < .5:
            X = X.flip(-2)
        loss = F.binary_cross_entropy_with_logits(model(X, f[ids]), y[ids])
        opt.zero_grad(set_to_none=True)
        loss.backward()
        opt.step()
        if (step + 1) % 100 == 0:
            print('step',step+1,'loss',round(loss.item(),4),flush=True)
    model.eval()
    dev, test = [np.flatnonzero(split == k) for k in (1, 2)]
    pred = infer(model, x[dev], f[dev])
    target = actual[dev] == 1
    options = []
    table = {}
    for h in (.5, .6, .65, .70, .75, .8, .85, .90, .95, .98):
        d = confusion(target, pred >= h)
        tp = d['correct_delete']
        table[h] = d
        f05 = 1.25 * tp / max(.25*d['target_delete'] + d['selected_delete'], 1)
        options.append((f05, h))
    high = max(options)[1]
    torch.save(dict(model=model.state_dict(), threshold=high), out / 'PIXEL_MODEL.pt')
    result = dict(threshold=high, dev=table,
                  test=confusion(actual[test] == 1, infer(model, x[test], f[test]) >= high))
    (out / 'PIXEL_RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print(result['threshold'], result['test'], flush=True)


def thin_paths(mask):
    vertices = np.argwhere(mask)
    index = np.full((mask.shape[0]+2, mask.shape[1]+2), -1, dtype=np.int32)
    index[tuple((vertices+1).T)] = np.arange(len(vertices))
    cells = vertices[:, None] + NEIGHBORS + 1
    neighbors = index[cells[..., 0], cells[..., 1]]
    arcs = [row[row >= 0].tolist() for row in neighbors]
    used = set()

    def trace(a, b):
        chain = [a]
        while (a,b) not in used:
            used.update(((a,b),(b,a)))
            chain.append(b)
            if b == chain[0] or len(arcs[b]) != 2:
                break
            nxt = arcs[b][1] if arcs[b][0] == a else arcs[b][0]
            a,b = b,nxt
        return chain

    paths = []
    for a in sorted(range(len(arcs)), key=lambda i: len(arcs[i]) == 2):
        if not arcs[a]:
            paths.append([a])
        for b in arcs[a]:
            if (a,b) not in used:
                paths.append(trace(a,b))
    return vertices, np.array(list(map(len, arcs))), paths


def draw_line(a, b):
    delta = b-a
    steps = int(np.abs(delta).max())
    return np.rint(a + np.linspace(0, 1, steps+1)[:, None]*delta).astype(int)


def repair(thin, ink, drop):
    """Shorten terminal chains, and replace internal runs with a safe connection."""
    vertices, degree, paths = thin_paths(thin)
    keep = ~drop[tuple(vertices.T)] | (degree >= 3)
    corrected = thin.copy()
    changes = Counter()
    for ids in paths:
        cyclic = len(ids) > 2 and ids[0] == ids[-1]
        if cyclic:
            anchors = np.flatnonzero(keep[ids[:-1]])
            if len(anchors) < 3:
                continue
            first = anchors[0]
            ids = ids[first:-1] + ids[:first+1]
        if keep[ids].all():
            continue
        points = vertices[ids]
        remain = np.flatnonzero(keep[ids])
        if not len(remain):
            corrected[tuple(points.T)] = False
            changes['shortened_pixels'] += len(points)
            continue
        removed_start = points[:remain[0]]
        removed_end = points[remain[-1]+1:]
        corrected[tuple(removed_start.T)] = False
        corrected[tuple(removed_end.T)] = False
        changes['shortened_pixels'] += len(removed_start)+len(removed_end)
        for a,b in zip(remain, remain[1:]):
            if b-a <= 1:
                continue
            candidate = draw_line(points[a], points[b])
            replaced = {tuple(x) for x in points[a:b+1]}
            if len(candidate) == len(replaced) and all(tuple(x) in replaced for x in candidate):
                continue
            added = [tuple(x) for x in candidate if tuple(x) not in replaced]
            if any(not ink[p] or corrected[p] for p in added):
                continue
            # A shortcut may touch its current chain, but may not acquire an external neighbor.
            if any(0 <= p[0]+dy < len(thin) and 0 <= p[1]+dx < thin.shape[1]
                   and corrected[p[0]+dy,p[1]+dx] and (p[0]+dy,p[1]+dx) not in replaced
                   for p in added for dy,dx in NEIGHBORS):
                continue
            # Every pre-existing junction is a retained point, even if the path loops back to it.
            corrected[tuple(points[a+1:b].T)] = False
            corrected[tuple(candidate.T)] = True
            changes['shortcuts'] += 1
    return corrected, changes


def replay(out, device):
    _, meta = metadata()
    checkpoint = torch.load(out / 'PIXEL_MODEL.pt', map_location=device, weights_only=True)
    model = PixelVerifier().to(device).eval()
    model.load_state_dict(checkpoint['model'], strict=True)
    count = Counter()
    with (out / 'EDITED_PIXELS.jsonl').open('w', encoding='utf8') as output:
        for j,row in enumerate(previous.lines(out / 'THIN.jsonl'), 1):
            m = meta[row['id']]
            pixels = row['pixels']
            if row['reliableFrame'] and m['split'] != 'train':
                thin, native, aligned, indices, degree = read_thin(row, m['path'])
                x,f = patches(thin, native, indices, degree, row)
                probability = infer(model, torch.from_numpy(x).to(device), torch.from_numpy(f).to(device))
                drop = np.zeros(thin.shape, dtype=bool)
                drop[tuple(indices.T)] = probability >= checkpoint['threshold']
                fixed, changes = repair(thin, aligned, drop)
                assert fixed[thin & (degree >= 3)].all()
                pixels = np.flatnonzero(fixed).tolist()
                if not np.array_equal(thin, fixed):
                    count['images_changed'] += 1
                count.update(changes)
            output.write(json.dumps(dict(id=row['id'], pixels=pixels), separators=(',', ':')) + '\n')
            if j % 1500 == 0:
                print('decoded',j,flush=True)
    (out / 'EDIT_COUNTS.json').write_text(json.dumps(count, indent=2), encoding='utf8')


def report(out):
    _, meta = metadata()
    rows = {r['id']:r for r in previous.lines(out / 'OUTCOMES.jsonl')}
    templates = {m['name']:rows[i] for i,m in meta.items() if m['kind']=='template' and m['split']=='test'}
    methods = ('baseline', 'raw', 'edited', 'editedWithPrune')
    stats = {}
    for arm in methods:
        pool = Counter(tuple(x[arm]) for x in templates.values())
        pos, neg = Counter(), Counter()
        res = defaultdict(Counter)
        for i,m in meta.items():
            if m['split']!='test' or m['kind']=='template':
                continue
            r=rows[i]
            empty = not pool[tuple(r[arm])]
            if m['kind']=='edited':
                neg.update(cases=1, hard_rejected=int(empty))
                continue
            gold = r[arm] == templates[m['name']][arm]
            base = r['baseline'] == templates[m['name']]['baseline']
            values = dict(cases=1, correct_candidate=int(gold), hard_empty=int(empty), gained=int(gold and not base),
                          lost=int(base and not gold))
            pos.update(values)
            res[m['resolution']].update(values)
        stats[arm]=dict(test=pos, edited=neg, by_resolution=res)
    (out / 'TOPOLOGY_RESULTS.json').write_text(json.dumps(stats, indent=2), encoding='utf8')
    print(json.dumps({k:{p:z[p] for p in ('test', 'edited')} for k,z in stats.items()}, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('cache', 'train', 'replay', 'report'))
    parser.add_argument('--out', type=Path, default=OUT)
    args = parser.parse_args()
    torch.set_num_threads(2)
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    if args.phase in ('train', 'replay'):
        {'train':train, 'replay':replay}[args.phase](args.out, device)
    else:
        {'cache':cache, 'report':report}[args.phase](args.out)
