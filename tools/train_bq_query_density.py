"""Learn where to read native BQ features from the query alone."""

import argparse
import copy
import hashlib
import json
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_sparse_readout as sparse
from train_bq_point_match_and_bound_warp import similarity_points


local, original, trial, reference = sparse.local, sparse.original, sparse.trial, sparse.reference
OUT = local.OUT.parent / 'bq_query_density'
ARMS = ('regular_read', 'density_read')
GRID = 8
WIDTH = 24
ALL_LEVELS = (1, 2, 0, 3)


def reading_frame(image):
    height, width = image.shape[-2:]
    grid = original.base.unit_grid(height, width, len(image), image.device)
    ink = image[:, 0]
    support = ink > 0
    minimum = grid.masked_fill(~support[..., None], 1.).amin((1, 2))
    maximum = grid.masked_fill(~support[..., None], -1.).amax((1, 2))
    half_span = (.5 * (maximum - minimum).amax(-1) + 2 / width).clamp(4 / width, 1.)
    anchors = original.base.unit_grid(GRID, GRID, len(image), image.device)
    anchors = anchors * half_span[:, None, None, None] + ((minimum + maximum) * .5)[:, None, None]
    anchors = anchors.clamp(-1 + 1 / width, 1 - 1 / width)
    mass = ink / ink.sum((1, 2), keepdim=True).clamp_min(1)
    center = (grid * mass[..., None]).sum((1, 2))
    spread = ((grid - center[:, None, None]).square().sum(-1) * mass).sum((1, 2)).sqrt().clamp_min(4 / width)
    near_ink = F.max_pool2d(image, 3, 1, 1)
    prior = F.grid_sample(near_ink, anchors, align_corners=False)[:, 0]
    return anchors, half_span, center, spread, prior


class FeatureRead(nn.Module):
    def __init__(self, channels, stride, adaptive):
        super().__init__()
        self.project = nn.Conv2d(channels, WIDTH, 1)
        self.stride = stride
        self.proposal = None
        if adaptive:
            self.proposal = nn.Sequential(nn.Conv2d(WIDTH + 1, 16, 3, padding=1), nn.SiLU(), nn.Conv2d(16, 3, 1))
            nn.init.zeros_(self.proposal[-1].weight)
            nn.init.zeros_(self.proposal[-1].bias)

    def forward(self, level, frame, side, *, learn_positions):
        anchor, half_span, center, spread, ink = frame
        features = F.normalize(self.project(level), dim=1)
        tokens = sparse.sample_features(features, anchor[:, None], side, self.stride)[:, 0]
        points, density = anchor, (.20 + .80 * ink).log()
        if learn_positions and self.proposal is not None:
            hints = torch.cat((tokens, ink[..., None]), -1).permute(0, 3, 1, 2)
            change = self.proposal(hints).permute(0, 2, 3, 1)
            density = density + 2 * change[..., 0].tanh()
            shift_limit = 2 * half_span / GRID
            points = anchor + change[..., 1:].tanh() * shift_limit[:, None, None, None]
            points = points.clamp(-1 + 1 / side, 1 - 1 / side)
            tokens = sparse.sample_features(features, points[:, None], side, self.stride)[:, 0]
        weights = density.flatten(1).softmax(-1)
        position = ((points - center[:, None, None]) / spread[:, None, None, None]).flatten(1, 2)
        mean_shift = (points - anchor).norm(dim=-1).mean((1, 2)) * side / 2
        entropy = -(weights * weights.clamp_min(1e-8).log()).sum(-1)
        return (F.normalize(tokens.flatten(1, 2), dim=-1), position, weights), (mean_shift, entropy)


