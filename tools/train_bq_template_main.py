#!/usr/bin/env python3
"""Train the native-input template-conditioned backbone as the sole ranker."""

import json
import math
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import eval_bq_aligned_template_rerank as transfer


local, distill, post, prior = transfer.local, transfer.distill, transfer.post, transfer.prior
trial = local.trial
OUT = local.OUT.parent / 'bq_template_main_400'
SEED = prior.SEED + 314
STEPS = 400
ORDINARY_PER_STEP = 36
PAIRS_PER_STEP = 4
TRAIN_PER_SYMBOL = 24
FEATURES_PER_LEVEL = 16
GEOMETRY_FEATURES = 10


def near(image):
    return F.max_pool2d(image, 3, stride=1, padding=1)


def masked_mean(signal, mask):
    return (signal * mask).sum((-2, -1)) / mask.sum((-2, -1)).clamp_min(1e-6)


def spatial_evidence(query, templates):
    near_query = near(query)
    near_templates = near(templates)
    q_size = query.sum((-2, -1))
    t_size = templates.sum((-2, -1))
    strict = 2 * (query * templates).sum((-2, -1)) / (q_size + t_size).clamp_min(1e-6)
    precision = masked_mean(near_query, templates)
    recall = masked_mean(near_templates, query)
    tolerance = 2 * precision * recall / (precision + recall).clamp_min(1e-6)
    coarse = .6 * strict + .4 * tolerance

    # Favor plausible peers when constructing the shared spatial context.
    # Every candidate subsequently receives its own final score.
    vote = (14 * coarse).softmax(1)[..., None, None]
    mean = (vote * templates).sum(1, keepdim=True)
    peer = (mean - vote * templates) / (1 - vote).clamp_min(1e-4)
    unique = (templates - peer).clamp_min(0)
    variance = (vote * (templates - mean).square()).sum(1, keepdim=True)
    disagreement = 2 * (variance + 1e-8).sqrt() - 2e-4
    shared = (mean.square() - (vote * templates).square().sum(1, keepdim=True)).clamp_min(0)
    shared = shared / (1 - vote.square().sum(1, keepdim=True)).clamp_min(1e-4)
    novel = near_query * (1 - near(shared.clamp(max=1)))
    distinctive_support = masked_mean(novel, unique)
    missing = templates * (1 - near_query)
    extra = query * (1 - near_templates)
    strict_precision = masked_mean(query, templates)
    strict_recall = masked_mean(templates, query)
    scale = ((t_size + 1) / (q_size + 1)).log()
    geometry = torch.stack((strict, precision, recall, tolerance, coarse, distinctive_support,
                            strict_precision, strict_recall, scale, masked_mean(query, unique)), -1)
    return geometry, coarse, (templates, unique, missing, extra), (disagreement * novel).clamp_min(0)


class Matcher(nn.Module):
    def __init__(self, bq, *, initialize_from_same_outline=True):
        super().__init__()
        # The four input stages and per-resolution gate start from the working
        # same-outline model, with a new global and local relation readout.
        self.pyramid = local.Matcher(bq)
        if initialize_from_same_outline:
            checkpoint = transfer.trial.staged.read(local.OUT / 'MODEL.pt')
            self.pyramid.load_state_dict(checkpoint['model'], strict=True)
        self.pyramid.register_parameter('score_scale', None)
        self.spatial_project = nn.ModuleList(nn.Conv2d(layer.channels, FEATURES_PER_LEVEL, 1) for layer in bq.cross)
        feature_width = GEOMETRY_FEATURES + len(self.spatial_project) * 4 * FEATURES_PER_LEVEL
        self.score = nn.Sequential(nn.LayerNorm(feature_width), nn.Linear(feature_width, 160),
                                   nn.SiLU(), nn.Linear(160, 64), nn.SiLU(), nn.Linear(64, 1))
        nn.init.zeros_(self.score[-1].weight)
        nn.init.zeros_(self.score[-1].bias)
        self.log_geometry_gain = nn.Parameter(torch.tensor(math.log(10.)))

    def forward(self, query, templates, gated=True):
        geometry, coarse, masks, focus = spatial_evidence(query, templates)
        feature = self.pyramid.stem(query)
        shape_features = [geometry]
        for stage, conf, strength, project in zip(self.pyramid.stages, self.pyramid.confidence,
                                                  self.pyramid.log_strength, self.spatial_project):
            feature = stage(feature, None)
            size = feature.shape[-2:]
            if gated:
                gain = 1 + strength.exp().clamp(max=3.) * F.adaptive_max_pool2d(focus, size) * conf(feature).sigmoid()
                feature = feature * gain
            descriptors = project(feature).flatten(2).transpose(1, 2)
            pooled = torch.stack([F.adaptive_avg_pool2d(mask, size).flatten(2) for mask in masks], dim=2)
            weights = pooled / pooled.sum(-1, keepdim=True).clamp_min(1e-6)
            associations = torch.bmm(weights.flatten(1, 2), descriptors).unflatten(1, (templates.shape[1], 4))
            shape_features.append(associations.flatten(2))
        scores = self.score(torch.cat(shape_features, dim=-1)).squeeze(-1)
        return self.log_geometry_gain.exp() * coarse + scores, coarse


