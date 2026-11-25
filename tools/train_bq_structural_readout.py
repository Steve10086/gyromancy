#!/usr/bin/env python3
"""Train structural ranking evidence on top of the frozen S200 geometry."""

from collections import defaultdict
import json
import math
import time
from typing import NamedTuple

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import audit_bq_controlled_shape as controlled


trial, original = controlled.trial, controlled.original
warp, correction = controlled.warp, controlled.correction
OUT = controlled.OUT / 'trained_readout'
SEED = 89751
SIDE = 16
STEPS = 400
BATCH = 256
CANDIDATES = 6


class Packet(NamedTuple):
    query: torch.Tensor
    maps: torch.Tensor
    legacy: torch.Tensor
    connector: torch.Tensor
    target: torch.Tensor

    def select(self, indices):
        return Packet(*(value[indices] for value in self))


def pool(value):
    return F.adaptive_avg_pool2d(value, (SIDE, SIDE))


def weighted_mean(value, weight):
    return (value * weight).sum((-2, -1)) / weight.sum((-2, -1)).clamp_min(.1)


class Readout(nn.Module):
    """Keep local registration evidence until the ranking head has compared it."""

    def __init__(self):
        super().__init__()
        self.reduce_query = nn.Conv2d(original.main.FEATURES_PER_LEVEL, 6, 1)
        self.evidence = nn.Sequential(nn.Conv2d(18, 24, 1), nn.SiLU(),
                                      nn.Conv2d(24, 24, 3, padding=1, groups=24), nn.SiLU(),
                                      nn.Conv2d(24, 2, 1))
        self.rank = nn.Sequential(nn.Linear(2 * (9 + 3) + 6, 32), nn.SiLU(), nn.Linear(32, 1))
        nn.init.zeros_(self.rank[-1].weight)
        nn.init.zeros_(self.rank[-1].bias)

    def forward(self, data):
        query, templates, base = data.query.float(), data.maps.float(), data.legacy.float()
        ink, near = query[:, :1], query[:, 1:2]
        rigid, liquid, rigid_near, liquid_near, agreement = templates.unbind(2)
        weight = (base / 5.).softmax(1)[..., None, None]
        peer = ((weight * liquid).sum(1, keepdim=True) - weight * liquid) / (1 - weight).clamp_min(1e-4)
        difference = liquid - peer
        query_features = self.reduce_query(query[:, 2:])[:, None].expand(-1, base.shape[1], -1, -1, -1)
        paired = torch.stack((ink.expand_as(rigid), near.expand_as(rigid), rigid, liquid, agreement,
                              (ink - rigid).abs(), (ink - liquid).abs(), difference,
                              rigid * (1 - near), ink * (1 - rigid_near),
                              liquid * (1 - near), ink * (1 - liquid_near)), 2)
        spatial = self.evidence(torch.cat((paired, query_features), 2).flatten(0, 1))
        local = spatial.unflatten(0, base.shape)
        region = difference.abs()
        observations = [F.adaptive_avg_pool2d(spatial, (3, 3)).flatten(1).unflatten(0, base.shape)]
        observations.extend(weighted_mean(local, mask[:, :, None]) for mask in
                            (region, torch.maximum(ink, rigid), torch.maximum(ink, liquid)))
        observations.extend(value[..., None] for value in (
            weighted_mean(near, rigid), weighted_mean(rigid_near, ink),
            weighted_mean(near, liquid), weighted_mean(liquid_near, ink),
            weighted_mean(agreement, region), weighted_mean(ink, difference.clamp_min(0))))
        delta = self.rank(torch.cat(observations, -1)).squeeze(-1)
        return base + delta, local[:, :, 1]


