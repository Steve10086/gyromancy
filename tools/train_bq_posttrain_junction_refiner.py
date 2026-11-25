"""Controlled post-training comparison of centerlines and ordered junctions."""

import argparse
from functools import partial
import hashlib
import json

import numpy as np
import torch
import torch.nn.functional as F

import audit_bq_warp_false_positives as fp_audit
import bq_posttrain_junction_labels as geometry
import eval_bq_fp_refiner as fp_eval
import eval_bq_velocity_field as standard
import probe_bq_velocity_field as probe
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_quadrant_equal_data as quad
import train_bq_edge_refiner as edge
import train_bq_fp_refiner as fp
import train_bq_staged_edge_refiner as staged


OUT = geometry.OUT
SOURCE = edge.OUT / 'edges' / 'LAST.pt'
STEPS = 150
EDGE_STAGE = 75
RASTER_RAMP = 25
EDGE_WEIGHT = .4
JUNCTION_WEIGHT = .4
SPAN_WEIGHT = .25
ARMS = ('pixel', 'edge', 'junction')
rigid, CAP = staged.rigid, staged.CAP
rec = rigid.rec


class Labels:
    def __init__(self, data, device):
        with np.load(geometry.CACHE, allow_pickle=False) as saved:
            digest = hashlib.sha256((data['corpus'] / 'manifest.tsv').read_bytes()).hexdigest()
            if saved['manifest_sha256'].item() != digest:
                raise ValueError('landmark cache and manifest do not match')
            self.target, self.query, self.types = (torch.from_numpy(saved[key]).to(device)
                                                   for key in ('target', 'query', 'types'))
            self.target_edges, self.query_edges, self.count = (torch.from_numpy(saved[key]).to(device)
                                                                 for key in ('target_edges', 'query_edges', 'edge_count'))
        self.edge_ids = torch.arange(self.target_edges.shape[1], device=device)

    def batch(self, items):
        cases = torch.tensor([i for i, _ in items], device=self.target.device)
        return (self.target[cases], self.query[cases], self.types[cases], self.target_edges[cases],
                self.query_edges[cases], self.edge_ids[None] < self.count[cases, None])

    def loss(self, grid, items, side, *, with_junction):
        target, query, types, target_edges, query_edges, mask = self.batch(items)
        unit = side / 2
        mapped_edges = edge.sample(grid, target_edges)
        center = huber((mapped_edges - query_edges) * unit).mean(-1)
        result = EDGE_WEIGHT * (center * mask).sum(1).div(mask.sum(1)).mean()
        if with_junction:
            mapped = edge.sample(grid, target[:, None])[:, 0]
            result = result + junction_loss(mapped, query, types, unit)
        return result


def huber(delta):
    return F.smooth_l1_loss(delta, torch.zeros_like(delta), beta=1., reduction='none').sum(-1)


def junction_loss(mapped, query, types, unit):
    costs = huber((mapped - query) * unit)
    junctions = (types == geometry.CONTACT) | (types == geometry.CROSSING)
    spans = types == geometry.SPAN
    node_cost = (costs * junctions).sum() / junctions.sum().clamp_min(1)
    span_cost = (costs * spans).sum() / spans.sum().clamp_min(1)
    return JUNCTION_WEIGHT * node_cost + SPAN_WEIGHT * span_cost


def items_for(data, indices):
    return [(int(i), [data['field_target_index'][data['rows'][i]['template_id']]]) for i in indices]


def sample(data, buckets, step):
    rng = np.random.default_rng([post.SEED, step])
    chosen = rng.choice(data['split']['train'], size=32, replace=False)
    indices = []
    for position, name in enumerate(chosen):
        repeat = {position % 6, (position + 3) % 6}
        for sector, group in enumerate(buckets[name]):
            indices.extend(rng.choice(group, size=2 if sector in repeat else 1, replace=False))
    return items_for(data, indices)


def raster_weight(arm, index):
    if arm == 'pixel':
        return 1.
    return max(0., min(1., (index - EDGE_STAGE + 1) / RASTER_RAMP))


def step(model, data, items, opt, scaler, device, labels, arm, index):
    field = None if arm == 'pixel' else partial(labels.loss, with_junction=arm == 'junction')
    objective = partial(rigid.losses, field_penalty=field, raster_weight=raster_weight(arm, index))
    return quad.do_step(model, data, items, opt, scaler, device, loss_fn=objective)


def new_model(device):
    return staged.load_model(staged.read(SOURCE), device)


