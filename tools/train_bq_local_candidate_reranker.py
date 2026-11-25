#!/usr/bin/env python3
"""Train a local pair comparator on frozen BQ projections and rerank the original top eight."""

from collections import Counter, defaultdict
import json
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_verified_kept_views as views


reference, kept, edited, trial, original = views.reference, views.kept, views.edited, views.trial, views.original
OUT = views.OUT.parent / 'bq_local_candidate_reranker'
SOURCE = views.OUT / 'MORE_VIEWS.pt'
TOP_K = 8
CASES_PER_SIDE = 1024
STEPS = 360
BATCH = 32
SEED = 17361
WEIGHTS = (0., .25, .5, 1., 2., 4., 8.)


class PairReadout(nn.Module):
    """Compare aligned patches before summing them; reversing candidates reverses the score."""

    def __init__(self):
        super().__init__()
        self.patch = nn.Sequential(nn.Conv2d(7, 16, 3, padding=1), nn.SiLU(),
                                   nn.Conv2d(16, 16, 3, dilation=2, padding=2), nn.SiLU(),
                                   nn.Conv2d(16, 2, 1))

    def forward(self, query, first, second):
        a, af = first.unbind(1)
        b, bf = second.unbind(1)
        delta = a - b
        distance = delta.abs()
        q = query[:, 0]
        ab = torch.stack((q, a, b, af, bf, delta, distance), dim=1)
        ba = torch.stack((q, b, a, bf, af, -delta, distance), dim=1)
        forward, backward = self.patch(torch.cat((ab, ba))).chunk(2)
        local = .5 * (forward[:, 0] - backward[:, 0])
        importance = (.5 * (forward[:, 1] + backward[:, 1])).sigmoid()
        weights = F.max_pool2d(distance[:, None], 3, stride=1, padding=1)[:, 0] * importance
        return (weights * local).sum((-2, -1)) / weights.sum((-2, -1)).clamp_min(1e-6)


def channels(query, state, alignment):
    masks, projected_detail = alignment[:, :, 0], alignment[:, :, 1:]
    q = F.interpolate(state[2].float(), query.shape[-2:], mode='bilinear', align_corners=False)
    similarity = (F.normalize(q, dim=1)[:, None] * F.normalize(projected_detail, dim=2)).sum(2)
    return torch.stack((masks, similarity), dim=2).half()


def training_cases(base, audit, device):
    archive = json.loads((views.LABELS / 'SUMMARY.json').read_text(encoding='utf8'))
    combined, labels, _, _ = edited.catalogue(base, audit, device)
    data, start = kept.extend(combined, labels, device, reference.verified, labels_dir=views.LABELS)
    boundary = len(data['rows']) - archive['new_views']
    old = kept.KeptSampler(base, data, start, stop=boundary)
    sampler = views.MoreViews(old, data, start, boundary)
    collected = defaultdict(dict)
    heldout = set(archive['protected_groups'])
    for step in range(700, 1000):
        example, _ = sampler.next(step)
        for i, candidates in example:
            if i < start:
                continue
            row = data['rows'][i]
            side = int(row['resolution'])
            if row['split'] != 'train' or row['source_case'] in heldout:
                raise ValueError('A development or validation view entered training')
            if len(collected[side]) < CASES_PER_SIDE:
                collected[side].setdefault(i, candidates)
        if sum(map(len, collected.values())) == 4 * CASES_PER_SIDE:
            break
    if sum(map(len, collected.values())) != 4 * CASES_PER_SIDE:
        raise ValueError('Insufficient verified training views')
    return data, [item for group in collected.values() for item in group.items()]


@torch.inference_mode()
def cache_training(model, data, examples, device):
    chosen = sorted({candidate for _, ids in examples for candidate in ids})
    positions = {identity: j for j, identity in enumerate(chosen)}
    masks = data['target_masks'][chosen]
    bank = edited.correction.build_raster_bank(masks)
    states = trial.bank_views(model, masks)
    groups = defaultdict(list)
    for part in original.main.post.frozen.grouped_batches(data, examples, 16):
        ids = torch.tensor([[positions[i] for i in ids] for _, ids in part], device=device)
        query = original.previous.batch_queries(data, part, device)
        state = model.encode_query(query)
        support = edited.correction.raster_scores(query, bank[ids])
        quarters = edited.correction.raster_vote(support)
        projected, _, _ = model.compare(state, tuple(t[ids, quarters] for t in states), 1.)
        family = data['parents']
        weights = torch.tensor([[3. if family[data['names'][i]] == family[data['names'][ids[0]]] else 1.
                                 for i in ids[1:]] for _, ids in part], device=device)
        groups[query.shape[-1]].append((query.half(), channels(query, state, projected), weights))
    return {side: tuple(torch.cat(values) for values in zip(*parts)) for side, parts in groups.items()}


