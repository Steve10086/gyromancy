"""Read the raw thin graph once and emit explicit polylines without rasterizing them."""
from collections import Counter, defaultdict
import json

import numpy as np
import torch

import train_raw_thin_pixels as thin
import train_skeleton_elements as elements


TOLERANCES = (.25, .45, .65)
PRIMARY_TOLERANCE = .45


def distance_to_segment(points, a, b):
    delta = b-a
    t = ((points-a) @ delta / max(delta @ delta, 1e-12)).clip(0., 1.)
    return np.linalg.norm(points-a-t[:, None]*delta, axis=1)


def fit(points, tolerance):
    """Ordered support vertices with bounded deviation in native pixel units."""
    n = len(points)
    if n < 3:
        return np.arange(n)
    keep = [0, n-1]
    if np.array_equal(points[0], points[-1]):
        peak = int(np.linalg.norm(points - points[0], axis=1).argmax())
        keep.insert(1, peak)
    stack = list(zip(keep, keep[1:]))
    while stack:
        a,b = stack.pop()
        if b-a <= 1:
            continue
        distance = distance_to_segment(points[a+1:b], points[a], points[b])
        k = int(distance.argmax())
        if distance[k] > tolerance:
            mid = a+k+1
            keep.append(mid)
            stack.extend(((a, mid), (mid, b)))
    # A closed contour needs at least three distinct positions to represent a loop.
    if np.array_equal(points[0], points[-1]) and len(keep) == 3:
        peak = keep[1]
        k = int(distance_to_segment(points[1:-1], points[0], points[peak]).argmax()) + 1
        if k != peak:
            keep.append(k)
    return np.asarray(sorted(set(keep)))


def trim(paths, degree, drop):
    for ids in paths:
        protected = (degree[ids] >= 3) | ~drop[ids]
        if len(ids) > 2 and ids[0] == ids[-1]:
            # Rotate pure loops to a retained position, keeping junction-anchored loops fixed.
            retained = np.flatnonzero(protected[:-1])
            first = int(retained[0]) if len(retained) >= 3 else 0
            ids = ids[first:-1] + ids[:first+1]
            protected = (degree[ids] >= 3) | ~drop[ids]
            if protected[:-1].sum() < 3:
                protected[:] = True
        kept = np.flatnonzero(protected)
        if len(kept):
            lo, hi = kept[0], kept[-1]+1
            yield ids[lo:hi], kept-lo


def arclength(points):
    return np.r_[0., np.linalg.norm(np.diff(points, axis=0), axis=1).cumsum()]


def spans(points, anchors):
    deviations = np.zeros(len(points))
    for a,b in zip(anchors, anchors[1:]):
        deviations[a:b+1] = distance_to_segment(points[a:b+1], points[a], points[b])
    return deviations


