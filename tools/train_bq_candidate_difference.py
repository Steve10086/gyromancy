#!/usr/bin/env python3
"""Test a spatial BQ gate driven by differences between candidate responses."""

import json
import math
import time
from collections import defaultdict

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_template_context as previous


prior = previous.prior
OUT = previous.OUT.parent / 'bq_candidate_difference_200'
STEPS = 200
SOURCES_PER_STEP = 16
SPATIAL_LOSS_WEIGHT = .35
VARIANTS = ('a', 'b', 'missing')


class CandidateDifference(previous.TemplateConditioning):
    def __init__(self, channels):
        super().__init__(channels)
        width = previous.WIDTH
        self.spatial_gate = nn.Sequential(nn.Linear(2 * width, width, bias=False), nn.SiLU(),
                                          nn.Linear(width, 1, bias=False))
        nn.init.zeros_(self.spatial_gate[-1].weight)
        self.local_match = nn.Linear(2 * width, 1)

    def forward(self, feature, bank, gated=True):
        templates, keys, values, tw = bank
        count, sites = templates.shape[1:3]
        side = min(previous.QUERY_SIDE, *feature.shape[-2:])
        q = self.query_projection(previous.spatial_tokens(feature, side))
        heads = self.heads(q + self.positions(side, feature.device))
        dots = (heads @ keys.transpose(-2, -1)) * heads.shape[-1] ** -.5
        attention = dots.unflatten(-1, (count, sites)).softmax(-1)
        responses = torch.einsum('bhpnt,bhntd->bnphd', attention, values.unflatten(2, (count, sites))).flatten(-2)
        # Compare candidate responses at the same query site. Identical
        # candidates give exactly zero contrast, hence a neutral gate.
        contrast = (responses.amax(1) - responses.amin(1))
        site_logits = self.spatial_gate(torch.cat((contrast, contrast * F.normalize(q, dim=-1)), dim=-1)).squeeze(-1)
        actual_gain = 1 + .75 * site_logits.tanh()
        gain = actual_gain if gated else torch.ones_like(actual_gain)
        pyramid_gain = F.interpolate(gain.reshape(len(feature), 1, side, side),
                                     size=feature.shape[-2:], mode='bilinear', align_corners=False)
        feature = feature * pyramid_gain

        q = self.query_projection(previous.spatial_tokens(feature, side))
        qw = (self.query_weight(q).squeeze(-1) + gain.log()).softmax(-1)
        cosine = torch.einsum('bpd,bntd->bnpt', F.normalize(q, dim=-1), F.normalize(templates, dim=-1))
        coverage = (cosine.amax(-1) * qw[:, None]).sum(-1)
        support = (cosine.amax(-2) * tw).sum(-1)
        q_summary = (q * qw[..., None]).sum(1)[:, None]
        t_summary = (templates * tw[..., None]).sum(2)
        comparison = ((q_summary - t_summary).abs(), q_summary * t_summary,
                      coverage[..., None], support[..., None])
        match_q = F.normalize(q, dim=-1)[:, None]
        match_t = F.normalize(responses, dim=-1)
        local = self.local_match(torch.cat((match_q * match_t, (match_q - match_t).abs()), -1)).squeeze(-1)
        local_score = (local * qw[:, None]).sum(-1)
        return feature, torch.cat(comparison, dim=-1), local_score, site_logits, gain, qw


class Matcher(previous.ContextMatcher):
    def __init__(self, bq):
        super().__init__(bq, across_templates=True)
        self.levels = nn.ModuleList(CandidateDifference(cross.channels) for cross in bq.cross)

    def forward(self, query, prepared, gated=True):
        feature = self.stem(query)
        evidence, local, gates, gains, weights = [], [], [], [], []
        for stage, layer, bank in zip(self.stages, self.levels, prepared):
            feature, info, score, gate, gain, weight = layer(stage(feature, None), bank, gated)
            evidence.append(info)
            local.append(score)
            gates.append(gate)
            gains.append(gain)
            weights.append(weight)
        logits = self.readout(torch.cat(evidence, dim=-1)).squeeze(-1) + torch.stack(local).mean(0)
        return logits, gates, gains, weights


