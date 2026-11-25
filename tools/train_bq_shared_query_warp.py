"""Predict one query normalization from the candidate set, then rank in a shared frame."""

import argparse
import copy
import hashlib
import json
import math
import time
from collections import defaultdict

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_early_template_fusion as prior


baseline, original, trial, graph, oracle = prior.prior, prior.original, prior.trial, prior.graph, prior.oracle
OUT = prior.OUT.parent / 'bq_shared_query_warp'
ARMS = ('query_only', 'candidate_set')
TOP = 8


class SharedMatcher(nn.Module):
    def __init__(self, model, use_candidates):
        super().__init__()
        self.base = copy.deepcopy(model).eval().requires_grad_(False)
        self.use_candidates = use_candidates
        self.attention = copy.deepcopy(model.encoder.field_cross)
        self.field = copy.deepcopy(model.encoder.field_head)
        # Both strategies begin with the same identity map and preserve the original field parameterization.
        nn.init.zeros_(self.field[-1].weight)
        nn.init.zeros_(self.field[-1].bias)
        with torch.no_grad():
            self.field[-1].bias[0] = 1.
        self.attention.requires_grad_(True)
        self.field.requires_grad_(True)
        self.base.scorer.requires_grad_(True)
        self.base.log_geom_gain.requires_grad_(True)

    def field_parameters(self, query_tokens, template_tokens):
        references = template_tokens.flatten(1, 2) if self.use_candidates else query_tokens
        response, _ = self.attention(query_tokens, references, references, need_weights=False)
        return self.field(torch.cat((query_tokens, response), dim=-1).flatten(1)).float()

    def forward(self, query, query_tokens, template_tokens, payload, scale=1.):
        params = self.field_parameters(query_tokens, template_tokens)
        frame = original.base.unit_grid(32, 32, len(query), query.device)
        transform = original.rec.field.field_points(params, frame)
        aligned = F.grid_sample(query, transform, align_corners=False)
        rank_image = original.scaled_gradient(aligned, scale)
        state = self.base.encode_query(rank_image)
        # Every candidate receives the same aligned query and its unchanged template payload.
        residual = params.new_zeros(len(query), template_tokens.shape[1], 3)
        return self.base.score(rank_image, state, payload, residual), params, aligned


def rotate(points, quarters):
    angle = quarters.float()[:, None, None] * (math.pi / 2)
    x, y = points.unbind(-1)
    c, s = angle.cos(), angle.sin()
    return torch.stack((c * x - s * y, s * x + c * y), -1)


