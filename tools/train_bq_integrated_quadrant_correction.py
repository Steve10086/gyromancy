#!/usr/bin/env python3
"""Recover S200 quadrant selection using cached, rotation-indexed shape evidence."""

import argparse
import json
import math
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_integrated_quadrants as trial


OUT = trial.OUT / 'quadrant_correction'
ANGLE_STEP = 5
ANGLE_COUNT = 360 // ANGLE_STEP
PER_QUARTER = ANGLE_COUNT // 4
SIDE = 16
FIT_STEPS = 350


def normalized_raster(mask):
    """Center on the ink and normalize isotropic scale before comparison."""
    height, width = mask.shape[-2:]
    x = (torch.arange(width, dtype=mask.dtype, device=mask.device) + .5) * (2. / width) - 1
    y = (torch.arange(height, dtype=mask.dtype, device=mask.device) + .5) * (2. / height) - 1
    mass = mask[:, 0].sum((1, 2)).clamp_min(1.)
    marginal_x, marginal_y = mask[:, 0].sum(1), mask[:, 0].sum(2)
    cx, cy = (marginal_x * x).sum(1) / mass, (marginal_y * y).sum(1) / mass
    vx = (marginal_x * (x - cx[:, None]).square()).sum(1) / mass
    vy = (marginal_y * (y - cy[:, None]).square()).sum(1) / mass
    radius = (vx + vy).clamp_min(.002).sqrt() / .45
    zero = torch.zeros_like(cx)
    theta = torch.stack((radius, zero, cx, zero, radius, cy), 1).reshape(-1, 2, 3)
    grid = F.affine_grid(theta, (len(mask), 1, 2 * SIDE, 2 * SIDE), align_corners=False)
    raster = F.grid_sample(mask, grid, align_corners=False)
    return raster


def descriptor(raster):
    small = F.avg_pool2d(raster, 2)
    near = F.avg_pool2d(small, 3, stride=1, padding=1).flatten(1)
    broad = F.avg_pool2d(small, 5, stride=1, padding=2).flatten(1)
    return torch.cat((.8 * F.normalize(near, dim=1), .6 * F.normalize(broad, dim=1)), dim=1)


@torch.no_grad()
def build_raster_bank(masks):
    canonical = normalized_raster(masks.float())
    angles = torch.arange(PER_QUARTER, device=masks.device).float() * math.radians(ANGLE_STEP)
    c, s = angles.cos(), angles.sin()
    zero = torch.zeros_like(c)
    theta = torch.stack((c, s, zero, -s, c, zero), -1).reshape(-1, 2, 3)
    grid = F.affine_grid(theta, (PER_QUARTER, 1, 2 * SIDE, 2 * SIDE), align_corners=False)
    bank = []
    for group in canonical.split(40):
        count = len(group)
        rotated = F.grid_sample(group.repeat_interleave(PER_QUARTER, dim=0),
                                grid.repeat(count, 1, 1, 1), align_corners=False)
        bank.append(descriptor(rotated).unflatten(0, (count, PER_QUARTER)))
    return torch.cat(bank)


def raster_scores(query, bank):
    return descriptor_scores(descriptor(normalized_raster(query.float())), bank)


def descriptor_scores(tokens, bank):
    q = tokens.reshape(-1, 2, SIDE, SIDE)
    # Dot products against quarter-turned templates equal dot products against
    # the inverse-turned query. Keep only the first quadrant in the cache.
    views = torch.stack([q.rot90(k, (-2, -1)).flatten(1) for k in range(4)], 1)
    if bank.ndim == 4:
        return (views[:, None] @ bank.transpose(-1, -2)).flatten(-2)
    scores = (views @ bank.flatten(0, 1).T).unflatten(-1, bank.shape[:2])
    return scores.transpose(1, 2).flatten(-2)


def raster_vote(scores):
    return scores.argmax(-1) // PER_QUARTER


def interpolated_vote(scores, bias):
    peak = scores.argmax(-1, keepdim=True)
    earlier = scores.gather(-1, (peak - 1) % ANGLE_COUNT)
    center = scores.gather(-1, peak)
    later = scores.gather(-1, (peak + 1) % ANGLE_COUNT)
    offset = ((later - earlier) / (2 * (2 * center - earlier - later).clamp_min(1e-6))).clamp(-.5, .5)
    return (((peak + offset).squeeze(-1) * ANGLE_STEP + bias) % 360 / 90).long()