class FeatureCache:
    def __init__(self, model, masks):
        self.model = model
        self.views = trial.bank_views(model, masks)
        self.raster = correction.build_raster_bank(masks)

    @torch.no_grad()
    def extract(self, query, ids, target, connector=None):
        state = self.model.encode_query(query)
        curves = correction.raster_scores(query, self.raster if ids is None else self.raster[ids])
        phases = correction.raster_vote(curves)
        if ids is None:
            ids = torch.arange(self.raster.shape[0], device=query.device)[None].expand(len(query), -1)
        projected, residual, similarities = [], [], []
        for candidate, phase in zip(ids.split(16, dim=1), phases.split(16, dim=1)):
            views = [level[candidate, phase] for level in self.views]
            full, coarse, local = self.model.compare(state, views, 1.)
            # Sample the rigid silhouette only. The full projection still
            # supplies the original scorer and all its template features.
            masks = (views[0], views[1], views[2][:, :, :1])
            similarity, _ = warp.similarity_view(state, masks, coarse, local, output_size=(2 * SIDE, 2 * SIDE))
            projected.append(full)
            residual.append(local)
            similarities.append(similarity[:, :, 0])
        projected, residual, rigid = [torch.cat(parts, 1) for parts in (projected, residual, similarities)]
        score = self.model.score(query, state, projected, residual)
        legacy = score + warp.audit.OLD_WEIGHT * curves.amax(-1)
        liquid = projected[:, :, 0]
        qdetail = F.interpolate(state[2].float(), query.shape[-2:], mode='bilinear', align_corners=False)
        agreement = (F.normalize(qdetail, dim=1)[:, None] * F.normalize(projected[:, :, 1:], dim=2)).sum(2)
        maps = torch.stack([pool(x) for x in (rigid, liquid, original.main.near(rigid),
                                               original.main.near(liquid), agreement)], 2)
        qfeatures = self.model.feature_projection[1](state[0][1])
        q = torch.cat([pool(x) for x in (query, original.main.near(query), qfeatures)], 1)
        visible = torch.zeros_like(q[:, :1]) if connector is None else pool(connector)
        return Packet(q.half(), maps.half(), legacy, visible.half(), target)


def combine(packets):
    return Packet(*(torch.cat(fields) for fields in zip(*packets)))


def s200_training(model, data, device):
    names = sorted(data['split']['train'])
    ids = [data['name_index'][name] for name in names]
    masks = data['target_masks'][ids]
    cache = FeatureCache(model, masks)
    comparison = correction.raster_scores(masks.float(), cache.raster).amax(-1)
    comparison.fill_diagonal_(-torch.inf)
    neighbors = comparison.topk(9, dim=1).indices.cpu().numpy()
    rng = np.random.default_rng(SEED)
    records = []
    for j, name in enumerate(names):
        for i in rng.choice(data['groups'][name], 12, replace=False):
            near = [int(k) for k in rng.choice(neighbors[j], 3, replace=False)]
            other = [k for k in range(len(names)) if k != j and k not in near]
            candidates = [j, *near, *map(int, rng.choice(other, CANDIDATES - 4, replace=False))]
            records.append((int(i), candidates))
    packets = []
    for part in trial.main.post.frozen.grouped_batches(data, records, 32):
        query = original.previous.batch_queries(data, part, device)
        turns = rng.integers(0, 4, len(query))
        query = torch.stack([view.rot90(-int(k), (-2, -1)) for view, k in zip(query, turns)])
        ids = torch.tensor([candidate for _, candidate in part], device=device)
        target = F.one_hot(torch.zeros(len(ids), device=device, dtype=torch.long), CANDIDATES).float()
        packets.append(cache.extract(query, ids, target))
    return combine(packets), masks


def controlled_packets(model, templates, cases, device, distractors=None):
    names = {name: i for i, name in enumerate(sorted(templates))}
    template_pairs = np.stack([np.stack(templates[name][:2]) for name in names])
    masks = torch.tensor(template_pairs, device=device).flatten(0, 1)[:, None]
    if distractors is not None:
        masks = torch.cat((masks, distractors))
    cache = FeatureCache(model, masks)
    groups = defaultdict(list)
    for row in cases:
        groups[row.query.shape].append(row)
    packets, ordered = [], []
    rng = np.random.default_rng(SEED + 2)
    for rows in groups.values():
        for start in range(0, len(rows), 32):
            part = rows[start:start + 32]
            ordered.extend(part)
            ids = np.array([[2 * names[case.family], 2 * names[case.family] + 1] for case in part])
            if distractors is not None:
                extra = np.stack([rng.choice(len(distractors), CANDIDATES - 2, replace=False) for _ in part])
                ids = np.column_stack((ids, 2 * len(names) + extra))
            query = torch.tensor(np.stack([c.query for c in part]), device=device).float()[:, None]
            disputed = torch.tensor(np.stack([np.zeros_like(c.query) if c.common is None else
                                              (c.query & ~c.common.astype(bool)) for c in part]), device=device).float()[:, None]
            target = query.new_zeros((len(part), ids.shape[1]))
            variant = torch.tensor([c.variant for c in part], device=device)
            positive = variant[:, None] == torch.arange(2, device=device)[None]
            target[:, :2] = torch.where(variant[:, None] == 2, .5, positive.float())
            packets.append(cache.extract(query, torch.tensor(ids, device=device), target, disputed))
    return combine(packets), ordered