def geometry_loss(params, aligned, payload, phase, annotations, items, source_side):
    target, observed, valid = annotations.batch(items)
    device = target.device
    template_ids = torch.tensor([slots[0] for _, slots in items], device=device)
    orders = annotations.orders[template_ids]
    # Keep all annotated equivalents for rotationally symmetric templates.
    reference = rotate(target, phase[:, 0])
    sample = original.base.unit_grid(8, 8, len(params), device)
    pose = original.previous.partial.similarity_projection(sample, original.rec.field.field_points(params, sample))
    base_pose = original.fit_labeled_similarity(reference, observed, valid)
    base_direction = F.normalize(base_pose[:, :2], dim=-1)
    candidates = torch.arange(4, device=device)[None].expand(len(params), -1)
    allowed = candidates % (4 // orders[:, None]) == 0
    angle = torch.atan2(base_direction[:, 1], base_direction[:, 0])[:, None] - candidates * (math.pi / 2)
    directions = torch.stack((angle.cos(), angle.sin()), -1)
    scores = (F.normalize(pose[:, :2], dim=-1)[:, None] * directions).sum(-1)
    symmetry = scores.detach().masked_fill(~allowed, -torch.inf).argmax(1)
    reference = rotate(target, phase[:, 0] + symmetry)
    ref = original.fit_labeled_similarity(reference, observed, valid)
    angle_loss = (1 - scores.gather(1, symmetry[:, None])).mean()
    similarity = F.smooth_l1_loss((pose - ref) * (source_side / 2), torch.zeros_like(pose), beta=1.)
    projected = original.rec.field.field_points(params, reference)
    stroke = original.edge_error(projected, observed, valid, source_side, smooth=True).mean()
    raster = (1 - original.rec.reconstruction_scores(aligned, payload[:, 0, :1])[0]).mean()
    geometry = .2 * angle_loss + .15 * similarity + .3 * stroke + .3 * raster
    return geometry, stroke, raster


@torch.no_grad()
def cache_train(model, data, batches, device):
    used = sorted({i: members for batch in batches for i, members in batch}.items())
    ids = sorted({j for batch in batches for _, slots in batch for j in slots})
    lookup = {j: p for p, j in enumerate(ids)}
    masks = data['target_masks'][ids].float()
    tokens, _, payload = trial.bank_views(model, masks)
    raster = graph.topology.edited.correction.build_raster_bank(masks)
    cache = {}
    for part in original.main.post.frozen.grouped_batches(data, used, 32):
        images = original.previous.batch_queries(data, part, device)
        features = model.encoder.tokens(model.features(images)[-1])
        descriptors = graph.topology.edited.correction.descriptor(
            graph.topology.edited.correction.normalized_raster(images))
        for k, (i, _) in enumerate(part):
            cache[i] = (images[k], features[k], descriptors[k])
    return cache, lookup, tokens, payload, raster


def train_batch(cache, lookup, tokens, payload, raster, part, device):
    query, feature, desc = map(torch.stack, zip(*(cache[idx] for idx, _ in part)))
    selected = torch.tensor([[lookup[j] for j in members] for _, members in part], device=device)
    correction = graph.topology.edited.correction
    curves = correction.descriptor_scores(desc, raster[selected])
    phases = correction.raster_vote(curves)
    return query, feature, tokens[selected, phases], payload[selected, phases], phases


def train(arms, batches, cache, lookup, tokens, payload, raster, data, annotation, dest, device):
    optimizers = {name: torch.optim.AdamW((p for p in model.parameters() if p.requires_grad), lr=2.5e-4)
                  for name, model in arms.items()}
    history = []
    start = time.monotonic()
    for step, items in enumerate(batches, 1):
        rate = 2.5e-4 * (step / 10 if step <= 10 else .2 + .8 * .5 *
                         (1 + math.cos(math.pi * (step - 10) / max(1, len(batches) - 10))))
        for opt in optimizers.values():
            opt.zero_grad(set_to_none=True)
            opt.param_groups[0]['lr'] = rate
        stats = {name: np.zeros(4) for name in arms}
        for part in original.main.post.frozen.grouped_batches(data, items, 16):
            q, qt, tt, tp, phase = train_batch(cache, lookup, tokens, payload, raster, part, device)
            share = len(part) / len(items)
            for name, model in arms.items():
                logit, field, aligned = model(q, qt, tt, tp, scale=.25)
                target = torch.zeros_like(logit)
                target[:, 0] = 1.
                ranking = original.main.prior.objective(logit, target)
                geom, stroke, pixel = geometry_loss(field, aligned, tp, phase, annotation, part, q.shape[-1])
                ((ranking + geom) * share).backward()
                stats[name] += torch.stack((ranking, geom, stroke, pixel)).detach().cpu().numpy() * share
        for name, opt in optimizers.items():
            nn.utils.clip_grad_norm_(arms[name].parameters(), 5., error_if_nonfinite=True)
            opt.step()
        if step == 1 or step % 20 == 0 or step == len(batches):
            row = {'step': step, 'lr': rate, 'seconds': round(time.monotonic() - start, 1),
                   'losses': {k: dict(zip(('ranking', 'geometry', 'stroke', 'raster'), v.tolist())) for k, v in stats.items()}}
            history.append(row)
            print(json.dumps(row), flush=True)
    for name, model in arms.items():
        torch.save({'model': model.state_dict(), 'use_candidates': model.use_candidates}, dest / f'{name.upper()}.pt')
    return history


@torch.inference_mode()
def check_forward(arms, batch):
    q, qt, tt, tp, _ = batch
    group = arms['candidate_set']
    score, field, aligned = group(q, qt, tt, tp)
    assert field.shape == (len(q), 66) and aligned.shape == (len(q), 1, 32, 32)
    assert score.shape == tt.shape[:2]
    torch.testing.assert_close(arms['query_only'].field_parameters(qt, tt), field)
    p = torch.arange(tt.shape[1] - 1, -1, -1, device=q.device)
    reordered, f, a = group(q, qt, tt[:, p], tp[:, p])
    torch.testing.assert_close(f, field)
    torch.testing.assert_close(a, aligned)
    torch.testing.assert_close(reordered, score[:, p], atol=1e-5, rtol=1e-5)


def winner(row):
    scores = np.asarray(row['scores']) + 8 * np.asarray(row['relations'])
    return row['candidates'][np.argmax(scores)]


def summarize(rows, indices=None):
    chosen = rows if indices is None else [r for r in rows if r['index'] in indices]
    return {'cases': len(chosen),
            'top8_recall': sum(r['structure'] in r['candidates'] for r in chosen),
            'top1_bq_with_raster': sum(r['candidates'][np.argmax(r['scores'])] == r['structure'] for r in chosen),
            'top1_bq_with_raster_and_graph': sum(winner(r) == r['structure'] for r in chosen),
            'top1_raw_bq': (sum(r['candidates'][np.argmax(r['raw'])] == r['structure'] for r in chosen)
                            if chosen and 'raw' in chosen[0] else None)}


@torch.inference_mode()
def evaluate(model, arms, bank, indices, fixed, landmarks, device):
    names = sorted(bank['split']['val'])
    ids = [bank['name_index'][name] for name in names]
    index = {name: i for i, name in enumerate(names)}
    mask = bank['target_masks'][ids].float()
    tokens, _, payload = trial.bank_views(model, mask)
    correction = graph.topology.edited.correction
    rasters = correction.build_raster_bank(mask)
    protocol = graph.topology.edited.audit
    choose = protocol.choose_angles(rasters)
    evidence_bank = graph.GraphBank()
    result = {kind: defaultdict(list) for kind in ('fixed_shortlist', 'raster_shortlist')}
    geometry = []
    for part in original.main.post.frozen.grouped_batches(bank, [(i, []) for i in indices], 8):
        query = original.previous.batch_queries(bank, part, device)
        qt = model.encoder.tokens(model.features(query)[-1])
        phase, evidence = choose(query, None)
        lookup = torch.tensor([[index[n] for n in fixed[str(i)]['candidates']] for i, _ in part], device=device)
        selections = {'fixed_shortlist': lookup, 'raster_shortlist': evidence.topk(TOP, dim=1).indices}
        for kind, picked in selections.items():
            quarter = phase.gather(1, picked)
            t, p = tokens[picked, quarter], payload[picked, quarter]
            grouped = [{'index': i, 'side': int(bank['rows'][i]['resolution']), 'structure': bank['rows'][i]['structure'],
                        'scores': [0.] * TOP, 'candidates': [names[n] for n in picked[j].tolist()]}
                       for j, (i, _) in enumerate(part)]
            if kind == 'fixed_shortlist':
                for row in grouped:
                    old = fixed[str(row['index'])]
                    assert old['structure'] == row['structure'] and old['side'] == row['side']
                    row['relations'] = old['relations']
                    result[kind]['initial'].append(old)
            else:
                grouped = graph.add_evidence(bank, grouped, evidence_bank, progress=False)
                for j, row in enumerate(grouped):
                    result[kind]['raster_only'].append(dict(row, scores=(64 * evidence[j, picked[j]]).tolist()))
            for name, arm in arms.items():
                logits, field, aligned = arm(query, qt, t, p)
                calibrated = protocol.old_rank(logits, evidence.gather(1, picked))['calibrated_rank']
                selected_rows = [dict(row, scores=calibrated[j].tolist(), raw=logits[j].tolist())
                                 for j, row in enumerate(grouped)]
                result[kind][name].extend(selected_rows)
                if kind == 'fixed_shortlist':
                    for j, (case, _) in enumerate(part):
                        if case not in landmarks:
                            continue
                        chosen = grouped[j]['candidates'].index(grouped[j]['structure'])
                        source = landmarks[case]
                        mark = torch.from_numpy(source['edit']).to(device)[None, :, None]
                        mark = rotate(mark, quarter[j:j + 1, chosen])
                        actual = torch.from_numpy(source['query_edit']).to(device)
                        predicted = original.rec.field.field_points(field[j:j + 1], mark)[0, :, 0]
                        error = (predicted - actual).norm(dim=-1) * query.shape[-1] / 2
                        row = {'index': case, 'mode': name, 'error_px': float(error.median()),
                               'dice': float(original.rec.reconstruction_scores(aligned[j:j + 1], p[j:j + 1, chosen, :1])[0][0])}
                        geometry.append(row)
    return result, geometry


@torch.inference_mode()
def peer_probe(model, arms, bank, landmarks, record, device):
    names = sorted(bank['split']['val'])
    ids = [bank['name_index'][n] for n in names]
    lookup = {name: j for j, name in enumerate(names)}
    masks = bank['target_masks'][ids].float()
    tokens, _, _ = trial.bank_views(model, masks)
    policy = graph.topology.edited
    choose = policy.audit.choose_angles(policy.correction.build_raster_bank(masks))
    results = []
    for index, case in landmarks.items():
        query = torch.tensor(case['image'], device=device, dtype=torch.float32)[None, None]
        qt = model.encoder.tokens(model.features(query)[-1])
        phase, scores = choose(query, None)
        previous = [lookup[name] for name in record[str(index)]['candidates']]
        keep = [lookup[case['truth']], lookup[case['rival']]]
        alternate = keep + [p for p in scores[0].argsort(descending=True).tolist() if p not in previous][:TOP - 2]
        mark = rotate(torch.tensor(case['edit'], device=device)[None, :, None], phase[:, keep[0]])
        values = {}
        for name, arm in arms.items():
            placed = []
            for group in (previous, alternate):
                group = torch.tensor(group, device=device)[None]
                params = arm.field_parameters(qt, tokens[group, phase.gather(1, group)])
                placed.append(original.rec.field.field_points(params, mark))
            shift = (placed[0] - placed[1]).norm(dim=-1).median() * query.shape[-1] / 2
            values[name] = float(shift)
        results.append({'index': index, 'shift_px': values})
    return {k: float(np.median([r['shift_px'][k] for r in results])) for k in ARMS}, results


def main(args):
    started = time.monotonic()
    out = OUT / args.run
    out.mkdir(parents=True, exist_ok=True)
    if (out / 'RESULTS.json').exists():
        raise FileExistsError(out / 'RESULTS.json')
    device, base, audit, model, _ = trial.prepare()
    original_checkpoint = torch.load(baseline.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(original_checkpoint['model'])
    combined, annotation, _, _ = baseline.views.edited.catalogue(base, audit, device)
    data, start = baseline.views.kept.extend(combined, annotation, device, baseline.views.reference.verified,
                                             labels_dir=baseline.views.LABELS)
    extension = oracle.read(baseline.views.LABELS / 'SUMMARY.json')['new_views']
    boundary = len(data['rows']) - extension
    sampler = baseline.views.MoreViews(baseline.views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    batches = prior.batches_from(sampler, original_checkpoint['step'], args.steps, args.batch)
    cache, lookup, tokens, payload, raster = cache_train(model, data, batches, device)
    arms = {n: SharedMatcher(model, n == 'candidate_set').to(device) for n in ARMS}
    arms['candidate_set'].load_state_dict(arms['query_only'].state_dict())
    first = original.main.post.frozen.grouped_batches(data, batches[0], 4)[0]
    check_forward(arms, train_batch(cache, lookup, tokens, payload, raster, first, device))
    setup = {'steps': args.steps, 'batch': args.batch, 'candidates': TOP, 'unique_train_inputs': len(cache),
             'schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest(),
             'source': str(baseline.SOURCE), 'frozen_tower': True, 'shared_query_warp': True,
             'trainable_params': {k: sum(p.numel() for p in model.parameters() if p.requires_grad) for k, model in arms.items()}}
    print(json.dumps(setup), flush=True)
    result = {'protocol': setup, 'history': train(arms, batches, cache, lookup, tokens, payload, raster, data, annotation,
                                                  out, device)}
    del cache, tokens, payload, raster
    if not args.smoke:
        validation, indices, landmarks = baseline.eval_bank(base, device)
        anchors = {r['index']: r for r in landmarks}
        previous = prior.OUT / 'matched120'
        full = oracle.read(previous / 'LENGTH_AND_JITTER_ROWS.json')['initial']
        jitter = oracle.read(previous / 'JITTER_ROWS.json')['initial']
        results, geometry = {}, []
        for condition, records, usable in [('full', full, anchors), ('jitter', jitter, {})]:
            rows, edits = evaluate(model, arms, validation, sorted(map(int, records)), records, usable, device)
            geometry.extend(edits)
            results[condition] = {path: {name: summarize(group) for name, group in by_mode.items()}
                                  for path, by_mode in rows.items()}
            if condition == 'full':
                matched = set(indices['full'])
                results['paired_full'] = {path: {name: summarize(group, matched) for name, group in by_mode.items()}
                                          for path, by_mode in rows.items()}
            (out / f'{condition.upper()}_ROWS.json').write_text(json.dumps(rows), encoding='utf-8')
            print(json.dumps({'condition': condition, 'results': results[condition]}), flush=True)
        assert results['full']['fixed_shortlist']['initial']['top1_bq_with_raster_and_graph'] == 266
        assert results['jitter']['fixed_shortlist']['initial']['top1_bq_with_raster_and_graph'] == 271
        result['ranking'] = results
        result['geometry'] = {name: {'cases': len([r for r in geometry if r['mode'] == name]),
                                     'median_edit_error_px': float(np.median([r['error_px'] for r in geometry if r['mode'] == name])),
                                     'median_reconstruction_dice': float(np.median([r['dice'] for r in geometry if r['mode'] == name]))}
                              for name in ARMS}
        result['median_peer_shift_px'], result['peer_rows'] = peer_probe(model, arms, validation, anchors, full, device)
        result['geometry_rows'] = geometry
        print(json.dumps({'geometry': result['geometry'], 'median_peer_shift_px': result['median_peer_shift_px']}), flush=True)
    result['seconds'] = round(time.monotonic() - started, 1)
    (out / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--batch', type=int, default=64)
    parser.add_argument('--smoke', action='store_true')
    main(parser.parse_args())
