#!/usr/bin/env python3
"""Pretrain a shared similarity crop and the template-conditioned scorer on S200."""

import copy
import json
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import topo_bq_quadrant_pixel_overlap as old
import train_bq_template_main_s200_pretrain as previous


s200, main, protocol = previous.s200, previous.main, previous.protocol
OUT = s200.ROOT / 'bq_similarity_crop_s200'
SIZE = 32
MIN_NATIVE = 16
STEPS = 400
MICROBATCH = 32
SEED = previous.SEED


def bounds(query, direction):
    """Foreground bounds in the predicted axes, before any raster resampling."""
    coords = s200.base.unit_grid(query.shape[-2], query.shape[-1], len(query), query.device)
    c, s = direction[:, None, None].unbind(-1)
    x, y = coords.unbind(-1)
    axes = torch.stack((c * x + s * y, -s * x + c * y), -1)
    ink = query[:, 0, :, :, None] > 0
    lower = axes.masked_fill(~ink, torch.inf).amin((1, 2))
    upper = axes.masked_fill(~ink, -torch.inf).amax((1, 2))
    nonempty = ink.any((1, 2))
    lower = torch.where(nonempty, lower, torch.zeros_like(lower))
    upper = torch.where(nonempty, upper, torch.zeros_like(upper))
    return lower, upper, nonempty[:, 0]


def sample(query, pose):
    a, b, x, y = pose.unbind(-1)
    affine = torch.stack((a, -b, x, b, a, y), -1).unflatten(1, (2, 3))
    grid = F.affine_grid(affine, (len(query), 1, SIZE, SIZE), align_corners=False)
    return F.grid_sample(query, grid, align_corners=False)


class Normalize(nn.Module):
    """One query-only angle, isotropic scale and translation for all candidates."""

    def __init__(self, source):
        super().__init__()
        self.stem = copy.deepcopy(source.stem)
        self.stages = copy.deepcopy(source.stages)
        self.pose = nn.Sequential(nn.Linear(4 * 4 * 128, 192), nn.SiLU(), nn.Linear(192, 5))
        nn.init.zeros_(self.pose[-1].weight)
        nn.init.zeros_(self.pose[-1].bias)
        with torch.no_grad():
            self.pose[-1].bias[0] = 1.

    def forward(self, query):
        feature = self.stem(query)
        for layer in self.stages:
            feature = layer(feature, None)
        raw = self.pose(F.adaptive_avg_pool2d(feature, (4, 4)).flatten(1)).float()
        direction = F.normalize(raw[:, :2] + raw.new_tensor((1e-5, 0.)), dim=-1, eps=1e-8)
        c, s = direction.unbind(-1)
        lower, upper, nonempty = bounds(query, direction)
        identity = torch.stack((torch.ones_like(c), torch.zeros_like(s)), -1)
        raw_lower, raw_upper, _ = bounds(query, identity)
        side = query.shape[-1]
        extent = (raw_upper - raw_lower).amax(1) * (side / 2.) + 1.
        active = nonempty & (extent >= MIN_NATIVE - 1e-4)

        span = ((upper - lower).amax(1) + 2. / side).clamp_min(2. / side)
        scale = .5 * span * (.7 * raw[:, 2].tanh()).exp()
        center = (upper + lower) * .5 + .35 * span[:, None] * raw[:, 3:].tanh()
        cx, cy = center.unbind(-1)
        pose = torch.stack((scale * c, scale * s, c * cx - s * cy, s * cx + c * cy), -1)
        neutral = pose.new_tensor((SIZE / side, 0., 0., 0.)).expand_as(pose)
        pose = torch.where(active[:, None], pose, neutral)
        crop = sample(query, pose)
        if side == SIZE:
            # Preserve the previous centered padding pixel-for-pixel at <16.
            crop = torch.where(active[:, None, None, None], crop, query)
        return crop, pose, direction, active


def lr_at(step):
    return s200.base.previous.lr_at(step, protocol.SCHEDULE_STEPS, s200.base.previous.BQ_LR, protocol.WARMUP)


def save(path, model, step, **extras):
    temp = path.with_suffix('.tmp')
    torch.save({'model': model.state_dict(), 'step': step, **extras}, temp)
    temp.replace(path)


