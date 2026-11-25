"""Controlled pretraining comparison of alignment loss weighting and predictor width."""

import argparse
import copy
import hashlib
import json
import math
import time
from collections import Counter

import numpy as np
import torch
from torch import nn

import diag_bq_edit_position_oracle as oracle
import diag_bq_field_capacity as field_diagnostic
import s200_edit_warp_targets as targets
import train_bq_verified_kept_views as views


original, trial, graph = oracle.original, oracle.trial, oracle.graph
OUT = views.OUT.parent / 'bq_alignment_capacity'
SOURCE = oracle.connectivity.SOURCE
SEED = 11823
PEAK = .0002
LOSS_WEIGHTS = (.20, .15, .30, .30, .10)
WEIGHT_ON_EDIT = 4.


def widen_pair(block, first, last, active=False):
    layers = list(block)
    src, dst = layers[first], layers[last]
    width = 2 * src.out_features
    a = nn.Linear(src.in_features, width, device=src.weight.device)
    b = nn.Linear(width, dst.out_features, device=dst.weight.device)
    with torch.no_grad():
        a.weight[:src.out_features].copy_(src.weight)
        a.bias[:src.out_features].copy_(src.bias)
        b.weight.zero_()
        b.weight[:, :src.out_features].copy_(dst.weight)
        b.bias.copy_(dst.bias)
        if active:
            n = src.out_features
            a.weight[n:].copy_(src.weight)
            a.bias[n:].copy_(src.bias)
            # The duplicated hidden activations are identical at initialization.
            # Opposite perturbations break gradient symmetry without changing the sum.
            epsilon = torch.randn_like(dst.weight) * (.10 * dst.weight.std())
            b.weight[:, :n].copy_(.5 * dst.weight + epsilon)
            b.weight[:, n:].copy_(.5 * dst.weight - epsilon)
    layers[first], layers[last] = a, b
    return nn.Sequential(*layers)


def wider(model, active=False):
    model.encoder.field_head = widen_pair(model.encoder.field_head, 0, 2, active=active)
    model.refiner = widen_pair(model.refiner, 4, 6, active=active)
    return model


def params(model):
    return [p for module in (model.encoder.field_cross, model.encoder.field_head, model.refiner)
            for p in module.parameters()]


def schedule(sampler, offset, steps, batch):
    rng = np.random.default_rng(SEED)
    schedule = []
    for step in range(steps):
        items, info = sampler.next(offset + step)
        boundary = info['original_s200']
        half = batch // 2
        regular = rng.choice(boundary, half, replace=False)
        edited = rng.choice(np.arange(boundary, len(items)), batch - half, replace=False)
        schedule.append([(int(items[j][0]), [int(items[j][1][0])]) for j in np.r_[regular, edited]])
    return schedule


@torch.no_grad()
def cache_states(model, data, items, device):
    names = sorted({ids[0] for _, ids in items})
    mapping = {name: pos for pos, name in enumerate(names)}
    tensors = model.template_state
    bank = data['target_masks'][names].float()
    tokens, fine, _ = [torch.cat(parts) for parts in zip(*(tensors(chunk) for chunk in bank.split(48)))]
    cache = {}
    for group in original.main.post.frozen.grouped_batches(data, items, 40):
        query = original.previous.batch_queries(data, group, device)
        _, q_tokens, q_detail = model.encode_query(query)
        for index, (i, ids) in enumerate(group):
            j = mapping[ids[0]]
            cache[i] = (query[index], q_tokens[index], q_detail[index], tokens[j, None], fine[j, None])
    return cache


