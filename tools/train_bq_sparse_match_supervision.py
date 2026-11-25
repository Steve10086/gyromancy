"""Compare extra training against direct supervision of BQ neighborhood matches."""

import argparse
import copy
import hashlib
import json
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_sparse_coordinate_residual as residual


sparse, original, reference = residual.sparse, residual.original, residual.reference
START = residual.OUT / 'correlation5x5_120'
MATCH_WEIGHT = .25
TEMPERATURE = .18
TRAIN_ARMS = ('continued', 'learned_metric', 'supervised_metric')


class MetricReader(residual.ResidualReader):
    """Learn matching evidence from the shared native features before score projection."""

    WIDTH = 16

    def __init__(self, reader):
        super().__init__(reader, neighborhood=True)
        channels = self.reader.levels[0].project.in_channels
        self.query_metric = nn.Conv2d(channels, self.WIDTH, 1, bias=False)
        self.template_metric = nn.Linear(channels, self.WIDTH, bias=False)
        nn.init.zeros_(self.query_metric.weight)

    def metric_parameters(self):
        return [*self.query_metric.parameters(), *self.template_metric.parameters()]

    def templates(self, features, coords):
        tokens = super().templates(features, coords)
        native = F.normalize(features[0], dim=1)
        vectors = sparse.sample_features(native, coords[:, None], 4 * coords.shape[-2], self.reader.levels[0].stride)
        return (*tokens, vectors[:, 0])

    def matching_samples(self, query, token, anchors, side):
        fine = self.reader.levels[0]
        query_metric = self.query_metric(F.normalize(query, dim=1))
        query_metric = query_metric / query_metric.norm(dim=1, keepdim=True).clamp_min(1.)
        template_metric = F.normalize(self.template_metric(token[2]), dim=-1)
        samples = self.neighborhood.samples(torch.cat((fine.encode(query), query_metric), 1), anchors, side, fine.stride)
        reference, learned = samples.split((sparse.WIDTH, self.WIDTH), dim=-1)
        residual_similarity = (learned * template_metric[..., None, :]).sum(-1)
        return reference, residual_similarity

    def anchor_evidence(self, query, token, anchors, side):
        reference, residual_similarity = self.matching_samples(query, token, anchors, side)
        center = reference[..., len(self.neighborhood.offsets) // 2, :]
        return center, (reference * token[0][..., None, :]).sum(-1) + residual_similarity


def offset_loss(scores, anchors, target, visible, offsets, side, stride):
    """Weight the surrounding stencil cells by the fractional correspondence position."""
    target_offset = (target - anchors) * (side / (2 * stride))
    cell_distance = (target_offset[..., None, :] - offsets).abs()
    weights = (1 - cell_distance).clamp_min(0).prod(-1)
    stencil = anchors[..., None, :] + offsets * (2 * stride / side)
    inside = (stencil.abs() <= 1).all(-1)
    weights = weights * inside
    support = weights.sum(-1)
    valid = visible & (target_offset.abs().amax(-1) <= offsets.abs().max()) & (support > 0)
    log_prob = (scores / TEMPERATURE).masked_fill(~inside, -1e4).log_softmax(-1)
    losses = -(weights * log_prob).sum(-1) / support.clamp_min(1e-6)
    return (losses * valid).sum() / valid.sum().clamp_min(1)


def make_readers(checkpoint, device):
    reader = residual.ResidualReader(sparse.Reader(False), neighborhood=True).to(device)
    reader.load_state_dict(checkpoint['model'])
    learned = MetricReader(copy.deepcopy(reader.reader)).to(device)
    learned.shift.load_state_dict(reader.shift.state_dict())
    return {'start120': copy.deepcopy(reader).eval(), 'continued': reader,
            'learned_metric': learned, 'supervised_metric': copy.deepcopy(learned)}


def train(model, readers, targets, data, batches, checkpoint, output, device):
    bank = sparse.Bank(model, data, sorted({j for group in batches for _, ids in group for j in ids}))
    cached = bank.cache_tokens(readers['learned_metric'])
    optimizers = {}
    for name in TRAIN_ARMS:
        reader = readers[name]
        optimizer = torch.optim.AdamW(reader.shift.parameters())
        optimizer.load_state_dict(copy.deepcopy(checkpoint['optimizer']))
        if isinstance(reader, MetricReader):
            optimizer.add_param_group({'params': reader.metric_parameters(), 'lr': optimizer.param_groups[0]['lr']})
        optimizers[name] = optimizer

    history = []
    for step, items in enumerate(batches, checkpoint['step'] + 1):
        log = {name: np.zeros(4) for name in TRAIN_ARMS}
        for optimizer in optimizers.values():
            optimizer.zero_grad(set_to_none=True)
        for part in original.main.post.frozen.grouped_batches(data, items, 16):
            with torch.no_grad():
                query = original.previous.batch_queries(data, part, device)
                state = model.encode_query(query)
                ids = bank.lookup_ids(part, device)
                turns, coords, mask, pose, _, _ = bank.pose(query, state, ids)
                target_pos, visible = targets.create(query, part, coords, turns)
                token = tuple(x[ids, turns] for x in cached)
            shape = query.shape[-1]
            class_label = torch.zeros(len(part), dtype=torch.long, device=device)
            fraction = len(part) / len(items)
            for name in TRAIN_ARMS:
                reader = readers[name]
                logits, before, after, _, scores = reader.predict(state[0][1:3], token, coords, mask, pose, shape)
                base_error = (before[:, 0] - target_pos).norm(dim=-1) * (shape / 2)
                selected = visible & mask[:, 0, 0].bool() & (base_error <= residual.MAX_SHIFT_PX + 1)
                diff = (after[:, 0] - target_pos) * (shape / 2)
                loss = F.smooth_l1_loss(diff, torch.zeros_like(diff), reduction='none').sum(-1)
                geometry = (loss * selected).sum() / selected.sum().clamp_min(1)
                rank = F.cross_entropy(logits, class_label)
                match = offset_loss(scores[:, 0], before[:, 0], target_pos, selected & (base_error <= residual.MAX_SHIFT_PX),
                                    reader.neighborhood.offsets, shape, reader.reader.levels[0].stride)
                total = geometry + residual.RANK_WEIGHT * rank
                if name == 'supervised_metric':
                    total = total + MATCH_WEIGHT * match
                (total * fraction).backward()
                error = (diff.detach().norm(dim=-1) * selected).sum() / selected.sum().clamp_min(1)
                log[name] += np.array([float(x.detach()) for x in (geometry, rank, match, error)]) * fraction
        for name, optimizer in optimizers.items():
            params = [p for group in optimizer.param_groups for p in group['params']]
            nn.utils.clip_grad_norm_(params, 4., error_if_nonfinite=True)
            optimizer.step()
        metrics = {name: dict(zip(('geometry', 'ranking_ce', 'match_ce', 'anchor_error_px'), row.tolist()))
                   for name, row in log.items()}
        history.append({'step': step, **metrics})
        if step == checkpoint['step'] + 1 or step % 20 == 0 or step == checkpoint['step'] + len(batches):
            print(json.dumps(history[-1]), flush=True)
    for name in TRAIN_ARMS:
        torch.save({'step': history[-1]['step'], 'model': readers[name].state_dict(),
                    'optimizer': optimizers[name].state_dict(), 'metric': isinstance(readers[name], MetricReader)},
                   output / f'{name.upper()}.pt')
    return history


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


@torch.inference_mode()
def geometry_probe(model, readers, data, record, device, out):
    # Reuse pixel-verified correspondence from the previous frozen model audit.
    saved = np.load(START / 'CORRESPONDENCE_SCENES.npy', allow_pickle=True).item()
    bank = sparse.Bank(model, data, [data['name_index'][name] for name in data['split']['val']])
    cached = bank.cache_tokens(readers['supervised_metric'])
    items = [(r['index'], [data['name_index'][name] for name in r['candidates']]) for r in record]
    records = {r['index']: r for r in record}
    offsets = readers['start120'].neighborhood.offsets.cpu().numpy() * readers['start120'].reader.levels[0].stride
    results, cases = {}, {}
    for part, query in sparse.local.evaluation_batches(data, items, device, 1):
        state = model.encode_query(query)
        ids = bank.lookup_ids(part, device)
        turns, coords, mask, pose, _, _ = bank.pose(query, state, ids)
        tokens = tuple(x[ids, turns] for x in cached)
        side = query.shape[-1]
        values = {name: reader.predict(state[0][1:3], tokens, coords, mask, pose, side) for name, reader in readers.items()}
        for j, (index, _) in enumerate(part):
            if index not in saved:
                continue
            scene = saved[index]
            row = records[index]
            truth = row['candidates'].index(row['structure'])
            previous, _, _, target = scene['geometry']
            points = (values['start120'][1][j, truth].flatten(0, 1).cpu().numpy() + 1) * side / 2
            locations = np.linalg.norm(points[None] - previous[:, None], axis=-1).argmin(-1)
            np.testing.assert_allclose(points[locations], previous, atol=.01, rtol=0)
            assert len(np.unique(locations)) == len(locations)
            focus = scene['focus']
            gap, mean = {}, {}
            visual = {'image': scene['query'], 'templates': scene['templates'], 'rival': scene['rival'],
                      'truth': row['structure'], 'focus': focus, 'target': target, 'base': previous,
                      'moved': {}, 'maps': {}}
            for name, (logits, _, moved, _, scores) in values.items():
                p = (moved[j, truth].flatten(0, 1).cpu().numpy()[locations] + 1) * side / 2
                score = scores[j, truth].flatten(0, 1).cpu().numpy()[locations]
                grid = previous[:, None, :] + offsets
                allowed = (grid >= 0).all(-1) & (grid < side).all(-1)
                peak = np.where(allowed, score, -np.inf).argmax(-1)
                distance = np.linalg.norm(grid - target[:, None], axis=-1)
                close = allowed & (distance <= 1.5)
                best_close = np.where(close, score, -np.inf).max(-1)
                top3 = close.any(-1) & ((allowed & (score > best_close[:, None] + 1e-6)).sum(-1) < 3)
                error = np.linalg.norm(p - target, axis=-1)
                span = logits[j].cpu().numpy()
                gap[name] = float(span[truth] - max(np.delete(span, truth)))
                mean[name] = float(error.mean())
                results.setdefault(name, []).append((len(error), error.sum(), close[np.arange(len(error)), peak].sum(), top3.sum()))
                visual['moved'][name] = p
                visual['maps'][name] = score[focus].reshape(5, 5)
            visual['gap'], visual['error'] = gap, mean
            near = np.linalg.norm(previous[focus] + offsets - target[focus], axis=-1) <= 1.5
            visual['near'] = near.reshape(5, 5)
            cases[index] = visual
    stats = {}
    for name, lengths in results.items():
        count, error, peak, top3 = np.asarray(lengths).sum(0)
        stats[name] = {'cases': len(lengths), 'anchors': int(count), 'anchor_error_px': float(error / count),
                       'peak_within_1_5': float(peak / count), 'top3_within_1_5': float(top3 / count)}
    assert len(cases) == len(saved) and abs(stats['start120']['anchor_error_px'] - 1.88416) < .002
    np.save(out / 'GEOMETRY_SCENES.npy', cases, allow_pickle=True)
    return stats


def run(args):
    start_time = time.monotonic()
    output = residual.OUT / args.run
    output.mkdir(parents=True, exist_ok=args.eval_only)
    checkpoint = torch.load(START / 'CHECKPOINT.pt', map_location='cpu', weights_only=True)
    device, base, audit_data, model, _ = residual.trial.prepare()
    frozen = torch.load(reference.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(frozen['model'])
    model.eval().requires_grad_(False)
    readers = make_readers(checkpoint, device)
    if args.eval_only:
        for name in TRAIN_ARMS:
            state = torch.load(output / f'{name.upper()}.pt', map_location='cpu', weights_only=True)
            readers[name].load_state_dict(state['model'])
        training = output / 'TRAINING.json'
        report = read(training) if training.exists() else {'protocol': {'initial_step': checkpoint['step'],
                 'continued_steps': state['step'] - checkpoint['step'], 'batch': args.batch,
                 'offset_loss_weight': MATCH_WEIGHT, 'offset_temperature': TEMPERATURE}}
    else:
        report = train_from_checkpoint(args, output, device, model, readers, checkpoint, frozen, base, audit_data)
    evaluate_and_save(model, readers, base, device, output, report, start_time, args.eval_only)


def train_from_checkpoint(args, output, device, model, readers, checkpoint, frozen, base, audit_data):
    views = reference.views
    combined, labels, _, _ = views.edited.catalogue(base, audit_data, device)
    data, start = views.kept.extend(combined, labels, device, views.reference.verified, labels_dir=views.LABELS)
    local = residual.local
    boundary = len(data['rows']) - local.previous.oracle.read(views.LABELS / 'SUMMARY.json')['new_views']
    sampler = views.MoreViews(views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    # Advance the original sampler and its RNG through the first 120 steps before taking the new suffix.
    base_step = read(START / 'RESULTS.json')['protocol']['reader_step']
    first = frozen['step'] + base_step
    all_batches = local.previous.prior.batches_from(sampler, first, checkpoint['step'] + args.steps, args.batch)
    batches = all_batches[checkpoint['step']:]
    prefix_hash = hashlib.sha256(json.dumps(all_batches[:checkpoint['step']]).encode()).hexdigest()
    assert prefix_hash == read(START / 'RESULTS.json')['protocol']['schedule_sha256']
    protocol = {'initial_step': checkpoint['step'], 'continued_steps': args.steps, 'batch': args.batch,
                'offset_loss_weight': MATCH_WEIGHT, 'offset_temperature': TEMPERATURE,
                'schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest(),
                'trainable_params': {k: sum(p.numel() for p in v.parameters() if p.requires_grad) for k, v in readers.items()}}
    print(json.dumps(protocol), flush=True)
    history = train(model, readers, residual.Targets(labels), data, batches, checkpoint, output, device)
    report = {'protocol': protocol, 'history': history}
    (output / 'TRAINING.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report


def evaluate_and_save(model, readers, base, device, output, report, start_time, reuse_scores):
    validation, matched, landmarks = reference.eval_bank(base, device)
    rivals = {row['index']: row['rival'] for row in landmarks}
    local = residual.local
    records = {tag: read(local.RECORDED / f'{tag.upper()}_ROWS.json')['fixed_shortlist']['initial'] for tag in ('full', 'jitter')}
    mapping = dict(zip(matched['full'], matched['jitter']))
    records['jitter_matched_candidates'] = [dict(row, index=mapping[row['index']]) for row in records['full'] if row['index'] in mapping]
    initial = sparse.Reader(False).to(device).eval()
    initial.load_state_dict(torch.load(sparse.OUT / 'kept120' / 'CHECKPOINT.pt', map_location='cpu', weights_only=True)['heads']['pose_read'])
    for reader in readers.values():
        reader.eval()
    if reuse_scores and all((output / f'{name.upper()}_ROWS.json').exists() for name in records):
        ranked = {name: read(output / f'{name.upper()}_ROWS.json') for name in records}
        result = {'evaluation': {name: sparse.summarize(rows, rivals) for name, rows in ranked.items()},
                  'matched_length_ranking': residual.consistency.fixed_pair_metrics(ranked['full'], ranked['jitter_matched_candidates'], mapping)}
    else:
        result = residual.audit.heldout(model, {'initial_reader': initial, **readers}, validation, records, mapping, rivals, device, output)
    top1 = {group: {k: stats[k]['raw_top1'] for k in readers} for group, stats in result['evaluation'].items()}
    assert top1['full']['start120'] == 246 and top1['jitter']['start120'] == 239
    print(json.dumps({'top1': top1}), flush=True)
    geometry = geometry_probe(model, readers, validation, read(START / 'FULL_ROWS.json'), device, output)
    print(json.dumps({'geometry': geometry}), flush=True)
    report.update(result, top1=top1, geometry=geometry, seconds_this_invocation=round(time.monotonic() - start_time, 1))
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', default='match_supervision240')
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--eval-only', action='store_true')
    parser.set_defaults(batch=64)
    run(parser.parse_args())
