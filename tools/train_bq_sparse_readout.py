"""Train a BQ scorer that reads native features at template-conditioned positions."""

import argparse
import copy
import hashlib
import json
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_cross_scale_matching as local
from train_bq_point_match_and_bound_warp import similarity_points


original, trial, reference = local.original, local.trial, local.reference
OUT = local.OUT.parent / 'bq_sparse_readout'
ARMS = ('pose_read', 'offset_read')
WIDTH = 24
RADII = (3., 5.)


def template_anchors(mask):
    height, width = mask.shape[-2:]
    grid = original.base.unit_grid(height, width, len(mask), mask.device)
    mass = F.avg_pool2d(mask, 4)
    moments = F.avg_pool2d(mask * grid.permute(0, 3, 1, 2), 4) / mass.clamp_min(1e-6)
    centers = original.base.unit_grid(*mass.shape[-2:], len(mask), mask.device)
    coords = torch.where(mass.permute(0, 2, 3, 1) > 0, moments.permute(0, 2, 3, 1), centers)
    foreground = mass > 0
    background = (F.max_pool2d(mass, 3, stride=1, padding=1) > 0) & ~foreground
    return coords, mass[:, 0], torch.cat((foreground, background), dim=1).float()


def fit_pose(source, target, mass):
    source, target, mass = source.flatten(1, 2), target.flatten(1, 2), mass.flatten(1, 2)
    weight = mass / mass.sum(1, keepdim=True).clamp_min(1e-6)
    center = (weight[..., None] * source).sum(1)
    mapped_center = (weight[..., None] * target).sum(1)
    x, y = (source - center[:, None]).unbind(-1)
    u, v = (target - mapped_center[:, None]).unbind(-1)
    denom = ((x.square() + y.square()) * weight).sum(1).clamp_min(1e-6)
    a = ((x * u + y * v) * weight).sum(1) / denom
    b = ((x * v - y * u) * weight).sum(1) / denom
    cx, cy = center.unbind(-1)
    shift = mapped_center - torch.stack((a * cx - b * cy, b * cx + a * cy), -1)
    return torch.cat((a[:, None], b[:, None], shift), -1)


def sample_features(feature, coords, image_side, stride):
    """Batch every candidate's small grid against its one shared feature map."""
    batch, count, height, width = coords.shape[:4]
    indices = ((coords + 1) * (image_side / 2) - .5) / stride
    grid_x = (indices[..., 0] + .5) * (2 / feature.shape[-1]) - 1
    grid_y = (indices[..., 1] + .5) * (2 / feature.shape[-2]) - 1
    normalized = torch.stack((grid_x, grid_y), dim=-1)
    grid = normalized.reshape(batch, count * height, width, 2)
    values = F.grid_sample(feature, grid, align_corners=False)
    return values.unflatten(2, (count, height)).permute(0, 2, 3, 4, 1)


class ReadLevel(nn.Module):
    def __init__(self, channels, stride, adaptive):
        super().__init__()
        self.stride = stride
        self.project = nn.Conv2d(channels, WIDTH, 1)
        self.offset = nn.Linear(2 * WIDTH + 2, 2) if adaptive else None
        if self.offset is not None:
            nn.init.zeros_(self.offset.weight)
            nn.init.zeros_(self.offset.bias)
        self.relation = nn.Sequential(nn.Linear(4 * WIDTH + 4, 48), nn.LayerNorm(48), nn.SiLU(), nn.Linear(48, 16))

    def encode(self, features):
        return F.normalize(self.project(features), dim=1)

    def forward(self, query, token, base, original_xy, anchor_mask, radius, side):
        query_map = self.encode(query)
        center = sample_features(query_map, base, side, self.stride)
        sampled, displacement = center, base.new_zeros(base.shape[:-1])
        if self.offset is not None:
            sim_center = (center * token).sum(-1, keepdim=True)
            delta = self.offset(torch.cat((center, token, original_xy), -1)).tanh()
            delta = delta / delta.norm(dim=-1, keepdim=True).clamp_min(1.)
            displacement = delta.norm(dim=-1)
            chosen = sample_features(query_map, base + radius * delta, side, self.stride)
            sim_chosen = (chosen * token).sum(-1, keepdim=True)
            weight = (5 * (sim_chosen - sim_center) - displacement[..., None]).sigmoid()
            sampled = torch.lerp(center, chosen, weight)
        return self.summarize(center, sampled, token, base, original_xy, anchor_mask), shift_mean(displacement, anchor_mask)

    def summarize(self, center, sampled, token, base, original_xy, anchor_mask):
        sim_center = (center * token).sum(-1, keepdim=True)
        valid = (base.abs() <= 1).all(-1, keepdim=True).float()
        evidence = self.relation(torch.cat((center, token, (sampled - token).abs(), sampled * token,
                                            original_xy, sim_center, valid), dim=-1))
        weighted = anchor_mask.flatten(3)
        weighted = weighted / weighted.sum(-1, keepdim=True).clamp_min(1)
        return (weighted @ evidence.flatten(2, 3)).flatten(2)