def annotated_weights(atlas, data, annotations, used, start):
    prepared = {}
    label_targets = annotations.target.cpu().numpy()
    label_queries = annotations.query[start:].cpu().numpy()
    edge_counts = annotations.count.cpu().numpy()
    for index, ids in used:
        if index < start:
            continue
        row = data['rows'][index]
        mask = trial.base.load_frame(row['image_path'])
        n = edge_counts[ids[0]]
        if n == 0:
            continue
        canonical = label_targets[ids[0], :n]
        observed = label_queries[index - start, :n]
        selected = np.zeros(canonical.shape[:2], dtype=bool)
        operations = set()
        for candidate in row['visible_family_negatives'].split(','):
            if not candidate:
                continue
            pair = atlas.pair(row['structure'][2:], candidate[2:])
            if pair is None:
                continue
            coords, expected, diff, ops = pair
            points = coords[diff]
            adjusted = targets.mapped_points(canonical, observed, points)
            support = targets.sample(mask, (adjusted + 1) * (mask.shape[0] / 2))
            visible = (2 * support - 1) * (expected[0, diff].astype(float) - expected[1, diff]) >= .45
            if visible.sum() >= 2:
                distance = np.linalg.norm(canonical[:, :, None] - points[visible], axis=-1).min(-1) * 16
                selected |= (distance <= 2)
                operations.update(ops)
        if selected.any():
            table = np.ones(label_targets.shape[1:3], dtype=np.float32)
            table[:n][selected] = WEIGHT_ON_EDIT
            prepared[index] = (table, sorted(operations))
    return prepared


def predict_batch(model, cache, items):
    query, qt, qd, tt, td = map(torch.stack, zip(*(cache[i] for i, _ in items)))
    c, r = model.predict_fields(qt, qd, tt, td)
    return query, c, r


@torch.inference_mode()
def train_probe(model, cache, annotations, data, items, marked):
    points, distinctive, generic = [], [], []
    for group in original.main.post.frozen.grouped_batches(data, items, 32):
        query, c, r = predict_batch(model, cache, group)
        t, q, valid, *_ = annotations.correspondences(data, group, c[:, 0])
        error = (original.compose(c[:, 0], r[:, 0], t) - q).norm(dim=-1) * query.shape[-1] / 2
        for j, (index, _) in enumerate(group):
            table = marked.get(index)
            points.extend(error[j, valid[j]].cpu().flatten().tolist())
            if table is not None:
                check = table[0] > 1.
                values = error[j].cpu().numpy()
                distinctive.extend(values[check].tolist())
                generic.extend(values[~check & valid[j, :, None].cpu().numpy()].tolist())
    return {name: {'points': len(values), 'median_px': float(np.median(values)), 'p90_px': float(np.quantile(values, .9))}
            for name, values in [('all', points), ('edit', distinctive), ('outside_edit', generic)]}


def fit(kind, model, cache, data, annotations, marks, batches, training_probe, output, device):
    begin = time.monotonic()
    model.eval().requires_grad_(False)
    trainable = params(model)
    for p in trainable:
        p.requires_grad_(True)
    optimizer = torch.optim.AdamW(trainable, lr=PEAK, weight_decay=trial.base.previous.BQ_WD)
    history = []
    for step, items in enumerate(batches, 1):
        factor = min(1., step / 10) if step <= 10 else .5 * (1 + math.cos(math.pi * (step - 10) / len(batches)))
        optimizer.param_groups[0]['lr'] = PEAK * factor
        optimizer.zero_grad(set_to_none=True)
        stats = np.zeros(len(LOSS_WEIGHTS))
        for part in original.main.post.frozen.grouped_batches(data, items, 16):
            query, c, r = predict_batch(model, cache, part)
            weights = None
            if kind == 'edit_weight':
                default = np.ones(annotations.target.shape[1:3], dtype=np.float32)
                weights = torch.tensor(np.stack([marks[i][0] if i in marks else default for i, _ in part]), device=device)
            terms = original.geometry_losses(annotations, data, part, query, c, r, .30, stroke_weights=weights)
            share = len(part) / len(items)
            ((terms * terms.new_tensor(LOSS_WEIGHTS)).sum() * share).backward()
            stats += terms.detach().cpu().numpy() * share
        nn.utils.clip_grad_norm_(trainable, trial.base.previous.BQ_CLIP, error_if_nonfinite=True)
        optimizer.step()
        if step == 1 or step % 20 == 0 or step == len(batches):
            row = {'step': step, 'loss': stats.tolist(), 'seconds': round(time.monotonic() - begin, 2)}
            history.append(row)
            print(json.dumps({'arm': kind, **row}), flush=True)
    torch.save({'model': model.state_dict(), 'steps': len(batches)}, output / f'{kind.upper()}.pt')
    return {'history': history, 'train_probe': train_probe(model, cache, annotations, data, training_probe, marks)}


