#!/usr/bin/env python3
"""Use shared-pose template disagreement to weight native query locations."""

import copy
import json
import math
import time
from collections import defaultdict

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import diagnose_bq_outline_pose as outline
import train_bq_candidate_difference as trial


prior = trial.prior
rec = trial.previous.rec
OUT = trial.OUT.parent / 'bq_aligned_template_gate_200'
STEPS = 200
SOURCES_PER_STEP = 16
SEED = prior.SEED + 231


def exclusive_and_shared(templates):
    # Keep one exclusive map per candidate. In the two-template trial these
    # are simply the two positive sides of A minus B.
    peak, owner = templates.topk(2, dim=1)
    candidates = torch.arange(templates.shape[1], device=templates.device)[None, :, None, None]
    other = torch.where(owner[:, :1] == candidates, peak[:, 1:2], peak[:, :1])
    return (templates - other).clamp_min(0), templates.amin(1, keepdim=True)


def align_maps(templates, pose, side):
    exclusive, common = exclusive_and_shared(templates)
    xy = rec.base.unit_grid(side, side, len(templates), templates.device)
    a, b, x, y = pose[:, None, None].unbind(-1)
    u, v = xy[..., 0] - x, xy[..., 1] - y
    scale2 = a.square() + b.square()
    grid = torch.stack(((a * u + b * v) / scale2, (-b * u + a * v) / scale2), -1)
    aligned = F.grid_sample(torch.cat((exclusive, common), dim=1), grid, align_corners=False)
    return aligned[:, :-1], aligned[:, -1:]


class Matcher(nn.Module):
    def __init__(self, bq):
        super().__init__()
        self.stem = copy.deepcopy(bq.stem)
        self.stages = copy.deepcopy(bq.stages)
        self.confidence = nn.ModuleList(nn.Conv2d(layer.channels, 1, 1) for layer in bq.cross)
        for head in self.confidence:
            nn.init.zeros_(head.weight)
            nn.init.constant_(head.bias, 1.)
        self.log_strength = nn.Parameter(torch.full((len(self.stages),), math.log(1.5)))
        self.score_scale = nn.Parameter(torch.tensor(math.log(5.)))

    def forward(self, query, exclusive, common, gated=True):
        disagreement = exclusive.amax(1, keepdim=True)
        # A one-pixel tolerance handles rasterization differences. Shared ink
        # explains less of the candidate score than local unshared ink.
        visible = F.max_pool2d(query, 3, stride=1, padding=1)
        shared_near = F.max_pool2d(common, 3, stride=1, padding=1)
        novel = visible * (1 - shared_near)
        feature = self.stem(query)
        gains, scores = [], []
        for stage, head, strength in zip(self.stages, self.confidence, self.log_strength):
            feature = stage(feature, None)
            shape = feature.shape[-2:]
            confidence = head(feature).sigmoid()
            weight = F.adaptive_max_pool2d(disagreement * novel, shape)
            gain = 1 + strength.exp().clamp(max=3.) * weight * confidence if gated else torch.ones_like(weight)
            feature = feature * gain

            # Preserve per-candidate support in the native input coordinate
            # system until after weighting each location.
            active = F.interpolate(gain * confidence, size=query.shape[-2:],
                                   mode='bilinear', align_corners=False) * novel
            support = (active * exclusive).sum((-2, -1)) / exclusive.sum((-2, -1)).clamp_min(1e-6)
            gains.append(gain.flatten(1))
            scores.append(support)
        logits = torch.stack(scores).mean(0)
        logits = (logits - logits.mean(1, keepdim=True)) * self.score_scale.exp().clamp(max=30.)
        return logits, gains


def known_poses(table, names, device):
    return torch.tensor([table[name]['similarity'] for name in names], device=device).repeat_interleave(3, 0)


