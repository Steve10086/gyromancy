#!/usr/bin/env python3
"""Measure where a trained template bank changes the BQ query pyramid."""

import json
import math
from collections import defaultdict

import numpy as np
import torch
from torch.nn import functional as F

import train_bq_template_context as experiment


OUT = experiment.OUT
prior = experiment.prior
SIDES = ('a', 'b', 'missing')


def regions(images):
    first, second, shared = images[:, 0].bool()
    # Identical outline and pose, so the differing pixels identify the connector.
    return torch.stack(((first ^ second) & ~shared, first & second & shared)).float()[:, None]


def region_mean(values, masks):
    side = math.isqrt(values.shape[-1])
    weights = F.adaptive_avg_pool2d(masks, (side, side)).flatten(1)
    if weights.shape[-1] != values.shape[-1] or (weights.sum(1) == 0).any():
        raise ValueError('Empty or incompatible spatial comparison region')
    weights = weights / weights.sum(1, keepdim=True)
    return (values @ weights.T).cpu().numpy()


def inspect_position(layer, feature, bank):
    """Recover the attention weights and the signed gain used in forward()."""
    _, keys, values, _ = bank
    side = min(experiment.QUERY_SIDE, *feature.shape[-2:])
    query = layer.query_projection(experiment.spatial_tokens(feature, side))
    heads = layer.heads(query + layer.positions(side, feature.device))
    attention = ((heads @ keys.transpose(-2, -1)) * heads.shape[-1] ** -.5).softmax(-1)
    update = layer.residual((attention @ values).transpose(1, 2).flatten(2))
    gain = F.interpolate(update.transpose(1, 2).unflatten(2, (side, side)), size=feature.shape[-2:],
                         mode='bilinear', align_corners=False).tanh()
    projected = layer.query_projection(experiment.spatial_tokens(feature * (1 + gain), side))
    readout = layer.query_weight(projected).squeeze(-1).softmax(-1)
    return attention, gain, readout


def pooled_magnitude(feature, side):
    energy = feature.square().mean(1, keepdim=True)
    return F.adaptive_avg_pool2d(energy, (side, side)).flatten(1).sqrt()


def collect_pyramid(model, query, joint, local, input_regions, template_regions):
    feature = local_feature = model.stem(query)
    evidence = []
    statistics = []
    images = []
    for stage, layer, bank, restricted in zip(model.stages, model.levels, joint, local):
        before = stage(feature, None)
        attention, gain, importance = inspect_position(layer, before, bank)
        _, local_gain, _ = inspect_position(layer, before, restricted)
        feature, metrics = layer(before, bank)
        torch.testing.assert_close(feature, before * (1 + gain), rtol=1e-4, atol=2e-6)
        local_before = stage(local_feature, None)
        _, propagated_local_gain, local_importance = inspect_position(layer, local_before, restricted)
        local_feature = local_before * (1 + propagated_local_gain)
        evidence.append(metrics)
        side = math.isqrt(importance.shape[1])

        # The branch combines both templates. Their separate attention masses
        # show whether a query site favors the template with the visible stroke.
        candidate = attention.mean(1).unflatten(-1, (2, experiment.TEMPLATE_SIDE ** 2))
        advantage = candidate.sum(-1).diff(dim=-1).squeeze(-1).neg()
        gain_magnitude = pooled_magnitude(gain, side)
        peer_gain = pooled_magnitude(gain - local_gain, side)
        changed = pooled_magnitude(feature - local_feature, side)
        original = pooled_magnitude(local_feature, side)
        q_sign = torch.tensor([1, -1], device=query.device)[:, None]

        # Compare template positions separately. Marginalize over query sites
        # at which the paired input variants have different ink.
        q_region = F.adaptive_avg_pool2d(input_regions[:1], (side, side)).flatten()
        q_region = q_region / q_region.sum()
        key_attention = (candidate * q_region[None, :, None, None]).sum(1)
        key_attention = (key_attention / key_attention.sum(-1, keepdim=True)).mean(0)
        template_delta = (bank[0] - restricted[0]).square().mean(-1).sqrt()[0]
        statistics.append({
            'query_readout_weight': region_mean(importance * side ** 2, input_regions),
            'query_readout_without_template_interaction': region_mean(local_importance * side ** 2, input_regions),
            'query_readout_change_from_template_interaction': region_mean(
                (importance - local_importance).abs() * side ** 2, input_regions),
            'query_gate_rms': region_mean(gain_magnitude, input_regions),
            'query_gate_spatial_cv': (gain_magnitude.std(1, correction=0) / gain_magnitude.mean(1)).cpu().numpy(),
            'query_gate_change_from_template_interaction': region_mean(peer_gain, input_regions),
            'query_feature_change_from_template_interaction': region_mean(changed, input_regions),
            'query_feature_size_without_template_interaction': region_mean(original, input_regions),
            'attention_correct_template_advantage_clear': region_mean(advantage[:2] * q_sign, input_regions),
            'attention_candidate_difference_missing': region_mean(advantage[2:].abs(), input_regions),
            'attention_on_template_tokens': region_mean(key_attention * experiment.TEMPLATE_SIDE ** 2, template_regions),
            'template_token_change_from_interaction': region_mean(template_delta, template_regions),
        })
        images.append({'readout': importance[0].reshape(side, side).cpu().numpy() * side ** 2,
                       'peer_gain': peer_gain[0].reshape(side, side).cpu().numpy(),
                       'template_delta_a': template_delta[0].reshape(experiment.TEMPLATE_SIDE, -1).cpu().numpy(),
                       'advantage': advantage[0].reshape(side, side).cpu().numpy()})
    logits = model.readout(torch.cat(evidence, dim=-1)).squeeze(-1)
    return statistics, images, logits


