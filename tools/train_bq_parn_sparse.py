"""Train PARN shared features and correlations with the BQ sparse scoring backend."""

import argparse
import hashlib
import json
from pathlib import Path
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_parn as parn
import train_bq_sparse_match_supervision as supervised
from train_bq_point_match_and_bound_warp import similarity_points


detail = parn.detail
residual, sparse, original, reference = detail.residual, detail.sparse, detail.original, detail.reference
correction = sparse.local.correction
BATCH = 256
GEOMETRY_WEIGHT = .30
RANK_POSE_GRADIENT = .20


class PARNFeatures(nn.Module):
    """Use PARN's two deformable layers on native coordinates centered like BQ."""

    def __init__(self):
        super().__init__()
        width = parn.WIDTH
        self.stem = nn.Sequential(parn.block(nn.Conv2d(1, width, 3, padding=1)),
                                  parn.block(nn.Conv2d(width, width, 3, padding=1)))
        self.stages = nn.ModuleList(parn.block(parn.DeformConv(width)) for _ in range(2))
        for stage in self.stages:
            nn.init.zeros_(stage[0].offset.weight)
            nn.init.zeros_(stage[0].offset.bias)

    def forward(self, image):
        features = []
        state = self.stem(image.float())
        for stage in self.stages:
            # Odd pooling kernels keep cell i at pixel i * stride for sparse.sample_features.
            state = F.max_pool2d(stage(state), 3, stride=2, padding=1)
            features.append(state)
        return tuple(features)


class GeometryTokens(nn.Module):
    tokens = original.rec.ReconstructionField.tokens

    def __init__(self):
        super().__init__()
        self.field_position = nn.Linear(2, 128, bias=False)
        self.field_cross = nn.MultiheadAttention(128, 4, batch_first=True)
        terms = original.base.COUPLINGS * 4 * original.base.CONTROL_POINTS
        self.field_head = nn.Sequential(nn.Linear(16 * 256, 192), nn.SiLU(), nn.Linear(192, 2 + terms))
        nn.init.zeros_(self.field_head[-1].weight)
        nn.init.zeros_(self.field_head[-1].bias)
        with torch.no_grad():
            self.field_head[-1].bias[0] = 1.


class PairGeometry(nn.Module):
    pair_responses = original.Integrated.pair_responses
    fields_from_responses = original.Integrated.fields_from_responses
    predict_fields = original.Integrated.predict_fields

    def __init__(self, channels=parn.WIDTH, detail_channels=None):
        super().__init__()
        self.encoder = GeometryTokens()
        self.projection = nn.Identity() if channels == 128 else nn.Conv2d(channels, 128, 1)
        self.detail = nn.Conv2d(channels if detail_channels is None else detail_channels, original.DETAIL, 1)
        terms = original.base.COUPLINGS * 4 * original.base.CONTROL_POINTS
        self.refiner = nn.Sequential(nn.Conv2d(2 * original.DETAIL, 32, 3, padding=1), nn.SiLU(),
                                     nn.AdaptiveAvgPool2d((4, 4)), nn.Flatten(), nn.Linear(32 * 16, 96),
                                     nn.SiLU(), nn.Linear(96, terms))
        nn.init.zeros_(self.refiner[-1].weight)
        nn.init.zeros_(self.refiner[-1].bias)

    def encode(self, feature, detail_feature=None):
        detail_feature = feature if detail_feature is None else detail_feature
        return self.encoder.tokens(self.projection(feature)), self.detail(detail_feature)