class PoseCache:
    def __init__(self, data, requested, bank, label, device):
        self.data = data
        self.device = device
        self.bank = torch.tensor(bank, device=device)
        self.route = {int(i): j for j, i in enumerate(requested)}
        self.label = label
        self.poses = None

    @torch.inference_mode()
    def build(self, base):
        path = OUT / f'POSES_{self.label}.pt'
        field_digest = post.sha(prior.FIELD)
        meta = {'indices': list(self.route), 'bank': self.bank.tolist(), 'field_sha256': field_digest,
                'manifest_sha256': post.sha(self.data['corpus'] / 'manifest.tsv')}
        if path.exists():
            record = torch.load(path, weights_only=True)
            if record['meta'] != meta:
                raise ValueError(f'Pose cache metadata changed for {self.label}')
            self.poses = record['poses'].to(self.device)
            return
        selector = distill.selector_for(base, self.data['target_masks'])
        selector.render_local = False
        items = [(i, [self.data['name_index'][self.data['rows'][i]['symbol']]]) for i in self.route]
        self.poses = torch.empty((len(items), len(self.bank), 4), device=self.device)
        seen = 0
        for part in post.frozen.grouped_batches(self.data, items, 12):
            query = prior.images(self.data, part, self.device)
            encoded = selector.query_tokens(query)
            poses = []
            for chunk in self.bank.split(20):
                selector.align(query, encoded, chunk[None].expand(len(query), -1))
                poses.append(selector.poses)
            self.poses[[self.route[i] for i, _ in part]] = torch.cat(poses, 1)
            seen += len(part)
            if seen // 300 != (seen - len(part)) // 300:
                print(json.dumps({'pose_cache': self.label, 'cases': seen, 'total': len(items)}), flush=True)
        if seen != len(items) or not self.poses.isfinite().all():
            raise ValueError('Incomplete or non-finite pose cache')
        temp = path.with_suffix('.tmp')
        torch.save({'meta': meta, 'poses': self.poses.cpu()}, temp)
        temp.replace(path)

    def batches(self, indices, size):
        data = self.data
        inverse = {value: i for i, value in enumerate(self.bank.tolist())}
        items = [(i, [data['name_index'][data['rows'][i]['symbol']]]) for i in indices]
        masks = data['target_masks'][self.bank]
        for part in post.frozen.grouped_batches(data, items, size):
            query = prior.images(data, part, self.device)
            poses = self.poses[[self.route[i] for i, _ in part]]
            projected = transfer.project(masks[None].expand(len(query), -1, -1, -1, -1), poses, query.shape[-1])
            answers = torch.tensor([inverse[ids[0]] for _, ids in part], device=self.device)
            yield part, query, projected, answers