class MatchLevel(nn.Module):
    def __init__(self):
        super().__init__()
        self.relation = nn.Sequential(nn.Linear(2 * WIDTH + 5, 48), nn.LayerNorm(48), nn.SiLU(), nn.Linear(48, 16))

    def compare(self, score, descriptors, positions, density, opposite, opposite_xy, opposite_density, aligned):
        weights = (score + opposite_density.clamp_min(1e-8).log().unsqueeze(-2)).softmax(-1)
        seen = weights @ opposite
        paired_xy = weights @ opposite_xy
        if aligned:
            error = (positions - paired_xy).norm(dim=-1)
            strength = ((-2 * error.square()).exp() * density).sum(-1)
        else:
            x, y = positions.unbind(-1)
            u, v = paired_xy.unbind(-1)
            # In the reader without a pair pose, estimate rotation only for scoring.
            dot = ((x * u + y * v) * density).sum(-1)
            cross = ((u * y - v * x) * density).sum(-1)
            strength = torch.stack((dot, cross), -1).norm(dim=-1)
            c, s = dot / strength.clamp_min(1e-5), cross / strength.clamp_min(1e-5)
            rotated = torch.stack((c[..., None] * u - s[..., None] * v, s[..., None] * u + c[..., None] * v), -1)
            error = (positions - rotated).norm(dim=-1)
        radius = positions.norm(dim=-1)
        radial_error = (radius - paired_xy.norm(dim=-1)).abs()
        product = descriptors * seen
        scalars = torch.stack((product.sum(-1), error, radial_error, radius.expand_as(error), weights.amax(-1)), -1)
        evidence = self.relation(torch.cat(((descriptors - seen).abs(), product, scalars), -1))
        return torch.cat(((evidence * density[..., None]).sum(-2), strength[..., None]), -1)

    def forward(self, query, template, aligned_positions=None):
        q, qxy, qm = (x[:, None] for x in query)
        t, txy, tm = template
        aligned = aligned_positions is not None
        if aligned:
            qxy = aligned_positions
            distance2 = (qxy.unsqueeze(-2) - txy.unsqueeze(-3)).square().sum(-1)
            geometric_cost = 4 * distance2
        else:
            radial_gap = qxy.norm(dim=-1)[..., None] - txy.norm(dim=-1).unsqueeze(-2)
            geometric_cost = .6 * radial_gap.square()
        score = 8 * (q @ t.transpose(-1, -2)) - geometric_cost
        return torch.cat((self.compare(score, q, qxy, qm, t, txy, tm, aligned),
                          self.compare(score.transpose(-1, -2), t, txy, tm, q, qxy, qm, aligned)), -1)


def coordinates_in_template(positions, pose, input_center, input_spread, target_center, target_spread):
    """Move only the already-read coordinates; tokens and their densities are shared."""
    batch, count = pose.shape[:2]
    original_xy = positions * input_spread[:, None, None] + input_center[:, None]
    xy = original_xy[:, None].expand(-1, count, -1, -1).flatten(0, 1).unsqueeze(-2)
    mapped = similarity_points(pose.flatten(0, 1), xy, inverse=True).squeeze(-2).unflatten(0, (batch, count))
    return (mapped - target_center[:, :, None]) / target_spread[:, :, None, None]


class CandidateRegions(nn.Module):
    """Read each candidate's distinctive regions at the same input locations."""

    def __init__(self):
        super().__init__()
        self.readout = nn.Sequential(nn.Linear(3 * (WIDTH + 1), 32), nn.SiLU(), nn.Linear(32, 16))

    @staticmethod
    def weights(query, aligned, pose, rasters):
        _, points, density = query
        _, q_center, q_extent, t_center, t_extent = pose
        image_ink, template_ink = rasters
        batch, count = aligned.shape[:2]
        native = points * q_extent[:, None, None] + q_center[:, None]
        template = aligned * t_extent[:, :, None, None] + t_center[:, :, None]
        q, q_near = F.grid_sample(image_ink, native[:, None], align_corners=False)[:, :, 0].unbind(1)
        t, t_near = F.grid_sample(template_ink.flatten(0, 1), template.flatten(0, 1).unsqueeze(1),
                                  align_corners=False)[:, :, 0].unflatten(0, (batch, count)).unbind(2)
        q, q_near, density = q[:, None], q_near[:, None], density[:, None]
        q_size, t_size = (q * density).sum(-1), (t * density).sum(-1)
        overlap = (2 * (q * t * density).sum(-1)) / (q_size + t_size).clamp_min(1e-6)
        near_recall = (q * t_near * density).sum(-1) / q_size.clamp_min(1e-6)
        near_precision = (t * q_near * density).sum(-1) / t_size.clamp_min(1e-6)
        tolerance = 2 * near_recall * near_precision / (near_recall + near_precision).clamp_min(1e-6)
        votes = (14 * (.6 * overlap + .4 * tolerance)).softmax(1)[..., None]
        peer_mean = ((votes * t).sum(1, keepdim=True) - votes * t) / (1 - votes).clamp_min(1e-4)
        near_sum = (votes * t_near).sum(1, keepdim=True)
        near_shared = (near_sum.square() - (votes * t_near).square().sum(1, keepdim=True)).clamp_min(0)
        near_shared = near_shared / (1 - votes.square().sum(1, keepdim=True)).clamp_min(1e-4)
        unique = (t - peer_mean).clamp_min(0)
        evidence = torch.stack((unique * q_near * (1 - near_shared.clamp(0, 1)),
                                unique * (1 - q_near), (peer_mean - t).clamp_min(0) * q), dim=2)
        evidence = evidence * density.unsqueeze(-2)
        mass = evidence.sum(-1, keepdim=True)
        return evidence / mass.clamp_min(1e-6), mass

    def forward(self, features, evidence, mass):
        read = evidence @ features[:, None]
        return self.readout(torch.cat((read, mass), -1).flatten(2))