class CorrelationReader(supervised.MetricReader):
    """Evaluate PARN's coarse-scale cross and self contexts at the BQ reading points."""

    context = parn.PARN.context

    def __init__(self):
        super().__init__(sparse.Reader(False, channels=(parn.WIDTH, parn.WIDTH)))
        self.reader.requires_grad_(True)
        width = parn.WIDTH
        self.theta = nn.Sequential(nn.Conv2d(width, width, 1), nn.BatchNorm2d(width))
        self.distribute = nn.Sequential(nn.Conv2d(width, width, 1), nn.BatchNorm2d(width))
        self.fuse = nn.Linear(2 * width, sparse.WIDTH, bias=False)
        nn.init.normal_(self.fuse.weight, std=.01)

    def correlation_context(self, coarse):
        _, locations, values = self.context(coarse)
        direction = locations.transpose(1, 2).reshape_as(coarse).contiguous()
        return direction, values

    def templates(self, features, coords):
        tokens = super().templates(features, coords)
        direction, context = self.correlation_context(features[1])
        theta = sparse.sample_features(direction, coords[:, None], 4 * coords.shape[-2], 4)[:, 0]
        return (*tokens, theta, context)

    def distribute_context(self, theta, context):
        sizes = theta.shape
        pooled = (theta.flatten(2, 3) @ context).reshape(sizes)
        mapped = self.distribute(pooled.flatten(0, 1).permute(0, 3, 1, 2).contiguous())
        return mapped.permute(0, 2, 3, 1).unflatten(0, sizes[:2])

    def add_context(self, feature, theta, own, opposite):
        merged = torch.cat((self.distribute_context(theta, own), self.distribute_context(theta, opposite)), -1)
        return feature + self.fuse(merged)

    def position_logits(self, query, token, moved, coords, mask, side):
        fine, coarse, query_theta, query_context = query
        fine_score = self.reader.levels[0](fine, token[0], moved, coords, mask, 0., side)[0]
        level = self.reader.levels[1]
        center = sparse.sample_features(level.encode(coarse), moved, side, level.stride)
        theta = sparse.sample_features(query_theta, moved, side, level.stride)
        t_theta, t_context = token[3:]
        query_context = query_context[:, None]
        center = self.add_context(center, theta, query_context, t_context)
        template_center = self.add_context(token[1], t_theta, t_context, query_context)
        coarse_score = level.summarize(center, center, template_center, moved, coords, mask)
        return self.reader.scorer(torch.cat((fine_score, coarse_score), -1)).squeeze(-1)


class SparseMatcher(nn.Module):
    def templates(self, masks, coords):
        geometry, features = self.encode(masks)
        return (*geometry, *self.reader.templates(features, coords))

    def read_features(self, features):
        return features

    def score(self, query, template, coords, mass, mask):
        (qpose, qdetail), features = self.encode(query)
        c, r = self.geometry.predict_fields(qpose, qdetail, *template[:2])
        cloud = coords.flatten(0, 1)
        mapped = original.compose(c.flatten(0, 1), r.flatten(0, 1), cloud)
        pose = sparse.fit_pose(cloud, mapped, mass.flatten(0, 1)).reshape(coords.shape[0], -1, 4)
        applied = original.scaled_gradient(pose, RANK_POSE_GRADIENT)
        logits, points, moved, _, scores = self.reader.predict(self.read_features(features), template[2:],
                                                               coords, mask, applied, query.shape[-1])
        return logits, points, moved, scores, mapped.unflatten(0, coords.shape[:2])


class Hybrid(SparseMatcher):
    def __init__(self):
        super().__init__()
        self.features = PARNFeatures()
        self.geometry = PairGeometry()
        self.reader = CorrelationReader()

    def encode(self, image):
        features = self.features(image)
        return self.geometry.encode(features[1]), features

    def read_features(self, features):
        return (*features, *self.reader.correlation_context(features[1]))


class BQFeatures(nn.Module):
    def __init__(self):
        super().__init__()
        backbone = original.base.BQModel(use_q=False, strides=(1, 2, 2, 2))
        self.stem, self.stages = backbone.stem, backbone.stages

    def forward(self, image):
        levels = []
        features = self.stem(image.float())
        for stage in self.stages:
            features = stage(features)
            levels.append(features)
        return tuple(levels)


class BQScratch(SparseMatcher):
    def __init__(self, *, stride_detail=False):
        super().__init__()
        self.features = BQFeatures()
        self.geometry = PairGeometry(channels=128, detail_channels=96)
        self.stride_detail = stride_detail
        reader = sparse.Reader(False)
        if stride_detail:
            self.reader = detail.SharedDetailReader(reader, dense=True)
        else:
            self.reader = supervised.MetricReader(reader)
            self.reader.reader.requires_grad_(True)

    def encode(self, image):
        features = self.features(image)
        read = features[:3] if self.stride_detail else features[1:3]
        return self.geometry.encode(features[3], features[2]), read