def sources(data, split):
    rows = data['rows']
    groups = defaultdict(dict)
    lookup = data['templates_by_family']
    for i in data['partitions'][split]:
        row = rows[i]
        bucket = groups[row['source_case']]
        if row['variant'] in bucket:
            raise ValueError('Duplicate variant')
        bucket[row['variant']] = i
    return [(name, tuple(group[v] for v in VARIANTS),
             [lookup[rows[group['a']]['family'], side] for side in VARIANTS[:2]])
            for name, group in sorted(groups.items())]


def batches(data, groups, device):
    by_shape = defaultdict(list)
    for name, ids, candidates in groups:
        query = torch.cat([previous.rec.base.get_query(data, index, device) for index in ids])
        by_shape[query.shape[-2:]].append((name, candidates, query))
    for subset in by_shape.values():
        for start in range(0, len(subset), 8):
            names, candidates, query = zip(*subset[start:start + 8])
            yield names, torch.tensor(candidates, device=device), torch.stack(query)


def masks(query):
    a, b, missing = query[:, :, 0].bool().unbind(1)
    shared = a & b & missing
    exclusive_a, exclusive_b = a & ~b & ~missing, b & ~a & ~missing
    return torch.stack((exclusive_a, exclusive_b, exclusive_a | exclusive_b), dim=1), shared


def spatial_means(signal, regions, common):
    count = len(regions)
    side = math.isqrt(signal.shape[-1])
    regions = F.adaptive_avg_pool2d(regions.float().flatten(0, 1)[:, None], (side, side)).flatten(1)
    common = F.adaptive_avg_pool2d(common.float()[:, None], (side, side)).flatten(1).repeat_interleave(3, 0)
    valid = regions.sum(1) > 0
    focus = (signal.float() * regions).sum(1) / regions.sum(1).clamp_min(1e-8)
    reference = (signal.float() * common).sum(1) / common.sum(1).clamp_min(1e-8)
    return focus.reshape(count, 3), reference.reshape(count, 3), valid.reshape(count, 3)


def batch_loss(logits, gates, query):
    region, common = masks(query)
    targets = logits.new_tensor(((1., 0.), (0., 1.), (.5, .5))).repeat(len(query), 1)
    focus_cost = []
    for gate in gates:
        focus, shared, valid = spatial_means(gate, region, common)
        margin = focus - shared
        visible = F.softplus(.4 - margin[:, :2]) * valid[:, :2]
        missing = (F.smooth_l1_loss(margin[:, 2], torch.zeros_like(margin[:, 2]), reduction='none')
                   * valid[:, 2])
        focus_cost.append(visible.sum() / valid[:, :2].sum().clamp_min(1)
                          + .5 * missing.sum() / valid[:, 2].sum().clamp_min(1))
    rank = prior.objective(logits, targets)
    spatial = torch.stack(focus_cost).mean()
    return rank + SPATIAL_LOSS_WEIGHT * spatial, rank.detach(), spatial.detach()


