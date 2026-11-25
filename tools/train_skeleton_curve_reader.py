"""Improve the line/curve readout with native-scale geometry and raster context."""
import argparse
import json

import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter1d, map_coordinates
import torch
from torch import nn
from torch.nn import functional as F

import train_skeleton_elements as elem


OUTPUT = elem.edge.ROUND / 'learned_skeleton_curve_reader_v2'
SEED = 5639
WINDOWS = (1.0, 2.25, 4.5, 9.0)
INK_AXIAL = (-1.75, 0., 1.75)
INK_LATERAL = np.linspace(-2.7, 2.7, 7)
PROBE_WEIGHT = .25


def line_fit_features(points, span):
    path = gaussian_filter1d(points, .65, axis=0, mode='nearest')
    t = elem.PARAMETER * span
    u = np.linspace(0., 1., 9)
    # The quadratic residual is measured after removing the straight chord.
    arc_profile = u * (1. - u)
    arc_profile /= np.sqrt(np.mean(arc_profile ** 2))
    features = []
    for radius in WINDOWS:
        left = (t - radius).clip(0.)
        right = (t + radius).clip(max=span)
        available = right - left
        sample = elem.at(path, t, left[:, None] + available[:, None] * u)
        chord = sample[:, -1] - sample[:, 0]
        unit = elem.unit(chord)
        offset = sample - sample[:, :1]
        normal = unit[:, None, 0] * offset[..., 1] - unit[:, None, 1] * offset[..., 0]
        sag = np.mean(normal * arc_profile, axis=-1)
        smooth = normal - sag[:, None] * arc_profile
        straight_error = np.sqrt(np.mean(normal ** 2, axis=-1))
        smooth_error = np.sqrt(np.mean(smooth ** 2, axis=-1))
        chord_ratio = np.linalg.norm(chord, axis=-1) / available
        turns = np.diff(normal, n=2, axis=-1)
        concentration = np.max(np.abs(turns), axis=-1) / np.maximum(np.abs(turns).sum(-1), .06)
        features.extend((np.abs(sag).clip(max=3.) / 3, straight_error.clip(max=3.) / 3,
                         smooth_error.clip(max=2.) / 2, chord_ratio.clip(max=1.1),
                         concentration, available / (2 * radius)))
    return np.asarray(features, dtype=np.float32)


def ink_features(ink, points, span):
    t = elem.PARAMETER * span
    u = elem.at(points, t, (t - 1.).clip(0.))
    v = elem.at(points, t, (t + 1.).clip(max=span))
    tangent = elem.unit(v - u)
    normal = np.stack((-tangent[:, 1], tangent[:, 0]), axis=-1)
    locations = (points[:, None, None] + tangent[:, None, None] * np.asarray(INK_AXIAL)[None, :, None, None]
                 + normal[:, None, None] * INK_LATERAL[None, None, :, None])
    values = map_coordinates(ink, (locations[..., 1] - .5, locations[..., 0] - .5),
                             order=1, mode='constant', prefilter=False)
    return (values.reshape(len(t), -1).T * 255).round().astype(np.uint8)


def prepare(output):
    out = elem.OUTPUT
    edge = elem.edge
    manifest, digest = edge.manifest()
    folds = elem.read(edge.OUTPUT / 'SPLIT.json')
    heldout = edge.OUTPUT / 'production_validation'
    live = elem.read(heldout / 'SPLIT.json')
    assert digest == folds['manifest_sha256'] == live['manifest_sha256']
    wanted = {i: name for name in ('train', 'dev') for i in folds['indices'][name]}
    wanted.update({i: 'test' for i in live['indices']['test']})
    with np.load(out / 'PATHS.npz') as z:
        spans, splits = z['span'], z['split']
    n = len(spans)
    geom = np.empty((n, len(WINDOWS) * 6, elem.SAMPLES), dtype=np.float16)
    raster = np.empty((n, len(INK_AXIAL) * len(INK_LATERAL), elem.SAMPLES), dtype=np.uint8)
    resolution = np.empty(n, dtype=np.int8)
    cursor = 0

    def encode(graph, path, partition, side):
        nonlocal cursor
        if not graph['reliableFrame'] or not graph['edges']:
            return
        with Image.open(path) as file:
            ink = (np.asarray(file.convert('L')) < 128).astype(np.float32)
        assert ink.shape == (graph['height'], graph['width'])
        for e in graph['edges']:
            path = np.asarray(e['path'], dtype=np.float64)
            lengths = np.r_[0, np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=-1))]
            span = lengths[-1]
            if span < .4:
                continue
            assert splits[cursor] == partition and abs(spans[cursor] - span) < 1e-9
            points = elem.at(path, lengths / span, elem.PARAMETER)
            geom[cursor] = line_fit_features(points, span)
            raster[cursor] = ink_features(ink, points, span)
            resolution[cursor] = side
            cursor += 1

    seen, templates = set(), set()
    files = {'train': edge.OUTPUT / 'GRAPH_ROWS.jsonl', 'dev': out / 'development_replay/GRAPH_ROWS.jsonl',
             'test': heldout / 'GRAPH_ROWS.jsonl'}
    for partition, path in files.items():
        with path.open(encoding='utf8') as file:
            for row in map(json.loads, file):
                i = row['index']
                if wanted[i] != partition:
                    continue
                record = manifest[i]
                name = record['structure']
                if name not in templates:
                    encode(row['template'], edge.CORPUS / record['template_path'], partition, 32)
                    templates.add(name)
                encode(row['input'], edge.CORPUS / record['image_path'], partition, int(record['resolution']))
                seen.add(i)
                if len(seen) % 1500 == 0:
                    print('rasters', len(seen), 'paths', cursor, flush=True)
    assert seen == set(wanted) and cursor == n
    output.mkdir(parents=True, exist_ok=True)
    np.savez(output / 'NATIVE_EVIDENCE.npz', geometry=geom, ink=raster, resolution=resolution)