class Bank:
    def __init__(self, masks):
        self.raster = correction.build_raster_bank(masks)
        self.views = torch.stack([masks.rot90(-i, (-2, -1)) for i in range(4)], 1).flatten(0, 1).float()
        self.coords, self.mass, self.mask = sparse.template_anchors(self.views)

    @torch.no_grad()
    def candidates(self, query, ids):
        scores = correction.raster_scores(query, self.raster[ids])
        turns = correction.raster_vote(scores)
        return turns, 4 * ids + turns

    def select(self, model, selected):
        used, inverse = torch.unique(selected, return_inverse=True)
        features = model.templates(self.views[used], self.coords[used])
        return tuple(level[inverse] for level in features)


def masked_geometry(points, target, mask, side):
    delta = (points[:, 0] - target) * (side / 2)
    per_point = F.smooth_l1_loss(delta, torch.zeros_like(delta), reduction='none').sum(-1)
    return (per_point * mask).sum() / mask.sum().clamp_min(1)


def micro_step(model, query, bank, ids, items, targets):
    turns, selected = bank.candidates(query, ids)
    coords = bank.coords[selected]
    mask, mass = bank.mask[selected], bank.mass[selected]
    target, visible = targets.create(query, items, coords, turns)
    with torch.autocast('cuda', dtype=torch.bfloat16):
        values = bank.select(model, selected)
        logits, pre, post, corr, mapped = model.score(query, values, coords, mass, mask)
        valid = visible & mask[:, 0, 0].bool()
        side = query.shape[-1]
        distance = (pre[:, 0] - target).norm(dim=-1) * (side / 2)
        poses = masked_geometry(pre, target, valid, side)
        fields = masked_geometry(mapped, target, valid, side)
        local = masked_geometry(post, target, valid & (distance <= residual.MAX_SHIFT_PX + 1), side)
        match = supervised.offset_loss(corr[:, 0].float(), pre[:, 0].detach(), target, valid & (distance <= residual.MAX_SHIFT_PX),
                                       model.reader.neighborhood.offsets, side, model.reader.reader.levels[0].stride)
        rank = F.cross_entropy(logits, torch.zeros(len(query), dtype=torch.long, device=query.device))
        loss = rank + GEOMETRY_WEIGHT * (poses + fields + local) + supervised.MATCH_WEIGHT * match
    correct = (logits.detach().argmax(-1) == 0).float().mean()
    return loss, torch.stack((rank, poses, fields, local, match, correct)).detach().float()


def update_digest(digest, items):
    digest.update(json.dumps([(int(i), [int(j) for j in ids]) for i, ids in items]).encode())