class Matcher(nn.Module):
    def __init__(self, adaptive, *, context=False, four_levels=False):
        super().__init__()
        self.level_indices = ALL_LEVELS if four_levels else ALL_LEVELS[:2]
        self.readers = nn.ModuleList(FeatureRead((32, 64, 96, 128)[level], (1, 2, 4, 8)[level], adaptive and i < 2)
                                     for i, level in enumerate(self.level_indices))
        self.compare = nn.ModuleList(MatchLevel() for _ in self.readers)
        self.candidate_regions = nn.ModuleList(CandidateRegions() for _ in self.readers) if context else None
        width = len(self.readers) * (34 + (16 if context else 0))
        self.score = nn.Sequential(nn.Linear(width, 48), nn.LayerNorm(48), nn.SiLU(), nn.Linear(48, 1))

    def read(self, image, levels, *, learn_positions, frame=None):
        if frame is None:
            frame = reading_frame(image)
        parts = [reader(level, frame, image.shape[-1], learn_positions=learn_positions)
                 for reader, level in zip(self.readers[:2], levels)]
        tokens, stats = zip(*parts)
        if len(self.readers) > 2:
            more = []
            for reader, level, (_, positions, density) in zip(self.readers[2:], levels[2:], tokens):
                raw_xy = positions * frame[3][:, None, None] + frame[2][:, None]
                grid = raw_xy.unflatten(1, (GRID, GRID))[:, None]
                values = sparse.sample_features(reader.project(level), grid, image.shape[-1], reader.stride)[:, 0]
                more.append((F.normalize(values.flatten(1, 2), dim=-1), positions, density))
            tokens += tuple(more)
        return tokens, torch.stack([torch.stack(part, -1) for part in stats], dim=-2)

    def rank(self, query, templates, pose_args=None, rasters=None):
        aligned = (None,) * len(self.compare)
        if pose_args is not None:
            aligned = tuple(coordinates_in_template(packet[1], *pose_args) for packet in query)
        evidence = [match(a, b, position) for match, a, b, position in zip(self.compare, query, templates, aligned)]
        if self.candidate_regions is not None:
            regions = [CandidateRegions.weights(q, positions, pose_args, rasters)
                       for q, positions in zip(query[:2], aligned[:2])]
            evidence.extend(block(q[0], *regions[i % 2])
                            for i, (block, q) in enumerate(zip(self.candidate_regions, query)))
        return self.score(torch.cat(evidence, -1)).squeeze(-1)

    def rank_cached_views(self, query, cache, ids):
        """Score cached quarter turns after reading once, with no raster angle selector."""
        views = cache[0][0].shape[1]
        templates = tuple(tuple(x[ids].flatten(1, 2) for x in level) for level in cache)
        return self.rank(query, templates).unflatten(1, (ids.shape[1], views)).amax(-1)