class CurveReader(nn.Module):
    def __init__(self, inputs):
        super().__init__()
        self.encode = nn.Sequential(nn.Conv1d(inputs, 48, 1), nn.GroupNorm(8, 48), nn.GELU())
        self.local = nn.ModuleList(nn.Sequential(nn.Conv1d(48, 48, 5, padding=2*dilation, dilation=dilation),
                                                 nn.GroupNorm(8, 48), nn.GELU()) for dilation in (1, 2, 4))
        self.head = nn.Sequential(nn.Conv1d(96, 32, 1), nn.GELU(), nn.Conv1d(32, 1, 1))

    def forward(self, x):
        z = self.encode(x)
        for block in self.local:
            z = z + block(z)
        context = z.mean(-1, keepdim=True).expand_as(z)
        return self.head(torch.cat((z, context), dim=1)).squeeze(1)


def reverse(x):
    # Fits use unsigned residuals. Signed turns and both axes of the ink grid reverse.
    xx = x.flip(-1).clone()
    xx[:, [0, 3, 6]] *= -1
    if xx.shape[1] > 11 + 6 * len(WINDOWS):
        start = 11 + 6 * len(WINDOWS)
        xx[:, start:] = xx[:, start:].flip(1)
    return xx


def train_model(x, truth, split, steps):
    torch.manual_seed(SEED)
    rng = np.random.default_rng(SEED)
    model = CurveReader(x.shape[1]).to(x.device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=.0017, weight_decay=.01)
    y = torch.from_numpy(truth).to(x.device)
    train = np.flatnonzero((split == 'train') & (truth >= 0).any(1))
    straight = train[(truth[train] == 0).mean(1) >= .75]
    curved = train[(truth[train] == 1).mean(1) >= .75]
    for step in range(steps):
        ids = np.concatenate((rng.choice(train, 128), rng.choice(straight, 32), rng.choice(curved, 32)))
        xx, yy = x[ids], y[ids]
        if rng.random() < .5:
            xx, yy = reverse(xx), yy.flip(-1)
        prediction = model(xx)
        valid = yy >= 0
        loss = F.binary_cross_entropy_with_logits(prediction[valid], yy[valid].float())
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        optimizer.step()
        if (step + 1) % 200 == 0 or step + 1 == steps:
            print('step', step + 1, 'loss', round(loss.item(), 4), flush=True)
    return model.eval()


@torch.inference_mode()
def predict(model, x):
    return np.concatenate([((model(z) + model(reverse(z)).flip(-1)) * .5).sigmoid().cpu().numpy()
                           for z in x.split(1024)])


def dense_metrics(y, prediction):
    labeled = y >= 0
    return elem.classification(prediction[labeled], y[labeled] == 1)


def match_report(prob, frozen, ids, angles, spans, cases, thresholds):
    combined = np.stack((prob[ids], frozen[ids]), axis=1)
    tokens = [elem.decode(p, a, s, thresholds) for p, a, s in zip(combined, angles, spans, strict=True)]
    return elem.audit_matching(cases, tokens, (elem.CURVE, elem.CORNER))