def train(head, cache, device):
    rng = np.random.default_rng(SEED)
    optimizer = torch.optim.AdamW(head.parameters(), lr=.002, weight_decay=.0001)
    sizes = sorted(cache)
    probabilities = np.array([len(cache[s][0]) for s in sizes], dtype=float)
    probabilities /= probabilities.sum()
    history, recent = [], []
    for k in range(STEPS):
        side = rng.choice(sizes, p=probabilities)
        q, features, weight = cache[side]
        indices = torch.from_numpy(rng.choice(len(q), min(BATCH, len(q)), replace=False)).to(device)
        q, features, weight = q[indices].float(), features[indices].float(), weight[indices]
        q = q.repeat_interleave(TOP_K - 1, dim=0)
        a = features[:, 0].repeat_interleave(TOP_K - 1, dim=0)
        b = features[:, 1:].flatten(0, 1)
        optimizer.zero_grad(set_to_none=True)
        logits = head(q, a, b).reshape_as(weight)
        loss = (F.softplus(-logits) * weight).sum() / weight.sum()
        if not loss.isfinite():
            raise ValueError('Non-finite local training loss')
        loss.backward()
        torch.nn.utils.clip_grad_norm_(head.parameters(), 2., error_if_nonfinite=True)
        optimizer.step()
        recent.append(float(loss.detach()))
        if (k + 1) % 60 == 0:
            history.append({'step': k + 1, 'mean_pair_loss': float(np.mean(recent))})
            recent.clear()
            torch.save({'step': k + 1, 'model': head.state_dict()}, OUT / 'HEAD.pt')
            print(json.dumps(history[-1]), flush=True)
    return history


def tournament(head, query, features):
    a, b = torch.triu_indices(TOP_K, TOP_K, offset=1, device=query.device)
    local = head(query.repeat_interleave(len(a), dim=0), features[:, a].flatten(0, 1),
                 features[:, b].flatten(0, 1)).unflatten(0, (len(query), len(a)))
    matrix = local.new_zeros((len(query), TOP_K, TOP_K))
    matrix[:, a, b], matrix[:, b, a] = local, -local
    return matrix.mean(-1), matrix


@torch.inference_mode()
def predict(model, head, data, indices, device):
    names = sorted(data['split']['val'])
    positions = {name: j for j, name in enumerate(names)}
    ids = [data['name_index'][name] for name in names]
    masks = data['target_masks'][ids]
    bank = edited.correction.build_raster_bank(masks)
    states = trial.bank_views(model, masks)
    items = [(i, [positions[data['rows'][i]['structure']]]) for i in indices]
    rows = []
    for part in original.main.post.frozen.grouped_batches(data, items, 8):
        query = original.previous.batch_queries(data, part, device)
        state = model.encode_query(query)
        support = edited.correction.raster_scores(query, bank)
        quarters = edited.correction.raster_vote(support)
        chunks, residuals = [], []
        for start in range(0, len(ids), 16):
            template = trial.select_view([t[start:start + 16] for t in states], quarters[:, start:start + 16], len(query))
            projection, _, residual = model.compare(state, template, 1.)
            chunks.append(projection)
            residuals.append(residual)
        projection = torch.cat(chunks, dim=1)
        full_score = model.score(query, state, projection, torch.cat(residuals, 1))
        full_score += edited.audit.OLD_WEIGHT * support.amax(-1)
        order = full_score.argsort(dim=-1, descending=True)[:, :TOP_K]
        scores = full_score.gather(1, order)
        chosen = projection[torch.arange(len(query), device=device)[:, None], order]
        local, matrix = tournament(head, query, channels(query, state, chosen).float())
        for j, (index, truth) in enumerate(part):
            row = data['rows'][index]
            candidate_ids = order[j].tolist()
            slot = candidate_ids.index(truth[0]) if truth[0] in candidate_ids else None
            rows.append({'index': index, 'structure': row['structure'], 'side': int(row['resolution']),
                         'candidates': [names[i] for i in candidate_ids], 'scores': scores[j].tolist(),
                         'local': local[j].tolist(), 'true_vs_original_winner': None if slot is None else float(matrix[j, slot, 0])})
    return rows