class Bank(sparse.Bank):
    def __init__(self, model, data, ids, *, four_levels=False, context=False):
        level_indices = ALL_LEVELS if four_levels else ALL_LEVELS[:2]
        super().__init__(model, data, ids, level_indices=level_indices)
        self.features_by_level = dict(zip(level_indices, self.levels))
        shape = self.payload.shape[:2]
        masks = self.payload[:, :, :1].flatten(0, 1)
        self.frames = tuple(x.unflatten(0, shape) for x in reading_frame(masks))
        self.ink_packets = self.ink_evidence(masks).unflatten(0, shape) if context else None

    @staticmethod
    def ink_evidence(masks):
        return torch.cat((masks, original.main.near(masks)), 1)

    def region_rasters(self, image, ids, turns):
        if self.ink_packets is None:
            return None
        return self.ink_evidence(image), self.ink_packets[ids, turns]

    def pose_args(self, pose, ids, turns, frame):
        return pose, frame[2], frame[3], self.frames[2][ids, turns], self.frames[3][ids, turns]

    def template_packets(self, head, ids, turns):
        masks = self.payload[ids, turns, :1].flatten(0, 1)
        features = tuple(self.features_by_level[level][ids, turns].flatten(0, 1) for level in head.level_indices)
        frame = tuple(x[ids, turns].flatten(0, 1) for x in self.frames)
        packets, _ = head.read(masks, features, learn_positions=False, frame=frame)
        return tuple(tuple(x.unflatten(0, ids.shape) for x in packet) for packet in packets)

    @torch.no_grad()
    def cache_packets(self, head):
        masks = self.payload[:, :, :1]
        parts = []
        for start in range(0, len(masks), 32):
            stop = start + 32
            features = tuple(self.features_by_level[level][start:stop].flatten(0, 1) for level in head.level_indices)
            frame = tuple(x[start:stop].flatten(0, 1) for x in self.frames)
            packet, _ = head.read(masks[start:stop].flatten(0, 1), features, learn_positions=False, frame=frame)
            parts.append(packet)
        return tuple(tuple(torch.cat(field).unflatten(0, masks.shape[:2]) for field in zip(*level))
                     for level in zip(*parts))


def bank_options(heads):
    return {'four_levels': any(len(head.level_indices) == 4 for head in heads.values()),
            'context': any(head.candidate_regions is not None for head in heads.values())}


def fit(model, heads, data, batches, out, device, *, pair_pose=False, lr=.0015):
    ids = sorted({j for batch in batches for _, group in batch for j in group})
    bank = Bank(model, data, ids, **bank_options(heads))
    optimizers = {name: torch.optim.AdamW(head.parameters(), lr=lr) for name, head in heads.items()}
    history = []
    for step, items in enumerate(batches, 1):
        totals = {name: np.zeros(4) for name in heads}
        for optimizer in optimizers.values():
            optimizer.zero_grad(set_to_none=True)
        for part in original.main.post.frozen.grouped_batches(data, items, 12):
            with torch.no_grad():
                image = original.previous.batch_queries(data, part, device)
                ids = bank.lookup_ids(part, device)
                frame = reading_frame(image)
                rank_pose = None
                if pair_pose:
                    state = model.encode_query(image)
                    levels = state[0]
                    turn, _, _, pose, _, _ = bank.pose(image, state, ids)
                    rank_pose = bank.pose_args(pose, ids, turn, frame)
                else:
                    levels = model.features(image)
                    curves = local.correction.raster_scores(image, bank.raster[ids])
                    turn = local.correction.raster_vote(curves)
                rasters = bank.region_rasters(image, ids, turn)
            truth = torch.zeros(len(part), dtype=torch.long, device=device)
            for name, head in heads.items():
                query, stats = head.read(image, [levels[i] for i in head.level_indices], learn_positions=True, frame=frame)
                logits = head.rank(query, bank.template_packets(head, ids, turn), rank_pose, rasters)
                loss = F.cross_entropy(logits, truth)
                fraction = len(part) / len(items)
                (loss * fraction).backward()
                totals[name] += (float(loss.detach()) * fraction, int((logits.argmax(1) == 0).sum()),
                                 float(stats[..., 0].detach().mean()) * fraction,
                                 float(stats[..., 1].detach().mean()) * fraction)
        for name, optimizer in optimizers.items():
            nn.utils.clip_grad_norm_(heads[name].parameters(), 4., error_if_nonfinite=True)
            optimizer.step()
        record = {'step': step, **{name: dict(zip(('ce', 'correct', 'shift_px', 'density_entropy'), values.tolist()))
                                  for name, values in totals.items()}}
        history.append(record)
        if step == 1 or step % 20 == 0 or step == len(batches):
            print(json.dumps(record), flush=True)
            temp = out / 'CHECKPOINT.tmp'
            torch.save({'step': step, 'heads': {k: m.state_dict() for k, m in heads.items()},
                        'optimizers': {k: v.state_dict() for k, v in optimizers.items()}}, temp)
            temp.replace(out / 'CHECKPOINT.pt')
    return history