@torch.inference_mode()
def measure_crop(model, data, indices, device, crops=None):
    model.eval()
    items = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in indices]
    total = raw = error = active_count = accepted = 0.
    telemetry = []
    for part in main.post.frozen.grouped_batches(data, items, 64):
        query = previous.batch_queries(data, part, device)
        crop, pose, direction, active = model(query)
        if not pose.isfinite().all() or not crop.isfinite().all():
            raise ValueError('Non-finite similarity crop')
        if crops is not None:
            crops[[i for i, _ in part]] = crop.half()
        ids = [ids[0] for _, ids in part]
        truth = data['target_masks'][ids].float()
        score = s200.rec.reconstruction_scores(crop, truth)[0]
        theta = query.new_tensor([float(data['rows'][i]['angle']) for i, _ in part])
        err = ((torch.atan2(direction[:, 1], direction[:, 0]).rad2deg() - theta + 180) % 360 - 180).abs()
        total += float(score.sum())
        if query.shape[-1] == SIZE:
            unchanged = query
        else:
            unchanged = sample(query, pose.new_tensor((SIZE / query.shape[-1], 0., 0., 0.)).expand_as(pose))
        raw += float(s200.rec.reconstruction_scores(unchanged, truth)[0].sum())
        error += float(err[active].sum())
        accepted += int(((err <= 15) & active).sum())
        active_count += int(active.sum())
        if crops is not None:
            telemetry.extend((index, flag, value) for (index, _), flag, value in zip(part, active.tolist(), score.tolist()))
    return {'cases': len(indices), 'resampled': int(active_count), 'below_16_or_empty_bypassed': len(indices) - int(active_count),
            'mean_dice': total / len(indices), 'center_pad_mean_dice': raw / len(indices),
            'angle_mae_resampled_deg': error / max(active_count, 1), 'angle_within15_resampled': int(accepted)}, telemetry


def fit_crop(model, data, selection, device):
    optimizer = torch.optim.AdamW(model.parameters(), lr=s200.base.previous.BQ_LR,
                                  weight_decay=s200.base.previous.BQ_WD)
    stats, best = [], -1.
    buckets = s200.quad.build_buckets(data)
    for step in range(STEPS):
        model.train()
        optimizer.zero_grad(set_to_none=True)
        optimizer.param_groups[0]['lr'] = lr_at(step)
        items = s200.quad.sample_queries(data, buckets, step)
        for part in main.post.frozen.grouped_batches(data, items, MICROBATCH):
            query = previous.batch_queries(data, part, device)
            truth = data['target_masks'][[ids[0] for _, ids in part]].float()
            theta = query.new_tensor([float(data['rows'][i]['angle']) for i, _ in part]).deg2rad()
            with torch.autocast(device_type='cuda', dtype=torch.bfloat16):
                output, _, direction, active = model(query)
            if not active.any():
                continue
            dice = s200.rec.reconstruction_scores(output, truth)[0]
            angular = 1 - (direction * torch.stack((theta.cos(), theta.sin()), dim=1)).sum(1)
            loss = ((1 - dice + .2 * angular) * active).sum() / len(items)
            if not torch.isfinite(loss):
                raise ValueError('Non-finite similarity loss')
            loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), s200.base.previous.BQ_CLIP, error_if_nonfinite=True)
        optimizer.step()
        if (step + 1) % 50 == 0:
            metrics = measure_crop(model, data, selection, device)[0]
            record = {'stage': 'crop', 'step': step + 1, **metrics}
            stats.append(record)
            if metrics['mean_dice'] > best:
                best = metrics['mean_dice']
                save(OUT / 'CROP_BEST.pt', model, step + 1, history=stats)
            save(OUT / 'CROP_LAST.pt', model, step + 1, history=stats)
            print(json.dumps(record), flush=True)
    chosen = torch.load(OUT / 'CROP_BEST.pt', map_location=device, weights_only=True)
    model.load_state_dict(chosen['model'])
    return chosen['step'], stats


@torch.inference_mode()
def score(model, crops, data, indices, device):
    model.eval()
    names = data['split']['val']
    ids = [data['name_index'][name] for name in names]
    index = {name: pos for pos, name in enumerate(names)}
    masks = data['target_masks'][ids, 0].float()
    rows = []
    array = torch.tensor(indices, device=device)
    for batch in array.split(24):
        query = crops[batch].float()
        logits, _ = model(query, masks[None].expand(len(batch), -1, -1, -1))
        if not logits.isfinite().all():
            raise ValueError('Non-finite S200 scorer output')
        subset = [data['rows'][i] for i in batch.tolist()]
        truth = torch.tensor([index[row['structure']] for row in subset], device=device)
        ranks = (logits.argsort(1, descending=True).eq(truth[:, None]).int().argmax(1) + 1).tolist()
        rows.extend({'index': i, 'structure': row['structure'], 'resolution': int(row['resolution']),
                     'angle': float(row['angle']), 'rank': rank}
                    for i, row, rank in zip(batch.tolist(), subset, ranks))
    return rows


def summarize(rows):
    return {'cases': len(rows), 'top1': sum(row['rank'] == 1 for row in rows),
            'top3': sum(row['rank'] <= 3 for row in rows)}