def paired_type_metrics(cases, truth, predicted):
    observed = truth >= 0
    eligible = observed.mean(1) >= .70
    positive = (truth == 1).sum(1) / observed.sum(1).clip(min=1)
    dominant = np.where(positive >= .80, 1, np.where(positive <= .20, 0, -1))
    answer = ((predicted & observed).sum(1) * 2 >= observed.sum(1)).astype(int)
    out = {name: dict(pairs=0, agreement=0, both_correct=0) for name in ('line', 'curve')}
    for row in cases:
        if row['partition'] != 'test':
            continue
        for i, mate in enumerate(row['mates']):
            if mate < 0:
                continue
            a, b = row['template'][i], row['input'][mate]
            if min(a, b) < 0 or not eligible[a] or not eligible[b] or dominant[a] < 0 or dominant[a] != dominant[b]:
                continue
            metrics = out['curve' if dominant[a] else 'line']
            metrics['pairs'] += 1
            metrics['agreement'] += int(answer[a] == answer[b])
            metrics['both_correct'] += int(answer[a] == answer[b] == dominant[a])
    return out


def analyze(prob, frozen, data, native, cases, source):
    truth = data['y'][:, 0]
    test, dev = data['split'] == 'test', data['split'] == 'dev'
    threshold_grid = (.2, .3, .4, .5, .6, .7, .8)
    frozen_threshold = source['thresholds'][1]
    fixed_old = source['thresholds'][0]
    ids = sorted({i for r in cases for side in ('input', 'template') for i in r[side] if i >= 0})
    remap = {i: j for j, i in enumerate(ids)}
    local_cases = [dict(row, **{side: [remap.get(i, -1) for i in row[side]] for side in ('template', 'input')})
                   for row in cases]
    inputs = (prob, frozen, ids, data['angles'][ids], data['span'][ids], local_cases)
    audit = {t: match_report(*inputs, (t, frozen_threshold)) for t in threshold_grid}
    chosen = max(threshold_grid, key=lambda t: (audit[t]['dev'][str(PROBE_WEIGHT)]['matched'], -abs(t - .5)))
    reading = max(threshold_grid, key=lambda t: dense_metrics(truth[dev], prob[dev] >= t)['f1'])
    spans = data['span']
    # Use the same threshold calibration for both generations of the model.
    metrics = dense_metrics(truth[test], prob[test] >= reading)
    result = dict(pair_threshold=chosen, f1_threshold=reading, point_metrics=metrics,
                  fixed_type_threshold=match_report(*inputs, (fixed_old, frozen_threshold)),
                  paired=audit[chosen],
                  paired_type=paired_type_metrics(cases, truth, prob >= chosen),
                  calibration={t: r['dev'][str(PROBE_WEIGHT)]['matched'] for t, r in audit.items()},
                  by_span={}, by_resolution={})
    for low, high in ((0, 3), (3, 7), (7, 14), (14, np.inf)):
        sel = test & (spans >= low) & (spans < high)
        result['by_span'][f'{low}-{high}'] = dense_metrics(truth[sel], prob[sel] >= reading)
    for side in (16, 24, 32, 48):
        sel = test & (native['resolution'] == side)
        result['by_resolution'][str(side)] = dense_metrics(truth[sel], prob[sel] >= reading)
    return result


def run(output, steps):
    with np.load(elem.OUTPUT / 'PATHS.npz') as inputs, np.load(output / 'NATIVE_EVIDENCE.npz') as extra:
        data = {k: inputs[k] for k in inputs.files}
        native = {k: extra[k] for k in extra.files}
    torch.set_num_threads(2)
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    cases = elem.read(elem.OUTPUT / 'PAIRS.json')
    source = elem.read(elem.OUTPUT / 'RESULTS.json')
    model = elem.ElementReader().to(device).eval()
    model.load_state_dict(torch.load(elem.OUTPUT / 'BEST.pt', map_location=device, weights_only=True))
    old = torch.from_numpy(data['x']).to(device)
    with torch.inference_mode():
        predictions = predict(model, old)
    truth, split = data['y'][:, 0], data['split']
    results = {'old_reader': analyze(predictions[:, 0], predictions[:, 1], data, native, cases, source)}
    assert results['old_reader']['fixed_type_threshold'] == source['matching']['all']
    geometry = torch.cat((old, torch.from_numpy(native['geometry']).to(device=device, dtype=torch.float32)), 1)
    for arm, x in (('retrained_old_features', old), ('native_geometry', geometry), ('geometry_and_ink', None)):
        print(arm, flush=True)
        if x is None:
            x = torch.cat((geometry, torch.from_numpy(native['ink']).to(device=device, dtype=torch.float32) / 255), 1)
        model = train_model(x, truth, split, steps)
        torch.save(model.state_dict(), output / f'{arm}.pt')
        prob = predict(model, x)
        results[arm] = analyze(prob, predictions[:, 1], data, native, cases, source)
        (output / 'RESULTS.json').write_text(json.dumps(results, indent=2), encoding='utf8')
        print(arm, 'point', results[arm]['point_metrics'], 'match', results[arm]['paired']['typed_test_probe'], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'train'))
    parser.add_argument('--steps', type=int, default=850)
    args = parser.parse_args()
    prepare(OUTPUT) if args.phase == 'prepare' else run(OUTPUT, args.steps)