class VectorReference:
    def __init__(self, vectors, kinds, native):
        yy,xx = np.nonzero(native)
        w,h = int(np.ptp(xx)) + 1, int(np.ptp(yy)) + 1
        side = max(32,w,h)
        origin = np.array([xx.min() - (side-w)//2, yy.min()-(side-h)//2])
        self.paths = (vectors + 1) * (side/2) + origin
        self.start = self.paths[:, :-1]
        self.step = self.paths[:, 1:] - self.start
        self.norm = np.maximum((self.step**2).sum(-1), 1e-8)
        self.curve = np.array([k in ('circle', 'curve') for k in kinds])

    def identify(self, points, arclengths):
        if arclengths[-1] < 2.:
            return False
        sample = elements.at(points, arclengths, np.linspace(0., arclengths[-1], 17))
        delta = sample[:,None,None] - self.start
        fraction = ((delta * self.step).sum(-1) / self.norm).clip(0.,1.)
        distance = np.linalg.norm(delta - fraction[...,None]*self.step,axis=-1).min(-1)
        best = distance.argmin(-1)
        counts = Counter(best[distance.min(-1) <= 1.0].tolist())
        if not counts:
            return False
        idx, count = counts.most_common(1)[0]
        return bool(count >= 13 and self.curve[idx])


class Totals:
    def __init__(self):
        self.chains = 0
        self.input_segments = 0
        self.output_segments = 0
        self.segment_counts = []
        self.worst_each = []
        self.error = 0.
        self.pixels = 0

    def update(self, original, variation, error):
        self.chains += 1
        self.input_segments += original
        self.output_segments += variation
        self.segment_counts.append(variation)
        self.worst_each.append(error.max(initial=0.))
        self.error += float(error.sum())
        self.pixels += len(error)

    def result(self):
        return dict(chains=self.chains, input_segments=self.input_segments, output_segments=self.output_segments,
                    segments_median=float(np.median(self.segment_counts)),
                    max_error_p95_px=float(np.quantile(self.worst_each, .95)),
                    max_error_px=float(max(self.worst_each)), mean_error_px=self.error / self.pixels)


def run():
    torch.set_num_threads(2)
    out = thin.OUT / 'direct_polylines'
    out.mkdir(parents=True, exist_ok=True)
    digest, meta = thin.metadata()
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    source = torch.load(thin.OUT / 'PIXEL_MODEL.pt', map_location=device, weights_only=True)
    model = thin.PixelVerifier().to(device).eval()
    model.load_state_dict(source['model'], strict=True)
    with np.load(thin.SOURCE.LABELS) as data:
        assert data['source_sha256'].item() == digest
        names = {n:i for i,n in enumerate(data['names'])}
        queries, counts = (data[k] for k in ('query','edges'))
    kinds = elements.source_kinds(names)
    totals = defaultdict(Totals)
    numbers = Counter()

    with (out / 'POLYLINES.jsonl').open('w',encoding='utf8') as file:
        for row in thin.previous.lines(thin.OUT / 'THIN.jsonl'):
            m = meta[row['id']]
            if m['split'] != 'test' or m['kind'] != 'query':
                continue
            numbers['cases'] += 1
            mask, native, _, candidates, degree_map = thin.read_thin(row, m['path'])
            vertices, degree, paths = thin.thin_paths(mask)
            drop_map = np.zeros(mask.shape, dtype=bool)
            ref = None
            if row['reliableFrame']:
                x,f = thin.patches(mask,native,candidates,degree_map,row)
                probability = thin.infer(model, torch.from_numpy(x).to(device), torch.from_numpy(f).to(device))
                drop_map[tuple(candidates.T)] = probability >= source['threshold']
                n = names[m['name']]
                ref = VectorReference(queries[row['id'],:counts[n]], kinds[m['name']], native)
            drop = drop_map[tuple(vertices.T)]
            physical = ((vertices + .5 + np.array([row['y0'], row['x0']]))/row['scale'])[:,::-1]
            nodes, edges = {}, []
            for ids, selected in trim(paths,degree,drop):
                xy = physical[ids]
                if len(xy) == 1:
                    nodes[ids[0]] = xy[0].tolist()
                    continue
                closed = ids[0] == ids[-1]
                if closed and degree[ids[0]] < 3:
                    origin, end = -1, -1
                else:
                    origin, end = ids[0], ids[-1]
                    nodes[origin] = xy[0].tolist()
                    nodes[end] = xy[-1].tolist()
                arc = arclength(xy)
                curve = ref is not None and ref.identify(xy,arc)
                bits = [('model_only',selected)] + [(str(t),fit(xy,t)) for t in TOLERANCES]
                for mode, anchors in bits:
                    error = spans(xy,anchors)
                    for category in ('all','curve') if curve else ('all',):
                        totals[category,mode].update(len(xy)-1,len(anchors)-1,error)
                    if mode == str(PRIMARY_TOLERANCE):
                        assert error.max(initial=0.) <= PRIMARY_TOLERANCE + 1e-7
                        edges.append(dict(start=origin,end=end,closed=closed,points=xy[anchors].tolist()))
            assert all(p in nodes for p in np.flatnonzero(degree>=3)), row['id']
            file.write(json.dumps(dict(id=row['id'], nodes=[dict(id=i,xy=pt) for i,pt in nodes.items()],edges=edges),
                                  separators=(',',':')) + '\n')
            if numbers['cases']%800 == 0:
                print('read',numbers['cases'],flush=True)
    results = {'cases':numbers['cases'], 'primary_tolerance_px':PRIMARY_TOLERANCE}
    for category in ('all','curve'):
        results[category] = {method:total.result() for (key,method),total in totals.items() if key==category}
    (out/'RESULTS.json').write_text(json.dumps(results,indent=2),encoding='utf8')
    print(json.dumps(results,indent=2),flush=True)


if __name__=='__main__':
    run()