def s200_views(data, indices, names, device):
    positions = {name: i for i, name in enumerate(names)}
    items = [(i, [positions[data['rows'][i]['structure']]]) for i in indices]
    for q in range(4):
        for part in trial.main.post.frozen.grouped_batches(data, items, 8):
            query = original.previous.batch_queries(data, part, device).rot90(-q, (-2, -1)).contiguous()
            labels = torch.tensor([v[0] for _, v in part], device=device)
            yield query, F.one_hot(labels, len(names)).float(), q, [i for i, _ in part]


@torch.no_grad()
def cached_accuracy(readout, packet):
    n, correct, old = 0, 0, 0
    for part in torch.arange(len(packet.target), device=packet.target.device).split(16):
        batch = packet.select(part)
        actual = batch.target.argmax(-1)
        clear = batch.target.amax(-1) == 1.
        logits, _ = readout(batch)
        correct += int(((logits.argmax(-1) == actual) & clear).sum())
        old += int(((batch.legacy.argmax(-1) == actual) & clear).sum())
        n += int(clear.sum())
    return {'cases': n, 'top1': correct, 'baseline_top1': old}


def fit(readout, streams, dev):
    rng = torch.Generator(device=next(readout.parameters()).device).manual_seed(SEED + 3)
    opt = torch.optim.AdamW(readout.parameters(), lr=1.2e-3, weight_decay=.004)
    history, best = [], -1.
    for step in range(1, STEPS + 1):
        packets = [p.select(torch.randint(len(p.target), (n,), device=p.target.device, generator=rng))
                   for p, n in zip(streams, (BATCH * 3 // 4, BATCH // 8, BATCH // 8))]
        batch = combine(packets)
        logits, local = readout(batch)
        ranking = -(batch.target * logits.log_softmax(1)).sum(1).mean()
        connector = batch.connector.float()
        valid = connector.sum((1, 2, 3)) > 0
        localized = weighted_mean(local[:, :2], connector)
        local_loss = -(batch.target[:, :2] * localized.log_softmax(-1)).sum(1)
        local_loss = (local_loss * valid).sum() / valid.sum().clamp_min(1)
        drift = (logits - batch.legacy).square().mean()
        loss = ranking + .20 * local_loss + .005 * drift
        opt.param_groups[0]['lr'] = 1.2e-3 * min(1., step / 20) * (.15 + .85 * .5 * (1 + math.cos(math.pi * step / STEPS)))
        opt.zero_grad(set_to_none=True)
        loss.backward()
        nn.utils.clip_grad_norm_(readout.parameters(), 3., error_if_nonfinite=True)
        opt.step()
        if step % 50 == 0:
            metrics = {name: cached_accuracy(readout, packet) for name, packet in dev.items()}
            fraction = {name: value['top1'] / value['cases'] for name, value in metrics.items()}
            selection = .75 * fraction['s200'] + .125 * (fraction['corners'] + fraction['connections'])
            record = {'step': step, 'loss': float(loss.detach()), 'selection': selection, **metrics}
            history.append(record)
            if selection > best:
                best = selection
                torch.save({'readout': readout.state_dict(), 'step': step}, OUT / 'BEST.pt')
            print(json.dumps(record), flush=True)
    return history


@torch.no_grad()
def evaluate_s200(readout, model, data, indices, device):
    names = sorted(data['split']['val'])
    ids = [data['name_index'][name] for name in names]
    cache = FeatureCache(model, data['target_masks'][ids])
    rows = []
    for query, target, quarter, positions in s200_views(data, indices, names, device):
        packet = cache.extract(query, None, target)
        logits, _ = readout(packet)
        truth = target.argmax(1)
        def positions_of(scores):
            order = scores.argsort(1, descending=True)
            rank = (order.eq(truth[:, None]).int().argmax(1) + 1).tolist()
            return rank, [names[k] for k in order[:, 0].tolist()]

        rank, prediction = positions_of(logits)
        before, baseline = positions_of(packet.legacy)
        for i, r, p, b, old in zip(positions, rank, prediction, before, baseline):
            source = data['rows'][i]
            rows.append({'index': i, 'structure': source['structure'], 'rotation': quarter * 90,
                         'resolution': int(source['resolution']), 'rank': r, 'prediction': p,
                         'baseline_rank': b, 'baseline_prediction': old})
    return rows


@torch.no_grad()
def evaluate_control(readout, packet, cases):
    result = cached_accuracy(readout, packet)
    result['by_resolution'] = {}
    for side in controlled.RESOLUTIONS:
        indices = [i for i, case in enumerate(cases) if case.resolution == side]
        result['by_resolution'][str(side)] = cached_accuracy(readout, packet.select(indices))
    for variant in (0, 1):
        indices = [i for i, case in enumerate(cases) if case.variant == variant]
        result[f'variant_{variant}'] = cached_accuracy(readout, packet.select(indices))
    ambiguous = [i for i, case in enumerate(cases) if case.variant == 2]
    if ambiguous:
        data = packet.select(ambiguous)
        logits, _ = readout(data)
        gap = lambda value: float((value[:, 0] - value[:, 1]).abs().mean())
        result['missing'] = {'cases': len(ambiguous), 'mean_abs_margin': gap(logits),
                             'baseline_mean_abs_margin': gap(data.legacy)}
    return result


def ranking_report(rows):
    result = trial.report(rows)
    baseline = trial.report([{**row, 'rank': row['baseline_rank']} for row in rows])
    return {'readout': result, 'baseline': baseline}


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    device, data, provenance, model, original_step = trial.prepare()
    model.requires_grad_(False)
    dev, probe = trial.split_probe(data)
    s200, distractors = s200_training(model, data, device)
    frame_train = controlled.frames(seed=SEED + 10, families=32, views=2)
    connection_train = controlled.connections('train')
    corners = controlled_packets(model, *frame_train, device, distractors=distractors)[0]
    connections = controlled_packets(model, *connection_train, device, distractors=distractors)[0]
    print(json.dumps({'training_cache': {'s200': len(s200.target), 'corners': len(corners.target),
                                         'connections': len(connections.target)},
                      'seconds': round(time.monotonic() - start)}), flush=True)
    validation_ids = [data['name_index'][name] for name in sorted(data['split']['val'])]
    cache = FeatureCache(model, data['target_masks'][validation_ids])
    validation = {'s200': combine([cache.extract(q, None, t) for q, t, _, _ in
                                  s200_views(data, dev, sorted(data['split']['val']), device)]),
                  'corners': controlled_packets(model, *controlled.frames(seed=SEED + 11, families=12, views=1), device)[0],
                  'connections': controlled_packets(model, *controlled.connections('dev'), device)[0]}
    del cache
    torch.manual_seed(SEED)
    readout = Readout().to(device)
    history = fit(readout, (s200, corners, connections), validation)
    checkpoint = torch.load(OUT / 'BEST.pt', map_location=device, weights_only=True)
    readout.load_state_dict(checkpoint['readout'])
    del s200, corners, connections, validation
    result = {'manifest_sha256': provenance['manifest_sha256'], 'integrated_step': original_step,
              'readout_step': checkpoint['step'], 'steps': STEPS, 'batch': BATCH,
              'readout_parameters': sum(p.numel() for p in readout.parameters()), 'history': history}
    result['controls'] = {name: evaluate_control(readout, *controlled_packets(model, *corpus, device))
                          for name, corpus in (('corners', controlled.frames()), ('connections', controlled.connections()))}
    print(json.dumps({'held_out_controls': result['controls']}), flush=True)
    fresh = warp.audit.choose_fresh(data, set(dev) | set(probe))
    for name, indices in (('probe', probe), ('fresh', fresh)):
        rows = evaluate_s200(readout, model, data, indices, device)
        result[name] = ranking_report(rows)
        warp.audit.save_csv(OUT / f'{name.upper()}.csv', rows)
        print(json.dumps({name: result[name]}), flush=True)
    result['seconds'] = round(time.monotonic() - start, 1)
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')


if __name__ == '__main__':
    run()