def train(model, data, templates, groups, device):
    optimizer = torch.optim.AdamW(model.parameters(), lr=4e-4, weight_decay=previous.post.WD)
    history = []
    rng = np.random.default_rng(prior.SEED + 204)
    for step in range(STEPS):
        model.train()
        selected = [groups[i] for i in rng.choice(len(groups), SOURCES_PER_STEP, replace=False)]
        rate = 7e-5 + 3.3e-4 * min(1., (step + 1) / 12) * .5 * (1 + math.cos(math.pi * step / STEPS))
        optimizer.param_groups[0]['lr'] = rate
        optimizer.zero_grad(set_to_none=True)
        row = {'rank_loss': 0., 'spatial_loss': 0.}
        for _, ids, query in batches(data, selected, device):
            bank = model.prepare(templates, ids.repeat_interleave(3, 0))
            logits, gate, _, _ = model(query.flatten(0, 1), bank)
            loss, rank, spatial = batch_loss(logits, gate, query)
            if not torch.isfinite(loss):
                raise ValueError('Non-finite ranking or spatial loss')
            share = len(query) / SOURCES_PER_STEP
            (loss * share).backward()
            row['rank_loss'] += float(rank) * share
            row['spatial_loss'] += float(spatial) * share
        torch.nn.utils.clip_grad_norm_(model.parameters(), 5., error_if_nonfinite=True)
        optimizer.step()
        if (step + 1) % 25 == 0:
            history.append({'step': step + 1, **row})
            print(json.dumps(history[-1]), flush=True)
    return history


def readout_summary(rows):
    return {**prior.summarize(rows), **previous.paired_outlines(rows)}


@torch.inference_mode()
def evaluate(model, data, templates, groups, device):
    model.eval()
    scores = {name: [] for name in ('gated', 'gate_disabled')}
    spatial = {name: [defaultdict(list) for _ in model.levels] for name in scores}
    picture = None
    for names, ids, query in batches(data, groups, device):
        bank = model.prepare(templates, ids.repeat_interleave(3, 0))
        region, common = masks(query)
        for name in scores:
            logits, _, gains, weights = model(query.flatten(0, 1), bank, gated=name == 'gated')
            logits = logits.unflatten(0, (len(query), 3)).tolist()
            for example, cases in zip(names, logits):
                for variant, (a, b) in zip(VARIANTS, cases):
                    scores[name].append({'source_case': example, 'variant': variant, 'logit_a': a, 'logit_b': b})
            for i, (gain, weight) in enumerate(zip(gains, weights)):
                for label, value in [('feature_gain', gain), ('readout_weight', weight * weight.shape[1])]:
                    focus, shared, valid = spatial_means(value, region, common)
                    for key, mask in [('visible', valid[:, :2]), ('missing', valid[:, 2:])]:
                        columns = slice(0, 2) if key == 'visible' else slice(2, 3)
                        points = torch.stack((focus[:, columns][mask], shared[:, columns][mask]), 1)
                        spatial[name][i][label + '_' + key].extend(points.tolist())
            if name == 'gated' and 'test_014_32_0' in names:
                index = names.index('test_014_32_0')
                voxels = gains[0].unflatten(0, (len(query), 3))[index]
                picture = (query[index].cpu(), region[index].cpu(), voxels.cpu())
    results = {}
    for name, predictions in scores.items():
        previous.trial.probe.write_csv(OUT / f'PAIRS_{name}.csv', predictions)
        results[name] = readout_summary(predictions)
        results[name]['spatial'] = []
        for i, level in enumerate(spatial[name], 1):
            entry = {'level': i}
            for key, pairs in level.items():
                data_array = np.array(pairs)
                focus, shared = data_array.mean(0)
                entry[key] = {'samples': len(data_array), 'difference_region_mean': float(focus),
                              'shared_region_mean': float(shared), 'ratio': float(focus / shared),
                              'difference_region_higher': int((data_array[:, 0] > data_array[:, 1]).sum())}
            results[name]['spatial'].append(entry)
    return results, picture