def fit(model, data, masks, groups, poses, device):
    rng = np.random.default_rng(SEED)
    optimizer = torch.optim.AdamW(model.parameters(), lr=4e-4, weight_decay=trial.previous.post.WD)
    history = []
    for step in range(STEPS):
        model.train()
        selection = [groups[i] for i in rng.choice(len(groups), SOURCES_PER_STEP, replace=False)]
        rate = 7e-5 + 3.3e-4 * min(1., (step + 1) / 12) * .5 * (1 + math.cos(math.pi * step / STEPS))
        optimizer.param_groups[0]['lr'] = rate
        optimizer.zero_grad(set_to_none=True)
        total = 0.
        for names, ids, variants in trial.batches(data, selection, device):
            query = variants.flatten(0, 1)
            source = masks[ids].repeat_interleave(3, 0)
            exclusive, common = align_maps(source, known_poses(poses, names, device), query.shape[-1])
            logits, _ = model(query, exclusive, common)
            target = query.new_tensor(((1., 0.), (0., 1.), (.5, .5))).repeat(len(variants), 1)
            loss = prior.objective(logits, target)
            if not torch.isfinite(loss):
                raise ValueError('Non-finite loss in the aligned-gate experiment')
            weight = len(variants) / SOURCES_PER_STEP
            (loss * weight).backward()
            total += float(loss.detach()) * weight
        torch.nn.utils.clip_grad_norm_(model.parameters(), 5., error_if_nonfinite=True)
        optimizer.step()
        if (step + 1) % 25 == 0:
            history.append({'step': step + 1, 'loss': total})
            print(json.dumps(history[-1]), flush=True)
    return history


def estimate_poses(query, masks, ids, cache):
    matched = []
    for bitmap, candidates in zip(query[:, 0].cpu().numpy(), ids.cpu().tolist()):
        key = tuple(candidates)
        if key not in cache:
            common = masks[candidates].amin(0).cpu().numpy() > .5
            cache[key] = outline.describe(common, 'filled')
        matched.append(outline.match(cache[key], outline.describe(bitmap > .5, 'filled'))[0])
    return query.new_tensor(matched)


def summarize(rows):
    report = trial.readout_summary(rows)
    groups = defaultdict(dict)
    for row in rows:
        groups[row['source_case']][row['variant']] = row['logit_a'] - row['logit_b']
    gaps = np.array([[abs(case[v]) for v in trial.VARIANTS] for case in groups.values()])
    report['clear_absolute_margin'] = float(gaps[:, :2].mean())
    report['missing_gap_below_mean_clear'] = int((gaps[:, 2] < gaps[:, :2].mean(1)).sum())
    return report


@torch.inference_mode()
def evaluate(model, data, masks, groups, poses, device):
    model.eval()
    modes = ('known_pose', 'known_pose_gate_disabled', 'estimated_pose', 'estimated_pose_gate_disabled')
    scores = {mode: [] for mode in modes}
    measures = {mode: [defaultdict(list) for _ in model.stages] for mode in modes}
    rotation_errors = []
    cache = {}
    for names, ids, variants in trial.batches(data, groups, device):
        raw = variants.flatten(0, 1)
        ids = ids.repeat_interleave(3, 0)
        reference = known_poses(poses, names, device)
        estimated = estimate_poses(raw, masks, ids, cache)
        rotation_errors.extend(outline.degrees(estimated, reference).tolist())
        template = masks[ids]
        difference, shared = trial.masks(variants)
        for pose_name, pose in [('known_pose', reference), ('estimated_pose', estimated)]:
            exclusive, common = align_maps(template, pose, raw.shape[-1])
            for gated in (True, False):
                mode = pose_name if gated else pose_name + '_gate_disabled'
                logits, gains = model(raw, exclusive, common, gated=gated)
                for name, triples in zip(names, logits.unflatten(0, (len(names), 3)).tolist()):
                    for variant, (a, b) in zip(trial.VARIANTS, triples):
                        scores[mode].append({'source_case': name, 'variant': variant, 'logit_a': a, 'logit_b': b})
                for layer_measure, gain in zip(measures[mode], gains):
                    focus, common_gain, valid = trial.spatial_means(gain, difference, shared)
                    for key, columns in [('clear', slice(0, 2)), ('missing', slice(2, 3))]:
                        selection = valid[:, columns]
                        pairs = torch.stack((focus[:, columns][selection], common_gain[:, columns][selection]), 1)
                        layer_measure[key].extend(pairs.tolist())

    results = {}
    for mode, rows in scores.items():
        entry = summarize(rows)
        entry['spatial'] = []
        for i, layer in enumerate(measures[mode], 1):
            stats = {'level': i}
            for key, pairs in layer.items():
                values = np.array(pairs)
                focal, shared = values.mean(0)
                stats[key] = {'cases': len(values), 'difference_gain': float(focal), 'shared_gain': float(shared),
                              'gain_ratio': float(focal / shared), 'difference_higher': int((values[:, 0] > values[:, 1]).sum())}
            entry['spatial'].append(stats)
        results[mode] = entry
        trial.previous.trial.probe.write_csv(OUT / f'PAIRS_{mode}.csv', rows)
    results['pose_error'] = {'median_deg': float(np.median(rotation_errors)),
                             'over_30_deg': sum(error > 30 for error in rotation_errors), 'cases': len(rotation_errors)}
    return results