def shift_mean(displacement, anchor_mask):
    ink = anchor_mask[:, :, 0]
    return (displacement * ink).sum((-2, -1)) / ink.sum((-2, -1)).clamp_min(1)


class Reader(nn.Module):
    def __init__(self, adaptive, *, channels=(64, 96)):
        super().__init__()
        self.levels = nn.ModuleList(ReadLevel(channels, stride, adaptive)
                                    for channels, stride in zip(channels, local.STRIDES))
        self.scorer = nn.Sequential(nn.Linear(64, 48), nn.LayerNorm(48), nn.SiLU(), nn.Linear(48, 1))

    def templates(self, features, coords):
        grid = coords[:, None]
        side = 4 * coords.shape[-2]
        return tuple(sample_features(layer.encode(level), grid, side, layer.stride)[:, 0]
                     for layer, level in zip(self.levels, features))

    def forward(self, query, token, coords, mask, pose, side):
        positions = similarity_points(pose.flatten(0, 1), coords.flatten(0, 1)).unflatten(0, pose.shape[:2])
        packet = [layer(q, t, positions, coords, mask, radius * 2 / side, side)
                  for layer, q, t, radius in zip(self.levels, query, token, RADII)]
        evidence, shifts = zip(*packet)
        return self.scorer(torch.cat(evidence, -1)).squeeze(-1), torch.stack(shifts, -1) * shifts[0].new_tensor(RADII)


class Bank(local.Inputs):
    def __init__(self, model, data, ids, *, level_indices=(1, 2)):
        super().__init__(model, data, ids, level_indices=level_indices)
        self.coords, self.mass, self.anchors = [a.unflatten(0, self.payload.shape[:2]) for a in
                                                template_anchors(self.payload[:, :, :1].flatten(0, 1))]

    @torch.no_grad()
    def pose(self, query, qstate, ids, *, liquid=False):
        curves = local.correction.raster_scores(query, self.raster[ids])
        turns = local.correction.raster_vote(curves)
        tokens, detail = self.tokens[ids, turns], self.detail[ids, turns]
        if liquid:
            templates = tokens, detail, self.payload[ids, turns]
            output, c, r = self.model.compare(qstate, templates, 1.)
            baseline = self.model.score(query, qstate, output, r)
        else:
            c, r = self.model.predict_fields(qstate[1], qstate[2], tokens, detail)
            baseline = None
        coords = self.coords[ids, turns]
        points = coords.flatten(0, 1)
        warped = original.compose(c.flatten(0, 1), r.flatten(0, 1), points)
        pose = fit_pose(points, warped, self.mass[ids, turns].flatten(0, 1)).unflatten(0, ids.shape)
        mask = self.anchors[ids, turns]
        return turns, coords, mask, pose, 64 * curves.amax(-1), baseline

    def template_tokens(self, model, ids, turns, coords):
        feature = [level[ids, turns].flatten(0, 1) for level in self.levels]
        return tuple(value.unflatten(0, ids.shape) for value in model.templates(feature, coords.flatten(0, 1)))

    @torch.no_grad()
    def cache_tokens(self, model):
        result = [model.templates([x[start:start + 32].flatten(0, 1) for x in self.levels],
                                  self.coords[start:start + 32].flatten(0, 1))
                  for start in range(0, len(self.coords), 32)]
        return tuple(torch.cat(pieces).unflatten(0, self.coords.shape[:2]) for pieces in zip(*result))


