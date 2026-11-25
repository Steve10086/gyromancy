#!/usr/bin/env python3
"""S200 pretraining of shared features, two composed fields, and one scorer."""

import json
import math
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import topo_bq_sync_pretrain_corpus_symbolic as symbolic
import train_bq_edge_refiner as edge
import train_bq_template_main_s200_pretrain as previous


s200, main, protocol = previous.s200, previous.main, previous.protocol
rec, base = s200.rec, s200.base
OUT = s200.ROOT / 'bq_integrated_s200_400'
SEED = previous.SEED
STEPS = 400
MICROBATCH = 16
DETAIL = 12
GEOMETRY_STAGE = 100
GRADIENT_END = 200
RASTER_RAMP = 75


def compose(coarse, residual, points, inverse=False):
    if inverse:
        return rec.field.field_points(residual, rec.field.field_points(coarse, points, inverse=True), inverse=True)
    return rec.field.field_points(coarse, rec.field.field_points(residual, points))


def scaled_gradient(tensor, scale):
    return tensor.detach() + scale * (tensor - tensor.detach())


class Integrated(nn.Module):
    def __init__(self):
        super().__init__()
        self.encoder = rec.ReconstructionField()
        state = torch.load(previous.FIELD, map_location='cpu', weights_only=True)['model']
        self.encoder.load_state_dict(state)
        self.detail = nn.Conv2d(96, DETAIL, 1)
        self.refiner = nn.Sequential(nn.Conv2d(2 * DETAIL, 32, 3, padding=1), nn.SiLU(),
                                     nn.AdaptiveAvgPool2d((4, 4)), nn.Flatten(), nn.Linear(32 * 16, 96),
                                     nn.SiLU(), nn.Linear(96, base.COUPLINGS * 4 * base.CONTROL_POINTS))
        nn.init.zeros_(self.refiner[-1].weight)
        nn.init.zeros_(self.refiner[-1].bias)
        widths = (32, 64, 96, 128)
        self.feature_projection = nn.ModuleList(nn.Conv2d(c, main.FEATURES_PER_LEVEL, 1) for c in widths)
        self.gates = nn.ModuleList(nn.Conv2d(c, 1, 1) for c in widths)
        for gate in self.gates:
            nn.init.zeros_(gate.weight)
            nn.init.zeros_(gate.bias)
        width = main.GEOMETRY_FEATURES + 4 * 4 * main.FEATURES_PER_LEVEL + 3
        self.scorer = nn.Sequential(nn.LayerNorm(width), nn.Linear(width, 160), nn.SiLU(),
                                    nn.Linear(160, 64), nn.SiLU(), nn.Linear(64, 1))
        nn.init.zeros_(self.scorer[-1].weight)
        nn.init.zeros_(self.scorer[-1].bias)
        self.log_geom_gain = nn.Parameter(torch.tensor(math.log(10.)))

    def features(self, image):
        feature = self.encoder.stem(image)
        levels = []
        for stage in self.encoder.stages:
            feature = stage(feature, None)
            levels.append(feature)
        return levels

    def template_state(self, masks):
        levels = self.features(masks)
        fine = self.detail(levels[2])
        payload = torch.cat((masks, F.interpolate(fine, size=masks.shape[-2:], mode='bilinear', align_corners=False)), 1)
        return self.encoder.tokens(levels[-1]), fine, payload

    def encode_query(self, query):
        levels = self.features(query)
        return levels, self.encoder.tokens(levels[-1]), self.detail(levels[2])

    def pair_responses(self, query_tokens, target_tokens):
        batch = target_tokens.shape[0]
        q = query_tokens[:, None].expand_as(target_tokens).flatten(0, 1)
        t = target_tokens.flatten(0, 1)
        attended, _ = self.encoder.field_cross(q, t, t, need_weights=False)
        return attended.reshape(batch, -1, attended.shape[-2], attended.shape[-1])

    def fields_from_responses(self, query_tokens, fine, target_fine, attended, coarse_only=False):
        batch, count = attended.shape[:2]
        q = query_tokens[:, None].expand_as(attended).flatten(0, 1)
        coarse = self.encoder.field_head(torch.cat((q, attended.flatten(0, 1)), -1).flatten(1)).float()
        target = target_fine.flatten(0, 1)
        lattice = base.unit_grid(target.shape[-2], target.shape[-1], coarse.shape[0], coarse.device)
        coarse_at_detail = rec.field.field_points(coarse.detach(), lattice)
        repeated = fine[:, None].expand(-1, count, -1, -1, -1).flatten(0, 1)
        near = F.grid_sample(repeated.float(), coarse_at_detail, align_corners=False)
        raw = self.refiner(torch.cat(((near - target).abs(), near * target), 1)).float()
        local = .20 * raw.tanh()
        rotation = local.new_tensor((1., 0.)).expand(local.shape[0], -1)
        residual = torch.cat((rotation, local if not coarse_only else torch.zeros_like(local)), 1)
        return coarse.reshape(batch, -1, coarse.shape[-1]), residual.reshape(batch, -1, residual.shape[-1])

    def predict_fields(self, query_tokens, fine, target_tokens, target_fine, coarse_only=False):
        attended = self.pair_responses(query_tokens, target_tokens)
        return self.fields_from_responses(query_tokens, fine, target_fine, attended, coarse_only)

    def compare(self, query_state, template_state, scale, coarse_only=False):
        _, query_tokens, fine = query_state
        target_tokens, target_fine, payload = template_state
        batch, count = target_tokens.shape[:2]
        coarse, residual = self.predict_fields(query_tokens, fine, target_tokens, target_fine, coarse_only)
        height, width = query_state[0][0].shape[-2:]
        coords = base.unit_grid(height, width, batch * count, query_tokens.device)
        projected_coords = compose(scaled_gradient(coarse.flatten(0, 1), scale),
                                   scaled_gradient(residual.flatten(0, 1), scale), coords, inverse=True)
        projected = F.grid_sample(payload.flatten(0, 1).float(), projected_coords, align_corners=False)
        return projected.unflatten(0, (batch, count)), coarse, residual

    def score(self, query, query_state, projected, residual):
        levels, _, detail = query_state
        templates, translated = projected[:, :, 0], projected[:, :, 1:]
        geometry, coarse, masks, focus = main.spatial_evidence(query, templates)
        qdetail = F.interpolate(detail.float(), query.shape[-2:], mode='bilinear', align_corners=False)
        agreement = (F.normalize(qdetail, dim=1)[:, None] * F.normalize(translated, dim=2)).sum(2)
        alignment = torch.stack((main.masked_mean(agreement, templates), main.masked_mean(agreement, masks[1]),
                                 residual[:, :, 2:].square().mean(2)), -1)
        features = [geometry, alignment]
        state = None
        for level, readout, gate in zip(levels, self.feature_projection, self.gates):
            size = level.shape[-2:]
            update = F.adaptive_max_pool2d(focus, size) * gate(level).tanh()
            if state is not None:
                update = update + .5 * F.interpolate(state, size=size, mode='bilinear', align_corners=False)
            state = update.tanh()
            descriptors = readout(level * (1 + .25 * state)).flatten(2).transpose(1, 2)
            pooled = torch.stack([F.adaptive_avg_pool2d(mask, size).flatten(2) for mask in masks], dim=2)
            weights = pooled / pooled.sum(-1, keepdim=True).clamp_min(1e-6)
            observations = torch.bmm(weights.flatten(1, 2), descriptors).unflatten(1, (templates.shape[1], 4))
            features.append(observations.flatten(2))
        logits = self.scorer(torch.cat(features, dim=-1)).squeeze(-1)
        return logits + self.log_geom_gain.exp() * coarse

    def train_forward(self, query, bank, ids, scale):
        used, restore = torch.unique(ids, return_inverse=True)
        candidates = tuple(level[restore] for level in self.template_state(bank[used].float()))
        state = self.encode_query(query)
        projected, coarse, residual = self.compare(state, candidates, scale)
        return self.score(query, state, projected, scaled_gradient(residual, scale)), coarse, residual