def preflight(model, device):
    mask = torch.zeros((1, 2, 32, 32), device=device)
    mask[0, 0, 7:14, 11] = 1
    mask[0, 1, 19:23, 15] = 1
    identity = mask.new_tensor([[1, 0, 0, 0]])
    rotate90 = mask.new_tensor([[0, 1, 0, 0]])
    aligned, common = align_maps(mask, identity, 32)
    torch.testing.assert_close(aligned, mask)
    torch.testing.assert_close(align_maps(mask, rotate90, 32)[0], torch.rot90(mask, -1, (-2, -1)))
    q = mask[:, :1]
    scores, gain = model(q, aligned, common)
    reflected, other = model(q, aligned.flip(1), common)
    torch.testing.assert_close(scores.flip(1), reflected)
    for old, new in zip(gain, other):
        torch.testing.assert_close(old, new)
    for item in model(q, torch.zeros_like(aligned), common)[1]:
        torch.testing.assert_close(item, torch.ones_like(item))


def main():
    torch.set_num_threads(1)
    trial.previous.trial.rigid.shared.configure()
    trial.previous.trial.CAP.base.previous.seed_everything(SEED)
    device = torch.device('cuda')
    output = OUT / 'RESULTS.json'
    if output.exists():
        raise FileExistsError(output)
    OUT.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    poses = json.loads((outline.reference.OUT / 'VERIFIED_POSES.json').read_text(encoding='utf-8'))
    _, data = prior.load_corpus(device)
    masks = data['target_masks'][:, 0].float()
    bq = prior.checkpoint_model(device).bq
    model = Matcher(bq).to(device)
    preflight(model, device)
    train_groups, test_groups = (trial.sources(data, split) for split in ('train', 'test'))
    print(json.dumps({'preflight': 'verified clockwise grid; swap equivariance; neutral identical templates',
                      'train_sources': len(train_groups), 'test_sources': len(test_groups)}), flush=True)
    history = fit(model, data, masks, train_groups, poses, device)
    torch.save({'model': model.state_dict(), 'step': STEPS}, OUT / 'MODEL.pt')
    metrics = evaluate(model, data, masks, test_groups, poses, device)
    report = {'steps': STEPS, 'batch_cases': SOURCES_PER_STEP * 3, 'train_sources': len(train_groups),
              'test_sources': len(test_groups), 'train_pose': 'verified shared similarity fit from the outer contour',
              'estimation': 'existing filled-outline correlation, no synthetic pose at inference',
              'weights': 'shared template difference times local unexplained ink and learned feature confidence',
              'history': history, **metrics, 'seconds': round(time.monotonic() - start, 1)}
    output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({name: {k: val for k, val in row.items() if k != 'spatial'} for name, row in metrics.items()}),
          flush=True)


if __name__ == '__main__':
    main()