def summarize(records):
    rows = []
    for level, batch in enumerate(zip(*records), 1):
        result = {'level': level}
        for key in batch[0]:
            values = np.stack([row[key] for row in batch])
            if values.ndim == 2:
                result[key] = float(values.mean())
                continue
            difference, common = values.mean(axis=(0, 1))
            per_source = values.mean(axis=1)
            result[key] = {'different': float(difference), 'shared': float(common),
                           'fraction_sources_higher_at_difference': float((per_source[:, 0] > per_source[:, 1]).mean())}
        rows.append(result)
    return rows


def overview(path, query, inputs, templates, example, views):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(2, 4, figsize=(12, 6), layout='constrained')
    for ax, mask, title in zip(axes[0], [*templates[:2, 0], query[0, 0], inputs[0, 0]],
                               ('Template A', 'Template B', 'Input A', 'Differing ink (A vs B)')):
        ax.imshow(1 - mask.cpu().numpy(), cmap='gray', interpolation='nearest', vmin=0, vmax=1)
        ax.set_title(title)
    first = views[0]
    plots = [('template_delta_a', 'Template A token change', 'magma'),
             ('peer_gain', 'Input gain change', 'magma'),
             ('readout', 'Input readout weight', 'viridis'),
             ('advantage', 'Attention preference for A', 'coolwarm')]
    for ax, (key, title, cmap) in zip(axes[1], plots):
        plot = first[key]
        options = {'vmin': 0}
        if key == 'advantage':
            limit = max(.025, float(np.abs(plot).max()))
            options = {'vmin': -limit, 'vmax': limit}
        im = ax.imshow(plot, cmap=cmap, interpolation='nearest', **options)
        ax.set_title(title)
        fig.colorbar(im, ax=ax, shrink=.68)
    for ax in axes.flat:
        ax.set_axis_off()
    fig.suptitle(f'{example}  |  First pyramid level, same weights with or without template interaction')
    fig.savefig(path, dpi=145)
    plt.close(fig)


@torch.inference_mode()
def main():
    torch.set_num_threads(1)
    experiment.trial.rigid.shared.configure()
    device = torch.device('cuda')
    _, data = prior.load_corpus(device)
    encoder = prior.checkpoint_model(device).bq.eval()
    model = experiment.ContextMatcher(encoder, True).to(device).eval()
    source = OUT / 'template_interaction.pt'
    checkpoint = torch.load(source, map_location=device, weights_only=True)
    if checkpoint['step'] != experiment.STEPS:
        raise ValueError('Audit requires the completed checkpoint')
    model.load_state_dict(checkpoint['model'])
    features = experiment.template_features(encoder, data['target_masks'])
    groups = defaultdict(dict)
    manifests = data['rows']
    lookup = data['templates_by_family']
    for i in data['partitions']['test']:
        row = manifests[i]
        groups[row['source_case']][row['variant']] = i
    measurements = {'distorted_inputs': [], 'canonical_inputs': []}
    example = 'test_014_32_0'
    for case, variants in sorted(groups.items()):
        template = manifests[variants['a']]['family']
        ids = torch.tensor([[lookup[template, side] for side in ('a', 'b')]], device=device)
        t_images = data['target_masks'][[lookup[template, side] for side in ('a', 'b', 'common')]].float()
        t_regions = regions(t_images)
        joint = model.prepare(features, ids)
        local = [layer.prepare(level[ids], False) for layer, level in zip(model.levels, features)]
        query = torch.cat([experiment.rec.base.get_query(data, variants[side], device) for side in SIDES])
        q_regions = regions(query)
        stats, view, scores = collect_pyramid(model, query, joint, local, q_regions, t_regions)
        torch.testing.assert_close(scores, model(query, joint), rtol=1e-4, atol=2e-6)
        measurements['distorted_inputs'].append(stats)
        if case == example:
            overview(OUT / 'ATTENTION_EXAMPLE.png', query, q_regions, t_images, case, view)
        if case == min(key for key in groups if key.startswith(template + '_')):
            stats, _, _ = collect_pyramid(model, t_images, joint, local, t_regions, t_regions)
            measurements['canonical_inputs'].append(stats)
    report = {'checkpoint': str(source), 'variant_count_per_source': len(SIDES),
              'region_order': ['differing_connector_ink', 'shared_ink'],
              'contrast': 'same checkpoint; template self-attention across bank or within each template',
              'example': example}
    for label, levels in measurements.items():
        report[label] = {'sources': len(levels), 'measurements': summarize(levels)}
    (OUT / 'ATTENTION_AUDIT.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({label: len(levels) for label, levels in measurements.items()}), flush=True)


if __name__ == '__main__':
    main()