def template_label_frame(templates, target):
    """Map labels on native padded masks into the scorer's resized frame."""
    masks = templates[:, 0].bool()
    coords = torch.arange(32, device=templates.device)
    foreground = torch.stack((masks.any(1), masks.any(2)), dim=1)
    low = torch.where(foreground, coords, 32).amin(-1)
    high = torch.where(foreground, coords, -1).amax(-1)
    old_size = high - low + 1
    if not (old_size > 0).all():
        raise ValueError('Empty S200 template')
    new_size = (old_size * (32. / old_size.amax(1, keepdim=True)) + .5).long().clamp(1, 32)
    padding = (32 - new_size) // 2
    t = (target + 1) * 16
    t = (t - low[:, None, None]) * (new_size / old_size)[:, None, None] + padding[:, None, None]
    return t / 16 - 1


class Labels(edge.EdgeLabels):
    def __init__(self, data, audit, device):
        super().__init__(data, audit, device)
        self.target = template_label_frame(data['templates'], self.target)
        path = s200.ROOT / 'pretrain_templates_symbolic_v1/GENERATION.json'
        metadata = json.loads(path.read_text(encoding='utf8'))['per_template']
        orders = {'C4': 4, 'r180': 2, 'D2': 2}
        self.orders = torch.tensor([orders.get(metadata.get(name, {}).get('group'), 1) for name in data['names']], device=device)

    def correspondences(self, data, items, coarse):
        t, q, valid = self.batch(items)
        ids = [ids[0] for _, ids in items]
        angles = coarse.new_tensor([float(data['rows'][i]['angle']) for i, _ in items]).deg2rad()
        candidates = angles[:, None] + coarse.new_tensor((0., math.pi / 2, math.pi, 3 * math.pi / 2))
        allowed = torch.arange(4, device=coarse.device)[None] % (4 // self.orders[ids, None]) == 0

        grid = base.unit_grid(8, 8, len(coarse), coarse.device)
        fitted = previous.partial.similarity_projection(grid, rec.field.field_points(coarse, grid))
        direction = F.normalize(fitted[:, :2], dim=-1)
        hypothesized = torch.stack((candidates.cos(), candidates.sin()), -1)
        dot = (hypothesized * direction[:, None]).sum(-1)
        chosen = dot.detach().masked_fill(~allowed, -torch.inf).argmax(1)
        angle_score = dot.gather(1, chosen[:, None]).squeeze(1)
        rotated = chosen * (-math.pi / 2)
        c, s = rotated.cos()[:, None, None], rotated.sin()[:, None, None]
        tx, ty = t.unbind(-1)
        t = torch.stack((c * tx - s * ty, s * tx + c * ty), -1)
        reference = fit_labeled_similarity(t, q, valid)
        return t, q, valid, 1 - angle_score, fitted, reference


def fit_labeled_similarity(target, query, valid):
    target = target.flatten(1, 2)
    query = query.flatten(1, 2)
    valid = valid.repeat_interleave(target.shape[1] // valid.shape[1], 1).float()
    weight = valid / valid.sum(1, keepdim=True).clamp_min(1)
    tc = (target * weight[..., None]).sum(1)
    qc = (query * weight[..., None]).sum(1)
    x, y = (target - tc[:, None]).unbind(-1)
    u, v = (query - qc[:, None]).unbind(-1)
    denom = ((x.square() + y.square()) * weight).sum(1).clamp_min(1e-6)
    a = ((x * u + y * v) * weight).sum(1) / denom
    b = ((x * v - y * u) * weight).sum(1) / denom
    cx, cy = tc.unbind(1)
    qx, qy = qc.unbind(1)
    return torch.stack((a, b, qx - a * cx + b * cy, qy - b * cx - a * cy), 1)


def edge_error(mapped, target, edge_mask, side, smooth=False):
    difference = (mapped - target) * (side / 2.)
    if smooth:
        distance = F.smooth_l1_loss(difference, torch.zeros_like(difference), beta=1., reduction='none').sum(-1)
    else:
        distance = difference.norm(dim=-1)
    return (distance.mean(-1) * edge_mask).sum(1) / edge_mask.sum(1).clamp_min(1)


def geometry_losses(labels, data, items, query, coarse, residual, raster_weight, stroke_weights=None):
    c, r = coarse[:, 0], residual[:, 0]
    t, q, valid, angular, fitted, reference = labels.correspondences(data, items, c)
    ray = F.smooth_l1_loss((fitted - reference) * (query.shape[-1] / 2.), torch.zeros_like(fitted), beta=1.)
    points = compose(c, r, t)
    if stroke_weights is None:
        matched = edge_error(points, q, valid, query.shape[-1], smooth=True).mean()
    else:
        delta = (points - q) * (query.shape[-1] / 2.)
        error = F.smooth_l1_loss(delta, torch.zeros_like(delta), beta=1., reduction='none').sum(-1)
        weights = valid[:, :, None] * stroke_weights
        matched = ((weights * error).sum((1, 2)) / weights.sum((1, 2)).clamp_min(1)).mean()
    raster = query.new_zeros(())
    if raster_weight:
        grid = compose(c, r, base.unit_grid(32, 32, len(query), query.device))
        cropped = F.grid_sample(query, grid, align_corners=False)
        original = data['target_masks'][[ids[0] for _, ids in items]].float()
        raster = 1 - rec.reconstruction_scores(cropped, original)[0].mean()
    prior = residual[:, :, 2:].square().mean()
    return torch.stack((angular.mean(), ray, matched, raster, prior))


def train_step(model, labels, data, optimizer, step, device, *, feedback=None, items=None,
               ranking_auxiliary=None, geometry_auxiliary=None):
    model.train()
    optimizer.zero_grad(set_to_none=True)
    if items is None:
        items = protocol.sample_queries(data, step)
    if feedback is not None:
        items = feedback.prepare(items)
    scale = .2 * min(1., max(0., (step - GEOMETRY_STAGE) / (GRADIENT_END - GEOMETRY_STAGE)))
    raster = .30 * min(1., max(0., (step - GEOMETRY_STAGE) / RASTER_RAMP))
    stats = np.zeros(6, dtype=np.float64)
    extra_total = 0.
    geometry_total = 0.
    for part in main.post.frozen.grouped_batches(data, items, MICROBATCH):
        query = previous.batch_queries(data, part, device)
        ids = torch.tensor([ids for _, ids in part], device=device)
        with torch.autocast(device_type='cuda', dtype=torch.bfloat16):
            logits, coarse, residual = model.train_forward(query, data['target_masks'], ids, scale)
        if feedback is not None:
            feedback.observe(part, logits.detach())
        positive = torch.zeros_like(logits, dtype=torch.float32)
        positive[:, 0] = 1.
        ranking = main.prior.objective(logits, positive)
        auxiliary = geometry_losses(labels, data, part, query, coarse, residual, raster)
        weights = auxiliary.new_tensor((.20, .15, .30, raster, .10))
        loss = ranking + (weights * auxiliary).sum()
        share = len(part) / len(items)
        if ranking_auxiliary is not None:
            extra = ranking_auxiliary(part, logits)
            loss = loss + extra
            extra_total += float(extra.detach()) * share
        if geometry_auxiliary is not None:
            extra = geometry_auxiliary(part, coarse, residual)
            loss = loss + extra
            geometry_total += float(extra.detach()) * share
        if not torch.isfinite(loss):
            raise ValueError('Non-finite loss in the integrated model')
        (loss * share).backward()
        stats += np.array([float(ranking.detach()), *auxiliary.detach().cpu().tolist()]) * share
    torch.nn.utils.clip_grad_norm_(model.parameters(), base.previous.BQ_CLIP, error_if_nonfinite=True)
    optimizer.step()
    if feedback is not None:
        feedback.commit()
    result = dict(zip(('ranking', 'angle', 'coarse_pose', 'stroke', 'pixel', 'residual'), stats.tolist()))
    if ranking_auxiliary is not None:
        result['ranking_auxiliary'] = extra_total
    if geometry_auxiliary is not None:
        result['geometry_auxiliary'] = geometry_total
    return result


@torch.inference_mode()
def evaluate(model, labels, data, indices, device, *, label=None, coarse_only=False):
    model.eval()
    names = data['split']['val']
    ids = torch.tensor([data['name_index'][name] for name in names], device=device)
    lookup = {int(i): offset for offset, i in enumerate(ids.tolist())}
    parts = [model.template_state(mask.float()) for mask in data['target_masks'][ids].split(40)]
    cached = [torch.cat(parts) for parts in zip(*parts)]
    items = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in indices]
    results = []
    for part in main.post.frozen.grouped_batches(data, items, 8):
        query = previous.batch_queries(data, part, device)
        state = model.encode_query(query)
        projected, coarse, residual = [], [], []
        for start in range(0, len(ids), 16):
            bank = [value[None, start:start + 16].expand(len(query), -1, *value.shape[1:]) for value in cached]
            values, c, r = model.compare(state, bank, 1., coarse_only=coarse_only)
            projected.append(values)
            coarse.append(c)
            residual.append(r)
        projected, coarse, residual = (torch.cat(blocks, 1) for blocks in (projected, coarse, residual))
        logits = model.score(query, state, projected, residual)
        if not logits.isfinite().all():
            raise ValueError('Non-finite integrated matching scores')
        truth = torch.tensor([lookup[ids[0]] for _, ids in part], device=device)
        batch = torch.arange(len(query), device=device)
        ranks = (logits.argsort(1, descending=True).eq(truth[:, None]).int().argmax(1) + 1)
        rival = logits.masked_fill(torch.arange(len(names), device=device)[None] == truth[:, None], -torch.inf).amax(1)
        gap = logits[batch, truth] - rival
        c, r = coarse[batch, truth], residual[batch, truth]
        t, q, valid, angle, _, _ = labels.correspondences(data, part, c)
        coarse_error = edge_error(rec.field.field_points(c, t), q, valid, query.shape[-1])
        fine_error = edge_error(compose(c, r, t), q, valid, query.shape[-1])
        values = torch.stack((ranks, gap, coarse_error, fine_error, (1 - angle).clamp(-1, 1).acos().rad2deg()), 1).tolist()
        for (i, _), (rank, margin, before, after, error) in zip(part, values):
            row = data['rows'][i]
            results.append({'index': i, 'structure': row['structure'], 'resolution': int(row['resolution']),
                            'angle': float(row['angle']), 'rank': int(rank), 'margin': margin,
                            'coarse_stroke_px': before, 'refined_stroke_px': after, 'angle_error_deg': error})
        if label and len(results) // 1600 != (len(results) - len(part)) // 1600:
            print(json.dumps({'split': label, 'cases': len(results), 'total': len(indices)}), flush=True)
    if len(results) != len(indices) or set(row['index'] for row in results) != set(indices):
        raise ValueError('Integrated scoring changed the held-out split')
    if label:
        main.transfer.trial.probe.write_csv(OUT / f'{label}.csv', results)
    return results


def metrics(rows):
    return {'cases': len(rows), 'top1': sum(r['rank'] == 1 for r in rows),
            'top3': sum(r['rank'] <= 3 for r in rows),
            **{key: float(np.mean([r[key] for r in rows])) for key in ('margin', 'coarse_stroke_px', 'refined_stroke_px', 'angle_error_deg')}}


def run():
    torch.set_num_threads(1)
    main.transfer.trial.rigid.shared.configure()
    main.transfer.trial.staged.SWEEP.install_cache()
    base.previous.seed_everything(SEED)
    device = torch.device('cuda')
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / 'RESULTS.json'
    if path.exists():
        raise FileExistsError(path)
    start = time.monotonic()
    data, audit = s200.load_s200(device)
    labels = Labels(data, audit, device)
    model = Integrated().to(device)
    rng = np.random.default_rng(SEED)
    selection = [int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name], 4, replace=False)]
    reserved = set(selection)
    heldout = [i for name in data['split']['val'] for i in data['groups'][name] if i not in reserved]
    assert (len(data['split']['train']), len(data['split']['val']), len(heldout)) == (320, 80, 11200)
    variables = list(model.encoder.parameters())
    backbone = {id(param) for param in variables}
    new = [param for param in model.parameters() if id(param) not in backbone]
    optimizer = torch.optim.AdamW([{'params': variables}, {'params': new}], lr=base.previous.BQ_LR,
                                  weight_decay=base.previous.BQ_WD)
    initial = metrics(evaluate(model, labels, data, selection, device))
    history = [{'step': 0, 'selection': initial}]
    print(json.dumps(history[0]), flush=True)
    best = (-1, -1)
    for step in range(STEPS):
        lr = base.previous.lr_at(step, protocol.SCHEDULE_STEPS, base.previous.BQ_LR, protocol.WARMUP)
        optimizer.param_groups[0]['lr'] = .15 * lr
        optimizer.param_groups[1]['lr'] = lr
        losses = train_step(model, labels, data, optimizer, step, device)
        if (step + 1) % 25:
            continue
        record = {'step': step + 1, 'losses': losses, 'seconds': round(time.monotonic() - start, 1)}
        if (step + 1) % 50 == 0:
            stats = metrics(evaluate(model, labels, data, selection, device))
            record['selection'] = stats
            history.append(record)
            key = stats['top1'], stats['top3']
            if key > best:
                best = key
                save_checkpoint(OUT / 'BEST.pt', model, optimizer, step + 1, history)
            save_checkpoint(OUT / 'LAST.pt', model, optimizer, step + 1, history)
        print(json.dumps(record), flush=True)
    chosen = torch.load(OUT / 'BEST.pt', map_location=device, weights_only=True)
    model.load_state_dict(chosen['model'])
    print(json.dumps({'trained_steps': STEPS, 'best_step': chosen['step']}), flush=True)
    rows = evaluate(model, labels, data, heldout, device, label='S200_HELDOUT')
    report = {'protocol': {'corpus': 'S200', 'manifest_sha256': audit['manifest_sha256'], 'steps': STEPS,
                           'batch': protocol.BATCH, 'train_candidates': 8, 'test_candidates': 80,
                           'coarse_initialization': str(previous.FIELD), 'pretraining_only': True,
                           'ranking_to_coordinates': 'zero until update 100 then ramp to 0.20',
                           'raster_loss': 'zero until update 100 then ramp to weight 0.30'},
              'selected_step': chosen['step'], 'history': history, 'all': metrics(rows),
              'by_family': {name: metrics([r for r in rows if r['structure'].startswith(prefix)])
                            for name, prefix in [('common_branch', 'b'), ('symbolic', 'sy')]},
              'by_angle': {f'{a}-{a + 15}': metrics([r for r in rows if a <= r['angle'] < a + 15])
                           for a in range(0, 90, 15)},
              'previous_main': json.loads((previous.OUT / 'RESULTS.json').read_text())['heldout']['all']['new_main'],
              'seconds': round(time.monotonic() - start, 1)}
    path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({'heldout': report['all'], 'seconds': report['seconds']}), flush=True)


def save_checkpoint(path, model, optimizer, step, history):
    temp = path.with_suffix('.tmp')
    torch.save({'model': model.state_dict(), 'optimizer': optimizer.state_dict(), 'step': step, 'history': history}, temp)
    temp.replace(path)


if __name__ == '__main__':
    run()