def fit(model, arms, data, batches, output, device, *, motion_key='shift_px', motion_scale=1.):
    ids = sorted({j for batch in batches for _, members in batch for j in members})
    bank = Bank(model, data, ids)
    opt = {name: torch.optim.AdamW(reader.parameters(), lr=.0015) for name, reader in arms.items()}
    history = []
    for step, items in enumerate(batches, 1):
        meters = {name: np.zeros(3) for name in arms}
        for optimizer in opt.values():
            optimizer.zero_grad(set_to_none=True)
        for part in original.main.post.frozen.grouped_batches(data, items, 12):
            with torch.no_grad():
                query = original.previous.batch_queries(data, part, device)
                state = model.encode_query(query)
                ids = bank.lookup_ids(part, device)
                turns, coords, mask, pose, _, _ = bank.pose(query, state, ids)
            target = torch.zeros(len(part), dtype=torch.long, device=device)
            for name, reader in arms.items():
                tokens = bank.template_tokens(reader, ids, turns, coords)
                logits, shift = reader(state[0][1:3], tokens, coords, mask, pose, query.shape[-1])
                rank = F.cross_entropy(logits, target)
                penalty = shift.square().mean()
                loss = rank + .015 * penalty
                (loss * len(part) / len(items)).backward()
                meters[name] += (float(rank.detach()) * len(part), int((logits.argmax(1) == 0).sum()),
                                 float(shift.detach().mean()) * len(part))
        for name, optimizer in opt.items():
            nn.utils.clip_grad_norm_(arms[name].parameters(), 4., error_if_nonfinite=True)
            optimizer.step()
        row = {name: {'ce': float(v[0] / len(items)), 'correct': int(v[1]),
                       motion_key: float(motion_scale * v[2] / len(items))}
               for name, v in meters.items()}
        history.append({'step': step, **row})
        if step == 1 or step % 20 == 0 or step == len(batches):
            print(json.dumps(history[-1]), flush=True)
            tmp = output / 'CHECKPOINT.tmp'
            torch.save({'step': step, 'heads': {name: arm.state_dict() for name, arm in arms.items()},
                        'optimizers': {name: optimizer.state_dict() for name, optimizer in opt.items()}}, tmp)
            tmp.replace(output / 'CHECKPOINT.pt')
    return history


@torch.inference_mode()
def evaluate(model, arms, data, rows, device, *, level_indices=(1, 2)):
    ids = [data['name_index'][name] for name in sorted(data['split']['val'])]
    bank = Bank(model, data, ids, level_indices=level_indices)
    cached = {name: bank.cache_tokens(reader) for name, reader in arms.items()}
    items = [(r['index'], [data['name_index'][n] for n in r['candidates']]) for r in rows]
    originals = {r['index']: r for r in rows}
    output, benchmark = [], None
    for part, query in local.evaluation_batches(data, items, device, 1):
        state = model.encode_query(query)
        ids = bank.lookup_ids(part, device)
        turns, coords, mask, pose, prior, baseline = bank.pose(query, state, ids, liquid=True)
        guesses = {'liquid': baseline}
        shifts = {}
        tokens = {name: tuple(level[ids, turns] for level in maps) for name, maps in cached.items()}
        query_features = tuple(state[0][i] for i in level_indices)
        for name, reader in arms.items():
            guesses[name], shifts[name] = reader(query_features, tokens[name], coords, mask, pose, query.shape[-1])
        calibrated = {name: (score + prior).tolist() for name, score in guesses.items()}
        raw = {name: score.tolist() for name, score in guesses.items()}
        for j, (i, _) in enumerate(part):
            row = dict(originals[i], evaluated={name: values[j] for name, values in calibrated.items()},
                       raw={name: values[j] for name, values in raw.items()})
            if 'offset_read' in shifts:
                row['offset_px'] = shifts['offset_read'][j].tolist()
            output.append(row)
        if benchmark is None and query.shape[-1] == 32:
            benchmark = (tuple(x[:1].cpu() for x in query_features),
                         {name: tuple(x[:1].cpu() for x in value) for name, value in tokens.items()},
                         coords[:1].cpu(), mask[:1].cpu(), pose[:1].cpu())
    return output, benchmark