def summarize(rows, weight, parents):
    out = Counter()
    for row in rows:
        candidates = row['candidates']
        truth, original = row['structure'], candidates[0]
        new = candidates[int(np.argmax(np.asarray(row['scores']) + weight * np.asarray(row['local'])))]
        retrieved = truth in candidates
        out.update({'cases': 1, 'truth_in_top8': int(retrieved), 'baseline_top1': int(original == truth),
                    'reranked_top1': int(new == truth), 'newly_correct': int(new == truth and original != truth),
                    'newly_wrong': int(new != truth and original == truth),
                    'original_same_family_errors': int(original != truth and parents[original] == parents[truth]),
                    'reranked_same_family_errors': int(new != truth and parents[new] == parents[truth]),
                    'baseline_wrong_truth_retrieved': int(retrieved and original != truth),
                    'head_prefers_truth_to_original_winner': int(retrieved and original != truth and
                                                                row['true_vs_original_winner'] > 0)})
    return dict(out)


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    start = time.monotonic()
    device, base, audit, model, _ = trial.prepare()
    model.load_state_dict(torch.load(SOURCE, map_location='cpu', weights_only=True)['model'])
    model.eval().requires_grad_(False)
    data, examples = training_cases(base, audit, device)
    cache = cache_training(model, data, examples, device)
    composition = dict(Counter(data['rows'][i]['resolution'] for i, _ in examples))
    print(json.dumps({'training_cases': len(examples), 'by_resolution': composition}), flush=True)
    torch.manual_seed(SEED)
    head = PairReadout().to(device)
    history = train(head, cache, device)
    del cache, data

    cohorts = reference.probes(base, device)
    dev, eval_dev = cohorts['other_train_groups']
    observed = predict(model, head.eval(), dev, eval_dev, device)
    calibration = {w: summarize(observed, w, dev['parents']) for w in WEIGHTS}
    chosen = max(WEIGHTS, key=lambda w: calibration[w]['reranked_top1'])
    print(json.dumps({'selected_weight': chosen, 'development': calibration[chosen], 'sweep': {
        w: calibration[w]['reranked_top1'] for w in WEIGHTS}}), flush=True)

    validation, test = cohorts['validation']
    factor_file = views.OUT.parent / 'bq_kept_verified_review' / 'FACTORS.json'
    matched = json.loads(factor_file.read_text(encoding='utf8'))['matched_ranks']['full']
    length = {**validation, 'rows': list(validation['rows'])}
    altered = []
    for i in matched:
        altered.append(len(length['rows']))
        image = views.OUT.parent / 'bq_kept_factor_diag' / 'cases' / 'length' / 'true' / f'{i}.png'
        length['rows'].append(dict(length['rows'][int(i)], image_path=str(image.resolve())))
    results = {}
    for tag, (data, indices) in [('heldout', (validation, test)), ('length_only', (length, altered))]:
        rows = predict(model, head, data, indices, device)
        parents = data['parents']
        summary = summarize(rows, chosen, parents)
        results[tag] = {'all': summary, 'by_resolution': {side: summarize([r for r in rows if r['side'] == side], chosen, parents)
                                                         for side in (16, 24, 32, 48)},
                        'unit_weight': summarize(rows, 1., parents)}
        (OUT / f'{tag.upper()}_ROWS.json').write_text(json.dumps(rows, indent=2), encoding='utf8')
        print(json.dumps({'split': tag, 'result': summary}), flush=True)
    if results['heldout']['all']['baseline_top1'] != 291 or results['heldout']['all']['truth_in_top8'] != 499:
        raise ValueError('Frozen model and shortlist must reproduce the original kept case counts')
    torch.save({'step': STEPS, 'model': head.state_dict(), 'weight': chosen}, OUT / 'HEAD.pt')
    result = {'checkpoint': str(SOURCE), 'train_cases': len(examples), 'train_by_resolution': composition,
              'history': history, 'selected_weight': chosen, 'calibration': calibration, 'evaluation': results,
              'seconds': round(time.monotonic() - start, 1)}
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf8')


if __name__ == '__main__':
    run()