def train(model, data, targets, sampler, args, output, device, protocol, checkpoint=None):
    bank = Bank(data['target_masks'])
    fast = [p for name, p in model.named_parameters() if '.offset.' not in name]
    offsets = [p for name, p in model.named_parameters() if '.offset.' in name]
    optimizer = torch.optim.AdamW([{'params': fast}, {'params': offsets, 'lr': .0002}], lr=.001)
    history, digest = [], hashlib.sha256()
    if checkpoint is not None:
        optimizer.load_state_dict(checkpoint['optimizer'])
        history = list(checkpoint['report']['history'])
        assert len(history) == checkpoint['step'] and history[-1]['step'] == checkpoint['step']
        for step in range(checkpoint['step']):
            items, _ = sampler.next(step)
            update_digest(digest, items)
        if digest.hexdigest() != checkpoint['report']['protocol']['schedule_sha256_through_checkpoint']:
            raise ValueError('The replayed training schedule differs from the checkpoint')
        print(json.dumps({'verified_training_prefix': checkpoint['step'], 'next_step': checkpoint['step'] + 1}), flush=True)
    first_step = len(history) + 1
    torch.cuda.reset_peak_memory_stats()
    for step in range(first_step, args.steps + 1):
        start = time.monotonic()
        items, _ = sampler.next(step - 1)
        if len(items) != BATCH:
            raise ValueError(f'Expected {BATCH} cases at step {step}, got {len(items)}')
        update_digest(digest, items)
        optimizer.zero_grad(set_to_none=True)
        stats = torch.zeros(6, device=device)
        parts = original.main.post.frozen.grouped_batches(data, items, args.microbatch)
        for part in parts:
            query = original.previous.batch_queries(data, part, device)
            ids = torch.tensor([group for _, group in part], device=device)
            loss, row = micro_step(model, query, bank, ids, part, targets)
            fraction = len(part) / BATCH
            (fraction * loss).backward()
            stats += fraction * row
        grad = nn.utils.clip_grad_norm_(model.parameters(), 4., error_if_nonfinite=True)
        optimizer.step()
        row = dict(zip(('ce', 'pose', 'field', 'coordinate', 'match', 'top1'), stats.cpu().tolist()))
        row.update(step=step, max_parallel=max(map(len, parts)), mean_parallel=BATCH / len(parts),
                   grad_norm=float(grad), seconds=round(time.monotonic() - start, 3),
                   peak_gib=round(torch.cuda.max_memory_allocated() / 2 ** 30, 3))
        history.append(row)
        if step == first_step or step % 20 == 0 or step == args.steps:
            print(json.dumps(row), flush=True)
            report = {'protocol': {**protocol, 'schedule_sha256_through_checkpoint': digest.hexdigest()}, 'history': history}
            parn.save(model, optimizer, step, report, output / 'CHECKPOINT.pt')
            if step % 100 == 0 and step != args.steps:
                parn.save(model, optimizer, step, report, output / f'STEP_{step}.pt')
    return report


@torch.inference_mode()
def rank(model, data, rows, device, *, score_key='hybrid'):
    bank = Bank(data['target_masks'])
    by_index = {r['index']: r for r in rows}
    ids = sorted({data['name_index'][n] for r in rows for n in r['candidates']})
    keys = torch.tensor([4 * gid + turn for gid in ids for turn in range(4)], device=device)
    packs = [model.templates(bank.views[chunk], bank.coords[chunk]) for chunk in keys.split(64)]
    cached = tuple(torch.cat(values) for values in zip(*packs))
    lookup = torch.zeros(len(bank.views), dtype=torch.long, device=device)
    lookup[keys] = torch.arange(len(keys), device=device)
    items = [(r['index'], [data['name_index'][n] for n in r['candidates']]) for r in rows]
    results = []
    for part, query in residual.local.evaluation_batches(data, items, device, 1):
        ids = torch.tensor([group for _, group in part], device=device)
        turns, keys = bank.candidates(query, ids)
        values = tuple(chunk[lookup[keys]] for chunk in cached)
        logits = model.score(query, values, bank.coords[keys], bank.mass[keys], bank.mask[keys])[0].cpu().tolist()
        for (idx, _), values in zip(part, logits):
            r = by_index[idx]
            results.append(dict(index=idx, candidates=r['candidates'], structure=r['structure'],
                                resolution=int(data['rows'][idx]['resolution']),
                                bq=r['bq'], parn=r['parn'], **{score_key: values}))
    return results


def score_sets(model, data, device, records, output=None, *, score_key='hybrid'):
    result = {}
    for tag, cases in records.items():
        rows = rank(model, data, cases, device, score_key=score_key)
        groups = {'all': rows, **{str(n): [r for r in rows if r['resolution'] == n] for n in (16, 24, 32, 48)}}
        metrics = {name: {'cases': len(group), **{arm: sum(row['candidates'][int(np.argmax(row[arm]))] == row['structure']
                                                          for row in group) for arm in ('bq', 'parn', score_key)}}
                   for name, group in groups.items()}
        if output is not None:
            (output / f'{tag}_ROWS.json').write_text(json.dumps(rows), encoding='utf-8')
        result[tag.lower()] = metrics
    return result