def annotate(rows, orders):
    for row in rows:
        quarter = row['rotation'] // 90
        row['quarter_correct'] = (row['positive_phase'] - quarter) % (4 // orders[row['structure']]) == 0
    return rows


def report(rows):
    result = trial.report(rows)
    groups = [(result['all'], rows)]
    groups.extend((result['by_quadrant'][str(90 * q)], [r for r in rows if r['rotation'] == 90 * q])
                  for q in range(4))
    for stats, group in groups:
        correct = [r for r in group if r['quarter_correct']]
        incorrect = [r for r in group if not r['quarter_correct']]
        stats['equivalent_quarter_correct'] = len(correct)
        stats['literal_quarter_correct'] = sum(r['positive_phase'] * 90 == r['rotation'] for r in group)
        stats['matching_if_quarter_correct'] = trial.summarize(correct)
        stats['matching_if_quarter_wrong'] = trial.summarize(incorrect)
    return result


def validation_bank(data, bank):
    return bank[[data['name_index'][name] for name in sorted(data['split']['val'])]]


def run_raster():
    OUT.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    device, data, audit, model, _ = trial.prepare()
    _, probe = trial.split_probe(data)
    orders = trial.original.Labels(data, audit, device).orders.tolist()
    labels = {name: orders[i] for name, i in data['name_index'].items()}
    bank = validation_bank(data, build_raster_bank(data['target_masks']))

    def choose(query, state):
        evidence = raster_scores(query, bank)
        return raster_vote(evidence), evidence

    rows = annotate(trial.evaluate(model, None, data, probe, device, choose=choose), labels)
    trial.main.transfer.trial.probe.write_csv(OUT / 'RASTER.csv', rows)
    result = {'manifest_sha256': audit['manifest_sha256'], 'angle_step': ANGLE_STEP,
              'evaluation': report(rows), 'seconds': round(time.monotonic() - start, 1)}
    (OUT / 'RASTER.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({'all': result['evaluation']['all'], 'seconds': result['seconds']}), flush=True)


@torch.inference_mode()
def inspect_boundary():
    OUT.mkdir(parents=True, exist_ok=True)
    device, data, _, model, _ = trial.prepare()
    dev, _ = trial.split_probe(data)
    bank = bank_tokens(model, data)
    near_boundary = [i for i in dev if min(float(data['rows'][i]['angle']),
                                           90 - float(data['rows'][i]['angle'])) < 15]
    items = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in near_boundary]
    summaries = [[], []]
    for part in trial.main.post.frozen.grouped_batches(data, items, 16):
        raw = trial.original.previous.batch_queries(data, part, device)
        names = torch.tensor([ids[0] for _, ids in part], device=device)
        later = torch.tensor([float(data['rows'][i]['angle']) >= 75 for i, _ in part], device=device)
        delta = torch.where(later, 1, -1)
        for q in range(4):
            query = raw.rot90(-q, (-2, -1)).contiguous()
            state = model.encode_query(query)
            phases = (q + torch.stack((torch.zeros_like(delta), delta), 1)) % 4
            views = [level[names[:, None], phases] for level in bank]
            projected, _, _ = model.compare(state, views, 1.)
            aligned = projected[:, :, :1].flatten(0, 1)
            target = query.repeat_interleave(2, dim=0)
            overlap = trial.original.rec.reconstruction_scores(aligned, target)[0].unflatten(0, (-1, 2))
            for j in range(2):
                summaries[j].append(overlap[later == bool(j)].cpu())
    result = {}
    for label, parts in zip(('0-15', '75-90'), summaries):
        exact, neighbor = torch.cat(parts).T
        result[label] = {'views': len(exact), 'given_dice': float(exact.mean()),
                         'neighbor_dice': float(neighbor.mean()),
                         'neighbor_improves': int((neighbor > exact).sum()),
                         'neighbor_within_0.05': int((neighbor >= exact - .05).sum())}
    (OUT / 'BOUNDARY_DEV.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({'dev_boundary': result}), flush=True)


def bank_tokens(model, data):
    return trial.bank_views(model, data['target_masks'])


class ShapeSelector(nn.Module):
    """Calibrate geometric evidence with the shared 4x4 tokens."""

    def __init__(self):
        super().__init__()
        self.tokens = trial.QuarterSelector()
        self.adapter = nn.Sequential(nn.LayerNorm(128), nn.Linear(128, 48), nn.SiLU(), nn.Linear(48, 128))
        self.angle_readout = nn.Sequential(nn.Linear(PER_QUARTER + 1, 32), nn.SiLU(), nn.Linear(32, 1))
        self.log_temperature = nn.Parameter(torch.tensor(math.log(36.)))
        self.token_weight = nn.Parameter(torch.tensor(-1.5))
        for output in (self.adapter[-1], self.angle_readout[-1]):
            nn.init.zeros_(output.weight)
            nn.init.zeros_(output.bias)

    def shared(self, tokens):
        size = tokens.detach().square().mean(-1, keepdim=True).clamp_min(1e-4).sqrt()
        return tokens + .08 * size * self.adapter(tokens).tanh()

    def score(self, query, embedded_templates, evidence):
        curve = evidence.unflatten(-1, (4, PER_QUARTER))
        peaks = curve.amax(-1, keepdim=True)
        relative = (curve - peaks) * 20
        difference = peaks.squeeze(-1) - peaks.squeeze(-1).amax(-1, keepdim=True)
        token_logits = self.tokens.score(query, embedded_templates)
        local = self.angle_readout(torch.cat((relative, peaks), -1)).squeeze(-1)
        return self.log_temperature.exp() * difference + local + self.token_weight.sigmoid() * token_logits

    def forward(self, query, templates, evidence):
        tokens = self.shared(query)
        context = self.tokens.embed(self.shared(templates))
        return self.score(tokens, context, evidence), tokens


class SharedMatcher(trial.original.Integrated):
    """Use the updated tokens in both the selector and the existing fields."""

    def __init__(self, checkpoint, selector):
        super().__init__()
        self.load_state_dict(checkpoint)
        self.selector = selector

    def template_state(self, masks):
        tokens, fine, payload = super().template_state(masks)
        return self.selector.shared(tokens), fine, payload

    def encode_query(self, query):
        levels, tokens, detail = super().encode_query(query)
        return levels, self.selector.shared(tokens), detail


@torch.inference_mode()
def training_cache(model, data, indices, raster, device):
    items = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in indices]
    record = []
    for part in trial.main.post.frozen.grouped_batches(data, items, 48):
        query = trial.original.previous.batch_queries(data, part, device)
        names = torch.tensor([ids[0] for _, ids in part], device=device)
        paired = raster[names, None]
        evidence = raster_scores(query, paired).squeeze(1)
        for q in range(4):
            view = query.rot90(-q, (-2, -1)).contiguous()
            tokens = model.encoder.tokens(model.encoder.encode(view))
            record.append((tokens.half(), names, torch.full_like(names, q), evidence.roll(PER_QUARTER * q, -1)))
    return tuple(torch.cat(column) for column in zip(*record))


@torch.no_grad()
def selector_metrics(selector, cache, targets, orders):
    tokens, names, quarters, curves = cache
    total, literal = 0, 0
    for ids in torch.arange(len(tokens), device=tokens.device).split(trial.SELECTOR_BATCH):
        selected = selector(tokens[ids].float(), targets[names[ids], None], curves[ids, None])[0][:, 0].argmax(-1)
        allowed = trial.equivalent(quarters[ids], orders[names[ids]])
        total += int(allowed.gather(1, selected[:, None]).sum())
        literal += int((selected == quarters[ids]).sum())
    return {'cases': len(tokens), 'equivalent_correct': total, 'literal_correct': literal}


def train_correction(selector, training, dev, targets, orders):
    tokens, names, quarters, curves = training
    rng = torch.Generator(device=tokens.device).manual_seed(trial.SEED + 97)
    optimizer = torch.optim.AdamW(selector.parameters(), lr=1e-3, weight_decay=1e-4)
    history, best = [], -1
    for step in range(1, FIT_STEPS + 1):
        ids = torch.randint(len(tokens), (trial.SELECTOR_BATCH,), device=tokens.device, generator=rng)
        current = tokens[ids].float()
        logits, changed = selector(current, targets[names[ids], None], curves[ids, None])
        allowed = trial.equivalent(quarters[ids], orders[names[ids]])
        classification = -logits[:, 0].log_softmax(1).masked_fill(~allowed, -torch.inf).logsumexp(1).mean()
        drift = (changed - current).square().mean() / current.square().mean().clamp_min(1e-4)
        loss = classification + 5. * drift
        optimizer.param_groups[0]['lr'] = 1e-4 + 9e-4 * min(1., step / 20) * .5 * (1 + math.cos(math.pi * step / FIT_STEPS))
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        nn.utils.clip_grad_norm_(selector.parameters(), 5., error_if_nonfinite=True)
        optimizer.step()
        if step % 50 == 0:
            metrics = selector_metrics(selector, dev, targets, orders)
            metrics.update(step=step, loss=float(loss.detach()), drift=float(drift.detach()))
            history.append(metrics)
            if metrics['equivalent_correct'] > best:
                best = metrics['equivalent_correct']
                torch.save({'model': selector.state_dict(), 'step': step}, OUT / 'HYBRID_BEST.pt')
            print(json.dumps({'stage': 'hybrid', **metrics}), flush=True)
    return history


def run_hybrid():
    OUT.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    device, data, audit, model, original_step = trial.prepare()
    dev, probe = trial.split_probe(data)
    labels = trial.original.Labels(data, audit, device)
    order = dict(zip(data['names'], labels.orders.tolist()))
    rng = np.random.default_rng(trial.SEED + 91)
    train = [int(i) for name in sorted(data['split']['train'])
             for i in rng.choice(data['groups'][name], trial.TRAIN_PER_STRUCTURE, replace=False)]
    if any(data['rows'][i]['split'] != 'train' for i in train):
        raise ValueError('Found a held-out template in selector training')
    raster = build_raster_bank(data['target_masks'])
    targets = bank_tokens(model, data)[0].clone()
    training = tuple(t.clone() for t in training_cache(model, data, train, raster, device))
    development = tuple(t.clone() for t in training_cache(model, data, dev, raster, device))
    selector = ShapeSelector().to(device)
    old = torch.load(trial.OUT / 'SELECTOR_BEST.pt', map_location=device, weights_only=True)
    selector.tokens.load_state_dict(old['model'])
    history = train_correction(selector, training, development, targets, labels.orders)
    checkpoint = torch.load(OUT / 'HYBRID_BEST.pt', map_location=device, weights_only=True)
    selector.load_state_dict(checkpoint['model'])
    selector.eval()
    updated = SharedMatcher(model.state_dict(), selector).to(device).eval()
    raster = validation_bank(data, raster)
    with torch.no_grad():
        embedded = selector.tokens.embed(selector.shared(validation_bank(data, targets)))

    def choose(query, state):
        evidence = raster_scores(query, raster)
        return selector.score(state[1], embedded, evidence).argmax(-1), evidence

    rows = annotate(trial.evaluate(updated, None, data, probe, device, choose=choose), order)
    oracle = trial.evaluate(updated, None, data, probe, device)
    trial.main.transfer.trial.probe.write_csv(OUT / 'HYBRID.csv', rows)
    trial.main.transfer.trial.probe.write_csv(OUT / 'HYBRID_GIVEN_QUADRANT.csv', oracle)
    result = {'manifest_sha256': audit['manifest_sha256'], 'angle_step': ANGLE_STEP,
              'integrated_step': original_step, 'best_selector_step': checkpoint['step'],
              'train_cases': len(train), 'train_views': len(training[0]),
              'history': history, 'evaluation': report(rows), 'given_quadrant': trial.report(oracle),
              'seconds': round(time.monotonic() - start, 1)}
    (OUT / 'HYBRID.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({'all': result['evaluation']['all'], 'given_quadrant': result['given_quadrant']['all'],
                      'seconds': result['seconds']}), flush=True)