def fit_matcher(model, crops, data, selection, device):
    optimizer = torch.optim.AdamW(model.parameters(), lr=s200.base.previous.BQ_LR,
                                  weight_decay=s200.base.previous.BQ_WD)
    history, key = [], (-1, -1)
    for step in range(STEPS):
        model.train()
        optimizer.zero_grad(set_to_none=True)
        optimizer.param_groups[0]['lr'] = lr_at(step)
        items = protocol.sample_queries(data, step)
        total = 0.
        for start in range(0, len(items), MICROBATCH):
            part = items[start:start + MICROBATCH]
            query = crops[[i for i, _ in part]].float()
            ids = torch.tensor([ids for _, ids in part], device=device)
            candidates = data['target_masks'][ids][:, :, 0].float()
            truth = query.new_zeros(ids.shape)
            truth[:, 0] = 1.
            with torch.autocast(device_type='cuda', dtype=torch.bfloat16):
                logits, _ = model(query, candidates)
            loss = main.prior.objective(logits, truth) * (len(part) / len(items))
            if not torch.isfinite(loss):
                raise ValueError('Non-finite S200 score loss')
            loss.backward()
            total += float(loss.detach())
        torch.nn.utils.clip_grad_norm_(model.parameters(), s200.base.previous.BQ_CLIP, error_if_nonfinite=True)
        optimizer.step()
        if (step + 1) % 50 == 0:
            stats = summarize(score(model, crops, data, selection, device))
            record = {'stage': 'matching', 'step': step + 1, 'loss': total, **stats}
            history.append(record)
            rank = stats['top1'], stats['top3']
            if rank > key:
                key = rank
                save(OUT / 'MAIN_BEST.pt', model, step + 1, history=history)
            save(OUT / 'MAIN_LAST.pt', model, step + 1, history=history)
            print(json.dumps(record), flush=True)
    selected = torch.load(OUT / 'MAIN_BEST.pt', map_location=device, weights_only=True)
    model.load_state_dict(selected['model'])
    return selected['step'], history


def preflight(model, device):
    query = torch.zeros(2, 1, 32, 32, device=device)
    query[0, 0, 12:19, 13:18] = 1
    query[1, 0, 8:24, 13:18] = 1
    output, _, _, active = model(query)
    assert active.tolist() == [False, True] and output.shape == query.shape
    torch.testing.assert_close(query[0], output[0], rtol=0, atol=0)
    unit = query.new_tensor(((1., 0., 0., 0.), (0., 1., 0., 0.)))
    expected = torch.cat((query[:1], query[1:].rot90(1, (-2, -1))))
    torch.testing.assert_close(sample(query, unit), expected)


def run():
    torch.set_num_threads(1)
    main.transfer.trial.rigid.shared.configure()
    main.transfer.trial.staged.SWEEP.install_cache()
    s200.base.previous.seed_everything(SEED)
    device = torch.device('cuda')
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / 'RESULTS.json'
    if path.exists():
        raise FileExistsError(path)
    start = time.monotonic()
    data, audit = s200.load_s200(device)
    encoder = s200.rec.ReconstructionField()
    encoder.load_state_dict(torch.load(previous.FIELD, map_location='cpu', weights_only=True)['model'])
    crop = Normalize(encoder).to(device)
    preflight(crop, device)
    rng = np.random.default_rng(SEED)
    selection = [int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name], 4, replace=False)]
    reserved = set(selection)
    train = [i for name in data['split']['train'] for i in data['groups'][name]]
    heldout = [i for name in data['split']['val'] for i in data['groups'][name] if i not in reserved]
    crop_step, crop_history = fit_crop(crop, data, selection, device)
    crops = torch.empty(len(data['rows']), 1, SIZE, SIZE, device=device, dtype=torch.float16)
    print(json.dumps({'stage': 'cache_normalized', 'training_cases': len(train), 'heldout_cases': len(heldout)}), flush=True)
    crop_train, _ = measure_crop(crop, data, train, device, crops=crops)
    measure_crop(crop, data, selection, device, crops=crops)
    crop_val, details = measure_crop(crop, data, heldout, device, crops=crops)
    print(json.dumps({'stage': 'crop_heldout', 'selected_step': crop_step, **crop_val}), flush=True)
    model = main.Matcher(old.PixelOverlapMatcher().bq, initialize_from_same_outline=False).to(device)
    step, history = fit_matcher(model, crops, data, selection, device)
    predictions = score(model, crops, data, heldout, device)
    if set(row['index'] for row in predictions) != set(heldout):
        raise ValueError('S200 validation case coverage differs')
    info = {i: (flag, dice) for i, flag, dice in details}
    for row in predictions:
        row['resampled'], row['crop_dice'] = info[row['index']]
    main.transfer.trial.probe.write_csv(OUT / 'S200_HELDOUT.csv', predictions)
    report = {'stage': 'S200 pretraining only', 'manifest_sha256': audit['manifest_sha256'],
              'normalizer': 'input-only similarity, foreground bounds plus learned corrections and one 32px sample',
              'below_16': 'foreground extent before padding; keep native pixel size and centered padding',
              'crop_step': crop_step, 'matching_step': step, 'candidate_count': len(data['split']['val']),
              'crop_training': crop_train, 'crop_heldout': crop_val, 'crop_history': crop_history,
              'matching_history': history, 'heldout': summarize(predictions),
              'by_resolution': {side: summarize([r for r in predictions if r['resolution'] == side])
                                for side in (16, 24, 32, 48)},
              'same_s200_previous': json.loads((previous.OUT / 'RESULTS.json').read_text())['heldout']['all'],
              'seconds': round(time.monotonic() - start, 1)}
    path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({'stage': 'complete', 'heldout': report['heldout'], 'seconds': report['seconds']}), flush=True)


if __name__ == '__main__':
    run()