def eval_bank(base, device):
    data, _ = graph.reference.evaluation.bank_data(base, device)
    data['split']['val'] = sorted(n for n in data['split']['val'] if graph.canonical_topology(n)[0] == 1)
    prior = oracle.read(oracle.PRIOR / 'ERRORS_BY_EDIT_AND_GEOMETRY.json')['cases']
    ids = [r['index'] for r in prior if 'jitter' in r['winners']]
    assert len(ids) == 320 and len(data['split']['val']) == 210
    past = oracle.read(oracle.OUT / 'RESULTS.json')['source']['cases']
    cuts = {r['index'] for r in past if r['condition'] == 'full'}
    atlas = targets.EditAtlas()
    landmarks = [oracle.prepare_case(atlas, data, r, 'full', device) for r in prior if r['index'] in cuts]
    assert len(landmarks) == 31 and all(isinstance(c, dict) for c in landmarks)
    data['rows'] = list(data['rows'])
    condition = {'full': ids, 'jitter': []}
    renders = oracle.ROOT / 'bq_kept_factor_diag' / 'cases' / 'jitter' / 'true'
    for i in ids:
        condition['jitter'].append(len(data['rows']))
        data['rows'].append(dict(data['rows'][i], image_path=str(renders / f'{i}.png')))
    return data, condition, landmarks


@torch.inference_mode()
def evaluate(model, bank, indices, cases, evidence, device):
    initial = field_diagnostic.predict(model, bank, cases, device)
    pixels, edits, rows = [], [], []
    for case, (angle, coarse, residual) in zip(cases, initial):
        source = torch.from_numpy(case['canonical']).to(device)
        predicted = original.compose(coarse[None], residual[None], oracle.rotate(source, angle)[None])[0]
        reference = torch.from_numpy(case['observed']).to(device)
        scale = case['image'].shape[0] / 2
        errors = (predicted - reference).norm(dim=-1).cpu().numpy() * scale
        xy = torch.from_numpy(case['edit']).to(device)[None, :, None]
        placed = original.compose(coarse[None], residual[None], oracle.rotate(xy, angle))[0, :, 0]
        goal = torch.from_numpy(case['query_edit']).to(device)
        local = (placed - goal).norm(dim=-1).cpu().numpy() * scale
        row = {'index': case['index'], 'side': case['side'], 'landmark_median': float(np.median(errors)),
               'landmark_p90': float(np.quantile(errors, .9)), 'edit_median': float(np.median(local))}
        pixels.append(row['landmark_median'])
        edits.append(row['edit_median'])
        rows.append(row)
    stats = {'geometry': {'cases': len(rows), 'landmark_median_px': float(np.median(pixels)),
                          'edit_median_px': float(np.median(edits)),
                          'landmark_case_p90_px': float(np.median([r['landmark_p90'] for r in rows]))},
             'case_geometry': rows}
    for condition, ids in indices.items():
        scores = graph.add_evidence(bank, graph.base_shortlists(model, bank, ids, device), evidence)
        stats[condition] = graph.summarize(scores, 'relations', 8., bank['parents'])
    return stats