def train_step(model, optimizer, bank, indices, data, pair_groups, poses, device):
    model.train()
    optimizer.zero_grad(set_to_none=True)
    ordinary_loss = pair_loss = 0.
    for _, query, templates, ids in bank.batches(indices, 12):
        logits, _ = model(query, templates)
        loss = F.cross_entropy(logits.float(), ids)
        (loss * .75 * len(query) / len(indices)).backward()
        ordinary_loss += float(loss.detach()) * len(query) / len(indices)

    masks = data['target_masks']
    for names, ids, variants in trial.batches(data, pair_groups, device):
        query = variants.flatten(0, 1)
        poses_for_pairs = local.known_poses(poses, names, device)[:, None].expand(-1, 2, -1)
        projected = transfer.project(masks[ids].repeat_interleave(3, 0), poses_for_pairs, query.shape[-1])
        logits, _ = model(query, projected)
        labels = query.new_tensor(((1., 0.), (0., 1.), (.5, .5))).repeat(len(variants), 1)
        loss = prior.objective(logits, labels)
        (loss * .25 * len(variants) / len(pair_groups)).backward()
        pair_loss += float(loss.detach()) * len(variants) / len(pair_groups)

    torch.nn.utils.clip_grad_norm_(model.parameters(), 5., error_if_nonfinite=True)
    optimizer.step()
    return {'ordinary_ce': ordinary_loss, 'same_outline_loss': pair_loss}


@torch.inference_mode()
def rank(model, cache, indices, write=False):
    model.eval()
    methods = ('new_main', 'geometry_init', 'gate_disabled') if write else ('new_main', 'geometry_init')
    all_ranks = {key: [] for key in methods}
    rows = []
    for part, query, masks, truth in cache.batches(indices, 16):
        logits, coarse = model(query, masks)
        scores = {'new_main': logits, 'geometry_init': coarse}
        if write:
            scores['gate_disabled'], _ = model(query, masks, gated=False)
        ranks = {}
        for key, outputs in scores.items():
            if not outputs.isfinite().all():
                raise ValueError(f'Non-finite rank output: {key}')
            match = outputs.argsort(1, descending=True).eq(truth[:, None])
            ranks[key] = (match.int().argmax(1) + 1).tolist()
            all_ranks[key].extend(ranks[key])
        if write:
            for (i, _), new, geometry, disabled in zip(part, *(ranks[key] for key in methods)):
                sample = cache.data['rows'][i]
                rows.append({'case_index': i, 'symbol': sample['symbol'], 'angle': sample['angle'],
                             'resolution': sample['resolution'], 'new_main_rank': new,
                             'geometry_rank': geometry, 'gate_disabled_rank': disabled})
    if write:
        transfer.trial.probe.write_csv(OUT / f'PREDICTIONS_{cache.label}.csv', rows)
    return {key: {'cases': len(ranks), 'top1': sum(rank == 1 for rank in ranks),
                  'top3': sum(rank <= 3 for rank in ranks)} for key, ranks in all_ranks.items()}


@torch.inference_mode()
def sibling_test(model, data, groups, device):
    model.eval()
    masks = data['target_masks']
    raw_masks = masks[:, 0].float()
    rows, posed = [], {}
    for names, ids, variants in trial.batches(data, groups, device):
        ids = ids.repeat_interleave(3, 0)
        query = variants.flatten(0, 1)
        pose = local.estimate_poses(query, raw_masks, ids, posed)
        projected = transfer.project(masks[ids], pose[:, None].expand(-1, 2, -1), query.shape[-1])
        logits, _ = model(query, projected)
        for name, pair in zip(names, logits.reshape(-1, 3, 2).tolist()):
            for variant, (first, second) in zip(trial.VARIANTS, pair):
                rows.append({'source_case': name, 'variant': variant, 'logit_a': first, 'logit_b': second})
    transfer.trial.probe.write_csv(OUT / 'PREDICTIONS_SAME_OUTLINE.csv', rows)
    return local.summarize(rows)


@torch.inference_mode()
def preflight(model, data, subset, device):
    _, ids, variants = next(trial.batches(data, subset[:1], device))
    query = variants.flatten(0, 1)
    masks = F.interpolate(data['target_masks'][ids][:, :, 0].float(), query.shape[-2:], mode='bilinear',
                          align_corners=False).expand(len(query), -1, -1, -1)
    old = model(query, masks)[0]
    new = model(query, masks.flip(1))[0]
    torch.testing.assert_close(old, new.flip(1), rtol=2e-5, atol=2e-6)
    if old.shape != (len(query), 2) or not old.isfinite().all():
        raise ValueError('New matcher did not score all supplied candidates')