def preflight(data, labels, device):
    points = torch.tensor([[[0., 0.], [3., 0.], [1.5, 0.]]], device=device)
    types = torch.tensor([[geometry.CONTACT, geometry.CROSSING, geometry.SPAN]], device=device)
    assert junction_loss(points, points, types, 1.) == 0
    assert junction_loss(points[:, [1, 0, 2]], points, types, 1.) > 0
    assert raster_weight('junction', 74) == 0 and raster_weight('junction', 99) == 1
    buckets = post.field_buckets(data, data['split']['train'])
    items = sample(data, buckets, 0)
    assert len(items) == len({i for i, _ in items}) == 256
    model = new_model(device)
    before = model.readout[-1].weight.detach().clone()
    stats = step(model, data, items, staged.optimizer(model), torch.amp.GradScaler('cuda'), device, labels, 'junction', 0)
    assert stats['dice_loss'] == 0 and not torch.equal(before, model.readout[-1].weight.detach())
    print(json.dumps({'preflight': 'swapping junction correspondence incurs loss; first stage has zero raster loss',
                      'batch': stats['cases'], 'gradient_norm': stats['gradient_norm']}), flush=True)


def row_stats(predicted, truth, types, side):
    pairs = torch.cdist(predicted, truth) * (side / 2)
    exact = pairs.diagonal(dim1=1, dim2=2)
    is_junction = (types == geometry.CONTACT) | (types == geometry.CROSSING)
    closest = pairs.masked_fill(~is_junction[:, None], torch.inf).amin(-1)
    wrong = (exact > 2) & (closest <= 1) & is_junction
    return exact, wrong


@torch.inference_mode()
def evaluate(models, data, labels, indices, device, csv_path=None, *, shared_coarse=True):
    for model in models.values():
        model.eval()
    rows, nodes = [], []
    for side, part in post.batching.split_batches(data, items_for(data, indices)):
        query, _, template, _ = rec.make_batch(data, part, device)
        coords = rec.base.unit_grid(32, 32, len(part), device)
        if shared_coarse:
            params = next(iter(models.values())).coarse.field_parameters(query, template)
            coarse = F.grid_sample(query, rec.field.field_points(params, coords), align_corners=False)
        target, truth, types, target_edges, query_edges, valid_edges = labels.batch(part)
        outputs, nodes_by_model, extra = [], {}, {}
        for name, model in models.items():
            if not shared_coarse:
                params = model.coarse.field_parameters(query, template)
                coarse = F.grid_sample(query, rec.field.field_points(params, coords), align_corners=False)
            out = model.details(query, template, params, coarse)
            outputs.append(out['output'])
            exact, wrong = row_stats(edge.sample(out['forward'], target[:, None])[:, 0], truth, types, side)
            nodes_by_model[name] = (exact.cpu().numpy(), wrong.cpu().numpy())
            diff = ((edge.sample(out['forward'], target_edges) - query_edges).norm(dim=-1).mean(-1) * (side / 2))
            dice, _, iou = rec.reconstruction_scores(out['output'], template)
            extra[name] = {'dice': dice, 'hard_iou': iou, 'fallback': ~out['valid'],
                           'high_anisotropy': fp_eval.distortion.strain_fraction(out['forward'], template, relative_to='anisotropy'),
                           'edge_px': (diff * valid_edges).sum(1) / valid_edges.sum(1)}
        raster = fp_audit.stage_metrics(outputs, template, stages=tuple(models))
        for name, values in extra.items():
            raster[name].update(values)
        raster = {name: {key: value.cpu() for key, value in values.items()} for name, values in raster.items()}
        types = types.cpu().numpy()
        for j, (case, _) in enumerate(part):
            meta = data['rows'][case]
            keys = {key: meta[key] for key in ('symbol', 'resolution', 'angle')}
            keys['case'] = meta['image_path']
            rows.append({**keys, **fp_audit.evaluation.flatten(raster, j)})
            for k in np.flatnonzero(types[j]):
                nodes.append({**keys, 'kind': int(types[j, k]), **{f'{name}_{key}': float(value[j, k])
                              for name, values in nodes_by_model.items() for key, value in zip(('px', 'wrong'), values)}})
    if csv_path:
        probe.write_csv(csv_path, nodes)
    reports = {'raster': fp_eval.result_summary(rows, stages=tuple(models)), 'geometry': {}, 'cases': len(rows)}
    groups = {'junctions': [row for row in nodes if row['kind'] != geometry.SPAN],
              'crossings': [row for row in nodes if row['kind'] == geometry.CROSSING],
              'spans': [row for row in nodes if row['kind'] == geometry.SPAN]}
    for kind, group in groups.items():
        reports['geometry'][kind] = {'points': len(group)}
        for name in models:
            reports['geometry'][kind][name] = {'error_px': float(np.mean([row[f'{name}_px'] for row in group]))}
            if kind != 'spans':
                reports['geometry'][kind][name]['wrong_pct'] = float(100 * np.mean([row[f'{name}_wrong'] for row in group]))
    reports['geometry']['centerline_px'] = {name: float(np.mean([row[f'{name}_edge_px'] for row in rows])) for name in models}
    return reports