def visualize(picture):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    query, region, gate = picture
    side = math.isqrt(gate.shape[-1])
    fig, axes = plt.subplots(3, 3, figsize=(8, 8), layout='constrained')
    grid = gate.reshape(3, side, side)
    limit = max(.05, float((grid - 1).abs().max()))
    for i, name in enumerate(('Stroke A', 'Stroke B', 'Stroke missing')):
        axes[i, 0].imshow(1 - query[i, 0], cmap='gray', vmin=0, vmax=1)
        axes[i, 0].set_title(name)
        axes[i, 1].imshow(1 - region[i].float(), cmap='gray', vmin=0, vmax=1)
        axes[i, 1].set_title('Difference region')
        heat = axes[i, 2].imshow(grid[i], cmap='coolwarm', vmin=1 - limit, vmax=1 + limit,
                                interpolation='nearest')
        axes[i, 2].set_title('First-stage feature gain')
        fig.colorbar(heat, ax=axes[i, 2], shrink=.72)
    for ax in axes.flat:
        ax.set_axis_off()
    fig.savefig(OUT / 'SAME_OUTLINE_GAIN.png', dpi=145)
    plt.close(fig)


@torch.inference_mode()
def preflight(model, templates, data, group, device):
    _, ids, query = next(batches(data, [group], device))
    q = query.flatten(0, 1)
    ids = ids.repeat_interleave(3, 0)
    same = model.prepare(templates, ids[:, :1].expand(-1, 2))
    for gain in model(q, same)[2]:
        torch.testing.assert_close(gain, torch.ones_like(gain), rtol=0, atol=1e-6)
    values = model(q, model.prepare(templates, ids))
    reordered = model(q, model.prepare(templates, ids.flip(1)))
    torch.testing.assert_close(values[0].flip(1), reordered[0], rtol=1e-5, atol=1e-6)
    for original, swapped in zip(values[2], reordered[2]):
        torch.testing.assert_close(original, swapped, rtol=1e-5, atol=1e-6)


def main():
    torch.set_num_threads(1)
    previous.trial.rigid.shared.configure()
    previous.trial.staged.SWEEP.install_cache()
    previous.trial.CAP.base.previous.seed_everything(prior.SEED + 204)
    device = torch.device('cuda')
    output = OUT / 'RESULTS.json'
    if output.exists():
        raise FileExistsError(output)
    OUT.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    _, data = prior.load_corpus(device)
    encoder = prior.checkpoint_model(device).bq.eval().requires_grad_(False)
    templates = [level.clone() for level in previous.template_features(encoder, data['target_masks'])]
    model = Matcher(encoder).to(device).requires_grad_(True)
    checkpoint = previous.OUT / 'template_interaction.pt'
    state = torch.load(checkpoint, map_location='cpu', weights_only=True)
    incompatible = model.load_state_dict(state['model'], strict=False)
    if incompatible.unexpected_keys or any('.spatial_gate.' not in key and '.local_match.' not in key
                                           for key in incompatible.missing_keys):
        raise ValueError('Base matcher and new matcher disagree')
    train_cases, test_cases = (sources(data, split) for split in ('train', 'test'))
    preflight(model.eval(), templates, data, train_cases[0], device)
    print(json.dumps({'preflight': 'identical candidates give neutral gates; swapping candidates swaps scores only',
                      'train_sources': len(train_cases), 'test_sources': len(test_cases),
                      'cases_per_step': SOURCES_PER_STEP * 3}), flush=True)
    history = train(model, data, templates, train_cases, device)
    preflight(model.eval(), templates, data, test_cases[0], device)
    torch.save({'model': model.state_dict(), 'step': STEPS}, OUT / 'MODEL.pt')
    result, picture = evaluate(model, data, templates, test_cases, device)
    report = {'steps': STEPS, 'batch_cases': SOURCES_PER_STEP * 3, 'spatial_loss_weight': SPATIAL_LOSS_WEIGHT,
              'checkpoint': str(checkpoint), 'train_sources': len(train_cases), 'test_sources': len(test_cases),
              'inputs': 'same-outline cases, native square, no resampling', 'history': history, **result,
              'seconds': round(time.monotonic() - start, 1)}
    output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    if picture:
        visualize(picture)
    print(json.dumps({name: {k: v for k, v in record.items() if k != 'spatial'}
                      for name, record in result.items()}), flush=True)


if __name__ == '__main__':
    main()
