#!/usr/bin/env python3
"""Test candidate context and local comparisons with the projection head held fixed."""

from collections import Counter
import json

import numpy as np
import torch
import torch.nn.functional as F

import train_bq_verified_kept_views as views


reference, edited, trial, original = views.reference, views.edited, views.trial, views.original
OUT = views.OUT / 'ranking_diagnostic'


def pair_evidence(query, masks, smooth=False):
    """Compare two candidates at pixels where their projected ink differs."""
    if smooth:
        query = F.avg_pool2d(query, 3, stride=1, padding=1)
        masks = F.avg_pool2d(masks, 3, stride=1, padding=1)
    a, b = masks[:, :, None], masks[:, None, :]
    difference = a - b
    weight = difference.abs()
    error_advantage = difference * (2 * query[:, :, None] - a - b)
    return (error_advantage * weight).sum((-1, -2)) / weight.sum((-1, -2)).clamp_min(1e-6)


def local_error(query, pair, smooth=False):
    if smooth:
        pair = F.avg_pool2d(pair, 3, stride=1, padding=1)
        query = F.avg_pool2d(query, 3, stride=1, padding=1)
    a, b = pair.unbind(1)
    delta = a - b
    w = delta.abs()
    return (delta * (2 * query[:, 0] - a - b) * w).sum((-1, -2)) / w.sum((-1, -2)).clamp_min(1e-6)


def rank(scores, truth):
    order = scores.argsort(dim=1, descending=True)
    return order[:, 0], (order.eq(truth[:, None]).int().argmax(1) + 1)


@torch.inference_mode()
def evaluate(model, data, indices, device):
    model.eval()
    names = sorted(data['split']['val'])
    positions = {name: j for j, name in enumerate(names)}
    ids = [data['name_index'][name] for name in names]
    masks = data['target_masks']
    cached = trial.bank_views(model, masks[ids])
    cache = edited.correction.validation_bank(data, edited.correction.build_raster_bank(masks))
    choose = edited.audit.choose_angles(cache)
    prior_weight = edited.audit.OLD_WEIGHT
    items = [(i, [positions[data['rows'][i]['structure']]]) for i in indices]
    captures = []
    results = []
    width = model.log_geom_gain.exp()
    handle = model.scorer.register_forward_hook(lambda _module, _inputs, output: captures.append(output.squeeze(-1)))
    try:
        for part in original.main.post.frozen.grouped_batches(data, items, 8):
            captures.clear()
            query = original.previous.batch_queries(data, part, device)
            state = model.encode_query(query)
            quarters, prior = choose(query, state)
            pieces, residuals = [], []
            for start in range(0, len(ids), 16):
                target = trial.select_view([t[start:start + 16] for t in cached], quarters[:, start:start + 16], len(query))
                projected, _, residual = model.compare(state, target, 1.)
                pieces.append(projected)
                residuals.append(residual)
            projected = torch.cat(pieces, dim=1)
            residual = torch.cat(residuals, dim=1)
            truth = torch.tensor([t[0] for _, t in part], device=device)
            batch = torch.arange(len(query), device=device)
            logit = model.score(query, state, projected, residual)
            mlp = captures[0]
            overlap = (logit - mlp) / width
            full = logit + prior_weight * prior
            geometry = logit - mlp + prior_weight * prior
            variants = {'full': full, 'neural_only': mlp, 'no_fixed_prior': logit,
                        'prewarp_only': prior, 'postwarp_only': overlap, 'geometry_only': geometry}
            predictions, ranks = {}, {}
            for key, value in variants.items():
                p, r = rank(value, truth)
                predictions[key], ranks[key] = p.tolist(), r.tolist()

            for pool, candidates in [('full8', full.topk(8).indices), ('full32', full.topk(32).indices),
                                     ('prior8', prior.topk(8).indices), ('prior32', prior.topk(32).indices)]:
                batch_index = batch[:, None]
                projected_part = projected[batch_index, candidates]
                scores = model.score(query, state, projected_part, residual[batch_index, candidates])
                scores += prior_weight * prior[batch_index, candidates]
                prediction = candidates.gather(1, scores.argmax(1, keepdim=True)).squeeze(1)
                predictions[f'{pool}_same_scorer'] = prediction.tolist()
                ranks[f'{pool}_available'] = candidates.eq(truth[:, None]).any(1).tolist()
                if pool == 'full8':
                    for key, smooth in [('local_only', False), ('local_smooth_only', True)]:
                        comparison = pair_evidence(query, projected_part[:, :, 0], smooth)
                        choice = candidates.gather(1, comparison.mean(-1).argmax(1, keepdim=True)).squeeze(1)
                        predictions[key] = choice.tolist()

            top = torch.tensor(predictions['full'], device=device)
            shortlist = full.topk(32).indices.tolist()
            pair = projected[batch[:, None], torch.stack((truth, top), 1), 0]
            margins = {key: (value[batch, truth] - value[batch, top]).tolist()
                       for key, value in {**variants, 'prior_part': prior * prior_weight, 'overlap_part': logit - mlp}.items()}
            margins['local'] = local_error(query, pair).tolist()
            margins['local_smooth'] = local_error(query, pair, True).tolist()
            for j, (index, _) in enumerate(part):
                r = data['rows'][index]
                result = {'index': index, 'structure': r['structure'], 'resolution': int(r['resolution']),
                          'prediction': {key: names[value[j]] for key, value in predictions.items()},
                          'shortlist': [names[position] for position in shortlist[j]],
                          'rank': {key: value[j] for key, value in ranks.items()},
                          'true_minus_full_winner': {key: value[j] for key, value in margins.items()}}
                results.append(result)
    finally:
        handle.remove()
    return results