def summarize(rows, contrasts):
    existing = local.summarize(rows, contrasts)
    for name in rows[0]['raw']:
        correct, margins = 0, []
        for r in rows:
            names = r['candidates']
            values = np.asarray(r['raw'][name])
            correct += names[values.argmax()] == r['structure']
            if contrasts.get(r['index']) in names and r['structure'] in names:
                margins.append(float(values[names.index(r['structure'])] - values[names.index(contrasts[r['index']])]))
        existing[name]['raw_top1'] = correct
        existing[name]['raw_rival_wins'] = sum(x > 0 for x in margins)
        existing[name]['raw_rival_median_margin'] = float(np.median(margins)) if margins else None
    return existing


@torch.inference_mode()
def benchmark(arms, packet):
    if packet is None:
        return None
    torch.set_num_threads(4)
    query, cached, coords, mask, pose = packet
    results = {}
    for name, arm in arms.items():
        reader = copy.deepcopy(arm).cpu().eval()
        times = []
        for i in range(80):
            start = time.perf_counter()
            reader(query, cached[name], coords, mask, pose, 32)
            if i >= 15:
                times.append(1000 * (time.perf_counter() - start))
        results[name] = float(np.median(times))
    return results


def run(args):
    begin = time.monotonic()
    output = OUT / args.run
    output.mkdir(parents=True, exist_ok=False)
    device, base, audit, model, _ = trial.prepare()
    source = torch.load(reference.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(source['model'])
    model.eval().requires_grad_(False)
    combined, annotation, _, _ = reference.views.edited.catalogue(base, audit, device)
    data, start = reference.views.kept.extend(combined, annotation, device, reference.views.reference.verified,
                                               labels_dir=reference.views.LABELS)
    boundary = len(data['rows']) - local.previous.oracle.read(reference.views.LABELS / 'SUMMARY.json')['new_views']
    sampler = reference.views.MoreViews(reference.views.kept.KeptSampler(base, data, start, stop=boundary),
                                        data, start, boundary)
    batches = local.previous.prior.batches_from(sampler, source['step'], args.steps, args.batch)
    arms = dict(pose_read=Reader(False).to(device), offset_read=Reader(True).to(device))
    missing, unexpected = arms['offset_read'].load_state_dict(arms['pose_read'].state_dict(), strict=False)
    assert not unexpected and all('.offset.' in key for key in missing)
    protocol = {'steps': args.steps, 'batch': args.batch, 'candidates': len(batches[0][0][1]), 'source': str(reference.SOURCE),
                'source_step': source['step'], 'schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest(),
                'parameters': {k: sum(p.numel() for p in a.parameters()) for k, a in arms.items()},
                'offset_radii_px': RADII, 'training_score': 'native feature readout only',
                'starting_pose': 'similarity fitted to the full field at template ink anchors'}
    print(json.dumps(protocol), flush=True)
    report = {'protocol': protocol, 'training': fit(model, arms, data, batches, output, device), 'evaluation': {}}
    del data, combined, annotation, sampler
    if not args.smoke:
        data, paired, landmarks = reference.eval_bank(base, device)
        contrasts = {r['index']: r['rival'] for r in landmarks}
        for condition in ('full', 'jitter'):
            record = local.previous.oracle.read(local.RECORDED / f'{condition.upper()}_ROWS.json')
            for shortlist, old in [('fixed_shortlist', 'initial'), ('raster_shortlist', 'raster_only')]:
                key = f'{condition}_{shortlist}'
                results, packet = evaluate(model, arms, data, record[shortlist][old], device)
                summary = summarize(results, contrasts)
                if shortlist == 'fixed_shortlist':
                    assert summary['liquid']['top1_without_graph'] == (238 if condition == 'full' else 250), summary
                groups = {'overall': summary,
                          'by_resolution': {side: summarize([r for r in results if r['side'] == side], contrasts)
                                            for side in sorted({r['side'] for r in results})}}
                if condition == 'full':
                    subset = set(paired['full'])
                    groups['paired'] = summarize([r for r in results if r['index'] in subset], contrasts)
                report['evaluation'][key] = groups
                (output / f'{key.upper()}_ROWS.json').write_text(json.dumps(results), encoding='utf-8')
                (output / 'PROGRESS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
                print(json.dumps({'group': key, 'overall': summary}), flush=True)
        report['cpu_reader_median_ms_32px_8_candidates_4_threads'] = benchmark(arms, packet)
    report['seconds'] = round(time.monotonic() - begin, 1)
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--batch', type=int, default=64)
    parser.add_argument('--smoke', action='store_true')
    run(parser.parse_args())