def main():
    torch.set_num_threads(1)
    transfer.trial.rigid.shared.configure()
    transfer.trial.staged.SWEEP.install_cache()
    transfer.trial.CAP.base.previous.seed_everything(SEED)
    device = torch.device('cuda')
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / 'RESULTS.json'
    if path.exists():
        raise FileExistsError(path)
    start = time.monotonic()
    ordinary, synthetic = prior.load_corpus(device)
    base = prior.checkpoint_model(device).eval()
    model = Matcher(base.bq).to(device).eval()
    synth_train, synth_test = (trial.sources(synthetic, split) for split in ('train', 'test'))
    preflight(model, synthetic, synth_train, device)
    train = post.subset(ordinary, ordinary['split']['train'], TRAIN_PER_SYMBOL, SEED)
    true_bank = [ordinary['name_index'][name] for name in ordinary['split']['train']]
    reserve = post.subset(ordinary, ordinary['split']['val'], 32, post.SEED + 9)
    dev = reserve[::4]
    excluded = set(reserve)
    heldout = [i for n in ordinary['split']['val'] for i in ordinary['groups'][n] if i not in excluded]
    reused = post.load_reused_test(ordinary, device)
    old_test = list(range(len(reused['rows'])))
    train_cache = PoseCache(ordinary, train, true_bank, 'TRAIN_60', device)
    dev_cache = PoseCache(ordinary, dev, range(len(ordinary['names'])), 'DEV_70', device)
    train_cache.build(base)
    dev_cache.build(base)
    poses = json.loads((local.outline.reference.OUT / 'VERIFIED_POSES.json').read_text(encoding='utf-8'))
    optimizer = torch.optim.AdamW(model.parameters(), lr=4e-4, weight_decay=post.WD)
    rng = np.random.default_rng(SEED)
    best_key = (-1, -1)
    history = []
    for step in range(STEPS):
        optimizer.param_groups[0]['lr'] = 6e-5 + 3.4e-4 * min(1., (step + 1) / 20) * .5 * (1 + math.cos(math.pi * step / STEPS))
        selected = rng.choice(train, ORDINARY_PER_STEP, replace=False).tolist()
        pairs = [synth_train[i] for i in rng.choice(len(synth_train), PAIRS_PER_STEP, replace=False)]
        losses = train_step(model, optimizer, train_cache, selected, synthetic, pairs, poses, device)
        if (step + 1) % 50 == 0:
            stats = rank(model, dev_cache, dev)
            key = (stats['new_main']['top1'], stats['new_main']['top3'])
            record = {'step': step + 1, **losses, 'development': stats, 'seconds': round(time.monotonic() - start, 1)}
            history.append(record)
            if key > best_key:
                best_key = key
                torch.save({'model': model.state_dict(), 'step': step + 1}, OUT / 'BEST.pt')
            print(json.dumps(record), flush=True)

    torch.save({'model': model.state_dict(), 'step': STEPS}, OUT / 'LAST.pt')
    best = torch.load(OUT / 'BEST.pt', map_location=device, weights_only=True)
    model.load_state_dict(best['model'])
    print(json.dumps({'finished_training': STEPS, 'selected_step': best['step']}), flush=True)
    valid_cache = PoseCache(ordinary, heldout, range(len(ordinary['names'])), 'HELDOUT_70', device)
    old_cache = PoseCache(reused, old_test, range(len(reused['names'])), 'OLD_TEST_88', device)
    valid_cache.build(base)
    held = rank(model, valid_cache, heldout, write=True)
    print(json.dumps({'heldout_70': held}), flush=True)
    old_cache.build(base)
    old = rank(model, old_cache, old_test, write=True)
    print(json.dumps({'old_test_88': old}), flush=True)
    same_outline = sibling_test(model, synthetic, synth_test, device)
    report = {'steps': STEPS, 'selected_step': best['step'], 'batch': ORDINARY_PER_STEP + PAIRS_PER_STEP * 3,
              'train_cases': len(train), 'train_symbols': len(true_bank), 'same_outline_training_sources': len(synth_train),
              'base_usage': 'frozen coarse pose only; no BQ matching logits used',
              'heldout_70': held, 'old_test_88': old, 'same_outline': same_outline,
              'history': history, 'seconds': round(time.monotonic() - start, 1)}
    path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({'same_outline': same_outline, 'seconds': report['seconds']}), flush=True)


if __name__ == '__main__':
    main()