def choose_boundary_bias(development, orders):
    _, names, phases, curves = development
    allowed = trial.equivalent(phases, orders[names])
    methods = [('grid', raster_vote(curves))]
    methods.extend((bias, interpolated_vote(curves, bias)) for bias in (0., -2.5, 2.5, -5., 5.))
    counts = [{'bias': bias, 'equivalent_correct': int(allowed.gather(1, picks[:, None]).sum())}
              for bias, picks in methods]
    return max(counts, key=lambda row: row['equivalent_correct'])['bias'], counts


@torch.inference_mode()
def cpu_selector_latency(data, dev, bias, device):
    names = sorted(data['split']['val'])
    masks = data['target_masks'][[data['name_index'][name] for name in names]].cpu()
    bank = build_raster_bank(masks)
    queries = [trial.base.get_query(data, i, device).cpu() for i in dev[::13][:24]]

    def select(query):
        scores = raster_scores(query, bank)
        return raster_vote(scores) if bias == 'grid' else interpolated_vote(scores, bias)

    for query in queries[:8]:
        select(query)
    timing = []
    for _ in range(8):
        for query in queries:
            before = time.perf_counter()
            select(query)
            timing.append(1e3 * (time.perf_counter() - before))
    return {'threads': torch.get_num_threads(), 'candidate_templates': len(bank),
            'cache_bytes': bank.numel() * bank.element_size(), 'queries': len(queries),
            'median_ms': float(np.median(timing)), 'p95_ms': float(np.percentile(timing, 95))}