def main(args):
    begin = time.monotonic()
    output = OUT / args.run
    output.mkdir(parents=True, exist_ok=True)
    if (output / 'RESULTS.json').exists():
        raise FileExistsError(output / 'RESULTS.json')
    device, base, audit, model, _ = trial.prepare()
    source = torch.load(SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(source['model'])
    combined, annotation, _, _ = views.edited.catalogue(base, audit, device)
    data, start = views.kept.extend(combined, annotation, device, views.reference.verified, labels_dir=views.LABELS)
    count = oracle.read(views.LABELS / 'SUMMARY.json')['new_views']
    boundary = len(data['rows']) - count
    sampler = views.MoreViews(views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    batches = schedule(sampler, source['step'], args.steps, args.batch)
    used = sorted({i: ids for batch in batches for i, ids in batch}.items())
    cache = cache_states(model, data, used, device)
    atlas = targets.EditAtlas()
    marks = annotated_weights(atlas, data, annotation, used, start)
    presented = sum(i in marks for batch in batches for i, _ in batch)
    op_counts = Counter(op for _, op_list in marks.values() for op in op_list)
    seed = np.random.default_rng(SEED)
    supported = [item for item in used if item[0] in marks]
    samples = min(192, len(supported))
    train_items = [supported[i] for i in seed.choice(len(supported), samples, replace=False)]
    report = {'protocol': {'checkpoint': str(SOURCE), 'steps': args.steps, 'batch': args.batch,
                           'loss_weights': LOSS_WEIGHTS, 'edit_point_weight': WEIGHT_ON_EDIT,
                           'unique_train_inputs': len(used), 'edit_annotated_train_inputs': len(marks),
                           'edit_supervision_exposures': presented, 'edit_operations': dict(op_counts),
                           'same_schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest(),
                           'frozen_feature_tower_and_scorer': True,
                           'active_widening_initialization': args.active_widening}}
    print(json.dumps(report), flush=True)
    if not marks:
        raise ValueError('No trustworthy local supervision in the scheduled batches')
    wide = wider(copy.deepcopy(model), active=args.active_widening)
    with torch.inference_mode():
        _, c1, r1 = predict_batch(model, cache, used[:1])
        _, c2, r2 = predict_batch(wide, cache, used[:1])
        torch.testing.assert_close(c1, c2, atol=1e-5, rtol=1e-5)
        torch.testing.assert_close(r1, r2, atol=1e-5, rtol=1e-5)
    if not args.smoke:
        validation, ids, cases = eval_bank(base, device)
        evidence = graph.GraphBank()
        if args.compare_run is None:
            report['initial'] = {
                'train_probe': train_probe(model, cache, annotation, data, train_items, marks),
                'eval': evaluate(model, validation, ids, cases, evidence, device)
            }
        else:
            reference = oracle.read(OUT / args.compare_run / 'RESULTS.json')
            key = 'same_schedule_sha256'
            assert report['protocol'][key] == reference['protocol'][key], 'The matched training batches changed'
            report['protocol']['compare_run'] = args.compare_run
            report['initial'] = reference['initial']
        assert report['initial']['eval']['full']['reranked_top1'] == 215
        assert report['initial']['eval']['jitter']['reranked_top1'] == 271
        print(json.dumps({'arm': 'initial', 'geometry': report['initial']['eval']['geometry']}), flush=True)
    for name in args.arms:
        arm = wide if name == 'wider' else copy.deepcopy(model)
        report[name] = fit(name, arm, cache, data, annotation, marks, batches, train_items, output, device)
        report[name]['predictor_parameters'] = sum(p.numel() for p in params(arm))
        if not args.smoke:
            report[name]['eval'] = evaluate(arm, validation, ids, cases, evidence, device)
            print(json.dumps({'arm': name, 'geometry': report[name]['eval']['geometry'],
                              'train_probe': report[name]['train_probe'],
                              'top1': {k: report[name]['eval'][k]['reranked_top1'] for k in ids}}), flush=True)
        (output / 'PROGRESS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    report['seconds'] = round(time.monotonic() - begin, 2)
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--batch', type=int, default=64)
    parser.add_argument('--arms', nargs='+', choices=('control', 'edit_weight', 'wider'),
                        default=('control', 'edit_weight', 'wider'))
    parser.add_argument('--active-widening', action='store_true')
    parser.add_argument('--compare-run')
    parser.add_argument('--smoke', action='store_true')
    main(parser.parse_args())
