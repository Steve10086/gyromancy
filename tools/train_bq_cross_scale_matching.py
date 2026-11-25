"""Compare native-resolution local matching to BQ liquefaction on kept S200 families."""

import argparse
import copy
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_shared_query_warp as previous
from train_bq_point_match_and_bound_warp import similarity_points


original, trial, reference = previous.original, previous.trial, previous.baseline
correction = previous.graph.topology.edited.correction
OUT = previous.OUT.parent / 'bq_cross_scale_matching'
RECORDED = previous.OUT / 'matched120'
ARMS = ('same_level', 'cross_level')
STRIDES = (2, 4)
VOTE_SCALES = (.75, 1., 1.33)
VOTE_CANDIDATES = 3


def ink_at_levels(image):
    return tuple(F.max_pool2d(image, stride + 1, stride, stride // 2) for stride in STRIDES)


def feature_grid(mass, shape, stride):
    height, width = mass.shape[-2:]
    y = (torch.arange(height, device=mass.device) * stride + .5) * (2 / shape[0]) - 1
    x = (torch.arange(width, device=mass.device) * stride + .5) * (2 / shape[1]) - 1
    yy, xx = torch.meshgrid(y, x, indexing='ij')
    return torch.stack((xx, yy), -1)


def neighboring_cells(shape, device):
    height, width = shape
    y, x = torch.meshgrid(torch.arange(height, device=device), torch.arange(width, device=device), indexing='ij')
    offsets = torch.tensor(((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1),
                            (1, -1), (1, 0), (1, 1)), device=device)
    y = y.flatten()[:, None] + offsets[:, 0]
    x = x.flatten()[:, None] + offsets[:, 1]
    inside = (y >= 0) & (y < height) & (x >= 0) & (x < width)
    return y.clamp(0, height - 1) * width + x.clamp(0, width - 1), inside


def vote_for_matches(scores, source, target, source_ink, neighbors, bandwidth):
    """Filter tentative matches by locally shared displacement and residual scale."""
    values, ids = scores.topk(min(VOTE_CANDIDATES, scores.shape[-1]), dim=-1)
    matches = target.unsqueeze(-3).expand(*scores.shape, 2).gather(
        -2, ids[..., None].expand(*ids.shape, 2))
    neighbor_ids, inside = neighbors
    ink = source_ink[..., neighbor_ids] & inside
    count = ink.sum(-1).clamp_min(1)[..., None]
    source_step = source[..., neighbor_ids, :] - source[..., :, None, :]
    target_step = matches[..., neighbor_ids, :, :].unsqueeze(-3) - matches.unsqueeze(-3).unsqueeze(-2)
    source_step = source_step[..., None, None, :]
    dot = (target_step * source_step).sum(-1)
    direction_ok = dot > 0
    source2 = source_step.square().sum(-1)
    target2 = target_step.square().sum(-1)
    quality = ((values[..., neighbor_ids, :] - .25) * 8).sigmoid()
    quality = quality.masked_fill(values[..., neighbor_ids, :] <= -2., 0).unsqueeze(-2)
    scale_votes = []
    for scale in VOTE_SCALES:
        residual2 = (target2 - 2 * scale * dot + scale ** 2 * source2).clamp_min(0)
        kernel = torch.exp(-residual2 / bandwidth) * direction_ok
        supported = (kernel * quality).amax(-1)
        scale_votes.append((supported * ink[..., None]).sum(-2) / count)
    support = torch.stack(scale_votes).amax(0)
    support = torch.where(ink.any(-1)[..., None], support, 1.)
    adjusted = (values - .55 * (1 - support)).masked_fill(values <= -2., -2.)
    return adjusted.amax(-1)


class LocalMatcher(nn.Module):
    def __init__(self, cross_level, *, neighbor_vote=False):
        super().__init__()
        self.cross_level = cross_level
        self.neighbor_vote = neighbor_vote
        self.projections = nn.ModuleList(nn.Conv2d(channels, 24, 1) for channels in (64, 96))
        self.token_head = nn.Sequential(nn.Linear(6, 24), nn.SiLU(), nn.Linear(24, 8))
        self.readout = nn.Sequential(nn.Linear(4 * 11, 40), nn.SiLU(), nn.Linear(40, 1))
        nn.init.zeros_(self.readout[-1].weight)
        nn.init.zeros_(self.readout[-1].bias)

    def encode(self, levels):
        return tuple(F.normalize(projection(level).flatten(2).transpose(1, 2), dim=-1)
                     for projection, level in zip(self.projections, levels))

    def compare(self, q, t, q_xy, t_xy, q_mass, t_mass, radius, q_neighbors=None, t_neighbors=None,
                bandwidth=None):
        distance2 = (q_xy[:, None, :] - t_xy[..., None, :, :]).square().sum(-1) / radius.square()
        similarity = q[:, None] @ t.transpose(-2, -1)
        # Keep an explicit low score for cells with no nearby target ink.
        scores = similarity - .30 * distance2
        eligible = distance2 <= 1.
        if self.neighbor_vote:
            valid = eligible & q_mass[:, None, :, None] & t_mass[..., None, :]
            votes = scores.masked_fill(~valid, -2.)
            q_xy = q_xy.expand(*t_xy.shape[:2], *q_xy.shape)
            return (vote_for_matches(votes, q_xy, t_xy, q_mass[:, None], q_neighbors, bandwidth),
                    vote_for_matches(votes.transpose(-2, -1), t_xy, q_xy, t_mass, t_neighbors, bandwidth))
        into_query = scores.masked_fill(~eligible | ~t_mass[..., None, :], -2.).amax(-1)
        into_template = scores.masked_fill(~eligible | ~q_mass[:, None, :, None], -2.).amax(-2)
        return into_query, into_template

    def read(self, scores, ink, xy):
        confidence = ((scores - .25) * 8).sigmoid()
        features = torch.cat((scores[..., None], confidence[..., None],
                              ((.25 - scores) * 4).clamp(0, 1)[..., None],
                              xy, xy.square().sum(-1, keepdim=True)), -1)
        weight = ink.to(scores.dtype) / ink.sum(-1, keepdim=True).clamp_min(1)
        return torch.cat(((self.token_head(features) * weight[..., None]).sum(-2),
                          (scores * weight).sum(-1, keepdim=True),
                          (confidence * weight).sum(-1, keepdim=True),
                          ((scores < .25) * weight).sum(-1, keepdim=True)), -1)

    def score_encoded(self, query, template, query_ink, template_ink, pose, query_shape, template_shape):
        batch, count = pose.shape[:2]
        query_xy = tuple(feature_grid(mass, query_shape, stride).flatten(0, 1)
                         for mass, stride in zip(query_ink, STRIDES))
        canonical_xy = tuple(feature_grid(mass, template_shape, stride).flatten(0, 1)
                             for mass, stride in zip(template_ink, STRIDES))
        template_xy = tuple(similarity_points(pose.flatten(0, 1), xy[None, None]).flatten(1, 2)
                            .unflatten(0, (batch, count)) for xy in canonical_xy)
        query_weights = tuple(ink.flatten(1).bool() for ink in query_ink)
        template_weights = tuple(ink.flatten(2).bool() for ink in template_ink)
        comparisons = {}
        relative_scale = pose[..., :2].norm(dim=-1) * query_shape[-1] / template_shape[-1]
        # Use the same search radius for all scale combinations in a candidate pair.
        radius = ((4. + relative_scale).clamp(4.5, 7.) * (2 / query_shape[-1]))[..., None, None]
        if self.neighbor_vote:
            q_neighbors = tuple(neighboring_cells(mask.shape[-2:], pose.device) for mask in query_ink)
            t_neighbors = tuple(neighboring_cells(mask.shape[-2:], pose.device) for mask in template_ink)
        for q_level, t_level in ((0, 0), (1, 1), (0, 1), (1, 0)):
            if q_level == t_level or self.cross_level:
                vote_args = ()
                if self.neighbor_vote:
                    q_cell = STRIDES[q_level] * (2 / query_shape[-1])
                    t_cell = STRIDES[t_level] * (2 / query_shape[-1]) * relative_scale
                    bandwidth = (.5 * (q_cell ** 2 + t_cell.square()))[..., None, None, None, None]
                    vote_args = (q_neighbors[q_level], t_neighbors[t_level], bandwidth)
                comparisons[q_level, t_level] = self.compare(
                    query[q_level], template[t_level], query_xy[q_level], template_xy[t_level],
                    query_weights[q_level], template_weights[t_level], radius, *vote_args)

        evidence = []
        for level in range(len(STRIDES)):
            q_score, t_score = comparisons[level, level]
            if self.cross_level:
                q_score = torch.maximum(q_score, comparisons[level, 1 - level][0])
                t_score = torch.maximum(t_score, comparisons[1 - level, level][1])
            evidence.append(self.read(q_score, query_weights[level][:, None],
                                      query_xy[level].expand(*q_score.shape, 2)))
            evidence.append(self.read(t_score, template_weights[level], template_xy[level]))
        return self.readout(torch.cat(evidence, -1)).squeeze(-1)


class Inputs:
    def __init__(self, model, bank, template_ids, *, level_indices=(1, 2)):
        self.model = model
        self.lookup = {key: index for index, key in enumerate(template_ids)}
        masks = bank['target_masks'][template_ids].float()
        self.shape = masks.shape[-2:]
        self.tokens, self.detail, self.payload = trial.bank_views(model, masks)
        self.raster = correction.build_raster_bank(masks)
        levels, ink = [], []
        for turn in range(4):
            rotated = masks.rot90(-turn, (-2, -1))
            parts = []
            for chunk in rotated.split(40):
                features = model.features(chunk)
                parts.append(tuple(features[level] for level in level_indices))
            levels.append(tuple(torch.cat(steps) for steps in zip(*parts)))
            ink.append(ink_at_levels(rotated))
        self.levels = tuple(torch.stack(turns, 1) for turns in zip(*levels))
        self.ink = tuple(torch.stack(turns, 1) for turns in zip(*ink))

    @torch.no_grad()
    def prepare(self, image, state, ids, *, baseline=False):
        batch, count = ids.shape
        scores = correction.raster_scores(image, self.raster[ids])
        turns = correction.raster_vote(scores)
        raster = previous.graph.topology.edited.audit.OLD_WEIGHT * scores.amax(-1)
        tokens = self.tokens[ids, turns]
        attended = self.model.pair_responses(state[1], tokens)
        query_tokens = state[1].repeat_interleave(count, 0)
        coarse = self.model.encoder.field_head(torch.cat((query_tokens, attended.flatten(0, 1)), -1)
                                               .flatten(1)).float()
        lattice = original.base.unit_grid(8, 8, len(coarse), image.device)
        mapped = original.rec.field.field_points(coarse, lattice)
        pose = original.previous.partial.similarity_projection(lattice, mapped)
        payload = self.payload[ids, turns].flatten(0, 1)
        grid = original.base.unit_grid(*image.shape[-2:], len(coarse), image.device)
        projected = F.grid_sample(payload, similarity_points(pose, grid, inverse=True), align_corners=False)
        residual_shape = (batch, count, self.model.refiner[-1].out_features + 2)
        coarse_score = self.model.score(image, state, projected.unflatten(0, (batch, count)),
                                        coarse.new_zeros(residual_shape)) + raster
        raw_baseline = None
        if baseline:
            templates = (tokens, self.detail[ids, turns], payload.unflatten(0, (batch, count)))
            warped, _, residual = self.model.compare(state, templates, 1.)
            raw_baseline = self.model.score(image, state, warped, residual) + raster
        return (pose.unflatten(0, (batch, count)), turns, coarse_score, raw_baseline)

    def lookup_ids(self, part, device):
        return torch.tensor([[self.lookup[j] for j in members] for _, members in part], device=device)

    def score(self, arm, levels, query_ink, pose, ids, turns, shape, encoded=None):
        if encoded is None:
            encoded = tuple(level.unflatten(0, ids.shape) for level in arm.encode(
                [x[ids, turns].flatten(0, 1) for x in self.levels]))
        return arm.score_encoded(arm.encode(levels), encoded, query_ink,
                                 tuple(x[ids, turns] for x in self.ink), pose, shape, self.shape)

    @torch.no_grad()
    def projected_bank(self, arm):
        count = self.levels[0].shape[0]
        result = [arm.encode([x[begin:begin + 40].flatten(0, 1) for x in self.levels])
                  for begin in range(0, count, 40)]
        return tuple(torch.cat(parts).unflatten(0, (count, 4)) for parts in zip(*result))


def fit(model, arms, data, batches, output, device):
    ids = sorted({j for batch in batches for _, members in batch for j in members})
    bank = Inputs(model, data, ids)
    optimizers = {name: torch.optim.AdamW(arm.parameters(), lr=.002) for name, arm in arms.items()}
    history = []
    for step, items in enumerate(batches, 1):
        for optimizer in optimizers.values():
            optimizer.zero_grad(set_to_none=True)
        meters = {name: [0., 0] for name in ('similarity_only', *arms)}
        for part in original.main.post.frozen.grouped_batches(data, items, 12):
            query = original.previous.batch_queries(data, part, device)
            with torch.no_grad():
                state = model.encode_query(query)
                ink = ink_at_levels(query)
                choices = bank.lookup_ids(part, device)
                pose, turns, base, _ = bank.prepare(query, state, choices)
            truth = torch.zeros(len(part), dtype=torch.long, device=device)
            meters['similarity_only'][0] += float(F.cross_entropy(base, truth)) * len(part)
            meters['similarity_only'][1] += int((base.argmax(1) == 0).sum())
            for name, arm in arms.items():
                gain = bank.score(arm, state[0][1:3], ink, pose, choices, turns, query.shape[-2:])
                logits = base + gain
                loss = F.cross_entropy(logits, truth)
                (loss * (len(part) / len(items))).backward()
                meters[name][0] += float(loss.detach()) * len(part)
                meters[name][1] += int((logits.argmax(1) == 0).sum())
        for name, optimizer in optimizers.items():
            nn.utils.clip_grad_norm_(arms[name].parameters(), 4., error_if_nonfinite=True)
            optimizer.step()
        row = {'step': step, **{name: {'loss': loss / len(items), 'correct': count}
                               for name, (loss, count) in meters.items()}}
        history.append(row)
        if step == 1 or step % 20 == 0 or step == len(batches):
            print(json.dumps(row), flush=True)
            torch.save({'step': step, 'heads': {name: arm.state_dict() for name, arm in arms.items()},
                        'optimizers': {name: opt.state_dict() for name, opt in optimizers.items()},
                        'history': history}, output / 'CHECKPOINT.tmp')
            (output / 'CHECKPOINT.tmp').replace(output / 'CHECKPOINT.pt')
    return history


def evaluation_batches(data, items, device, zoom):
    if zoom == 1:
        for part in original.main.post.frozen.grouped_batches(data, items, 12):
            yield part, original.previous.batch_queries(data, part, device)
        return
    groups = defaultdict(list)
    for item in items:
        path = data['corpus'] / data['rows'][item[0]]['image_path']
        frame = original.base.load_frame(str(path))
        zoomed = original.base.native_square(frame.repeat(zoom, 0).repeat(zoom, 1))
        groups[zoomed.shape].append((item, zoomed))
    for group in groups.values():
        for start in range(0, len(group), 12):
            part, frames = zip(*group[start:start + 12])
            yield part, torch.from_numpy(np.stack(frames)[:, None]).to(device=device, dtype=torch.float32)


@torch.no_grad()
def evaluate(model, arms, data, rows, device, *, zoom=1):
    ids = [data['name_index'][n] for n in sorted(data['split']['val'])]
    bank = Inputs(model, data, ids)
    projected = {name: bank.projected_bank(arm) for name, arm in arms.items()}
    items = [(row['index'], [data['name_index'][n] for n in row['candidates']]) for row in rows]
    originals = {r['index']: r for r in rows}
    records = []
    timing_case = None
    for part, query in evaluation_batches(data, items, device, zoom):
        state = model.encode_query(query)
        choices = bank.lookup_ids(part, device)
        pose, turns, base, liquid = bank.prepare(query, state, choices, baseline=True)
        ink = ink_at_levels(query)
        chosen = {name: tuple(x[choices, turns] for x in cached) for name, cached in projected.items()}
        gains = {name: bank.score(arm, state[0][1:3], ink, pose, choices, turns, query.shape[-2:], chosen[name])
                 for name, arm in arms.items()}
        scores = {'liquid': liquid.tolist(), 'similarity_only': base.tolist(),
                  **{name: (base + gain).tolist() for name, gain in gains.items()}}
        if timing_case is None and query.shape[-1] == 32:
            timing_case = (tuple(x[:1].cpu() for x in state[0][1:3]), tuple(x[:1].cpu() for x in ink),
                           tuple(x[choices, turns][:1].cpu() for x in bank.ink), pose[:1].cpu(),
                           {name: tuple(x[:1].cpu() for x in value) for name, value in chosen.items()})
        for i, (index, _) in enumerate(part):
            row = originals[index]
            records.append(dict(row, native_side=int(query.shape[-1]),
                                evaluated={name: values[i] for name, values in scores.items()}))
    return records, timing_case


def summarize(rows, rivals):
    modes = rows[0]['evaluated']
    original_scores = lambda row: np.asarray(row['scores']) + 8 * np.asarray(row['relations'])
    result = {'cases': len(rows), 'recall_at_8': sum(r['structure'] in r['candidates'] for r in rows),
              'recorded_reference': sum(r['candidates'][original_scores(r).argmax()] == r['structure'] for r in rows)}
    for mode in modes:
        counts = defaultdict(int)
        margins, contrasts, raw_contrasts = [], [], []
        for row in rows:
            choices = row['candidates']
            logits = np.asarray(row['evaluated'][mode])
            scores = logits + 8 * np.asarray(row['relations'])
            counts['top1'] += choices[scores.argmax()] == row['structure']
            counts['top1_without_graph'] += choices[logits.argmax()] == row['structure']
            if row['structure'] in choices:
                true = choices.index(row['structure'])
                margins.append(float(scores[true] - np.delete(scores, true).max()))
                if rivals.get(row['index']) in choices:
                    rival = choices.index(rivals[row['index']])
                    contrasts.append(float(scores[true] - scores[rival]))
                    raw_contrasts.append(float(logits[true] - logits[rival]))
        result[mode] = dict(counts, median_margin=float(np.median(margins)) if margins else None,
                            old_rival_pairs=len(contrasts), old_rival_wins=sum(x > 0 for x in contrasts),
                            median_old_rival_margin=float(np.median(contrasts)) if contrasts else None,
                            old_rival_wins_without_graph=sum(x > 0 for x in raw_contrasts),
                            median_old_rival_margin_without_graph=(float(np.median(raw_contrasts))
                                                                  if raw_contrasts else None))
    return result


@torch.inference_mode()
def benchmark(arms, packet):
    if packet is None:
        return None
    torch.set_num_threads(4)
    levels, query_ink, template_ink, pose, templates = packet
    values = {}
    for name, model in arms.items():
        head = copy.deepcopy(model).cpu().eval()
        times = []
        for repeat in range(80):
            start = time.perf_counter()
            head.score_encoded(head.encode(levels), templates[name], query_ink, template_ink, pose, (32, 32), (32, 32))
            if repeat >= 15:
                times.append((time.perf_counter() - start) * 1000)
        values[name] = {'median': float(np.median(times)), 'p90': float(np.percentile(times, 90))}
    return values


def scale_probe(model, arms, base, device, output):
    bank, _, landmarks = reference.eval_bank(base, device)
    rivals = {r['index']: r['rival'] for r in landmarks}
    result = {}
    for condition in ('full', 'jitter'):
        records = previous.oracle.read(RECORDED / f'{condition.upper()}_ROWS.json')['fixed_shortlist']['initial']
        small = [row for row in records if row['side'] in (16, 24)]
        result[condition] = {}
        for zoom in (1, 2):
            rows, _ = evaluate(model, arms, bank, small, device, zoom=zoom)
            figures = summarize(rows, rivals)
            figures.pop('recorded_reference')
            result[condition][str(zoom)] = figures
            print(json.dumps({'condition': condition, 'zoom': zoom, 'figures': figures}), flush=True)
            (output / f'{condition.upper()}_{zoom}X_ROWS.json').write_text(json.dumps(rows), encoding='utf-8')
    return result


def main(args):
    started = time.monotonic()
    output = OUT / args.run
    output.mkdir(parents=True, exist_ok=False)
    device, base, audit, model, _ = trial.prepare()
    source = torch.load(reference.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(source['model'])
    model.eval().requires_grad_(False)
    names = ('cross_level', 'neighbor_vote') if args.neighbor_vote else ARMS

    def build_arms():
        return {name: LocalMatcher(name != 'same_level', neighbor_vote=name == 'neighbor_vote').to(device)
                for name in names}

    if args.scale_checkpoint:
        arms = build_arms()
        checkpoint = torch.load(args.scale_checkpoint, map_location='cpu', weights_only=True)
        for name, arm in arms.items():
            arm.load_state_dict(checkpoint['heads'][name])
            arm.eval()
        report = {'checkpoint': str(args.scale_checkpoint), 'step': checkpoint['step'],
                  'zoom_protocol': '2x nearest-neighbor on 16/24 px raster, fixed shortlist and graph prior',
                  'evaluation': scale_probe(model, arms, base, device, output),
                  'seconds': round(time.monotonic() - started, 1)}
        (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        return
    combined, annotation, _, _ = reference.views.edited.catalogue(base, audit, device)
    data, start = reference.views.kept.extend(combined, annotation, device, reference.views.reference.verified,
                                               labels_dir=reference.views.LABELS)
    boundary = len(data['rows']) - previous.oracle.read(reference.views.LABELS / 'SUMMARY.json')['new_views']
    sampler = reference.views.MoreViews(reference.views.kept.KeptSampler(base, data, start, stop=boundary),
                                        data, start, boundary)
    batches = previous.prior.batches_from(sampler, source['step'], args.steps, args.batch)
    arms = build_arms()
    arms[names[1]].load_state_dict(arms[names[0]].state_dict())
    protocol = {'steps': args.steps, 'batch': args.batch, 'candidates': len(batches[0][0][1]),
                'source': str(reference.SOURCE), 'trainable_params_per_arm': sum(p.numel() for p in arms[names[0]].parameters()),
                'seed': trial.SEED, 'schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest(),
                'query': 'native crop with existing minimum padding', 'strides': STRIDES,
                'template': 'existing canonical template raster', 'local_field': 'replaced by correspondence evidence',
                'scorer': 'frozen BQ similarity score plus learned correspondence evidence', 'arms': names}
    if args.neighbor_vote:
        protocol['vote'] = {'tentative_matches': VOTE_CANDIDATES, 'residual_scales': VOTE_SCALES,
                            'source_neighbors': 8, 'unsupported_score_penalty': .55}
    print(json.dumps(protocol), flush=True)
    result = {'protocol': protocol, 'history': fit(model, arms, data, batches, output, device)}
    del data, combined, annotation, sampler
    if not args.smoke:
        bank, paired, landmarks = reference.eval_bank(base, device)
        rival = {r['index']: r['rival'] for r in landmarks}
        result['evaluation'] = {}
        for condition in ('full', 'jitter'):
            recorded = previous.oracle.read(RECORDED / f'{condition.upper()}_ROWS.json')
            for shortlist, old in [('fixed_shortlist', 'initial'), ('raster_shortlist', 'raster_only')]:
                group = f'{condition}_{shortlist}'
                rows, packet = evaluate(model, arms, bank, recorded[shortlist][old], device)
                summary = summarize(rows, rival)
                if shortlist == 'fixed_shortlist':
                    expected = 266 if condition == 'full' else 271
                    assert summary['recorded_reference'] == expected, summary
                groups = {'overall': summary}
                if condition == 'full':
                    indices = set(paired['full'])
                    groups['paired'] = summarize([r for r in rows if r['index'] in indices], rival)
                groups['by_resolution'] = {side: summarize([r for r in rows if r['side'] == side], rival)
                                           for side in sorted({r['side'] for r in rows})}
                result['evaluation'][group] = groups
                (output / f'{group.upper()}_ROWS.json').write_text(json.dumps(rows), encoding='utf-8')
                print(json.dumps({'group': group, 'overall': summary}), flush=True)
                (output / 'PROGRESS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
        result['cpu_local_head_4_threads_8_candidates_ms'] = benchmark(arms, packet)
    result['seconds'] = round(time.monotonic() - started, 1)
    (output / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--batch', type=int, default=64)
    parser.add_argument('--smoke', action='store_true')
    parser.add_argument('--scale-checkpoint', type=Path)
    parser.add_argument('--neighbor-vote', action='store_true')
    main(parser.parse_args())