def evaluate(model, base, device, output, report, started):
    model.eval()
    data, _, _ = reference.eval_bank(base, device)
    source = residual.OUT / 'parn64_3200'
    records = {tag: supervised.read(source / f'{tag}_ROWS.json') for tag in ('FULL', 'JITTER')}
    score_key = report['protocol'].get('score_key', 'hybrid')
    report.update(score_sets(model, data, device, records, output, score_key=score_key))
    print(json.dumps({tag: report[tag] for tag in ('full', 'jitter')}), flush=True)
    resumed_at = report['protocol'].get('resumed_at')
    if resumed_at is not None:
        curve = []
        steps = sorted(int(p.stem.split('_')[1]) for p in output.glob('STEP_*.pt'))
        for step in steps:
            if step <= resumed_at:
                continue
            state = torch.load(output / f'STEP_{step}.pt', map_location='cpu', weights_only=True)
            assert state['step'] == step
            model.load_state_dict(state['model'])
            point = {'step': step, **score_sets(model, data, device, records, score_key=score_key)}
            curve.append(point)
            print(json.dumps({'validation_curve': point}), flush=True)
        report['validation_curve'] = curve
    report['seconds'] = round(time.monotonic() - started, 1)
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


def run(args):
    if args.steps < 1 or not 1 <= args.microbatch <= BATCH:
        raise ValueError('Expected positive steps and a microbatch between 1 and 256')
    started = time.monotonic()
    output = residual.OUT / args.run
    latest = output / 'CHECKPOINT.pt'
    resuming_in_place = args.resume is not None and args.resume.resolve() == latest.resolve()
    output.mkdir(parents=True, exist_ok=args.eval_only or resuming_in_place)
    device = torch.device('cuda')
    torch.set_num_threads(1)
    original.main.transfer.trial.rigid.shared.configure()
    original.main.transfer.trial.staged.SWEEP.install_cache()
    original.base.previous.seed_everything(original.SEED)
    base, audit = original.s200.load_s200(device)
    model = (Hybrid() if args.architecture == 'parn' else BQScratch(stride_detail=args.architecture == 'bq_stride12')).to(device)
    if args.eval_only:
        checkpoint = torch.load(latest, map_location='cpu', weights_only=True)
        model.load_state_dict(checkpoint['model'])
        report = checkpoint['report']
    else:
        checkpoint = None
        if args.resume is not None:
            checkpoint = torch.load(args.resume, map_location='cpu', weights_only=True)
            if checkpoint['step'] >= args.steps:
                raise ValueError('Set --steps to an absolute step after the resume checkpoint')
            old = checkpoint['report']['protocol']
            if (old['batch'], old['microbatch_cap']) != (BATCH, args.microbatch):
                raise ValueError('Batch and microbatch must match the resume checkpoint')
            if old.get('architecture', 'parn') != args.architecture:
                raise ValueError('Architecture must match the resume checkpoint')
            model.load_state_dict(checkpoint['model'])
        data, labels, sampler = detail.schedule_inputs(base, audit, device)
        protocol = {'steps': args.steps, 'batch': BATCH, 'microbatch_cap': args.microbatch, 'from_scratch': True,
                    'parameters': sum(p.numel() for p in model.parameters()), 'strides': [2, 4],
                    'geometry_weight_each': GEOMETRY_WEIGHT, 'correlation_weight': supervised.MATCH_WEIGHT,
                    'architecture': args.architecture, 'score_key': 'hybrid' if args.architecture == 'parn' else args.architecture,
                    'detail_strides': [1, 2] if args.architecture == 'bq_stride12' else []}
        if checkpoint is not None:
            protocol.update(resumed_at=checkpoint['step'], resumed_checkpoint=str(args.resume.resolve()))
        print(json.dumps(protocol), flush=True)
        report = train(model, data, residual.Targets(labels), sampler, args, output, device, protocol, checkpoint=checkpoint)
        del data, labels, sampler
    evaluate(model, base, device, output, report, started)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', default='parn_bq_scratch_400')
    parser.add_argument('--steps', type=int, default=400, help='absolute training step to stop at')
    parser.add_argument('--microbatch', type=int, default=64)
    parser.add_argument('--architecture', choices=('parn', 'bq_scratch', 'bq_stride12'), default='parn')
    parser.add_argument('--eval-only', action='store_true')
    parser.add_argument('--resume', type=Path, help='continue with saved model weights and AdamW state')
    run(parser.parse_args())