@torch.inference_mode()
def evaluate(model, heads, data, rows, device, *, pair_pose=False):
    bank = Bank(model, data, [data['name_index'][n] for n in sorted(data['split']['val'])], **bank_options(heads))
    templates = {name: bank.cache_packets(head) for name, head in heads.items()}
    items = [(r['index'], [data['name_index'][n] for n in r['candidates']]) for r in rows]
    original_rows = {r['index']: r for r in rows}
    records, bench = [], None
    for part, image in local.evaluation_batches(data, items, device, 1):
        state = model.encode_query(image)
        ids = bank.lookup_ids(part, device)
        turn, _, _, pose, prior, baseline = bank.pose(image, state, ids, liquid=True)
        frame = reading_frame(image)
        rank_pose = bank.pose_args(pose, ids, turn, frame) if pair_pose else None
        rasters = bank.region_rasters(image, ids, turn)
        raw = {'liquid': baseline}
        stats = {}
        chosen = {name: tuple(tuple(x[ids, turn] for x in level) for level in bank_values)
                  for name, bank_values in templates.items()}
        for name, head in heads.items():
            query, stats[name] = head.read(image, [state[0][j] for j in head.level_indices], learn_positions=True, frame=frame)
            raw[name] = head.rank(query, chosen[name], rank_pose, rasters)
        final = {name: (score + prior).tolist() for name, score in raw.items()}
        raw = {name: score.tolist() for name, score in raw.items()}
        for k, (i, _) in enumerate(part):
            records.append(dict(original_rows[i], raw={name: val[k] for name, val in raw.items()},
                                evaluated={name: val[k] for name, val in final.items()},
                                read_stats={name: v[k].tolist() for name, v in stats.items()}))
        if bench is None and image.shape[-1] == 32:
            bench = (image[:1].cpu(), tuple(x[:1].cpu() for x in state[0]),
                     {name: tuple(tuple(x[:1].cpu() for x in level) for level in packet) for name, packet in chosen.items()},
                     tuple(x[:1].cpu() for x in rank_pose) if rank_pose is not None else None,
                     tuple(x[:1].cpu() for x in rasters) if rasters is not None else None)
    return records, bench


@torch.inference_mode()
def benchmark(heads, packet):
    if packet is None:
        return None
    torch.set_num_threads(4)
    image, levels, templates, pose, rasters = packet
    timings = {}
    for name, model in heads.items():
        head = copy.deepcopy(model).cpu().eval()
        duration = []
        for k in range(65):
            start = time.perf_counter()
            query, _ = head.read(image, [levels[i] for i in head.level_indices], learn_positions=True)
            head.rank(query, templates[name], pose, rasters)
            if k >= 10:
                duration.append(1000 * (time.perf_counter() - start))
        timings[name] = float(np.median(duration))
    return timings


@torch.no_grad()
def region_arms(device, start):
    common = start['heads']['density_read']
    heads = {'shared_control': Matcher(True), 'candidate_regions': Matcher(True, context=True),
             'candidate_regions_4levels': Matcher(True, context=True, four_levels=True)}
    for arm in heads.values():
        weights = {k: v for k, v in common.items() if k != 'score.0.weight'}
        missing, unexpected = arm.load_state_dict(weights, strict=False)
        assert not unexpected and all(key == 'score.0.weight' or key.startswith((
            'candidate_regions.', 'readers.2.', 'readers.3.', 'compare.2.', 'compare.3.')) for key in missing)
        first = arm.score[0].weight
        first.zero_()
        first[:, :common['score.0.weight'].shape[1]].copy_(common['score.0.weight'])
    for level, same in zip(heads['candidate_regions_4levels'].candidate_regions, heads['candidate_regions'].candidate_regions):
        level.load_state_dict(same.state_dict())
    return {name: head.to(device) for name, head in heads.items()}