def summarize(rows, parent):
    n = len(rows)
    correct = Counter()
    same_family_wrong = Counter()
    for row in rows:
        truth = row['structure']
        for key, pred in row['prediction'].items():
            correct[key] += pred == truth
            same_family_wrong[key] += pred != truth and parent[pred] == parent[truth]
    full_errors = [r for r in rows if r['prediction']['full'] != r['structure']]
    family_errors = [r for r in full_errors if parent[r['structure']] == parent[r['prediction']['full']]]
    breakdown = {}
    for label, group in [('all', full_errors), ('family', family_errors)]:
        keys = rows[0]['true_minus_full_winner']
        breakdown[label] = {'cases': len(group), 'signs_favoring_truth': {
            k: sum(r['true_minus_full_winner'][k] > 1e-6 for r in group) for k in keys}, 'median_margins': {
            k: float(np.median([r['true_minus_full_winner'][k] for r in group])) if group else None for k in keys}}
    available = {key: sum(bool(r['rank'][key]) for r in rows)
                 for key in rows[0]['rank'] if key.endswith('_available')}
    switched = {}
    for key in rows[0]['prediction']:
        switched[key] = [sum((r['prediction'][a] == r['structure']) and (r['prediction'][b] != r['structure']) for r in rows)
                         for a, b in [(key, 'full'), ('full', key)]]
    return {'cases': n, 'top1': dict(correct), 'same_family_wrong': dict(same_family_wrong),
            'retrieved': available, 'changed_correct_wrong_vs_full': switched, 'fixed_wrong_rival': breakdown}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    device, base, _, model, _ = trial.prepare()
    data, probe = reference.evaluation.bank_data(base, device)
    verified = [i for i in probe if reference.verified(data['rows'][i])]
    model.load_state_dict(torch.load(views.OUT / 'MORE_VIEWS.pt', map_location='cpu', weights_only=True)['model'])
    atlas = views.OUT.parent / 'bq_kept_verified_review'
    factor = json.loads((atlas / 'FACTORS.json').read_text())
    matched = list(map(int, factor['matched_ranks']['full']))
    sets = {'verified_full': verified}
    for kind in ('canonical', 'length'):
        sets[kind] = []
        for i in matched:
            image = atlas.parent / 'bq_kept_factor_diag' / 'cases' / kind / 'true' / f'{i}.png'
            sets[kind].append(len(data['rows']))
            data['rows'].append(dict(data['rows'][i], image_path=str(image.resolve())))
    results = {}
    for kind, indices in sets.items():
        rows = evaluate(model, data, indices, device)
        summary = summarize(rows, data['parents'])
        results[kind] = {'all': summary, 'by_resolution': {str(side): summarize([r for r in rows if r['resolution'] == side], data['parents'])
                                                         for side in (16, 24, 32, 48)}, 'rows': rows}
        print(json.dumps({'condition': kind, 'top1': summary['top1'], 'retrieved': summary['retrieved'],
                          'family_errors': summary['fixed_wrong_rival']['family']}), flush=True)
    if results['verified_full']['all']['top1']['full'] != 291:
        raise ValueError('The fixed baseline differs from the stored evaluation')
    (OUT / 'RESULTS.json').write_text(json.dumps(results, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