def run_calibration():
    OUT.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    device, data, audit, model, original_step = trial.prepare()
    dev, probe = trial.split_probe(data)
    labels = trial.original.Labels(data, audit, device)
    order = dict(zip(data['names'], labels.orders.tolist()))
    raster = build_raster_bank(data['target_masks'])
    development = training_cache(model, data, dev, raster, device)
    bias, phase_trials = choose_boundary_bias(development, labels.orders)
    cache = validation_bank(data, raster)

    def choose(query, _):
        scores = raster_scores(query, cache)
        phase = raster_vote(scores) if bias == 'grid' else interpolated_vote(scores, bias)
        return phase, scores.amax(-1)

    weights = (0, 4, 8, 16, 32, 64)

    def sweep(logits, evidence):
        return {f'rank_{w}': logits + w * evidence for w in weights[1:]}

    development_rows = trial.evaluate(model, None, data, dev, device, choose=choose, calibrate=sweep)
    rank_trials = [{'weight': w, 'top1': sum(row['rank' if not w else f'rank_{w}'] == 1 for row in development_rows)}
                   for w in weights]
    weight = max(rank_trials, key=lambda row: row['top1'])['weight']
    print(json.dumps({'stage': 'calibrated_on_dev', 'boundary_bias': bias, 'phase_trials': phase_trials,
                      'rank_weight': weight, 'rank_trials': rank_trials}), flush=True)

    def calibrated(logits, evidence):
        return {'calibrated_rank': logits + weight * evidence}

    probe_rows = annotate(trial.evaluate(model, None, data, probe, device, choose=choose, calibrate=calibrated), order)
    selected_only = report(probe_rows)
    for row in probe_rows:
        row['uncalibrated_rank'] = row['rank']
        row['rank'] = row.pop('calibrated_rank')
    trial.main.transfer.trial.probe.write_csv(OUT / 'CALIBRATED.csv', probe_rows)
    result = {'manifest_sha256': audit['manifest_sha256'], 'integrated_step': original_step,
              'rotation_step': ANGLE_STEP, 'phase_trials': phase_trials, 'boundary_bias': bias,
              'rank_trials': rank_trials, 'rank_weight': weight, 'selection_only': selected_only,
              'evaluation': report(probe_rows), 'cpu_selector': cpu_selector_latency(data, dev, bias, device),
              'seconds': round(time.monotonic() - start, 1)}
    (OUT / 'CALIBRATED.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({'all': result['evaluation']['all'], 'selector_cpu': result['cpu_selector'],
                      'seconds': result['seconds']}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    modes = {'raster': run_raster, 'boundary': inspect_boundary, 'hybrid': run_hybrid, 'calibrate': run_calibration}
    parser.add_argument('mode', nargs='?', choices=modes, default='raster')
    modes[parser.parse_args().mode]()
