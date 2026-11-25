"""Extract a vector skeleton from one native BQ input using frozen copied features."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment
import torch
from torch import nn
from torch.nn import functional as F

import bq_posttrain_junction_labels as geometry
import train_skeleton_elements as reference
from topo_bq_tran import load_frame, native_square, read_mask
from topo_bq_tran_reconstruct import ReconstructionField


ROOT = reference.edge.ROUND
SOURCE = ROOT / 'bq_integrated_s200_400/BEST.pt'
OUT = ROOT / 'bq_input_skeleton_extractor_v1'
SCRATCH = ROOT / 'bq_input_skeleton_extractor_v1_scratch400'
FULL_DATA = ROOT / 'bq_input_skeleton_extractor_full_dataset'
EDGE_TYPES = ('line', 'curve', 'closed_curve')
POINT_TYPES = ('endpoint', 'corner', 'junction')
SAMPLES = 8
SEED = 7531


def save_json(path, value):
    path.write_text(json.dumps(value, indent=2), encoding='utf8')


class FeatureTower(nn.Module):
    def __init__(self):
        super().__init__()
        source = ReconstructionField()
        self.stem = source.stem
        self.stages = source.stages

    def forward(self, image):
        x = self.stem(image)
        levels = []
        for stage in self.stages:
            x = stage(x, None)
            levels.append(x)
        return levels


def copy_tower(output):
    if (output / 'FROZEN_TOWER.pt').exists():
        return
    src = torch.load(SOURCE, map_location='cpu', weights_only=True)
    weights = {k[len('encoder.'):]: v.clone() for k, v in src['model'].items()
               if k.startswith(('encoder.stem.', 'encoder.stages.'))}
    tower = FeatureTower()
    tower.load_state_dict(weights, strict=True)
    torch.save(dict(model=weights, source_step=src['step'], source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest()),
               output / 'FROZEN_TOWER.pt')


def annotated_graph(paths, kinds, side):
    """Split rendered source paths at real contacts and corners, retaining closed curves."""
    marks = [[] for _ in paths]
    positions, point_type = [], []
    closed = [np.linalg.norm(p[0] - p[-1]) < 1e-5 for p in paths]
    for i, path in enumerate(paths):
        if closed[i]:
            path[-1] = path[0]

    def mark(i, at, kind, xy=None):
        if closed[i] and at >= len(paths[i]) - 1 - geometry.EPS:
            at = 0.
        p = geometry.point(paths[i], at) if xy is None else xy
        for j, old in enumerate(positions):
            if np.linalg.norm(p - old) < 1e-4:
                point_type[j] = max(point_type[j], kind)
                break
        else:
            j = len(positions)
            positions.append(p)
            point_type.append(kind)
        marks[i].append((float(at), j))
        return j

    for (a, b), hits in geometry.all_hits(paths).items():
        for pa, pb in hits:
            xy = .5 * (geometry.point(paths[a], pa) + geometry.point(paths[b], pb))
            mark(a, pa, 2, xy)
            mark(b, pb, 2, xy)
    for i, name in enumerate(kinds):
        if name == 'square':
            for at in (0, 3, 6, 9) if closed[i] else (6,):
                mark(i, at, 1)
        if not closed[i]:
            mark(i, 0, 0)
            mark(i, len(paths[i]) - 1, 0)

    elements, types, endpoints = [], [], []
    for i, path in enumerate(paths):
        last = len(path) - 1
        knots = []
        for at, node in sorted(marks[i]):
            if not knots or at - knots[-1][0] > 1e-4:
                knots.append((at, node))
        free_loop = closed[i] and not knots
        if free_loop:
            intervals = [((0., -1), (float(last), -1))]
        else:
            if closed[i] and knots:
                knots.append((knots[0][0] + last, knots[0][1]))
            intervals = list(zip(knots, knots[1:]))
        extended = np.concatenate((path, path[1:]), axis=0) if closed[i] else path
        distance = np.r_[0., np.linalg.norm(np.diff(extended, axis=0), axis=1).cumsum()]
        control = np.arange(len(extended))
        for (a, u), (b, v) in intervals:
            s0, s1 = np.interp([a, b], control, distance)
            if (s1 - s0) * side / 2 < .50:
                continue
            t = np.linspace(s0, s1, SAMPLES, endpoint=not free_loop)
            points = reference.at(extended, distance, t)
            elements.append(points.tolist())
            types.append(2 if free_loop else int(kinds[i] in ('curve', 'circle')))
            endpoints.append([u, v])
    return dict(points=np.asarray(positions).reshape(-1, 2).tolist(), point_type=point_type,
                edges=elements, edge_type=types, endpoints=endpoints)


def array_rows(meta):
    for row in meta:
        labels = row['graph']
        for key, dims in [('points', (-1, 2)), ('edges', (-1, SAMPLES, 2)), ('endpoints', (-1, 2))]:
            labels[key] = np.asarray(labels[key]).reshape(dims)
        for key in ('point_type', 'edge_type'):
            labels[key] = np.asarray(labels[key], dtype=np.int64)
    return meta


def prepare(output, *, full=False):
    output.mkdir(parents=True, exist_ok=True)
    if not full:
        copy_tower(output)
    edge = reference.edge
    manifest, digest = edge.manifest()
    base = reference.read(edge.OUTPUT / 'SPLIT.json')
    hold = reference.read(edge.OUTPUT / 'production_validation/SPLIT.json')
    assert digest == base['manifest_sha256'] == hold['manifest_sha256']
    with np.load(edge.LABELS) as z:
        assert z['source_sha256'].item() == digest
        names = {n: i for i, n in enumerate(z['names'])}
        paths, counts = z['query'], z['edges']
    kinds = reference.source_kinds(names)
    split = {'train': base['indices']['train'], 'dev': base['indices']['dev'], 'test': hold['indices']['test']}
    if full:
        split = {name: [] for name in ('train', 'dev', 'test')}
        group_by_structure = {s: g for g, structures in base['structures'].items() for s in structures}
        for i, row in enumerate(manifest):
            split[group_by_structure[row['structure']]].append(i)

    def rows():
        for partition, indexes in split.items():
            for i in indexes:
                row = manifest[i]
                name = row['structure']
                image = load_frame(str(edge.CORPUS / row['image_path']))
                n = len(image)
                ref = paths[i, :counts[names[name]]].astype(np.float64)
                assert len(ref) == len(kinds[name])
                graph = annotated_graph(ref, kinds[name], n)
                yield dict(index=i, group=partition, structure=name, side=n,
                           resolution=int(row['resolution']), graph=graph), image
            print(partition, len(indexes), flush=True)

    if full:
        largest = max(32, max(int(row['resolution']) for row in manifest))
        count = sum(map(len, split.values()))
        pixels = np.lib.format.open_memmap(output / 'PIXELS.tmp.npy', mode='w+', dtype=np.uint8,
                                           shape=(count, largest, largest))
        with (output / 'LABELS.tmp.jsonl').open('w', encoding='utf8') as file:
            for i, (row, image) in enumerate(rows()):
                n = row['side']
                pixels[i, :n, :n] = image
                file.write(json.dumps(row, separators=(',', ':')) + '\n')
                if (i + 1) % 8000 == 0:
                    print('prepared', i+1, 'of', count, flush=True)
        pixels.flush()
        del pixels
        (output / 'PIXELS.tmp.npy').replace(output / 'PIXELS.npy')
        (output / 'LABELS.tmp.jsonl').replace(output / 'LABELS.jsonl')
        save_json(output / 'DATASET.json', dict(manifest_sha256=digest, groups={k: len(v) for k, v in split.items()}))
        return

    meta, images = zip(*rows(), strict=True)
    largest = max(map(len, images))
    pixels = np.zeros((len(images), largest, largest), dtype=np.uint8)
    for i, image in enumerate(images):
        n = len(image)
        pixels[i, :n, :n] = image
    np.save(output / 'PIXELS.npy', pixels)
    save_json(output / 'LABELS.json', meta)


class SkeletonExtractor(nn.Module):
    def __init__(self, tower, *, frozen=True):
        super().__init__()
        self.tower = tower.requires_grad_(not frozen)
        if frozen:
            self.tower.eval()
        self.project = nn.ModuleList(nn.Conv2d(width, 24, 1) for width in (32, 64, 96, 128))
        self.fuse = nn.Sequential(nn.Conv2d(97, 48, 3, padding=1), nn.GroupNorm(8, 48), nn.SiLU(),
                                  nn.Conv2d(48, 48, 3, padding=1), nn.GroupNorm(8, 48), nn.SiLU())
        self.point = nn.Conv2d(48, 9, 1)
        self.edge = nn.Conv2d(48, 3 + 3 * SAMPLES * 2, 1)
        with torch.no_grad():
            self.point.bias[:3].fill_(-2.2)
            self.edge.bias[:3].fill_(-2.2)

    def forward(self, image):
        height, width = image.shape[-2:]
        features = [F.interpolate(layer(x), (height, width), mode='bilinear', align_corners=False)
                    for layer, x in zip(self.project, self.tower(image), strict=True)]
        state = self.fuse(torch.cat((image, *features), dim=1))
        point, edge = self.point(state), self.edge(state)
        return (point[:, :3], point[:, 3:].unflatten(1, (3, 2)), edge[:, :3],
                edge[:, 3:].unflatten(1, (3, SAMPLES, 2)))


def anchors(graph, side, key):
    elements = graph[key]
    kinds = graph['point_type' if key == 'points' else 'edge_type']
    if key == 'points':
        center = elements
    else:
        center = np.where((kinds == 2)[:, None], elements.mean(1), elements[:, 3:5].mean(1))
    locations = ((center + 1) * side / 2).astype(np.int64).clip(0, side - 1)
    return kinds, locations


def batch_targets(meta, ids, side, device, key):
    heat = np.zeros((len(ids), 3, side, side), dtype=np.float32)
    positions, targets = [], []
    for b, i in enumerate(ids):
        graph = meta[i]['graph']
        for (typ, (x, y)), value in zip(zip(*anchors(graph, side, key), strict=True), graph[key], strict=True):
            if heat[b, typ, y, x] == 1:
                continue
            heat[b, typ, y, x] = 1
            positions.append((b, typ, y, x))
            origin = (np.array([x, y]) + .5) * (2 / side) - 1
            targets.append(value - origin)
    coords = torch.tensor(positions, device=device, dtype=torch.long).reshape(-1, 4)
    return torch.from_numpy(heat).to(device), coords, torch.tensor(np.asarray(targets), device=device, dtype=torch.float32)


def detection(logits, labels):
    logp = F.logsigmoid(logits.float())
    logq = F.logsigmoid(-logits.float())
    p = logp.exp()
    # Immediate neighboring pixels should not dominate the loss for subpixel anchors.
    close = F.max_pool2d(labels, 3, stride=1, padding=1).bool()
    return (-(labels * (1-p).square() * logp).sum()
            - (~close * p.square() * logq).sum()) / labels.sum().clamp_min(1.)


def geometry_loss(prediction, coords, target, is_edge):
    if not len(coords):
        return prediction.sum() * 0
    b, k, y, x = coords.unbind(1)
    query = prediction[b, k, ..., y, x].float()
    if not is_edge:
        return F.smooth_l1_loss(query, target, beta=.04)
    def error(a, b):
        return F.smooth_l1_loss(a, b, beta=.045, reduction='none').mean((1, 2))
    error_open = torch.minimum(error(query, target), error(query, target.flip(1)))
    closed = k == 2
    if closed.any():
        q, t = query[closed], target[closed]
        aligned = [error(q, curve.roll(i, dims=1)) for curve in (t, t.flip(1)) for i in range(SAMPLES)]
        error_open = error_open.clone()
        error_open[closed] = torch.stack(aligned).amin(0)
    return error_open.mean()


def train(model, arrays, meta, steps, batch, device):
    rng = np.random.default_rng(SEED)
    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=.0018, weight_decay=.012)
    buckets = defaultdict(list)
    for i, row in enumerate(meta):
        if row['group'] == 'train':
            buckets[row['side']].append(i)
    sizes = sorted(buckets)
    weights = np.array([len(buckets[k]) for k in sizes], dtype=float)
    weights /= weights.sum()
    model.train()
    if not any(p.requires_grad for p in model.tower.parameters()):
        model.tower.eval()
    for step in range(steps):
        side = int(rng.choice(sizes, p=weights))
        ids = rng.choice(buckets[side], batch, replace=len(buckets[side]) < batch)
        x = torch.from_numpy(arrays[ids, :side, :side]).to(device=device, dtype=torch.float32)[:, None]
        point, xy, edge, path = model(x)
        pt, pc, px = batch_targets(meta, ids, side, device, 'points')
        et, ec, ex = batch_targets(meta, ids, side, device, 'edges')
        losses = (detection(point, pt), geometry_loss(xy, pc, px, False),
                  detection(edge, et), geometry_loss(path, ec, ex, True))
        total = losses[0] + 9 * losses[1] + losses[2] + 13 * losses[3]
        if not torch.isfinite(total):
            raise RuntimeError(f'Nonfinite skeleton loss at step {step}')
        optimizer.zero_grad(set_to_none=True)
        total.backward()
        optimizer.step()
        if (step + 1) % 100 == 0 or step + 1 == steps:
            print('step', step+1, 'point score/xy, edge score/path', [round(v.item(), 4) for v in losses], flush=True)


def proposals(logits, offsets):
    probability = logits.sigmoid()
    peak = probability >= F.max_pool2d(probability, 3, stride=1, padding=1)
    limit = min(60, probability[0].numel())
    scores, flat = (probability * peak).flatten(1).topk(limit)
    h, w = probability.shape[-2:]
    result = []
    for b, (indices, confidence) in enumerate(zip(flat, scores, strict=True)):
        k, y, x = indices // (h*w), indices // w % h, indices % w
        o = torch.stack(((x + .5) * (2/w) - 1, (y + .5) * (2/h) - 1), dim=-1)
        values = offsets[b, k, ..., y, x]
        if values.ndim == 3:
            o = o[:, None]
        result.append((k.cpu().numpy(), (values + o).cpu().numpy(), confidence.cpu().numpy()))
    return result


@torch.inference_mode()
def predict(model, pixels, meta, group, device):
    buckets = defaultdict(list)
    for i, row in enumerate(meta):
        if row['group'] == group:
            buckets[row['side']].append(i)
    for side, ids in buckets.items():
        for i in range(0, len(ids), 64):
            batch = ids[i:i+64]
            x = torch.from_numpy(pixels[batch, :side, :side]).to(device=device, dtype=torch.float32)[:, None]
            pt, xy, ed, paths = model(x)
            yield from zip(batch, proposals(pt, xy), proposals(ed, paths), strict=True)


def assign(distance, valid, max_dist):
    a, b = linear_sum_assignment(np.where(valid & (distance <= max_dist), distance, 1e5))
    return {int(i): int(j) for i, j in zip(a, b, strict=True) if valid[i, j] and distance[i, j] <= max_dist}


def path_distance(predicted, target, kind):
    def dist(a, b):
        return np.linalg.norm(a[:, None] - b[None], axis=-1).mean(-1)
    out = np.minimum(dist(predicted, target), dist(predicted[:, ::-1], target))
    ids = np.flatnonzero(kind == 2)
    for offset in range(1, SAMPLES):
        p = np.roll(predicted[ids], offset, axis=1)
        out[ids] = np.minimum(out[ids], np.minimum(dist(p, target), dist(p[:, ::-1], target)))
    return out


def selected(packet, threshold):
    k, values, score = packet
    ok = score >= threshold
    return k[ok], values[ok], score[ok]


def assemble(pt, ed, thresholds, side):
    pk, points, ps = selected(pt, thresholds[0])
    ek, edges, es = selected(ed, thresholds[1])
    endpoints = np.full((len(ek), 2), -1, dtype=int)
    if len(pk) and len(ek):
        distance = np.linalg.norm(edges[:, [0, -1], None] - points[None, None], axis=-1) * (side / 2)
        endpoints = np.where(distance.min(2) <= 2., distance.argmin(2), -1)
        endpoints[ek == 2] = -1
    return pk, points, ps, ek, edges, es, endpoints


def serialize_graph(side, pk, points, ps, ek, edges, es, endpoints):
    return dict(side=side, point_type=pk.tolist(), points=points.tolist(), point_confidence=ps.tolist(),
                edge_type=ek.tolist(), edges=edges.tolist(), edge_confidence=es.tolist(), endpoints=endpoints.tolist())


def statistics(records, meta, thresholds, *, export=None):
    counts = defaultdict(Counter)
    for i, pt, ed in records:
        row = meta[i]
        factor = row['side'] / 2
        truth = row['graph']
        pk, points, ps, ek, edges, es, predicted = assemble(pt, ed, thresholds, row['side'])
        point_cost = np.linalg.norm(points[:, None] - truth['points'][None], axis=-1) * factor
        point_hit = assign(point_cost, pk[:, None] == truth['point_type'][None], 1.75)
        edge_cost = path_distance(edges, truth['edges'], ek) * factor
        edge_hit = assign(edge_cost, ek[:, None] == truth['edge_type'][None], 1.75)
        incidence = Counter()
        for a, b in edge_hit.items():
            required = truth['endpoints'][b]
            tip = [point_hit.get(k, -2) for k in predicted[a]]
            incidence['matched_edges_with_endpoints'] += int(min(required) >= 0)
            incidence['both_endpoints_correct'] += int(min(required) >= 0 and sorted(required) == sorted(tip))
        for scope in ('all', str(row['resolution'])):
            for prefix, names, kinds, expected, pairs in (
                    ('point', POINT_TYPES, pk, truth['point_type'], point_hit),
                    ('edge', EDGE_TYPES, ek, truth['edge_type'], edge_hit)):
                for k, name in enumerate(names):
                    counts[scope, prefix, name].update(predicted=int((kinds == k).sum()),
                        targets=int((expected == k).sum()), correct=sum(int(kinds[j] == k) for j in pairs))
            counts[scope, 'graph', 'incidence'].update(incidence)
        if export is not None:
            graph = serialize_graph(row['side'], pk, points, ps, ek, edges, es, predicted)
            graph['index'] = row['index']
            export.write(json.dumps(graph, separators=(',', ':')) + '\n')
    table = defaultdict(lambda: defaultdict(dict))
    for (scope, mode, label), values in sorted(counts.items()):
        if mode != 'graph':
            values = dict(values, f1=2 * values['correct'] / max(values['predicted'] + values['targets'], 1))
        table[scope][mode][label] = values
    return table


def run(output, steps, batch, evaluate, *, scratch=False, full=False, input_checkpoint=None):
    torch.manual_seed(SEED)
    torch.set_num_threads(2)
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    output.mkdir(parents=True, exist_ok=True)
    checkpoint = output / 'SKELETON.pt'
    if scratch and checkpoint.exists() and not evaluate:
        raise FileExistsError(checkpoint)
    tower = FeatureTower()
    source_step = None
    if not scratch:
        copied = torch.load(OUT / 'FROZEN_TOWER.pt', map_location='cpu', weights_only=True)
        tower.load_state_dict(copied['model'], strict=True)
        source_step = copied['source_step']
    initial = {k: v.clone() for k, v in tower.state_dict().items()}
    model = SkeletonExtractor(tower, frozen=not scratch).to(device)
    data = FULL_DATA if full else OUT
    pixels = np.load(data / 'PIXELS.npy', mmap_mode='r')
    if full:
        with (data / 'LABELS.jsonl').open(encoding='utf8') as file:
            meta = []
            for line in file:
                meta.append(array_rows([json.loads(line)])[0])
    else:
        meta = array_rows(reference.read(data / 'LABELS.json'))
    assert len(meta) == len(pixels)
    config = dict(steps=steps, batch=batch, source_step=source_step, tower_frozen=not scratch, full_data=full,
                  data_counts=dict(Counter(r['group'] for r in meta)))
    if evaluate:
        state = torch.load(input_checkpoint or checkpoint, map_location=device, weights_only=True)
        model.load_state_dict(state['model'], strict=True)
        config.update(steps=state['steps'], batch=state['batch'], tower_changed=state.get('tower_changed'))
        if input_checkpoint:
            config['evaluated_checkpoint'] = str(input_checkpoint)
            config['full_data'] = state.get('full_data', False)
    else:
        print(json.dumps({**config, 'device': str(device)}, ensure_ascii=False), flush=True)
        train(model, pixels, meta, steps, batch, device)
        changed = [k for k, v in model.tower.state_dict().items() if not torch.equal(v.cpu(), initial[k])]
        if scratch:
            assert all(any(k.startswith(prefix) for k in changed)
                       for prefix in ('stem.', *(f'stages.{i}.' for i in range(4))))
        else:
            assert not changed
        config['tower_changed'] = len(changed)
        torch.save(dict(model=model.state_dict(), **config), checkpoint)
    model.eval()
    calibration = list(predict(model, pixels, meta, 'dev', device))
    sweep = {}
    for threshold in (.12, .20, .30, .40, .50, .60):
        score = statistics(calibration, meta, (threshold, threshold))['all']
        sweep[threshold] = tuple(float(np.mean([r['f1'] for r in score[kind].values()])) for kind in ('point', 'edge'))
    thresholds = tuple(max(sweep, key=lambda t: sweep[t][k]) for k in (0, 1))
    print('calibrated thresholds', thresholds, flush=True)
    with (output / 'HELD_OUT_SKELETONS.jsonl').open('w', encoding='utf8') as file:
        test = statistics(predict(model, pixels, meta, 'test', device), meta, thresholds, export=file)
    save_json(output / 'RESULTS.json', dict(**config, thresholds=thresholds, validation_sweep=sweep, test=test))
    temp = output / 'SKELETON.tmp'
    torch.save(dict(model=model.state_dict(), **config, thresholds=thresholds), temp)
    temp.replace(checkpoint)
    print(json.dumps(test['all'], indent=2), flush=True)


@torch.inference_mode()
def extract(checkpoint, image):
    torch.set_num_threads(2)
    state = torch.load(checkpoint, map_location='cpu', weights_only=True)
    model = SkeletonExtractor(FeatureTower()).eval()
    model.load_state_dict(state['model'], strict=True)
    source = read_mask(image)
    ys, xs = np.nonzero(source)
    if not len(xs):
        return dict(point_types=POINT_TYPES, edge_types=EDGE_TYPES, side=32, origin_xy=[0, 0],
                    points=[], point_type=[], point_confidence=[], edges=[], edge_type=[], edge_confidence=[], endpoints=[])
    mask = native_square(source)
    x = torch.from_numpy(mask.copy()).float()[None, None]
    pt, xy, ed, shape = model(x)
    side = mask.shape[0]
    graph = serialize_graph(side, *assemble(proposals(pt, xy)[0], proposals(ed, shape)[0], state['thresholds'], side))
    width, height = int(np.ptp(xs)) + 1, int(np.ptp(ys)) + 1
    origin = [int(xs.min()) - (side - width) // 2, int(ys.min()) - (side - height) // 2]
    return dict(point_types=POINT_TYPES, edge_types=EDGE_TYPES, origin_xy=origin,
                coordinates='normalized padded native input', **graph)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'train', 'evaluate', 'extract'))
    parser.add_argument('--steps', type=int)
    parser.add_argument('--batch', type=int, help='images per update (default 256 for --scratch, 48 otherwise)')
    parser.add_argument('--image', type=Path)
    parser.add_argument('--checkpoint', type=Path)
    parser.add_argument('--scratch', action='store_true', help='train the tower and heads from random initialization')
    parser.add_argument('--full-data', action='store_true', help='use every image in the existing structure splits')
    args = parser.parse_args()
    if args.phase == 'prepare':
        prepare(FULL_DATA if args.full_data else OUT, full=args.full_data)
    elif args.phase == 'extract':
        if args.image is None:
            parser.error('extract requires --image')
        print(json.dumps(extract(args.checkpoint or OUT / 'SKELETON.pt', args.image)))
    else:
        steps = args.steps if args.steps is not None else (400 if args.scratch else 650)
        batch = args.batch if args.batch is not None else (256 if args.scratch else 48)
        output = OUT
        if args.scratch:
            output = SCRATCH if (steps, batch) == (400, 48) else ROOT / f'{OUT.name}_scratch{steps}_batch{batch}'
        if args.full_data:
            output = output.with_name(output.name + ('_reference_full_eval' if args.checkpoint else '_full'))
        run(output, steps, batch, args.phase == 'evaluate', scratch=args.scratch,
            full=args.full_data, input_checkpoint=args.checkpoint)