def run(args):
    started = time.monotonic()
    out = OUT / args.run
    out.mkdir(parents=True, exist_ok=False)
    device, base, audit, model, _ = trial.prepare()
    src = torch.load(reference.SOURCE, weights_only=True, map_location='cpu')
    model.load_state_dict(src['model'])
    model.eval().requires_grad_(False)
    combined, annotation, _, _ = reference.views.edited.catalogue(base, audit, device)
    data, start = reference.views.kept.extend(combined, annotation, device, reference.views.reference.verified,
                                               labels_dir=reference.views.LABELS)
    boundary = len(data['rows']) - local.previous.oracle.read(reference.views.LABELS / 'SUMMARY.json')['new_views']
    sampler = reference.views.MoreViews(reference.views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    prior_step = 0
    lr = .0015
    if args.region_checkpoint:
        assert args.pair_pose, 'Candidate-region readout requires aligned coordinates'
        start_head = torch.load(args.region_checkpoint, map_location='cpu', weights_only=True)
        prior_step = start_head['step']
        heads = region_arms(device, start_head)
        lr = .0008
    else:
        heads = {name: Matcher(name == 'density_read').to(device) for name in ARMS}
        missing, unexpected = heads['density_read'].load_state_dict(heads['regular_read'].state_dict(), strict=False)
        assert missing and all('.proposal.' in key for key in missing) and not unexpected
    batches = local.previous.prior.batches_from(sampler, src['step'] + prior_step, args.steps, args.batch)
    protocol = {'source': str(reference.SOURCE), 'source_step': src['step'], 'steps': args.steps, 'batch': args.batch,
                'schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest(), 'candidates': 8,
                'grid_per_level': GRID, 'template_quadrant': 'existing raster selector used only for template comparison',
                'query_inputs': 'native image and frozen BQ features',
                'levels': {name: m.level_indices for name, m in heads.items()},
                'parameters': {name: sum(x.numel() for x in model.parameters()) for name, model in heads.items()}}
    if args.pair_pose:
        protocol['pair_pose'] = 'final BQ field fitted to one similarity per pair, applied to token coordinates only'
    if args.region_checkpoint:
        protocol.update({'reader_checkpoint': args.region_checkpoint, 'reader_start_step': prior_step, 'lr': lr,
                         'region_evidence': 'candidate-distinctive ink, absent distinctive ink, ink fitting peers',
                         'outer_levels': 'stride 1 and 8 read at the existing input positions'})
    print(json.dumps(protocol), flush=True)
    report = {'protocol': protocol, 'history': fit(model, heads, data, batches, out, device, pair_pose=args.pair_pose, lr=lr),
              'evaluation': {}}
    del combined, annotation, sampler, data
    validation, paired, landmarks = reference.eval_bank(base, device)
    rivals = {r['index']: r['rival'] for r in landmarks}
    for condition in ('full', 'jitter'):
        tables = local.previous.oracle.read(local.RECORDED / f'{condition.upper()}_ROWS.json')
        for shortlist, mode in [('fixed_shortlist', 'initial'), ('raster_shortlist', 'raster_only')]:
            key = f'{condition}_{shortlist}'
            rows, sample = evaluate(model, heads, validation, tables[shortlist][mode], device, pair_pose=args.pair_pose)
            summary = sparse.summarize(rows, rivals)
            if shortlist == 'fixed_shortlist':
                assert summary['liquid']['top1_without_graph'] == (238 if condition == 'full' else 250)
            group = {'overall': summary, 'by_resolution': {side: sparse.summarize([r for r in rows if r['side'] == side], rivals)
                                                           for side in sorted({r['side'] for r in rows})}}
            if condition == 'full':
                subset = set(paired['full'])
                group['paired'] = sparse.summarize([r for r in rows if r['index'] in subset], rivals)
            report['evaluation'][key] = group
            (out / f'{key.upper()}_ROWS.json').write_text(json.dumps(rows), encoding='utf-8')
            (out / 'PROGRESS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
            print(json.dumps({'group': key, 'overall': summary}), flush=True)
    report['cpu_read_rank_median_ms_cached_32px_8_candidates'] = benchmark(heads, sample)
    report['seconds'] = round(time.monotonic() - started, 1)
    (out / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--batch', type=int, default=64)
    parser.add_argument('--pair-pose', action='store_true')
    parser.add_argument('--region-checkpoint')
    run(parser.parse_args())