def train(data, labels, selection, device, arm, *, directory=OUT, step_fn=step, protocol=None,
          model_factory=new_model, metric_model=None):
    CAP.base.previous.seed_everything(CAP.SEED)
    model = model_factory(device)
    opt, scaler = staged.optimizer(model), torch.amp.GradScaler('cuda')
    path = directory / f'{arm}.pt'
    config = {'arm': arm, 'source': str(SOURCE), 'steps': STEPS, 'edge_stage': EDGE_STAGE, 'raster_ramp': RASTER_RAMP,
              'batch': 256, 'split': 'original post-training field split', 'learning_rate': 'matched fp.rate',
              'junction_weight': JUNCTION_WEIGHT, 'span_weight': SPAN_WEIGHT, 'edge_weight': EDGE_WEIGHT,
              'labels_sha256': hashlib.sha256(geometry.CACHE.read_bytes()).hexdigest()}
    config.update(protocol or {})
    history, current = [], 0
    if path.exists():
        saved = staged.read(path)
        if saved['config'] != config:
            raise ValueError(f'stored run uses different labels or policy: {arm}')
        CAP.restore(saved, model, opt, scaler)
        history, current = saved['history'], saved['step']
    buckets = post.field_buckets(data, data['split']['train'])
    while current <= STEPS:
        if current % 25 == 0 and (not history or history[-1]['step'] != current):
            evaluated = model if metric_model is None else metric_model(model)
            metrics = evaluate({arm: evaluated}, data, labels, selection, device)
            result = {'step': current, 'junction_px': metrics['geometry']['junctions'][arm]['error_px'],
                      'wrong_pct': metrics['geometry']['junctions'][arm]['wrong_pct'],
                      'dice': metrics['raster'][arm]['dice']}
            history.append(result)
            CAP.save(path, model, opt, scaler, current, history, None, current, config)
            print(json.dumps({'arm': arm, **result}), flush=True)
        if current == STEPS:
            break
        for group in opt.param_groups:
            group['lr'] = fp.rate(current)
        step_fn(model, data, sample(data, buckets, current), opt, scaler, device, labels, arm, current)
        current += 1
    return model, history


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    torch.set_num_threads(1)
    rigid.shared.configure()
    staged.SWEEP.install_cache()
    device = torch.device('cuda')
    data = post.load_data(post.FIELD_DATA, device)
    labels = Labels(data, device)
    if args.preflight:
        preflight(data, labels, device)
        return
    selection = post.subset(data, data['split']['val'], 16, post.SEED + 9)
    excluded = set(selection)
    heldout = [i for name in data['split']['val'] for i in data['groups'][name] if i not in excluded]
    models, histories = {'initial': new_model(device)}, {}
    for arm in ARMS:
        models[arm], histories[arm] = train(data, labels, selection, device, arm)
    report = {'history': histories, 'label_audit': json.loads((OUT / 'LABEL_AUDIT.json').read_text(encoding='utf8')),
              'heldout': evaluate(models, data, labels, heldout, device, csv_path=OUT / 'HELDOUT_JUNCTIONS.csv')}
    with torch.inference_mode():
        game, images = fp_eval.from_game(models, device)
        fp_audit.preview(game, images, labels=('Input', 'Starting model', 'Pixels', 'Centerlines', 'Junctions and spans', 'Template'),
                         output=OUT / 'GAME_JUNCTION_OVERLAY.png')
    report['game'] = game
    path = OUT / 'COMPARISON.json'
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'heldout_geometry': report['heldout']['geometry']}), flush=True)
    report['frozen_main_ranking'] = standard.ranking(models, device, make_aligner=fp_eval.make_aligner, out=OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
