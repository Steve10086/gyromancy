"""Supervise local read coordinates on the frozen template-anchored BQ scorer."""

import argparse
import hashlib
import json
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import audit_bq_sparse_convergence as audit
import s200_edit_warp_targets as edits
import train_bq_sparse_length_consistency as consistency
import train_bq_sparse_readout as sparse
from train_bq_point_match_and_bound_warp import similarity_points


local, original, trial, reference = sparse.local, sparse.original, sparse.trial, sparse.reference
START = consistency.OUT / 'convergence600' / 'step360' / 'CHECKPOINT.pt'
OUT = sparse.OUT / 'coordinate_residual'
MAX_SHIFT_PX = 4.
RANK_WEIGHT = .35


class NeighborhoodCorrelation(nn.Module):
    """Compare a template token to each offset around its projected query anchor."""

    side = 5

    def __init__(self):
        super().__init__()
        axis = torch.arange(self.side) - self.side // 2
        self.register_buffer('offsets', torch.cartesian_prod(axis, axis).flip(-1), persistent=False)

    def samples(self, feature, anchors, image_side, stride, *, spacing=None):
        spacing = stride if spacing is None else spacing
        offsets = self.offsets.to(anchors) * (2 * spacing / image_side)
        neighborhood = anchors[..., None, :] + offsets
        sampled = sparse.sample_features(feature, neighborhood.flatten(3, 4), image_side, stride)
        return sampled.unflatten(-2, (anchors.shape[-2], len(offsets)))

    def forward(self, feature, token, anchors, image_side, stride):
        sampled = self.samples(feature, anchors, image_side, stride)
        center = sampled[..., len(self.offsets) // 2, :]
        return center, (sampled * token[..., None, :]).sum(-1)


class ResidualReader(nn.Module):
    def __init__(self, reader, *, neighborhood=False):
        super().__init__()
        self.reader = reader.requires_grad_(False).eval()
        self.neighborhood = NeighborhoodCorrelation() if neighborhood else None
        channels = 3 * sparse.WIDTH + 2
        if self.neighborhood is not None:
            channels += self.neighborhood.side ** 2
        self.shift = nn.Sequential(nn.Conv2d(channels, 40, 3, padding=1), nn.SiLU(),
                                   nn.Conv2d(40, 24, 3, padding=1), nn.SiLU(), nn.AdaptiveAvgPool2d((4, 4)),
                                   nn.Conv2d(24, 2, 1))
        nn.init.zeros_(self.shift[-1].weight)
        nn.init.zeros_(self.shift[-1].bias)

    def templates(self, features, coords):
        return self.reader.templates(features, coords)

    def anchor_evidence(self, query, token, anchors, side):
        fine = self.reader.levels[0]
        query_map = fine.encode(query)
        if self.neighborhood is None:
            return sparse.sample_features(query_map, anchors, side, fine.stride), None
        return self.neighborhood(query_map, token[0], anchors, side, fine.stride)

    def point_evidence(self, query, token, anchors, side):
        return self.anchor_evidence(query[0], token, anchors, side)

    def position_logits(self, query, token, moved, coords, mask, side):
        regions = [layer(q, t, moved, coords, mask, radius * 2 / side, side)[0]
                   for layer, q, t, radius in zip(self.reader.levels, query, token, sparse.RADII)]
        return self.reader.scorer(torch.cat(regions, -1)).squeeze(-1)

    def predict(self, query, token, coords, mask, pose, side):
        batch, height, width = coords.shape[0], coords.shape[-3], coords.shape[-2]
        anchors = similarity_points(pose.flatten(0, 1), coords.flatten(0, 1)).reshape(batch, -1, height, width, 2)
        at_anchor, scores = self.point_evidence(query, token, anchors, side)
        correlations = () if scores is None else (scores,)
        evidence = (at_anchor, token[0], (at_anchor - token[0]).abs(), coords, *correlations)
        grid = self.shift(torch.cat(evidence, -1).flatten(0, 1).permute(0, 3, 1, 2))
        offset = F.interpolate(grid, size=coords.shape[-3:-1], mode='bilinear', align_corners=False)
        offset = offset.tanh().permute(0, 2, 3, 1).reshape(batch, -1, height, width, 2)
        offset = MAX_SHIFT_PX * offset / offset.norm(dim=-1, keepdim=True).clamp_min(1.)
        moved = anchors + offset * (2 / side)
        logits = self.position_logits(query, token, moved, coords, mask, side)
        return logits, anchors, moved, offset, scores

    def infer(self, query, token, coords, mask, pose, side):
        return self.predict(query, token, coords, mask, pose, side)[:4]

    def forward(self, query, token, coords, mask, pose, side):
        logits, _, _, offset = self.infer(query, token, coords, mask, pose, side)
        ink = mask[:, :, 0]
        shift = (offset.norm(dim=-1) * ink).sum((-2, -1)) / ink.sum((-2, -1)).clamp_min(1)
        return logits, shift[..., None]


class Targets:
    def __init__(self, annotations):
        self.canonical = annotations.target.cpu().numpy()
        self.observed = annotations.query.cpu().numpy()
        self.counts = annotations.count.cpu().numpy()

    def create(self, query, items, coords, turns):
        points = coords[:, 0].cpu().numpy()
        quarter = turns[:, 0].cpu().tolist()
        remapped = np.zeros_like(points)
        usable = np.zeros(points.shape[:-1], dtype=bool)
        near = F.max_pool2d(query, 3, 1, 1)[:, 0].cpu().numpy()
        side = query.shape[-1]
        for j, ((case, ids), turn) in enumerate(zip(items, quarter)):
            n = self.counts[ids[0]]
            if n <= 0:
                continue
            x, y = points[j].reshape(-1, 2).T
            back = ((x, y), (y, -x), (-x, -y), (-y, x))[turn]
            expected = edits.mapped_points(self.canonical[ids[0], :n], self.observed[case, :n], np.stack(back, -1))
            remapped[j] = expected.reshape(points[j].shape)
            # Supervise actual correspondence on visible strokes, including antialiased subpixel locations.
            support = edits.sample(near[j], (expected + 1) * (side / 2))
            usable[j] = ((np.abs(expected) < 1).all(-1) & (support > .6)).reshape(points.shape[1:-1])
        return torch.from_numpy(remapped).to(query), torch.from_numpy(usable).to(query.device)


def fit(model, reader, targets, data, batches, out, device):
    ids = sorted({j for group in batches for _, candidates in group for j in candidates})
    bank = sparse.Bank(model, data, ids)
    cached = bank.cache_tokens(reader)
    optimizer = torch.optim.AdamW(reader.shift.parameters(), lr=.0015)
    history = []
    for step, items in enumerate(batches, 1):
        optimizer.zero_grad(set_to_none=True)
        log = np.zeros(5)
        for part in original.main.post.frozen.grouped_batches(data, items, 16):
            with torch.no_grad():
                query = original.previous.batch_queries(data, part, device)
                state = model.encode_query(query)
                chosen = bank.lookup_ids(part, device)
                turns, coords, mask, pose, _, _ = bank.pose(query, state, chosen)
                query_target, visible = targets.create(query, part, coords, turns)
                tokens = tuple(x[chosen, turns] for x in cached)
            logits, before, after, _ = reader.infer(state[0][1:3], tokens, coords, mask, pose, query.shape[-1])
            pixel = query.shape[-1] / 2
            base_error = (before[:, 0] - query_target).norm(dim=-1) * pixel
            selected = visible & mask[:, 0, 0].bool() & (base_error <= MAX_SHIFT_PX + 1)
            difference = (after[:, 0] - query_target) * pixel
            point_loss = F.smooth_l1_loss(difference, torch.zeros_like(difference), reduction='none').sum(-1)
            geometry = (point_loss * selected).sum() / selected.sum().clamp_min(1)
            target = torch.zeros(len(part), dtype=torch.long, device=device)
            rank = F.cross_entropy(logits, target)
            fraction = len(part) / len(items)
            ((geometry + RANK_WEIGHT * rank) * fraction).backward()
            log += (float(geometry.detach()) * fraction, float(rank.detach()) * fraction, int(selected.sum()),
                    float((base_error * selected).sum()), float((difference.detach().norm(dim=-1) * selected).sum()))
        nn.utils.clip_grad_norm_(reader.shift.parameters(), 4., error_if_nonfinite=True)
        optimizer.step()
        row = {'step': step, 'geometry': float(log[0]), 'ce': float(log[1]), 'labeled_anchors': int(log[2]),
               'baseline_anchor_error_px': float(log[3] / max(1, log[2])),
               'adjusted_anchor_error_px': float(log[4] / max(1, log[2]))}
        history.append(row)
        if step == 1 or step % 20 == 0 or step == len(batches):
            print(json.dumps(row), flush=True)
            temp = out / 'CHECKPOINT.tmp'
            torch.save({'step': step, 'model': reader.state_dict(), 'optimizer': optimizer.state_dict(),
                        'reader_source': str(START), 'neighborhood': reader.neighborhood is not None}, temp)
            temp.replace(out / 'CHECKPOINT.pt')
    return history


def run(args):
    started = time.monotonic()
    out = OUT / args.run
    out.mkdir(parents=True, exist_ok=False)
    device, base, audit_data, model, _ = trial.prepare()
    frozen = torch.load(reference.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(frozen['model'])
    model.eval().requires_grad_(False)
    checkpoint = torch.load(START, map_location='cpu', weights_only=True)
    initial = sparse.Reader(False).to(device).eval()
    initial.load_state_dict(checkpoint['heads']['paired_ce'])
    reader = ResidualReader(initial, neighborhood=args.neighborhood).to(device)
    views = reference.views
    combined, labels, _, _ = views.edited.catalogue(base, audit_data, device)
    data, start = views.kept.extend(combined, labels, device, views.reference.verified, labels_dir=views.LABELS)
    boundary = len(data['rows']) - local.previous.oracle.read(views.LABELS / 'SUMMARY.json')['new_views']
    sampler = views.MoreViews(views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    batches = local.previous.prior.batches_from(sampler, frozen['step'] + checkpoint['step'], args.steps, args.batch)
    protocol = {'reader_source': str(START), 'reader_step': checkpoint['step'], 'steps': args.steps,
                'batch': args.batch, 'max_shift_px': MAX_SHIFT_PX, 'rank_weight': RANK_WEIGHT,
                'correlation_side': reader.neighborhood.side if reader.neighborhood is not None else 0,
                'trainable_params': sum(p.numel() for p in reader.shift.parameters()),
                'schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest()}
    print(json.dumps(protocol), flush=True)
    report = {'protocol': protocol, 'history': fit(model, reader, Targets(labels), data, batches, out, device)}
    del data, labels, combined, sampler
    validation, matched, landmarks = reference.eval_bank(base, device)
    rivals = {r['index']: r['rival'] for r in landmarks}
    records = {tag: local.previous.oracle.read(local.RECORDED / f'{tag.upper()}_ROWS.json')['fixed_shortlist']['initial']
               for tag in ('full', 'jitter')}
    mapping = dict(zip(matched['full'], matched['jitter']))
    records['jitter_matched_candidates'] = [dict(r, index=mapping[r['index']]) for r in records['full'] if r['index'] in mapping]
    original_reader = sparse.Reader(False).to(device).eval()
    original_reader.load_state_dict(torch.load(sparse.OUT / 'kept120' / 'CHECKPOINT.pt', map_location='cpu', weights_only=True)['heads']['pose_read'])
    validation_summary = audit.heldout(model, dict(initial_reader=original_reader, step360=initial, coordinate_residual=reader.eval()),
                                       validation, records, mapping, rivals, device, out)
    report.update(validation_summary)
    full = {r['index']: r for r in json.loads((out / 'FULL_ROWS.json').read_text())}
    clean = {r['index']: r for r in json.loads((out / 'JITTER_MATCHED_CANDIDATES_ROWS.json').read_text())}

    def correct(row, arm):
        return row['candidates'][np.argmax(row['raw'][arm])] == row['structure']

    stable = [i for i,j in mapping.items() if correct(clean[j], 'initial_reader') and correct(clean[j], 'step360')]
    report['stable_jitter_cohort'] = {'cases': len(stable), 'length_errors': {name: sum(not correct(full[i], name) for i in stable)
                                                                           for name in ('step360', 'coordinate_residual')}}
    assert report['evaluation']['full']['step360']['raw_top1'] == 238 and len(stable) == 215
    print(json.dumps({'stable_jitter_cohort': report['stable_jitter_cohort'], 'top1': {
        tag: {name: g[name]['raw_top1'] for name in ('step360', 'coordinate_residual')}
        for tag, g in report['evaluation'].items()}}), flush=True)
    report['seconds'] = round(time.monotonic() - started, 1)
    (out / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--batch', type=int, default=64)
    parser.add_argument('--neighborhood', action='store_true', help='use directional 5x5 correlation at each anchor')
    run(parser.parse_args())
