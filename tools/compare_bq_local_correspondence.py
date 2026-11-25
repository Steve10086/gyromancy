"""Compare explicit correspondence readers and a direct fit on the existing BQ field."""

import argparse
import copy
import json
import time
from collections import defaultdict

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_alignment_capacity as prior


original, trial, graph, oracle = prior.original, prior.trial, prior.graph, prior.oracle
OUT = prior.OUT.parent / 'bq_local_correspondence'
LEARNED = ('same_cell', 'correlation', 'shift_confidence')
MODES = ('initial', *LEARNED, 'direct_fit')
RADIUS = 2
WINDOW = 2 * RADIUS + 1
CELLS = WINDOW ** 2
MIDDLE = CELLS // 2
TOP = 8


def descriptors(model, features, image):
    level = features[1]
    feature = F.normalize(model.feature_projection[1](level).float(), dim=1)
    ink = F.adaptive_avg_pool2d(image.float(), level.shape[-2:])
    return torch.cat((feature, ink), dim=1)


def evidence(query, template, coarse, residual):
    count, _, h, w = template.shape
    dx = (torch.arange(-RADIUS, w + RADIUS, device=template.device) + .5) * (2 / w) - 1
    dy = (torch.arange(-RADIUS, h + RADIUS, device=template.device) + .5) * (2 / h) - 1
    y, x = torch.meshgrid(dy, dx, indexing='ij')
    coords = torch.stack((x, y), -1)[None].expand(count, -1, -1, -1)
    warped = F.grid_sample(query, original.compose(coarse, residual, coords), align_corners=False)
    dim = template.shape[1] - 1
    values = F.unfold(warped, WINDOW).view(count, dim + 1, CELLS, h, w)
    near, source = values[:, :dim, MIDDLE], template[:, :dim]
    mass, q_ink = template[:, dim:], values[:, dim]
    common = torch.cat(((near - source).abs(), near * source, mass, q_ink[:, MIDDLE:MIDDLE + 1]), dim=1)
    confidence_ink = q_ink.clamp(0, 1)
    similarity = (F.normalize(values[:, :dim], dim=1) * source[:, :, None]).sum(1)
    costs = similarity * 9 + (confidence_ink + .08).log()
    return common, costs, mass, confidence_ink


def match_summary(costs, target_mass, q_ink):
    probability = costs.softmax(1)
    axis = torch.arange(-RADIUS, RADIUS + 1, device=costs.device, dtype=costs.dtype)
    y, x = torch.meshgrid(axis, axis, indexing='ij')
    offsets = torch.stack((x, y), 0).reshape(1, 2, CELLS, 1, 1)
    displacement = (probability[:, None] * offsets).sum(2)
    peak = probability.max(1, keepdim=True).values
    entropy = -(probability * probability.clamp_min(1e-8).log()).sum(1, keepdim=True) / np.log(CELLS)
    supported = (probability * q_ink).sum(1, keepdim=True)
    confidence = (target_mass * supported * (1 - entropy)).clamp(0, 1)
    # Allow a position to contribute little when its window has little ink or several plausible matches.
    channels = torch.cat((displacement / RADIUS, displacement / RADIUS * confidence, peak,
                          entropy, supported, confidence), dim=1)
    return channels, displacement, confidence


class ResidualUpdate(nn.Module):
    def __init__(self, channels):
        super().__init__()
        self.head = nn.Sequential(nn.Conv2d(channels, 24, 3, padding=1), nn.SiLU(),
                                  nn.AdaptiveAvgPool2d((4, 4)), nn.Flatten(), nn.Linear(24 * 16, 64),
                                  nn.SiLU(), nn.Linear(64, 4 * original.base.COUPLINGS * original.base.CONTROL_POINTS))
        nn.init.zeros_(self.head[-1].weight)
        nn.init.zeros_(self.head[-1].bias)

    def forward(self, inputs, current):
        minimum = (current[:, 2:] / .20).clamp(-.99999, .99999).atanh()
        updates = .20 * (minimum + self.head(inputs)).tanh()
        return torch.cat((current[:, :2], updates), 1)


def augmented_input(kind, packet):
    common, costs, mass, q_ink = packet
    if kind == 'same_cell':
        return common
    if kind == 'correlation':
        # Keep the relative position of all alternatives as channels.
        return torch.cat((common, (costs - costs.amax(1, keepdim=True)) / 9), dim=1)
    summary, _, _ = match_summary(costs, mass, q_ink)
    return torch.cat((common, summary), dim=1)


def solve_one_axis(coords, cross, delta, confidence, knots):
    hat = (1 - (((cross + 1) * (.5 * (knots - 1)))[:, :, None] -
                torch.arange(knots, device=coords.device)).abs()).clamp_min(0)
    design = torch.cat((hat * coords[:, :, None] * original.rec.field.LOCAL_LOG_SCALE,
                        hat * original.rec.field.LOCAL_SHIFT), dim=-1)
    weighted = design.transpose(1, 2) * confidence[:, None]
    normal = weighted @ design
    prior_matrix = torch.eye(2 * knots, device=coords.device)[None] * .50
    rhs = weighted @ delta[..., None]
    return torch.linalg.solve(normal + prior_matrix, rhs)[..., 0]


def direct_fit(packet, residual):
    _, costs, mass, q_ink = packet
    _, motion, confidence = match_summary(costs, mass, q_ink)
    return fit_residual_from_matches(motion, confidence, residual)


def fit_residual_from_matches(motion, confidence, residual):
    count, _, h, w = motion.shape
    frame = original.base.unit_grid(h, w, count, motion.device)
    x, y = frame.flatten(1, 2).unbind(-1)
    u, v = motion.flatten(2).unbind(1)
    weights = confidence[:, 0].flatten(1)
    delta_x = solve_one_axis(x, y, u * (2 / w), weights, original.base.CONTROL_POINTS)
    delta_y = solve_one_axis(y, x, v * (2 / h), weights, original.base.CONTROL_POINTS)
    # Small update to the first coupling, using only locations with reliable ink support.
    delta = torch.cat((delta_x, delta_y), 1).clamp(-.05, .05)
    slots = delta.shape[1]
    controls = torch.cat(((residual[:, 2:2 + slots] + delta).clamp(-.20, .20), residual[:, 2 + slots:]), 1)
    return torch.cat((residual[:, :2], controls), 1)


def estimate(kind, models, packet, residual):
    if kind == 'initial':
        return residual
    if kind == 'direct_fit':
        return direct_fit(packet, residual)
    return models[kind](augmented_input(kind, packet), residual)


@torch.no_grad()
def template_maps(model, masks):
    return torch.cat([descriptors(model, model.features(chunk), chunk) for chunk in masks.split(48)])


@torch.no_grad()
def training_cache(model, data, used, device):
    names = sorted({n[0] for _, n in used})
    ids = {n: j for j, n in enumerate(names)}
    masks = data['target_masks'][names].float()
    cached_maps = template_maps(model, masks)
    cts, details, _ = [torch.cat(parts) for parts in zip(*(model.template_state(x) for x in masks.split(48)))]
    cache = {}
    for part in original.main.post.frozen.grouped_batches(data, used, 24):
        q = original.previous.batch_queries(data, part, device)
        levels, query_tokens, query_fine = model.encode_query(q)
        order = torch.tensor([ids[n[0]] for _, n in part], device=device)
        c, r = model.predict_fields(query_tokens, query_fine, cts[order, None], details[order, None])
        packet = evidence(descriptors(model, levels, q), cached_maps[order], c[:, 0], r[:, 0])
        for j, (i, _) in enumerate(part):
            cache[i] = (q[j], c[j], r[j], *(value[j].half() for value in packet))
    return cache


def step_learned(modes, data, annotation, cache, batches, directory, device):
    template = next(iter(cache.values()))
    channels = template[3].shape[0]
    torch.manual_seed(prior.SEED)
    models = {kind: ResidualUpdate(channels + extra).to(device)
              for kind, extra in zip(modes, (0, CELLS, 8))}
    optimizers = {kind: torch.optim.AdamW(model.parameters(), lr=3e-4) for kind, model in models.items()}
    history = defaultdict(list)
    start = time.monotonic()
    for step, batch in enumerate(batches, 1):
        for opt in optimizers.values():
            opt.zero_grad(set_to_none=True)
        weighted = defaultdict(float)
        for part in original.main.post.frozen.grouped_batches(data, batch, 16):
            q, c, r, *packet = (torch.stack(values).float() for values in zip(*(cache[i] for i, _ in part)))
            for kind in modes:
                refined = estimate(kind, models, packet, r[:, 0])
                terms = original.geometry_losses(annotation, data, part, q, c, refined[:, None], .30)
                objective = (terms * terms.new_tensor(prior.LOSS_WEIGHTS)).sum()
                share = len(part) / len(batch)
                (objective * share).backward()
                weighted[kind] += float(objective.detach()) * share
        for kind, opt in optimizers.items():
            nn.utils.clip_grad_norm_(models[kind].parameters(), 5., error_if_nonfinite=True)
            opt.step()
        if step == 1 or step % 20 == 0 or step == len(batches):
            for kind in modes:
                history[kind].append({'step': step, 'loss': weighted[kind]})
            print(json.dumps({'step': step, 'objectives': weighted, 'seconds': round(time.monotonic() - start, 1)}), flush=True)
    for kind in modes:
        torch.save({'update': models[kind].state_dict(), 'mode': kind}, directory / f'{kind.upper()}.pt')
    return models, history


def rotation_cache(model, masks):
    return torch.stack([template_maps(model, masks.rot90(-q, (-2, -1))) for q in range(4)], dim=1)


def chosen_maps(cache, picked, ids):
    return cache[ids, picked]


@torch.inference_mode()
def rank(model, models, bank, indices, evidence_bank, device, *, alternative=None):
    names = sorted(bank['split']['val'])
    ids = [bank['name_index'][n] for n in names]
    cached = trial.bank_views(model, bank['target_masks'][ids])
    desc = (rotation_cache(model, bank['target_masks'][ids].float()) if alternative is None
            else alternative.cache_maps(model, bank['target_masks'][ids].float()))
    protocol = graph.topology.edited
    raster = protocol.correction.validation_bank(bank, protocol.correction.build_raster_bank(bank['target_masks']))
    choose = protocol.audit.choose_angles(raster)
    modes = MODES if alternative is None else alternative.modes
    combined = {kind: {} for kind in modes}
    benchmark = None
    positions = {name: k for k, name in enumerate(names)}
    items = [(i, [positions[bank['rows'][i]['structure']]]) for i in indices]
    for part in original.main.post.frozen.grouped_batches(bank, items, 8):
        query = original.previous.batch_queries(bank, part, device)
        state = model.encode_query(query)
        phase, evidence_raster = choose(query, state)
        collection = [model.compare(state, trial.select_view([v[s:s + 16] for v in cached], phase[:, s:s + 16], len(part)), 1.)
                      for s in range(0, len(ids), 16)]
        projected, coarse, residual = [torch.cat(parts, 1) for parts in zip(*collection)]
        logits = model.score(query, state, projected, residual)
        baseline = protocol.audit.old_rank(logits, evidence_raster)['calibrated_rank']
        shortlist = baseline.argsort(1, descending=True)[:, :TOP]
        cases = torch.arange(len(part), device=device)[:, None]
        c, r = coarse[cases, shortlist].flatten(0, 1), residual[cases, shortlist].flatten(0, 1)
        quarters = phase[cases, shortlist]
        native = original.base.unit_grid(query.shape[-2], query.shape[-1], len(c), device)
        payload = cached[2][shortlist, quarters].flatten(0, 1)
        baseline_np = baseline.gather(1, shortlist).cpu().numpy()
        if alternative is None:
            qmap = descriptors(model, state[0], query).repeat_interleave(TOP, 0)
            tmap = chosen_maps(desc, quarters, shortlist).flatten(0, 1)
            packet = evidence(qmap, tmap, c, r)
            changes = {kind: (original.compose(c, update, native, inverse=True), update)
                       for kind in modes if kind != 'initial'
                       for update in [estimate(kind, models, packet, r)]}
            if benchmark is None and query.shape[-1] == 32:
                benchmark = [v[:TOP].cpu() for v in (qmap, tmap, c, r, payload, native)]
        else:
            selected = (desc[shortlist, quarters] if isinstance(desc, torch.Tensor)
                        else tuple(value[shortlist, quarters] for value in desc))
            changes = alternative.grids(state[0], query, selected, c, r, native)
        for kind in modes:
            if kind == 'initial':
                scores = baseline_np
            else:
                grid, update = changes[kind]
                adjusted = F.grid_sample(payload.float(), grid, align_corners=False).unflatten(0, (-1, TOP))
                all_projected, all_residual = projected.clone(), residual.clone()
                all_projected[cases, shortlist] = adjusted
                all_residual[cases, shortlist] = update.unflatten(0, (-1, TOP))
                changed = model.score(query, state, all_projected, all_residual)
                scores = protocol.audit.old_rank(changed, evidence_raster)['calibrated_rank'].gather(1, shortlist).cpu().numpy()
            for j, (idx, _) in enumerate(part):
                combined[kind][idx] = scores[j].tolist()
        shortlist_rows = [{'index': i, 'side': int(bank['rows'][i]['resolution']), 'structure': bank['rows'][i]['structure'],
                           'candidates': [names[k] for k in shortlist[j].tolist()], 'scores': baseline_np[j].tolist()}
                          for j, (i, _) in enumerate(part)]
        for row in graph.add_evidence(bank, shortlist_rows, evidence_bank, progress=False):
            k = row['index']
            for kind in modes:
                stored = combined[kind][k]
                combined[kind][k] = dict(row, scores=stored)
    result = {}
    for kind in modes:
        rows = list(combined[kind].values())
        matches = graph.summarize(rows, 'relations', 8., bank['parents'])
        matches['current_bq'] = sum(r['candidates'][np.argmax(r['scores'])] == r['structure'] for r in rows)
        result[kind] = matches
    return result, combined, benchmark


@torch.inference_mode()
def geometry(model, models, validation, landmarks, device):
    starting = prior.field_diagnostic.predict(model, validation, landmarks, device)
    result = {kind: [] for kind in MODES}
    for case, (quarter, c, r) in zip(landmarks, starting):
        q = torch.tensor(case['image'], device=device, dtype=torch.float32)[None, None]
        ticket = validation['name_index'][case['truth']]
        t = validation['target_masks'][ticket:ticket + 1].float().rot90(-quarter, (-2, -1))
        qmap, tmap = [descriptors(model, model.features(x), x) for x in (q, t)]
        packet = evidence(qmap, tmap, c[None], r[None])
        mark = torch.from_numpy(case['edit']).to(device)[None, :, None]
        goal = torch.from_numpy(case['query_edit']).to(device)
        for kind in MODES:
            refined = estimate(kind, models, packet, r[None])
            output = original.compose(c[None], refined, oracle.rotate(mark, quarter))[0, :, 0]
            errors = (output - goal).norm(dim=-1) * q.shape[-1] / 2
            result[kind].append({'index': case['index'], 'edit_error_px': float(errors.median())})
    return result


@torch.inference_mode()
def benchmark(models, batch):
    torch.set_num_threads(4)
    q, t, c, r, payload, native = batch
    cpu_models = {kind: copy.deepcopy(net).cpu().eval() for kind, net in models.items()}
    report = {}
    for kind in MODES:
        times = []
        for i in range(40):
            tick = time.perf_counter()
            update = r if kind == 'initial' else estimate(kind, cpu_models, evidence(q, t, c, r), r)
            grid = original.compose(c, update, native, inverse=True)
            F.grid_sample(payload.float(), grid, align_corners=False)
            if i >= 8:
                times.append((time.perf_counter() - tick) * 1000)
        report[kind] = float(np.median(times))
    return report


def main(args):
    directory = OUT / args.run
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / 'RESULTS.json').exists():
        raise FileExistsError(directory / 'RESULTS.json')
    start_time = time.monotonic()
    device, base, audit, model, _ = trial.prepare()
    source = torch.load(prior.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(source['model'])
    model.eval().requires_grad_(False)
    combined, annotation, _, _ = prior.views.edited.catalogue(base, audit, device)
    data, start = prior.views.kept.extend(combined, annotation, device, prior.views.reference.verified,
                                          labels_dir=prior.views.LABELS)
    extension = oracle.read(prior.views.LABELS / 'SUMMARY.json')['new_views']
    boundary = len(data['rows']) - extension
    sampler = prior.views.MoreViews(prior.views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    batches = prior.schedule(sampler, source['step'], args.steps, args.batch)
    used = sorted({i: ids for part in batches for i, ids in part}.items())
    print(json.dumps({'training_examples': len(used), 'steps': args.steps, 'batch': args.batch}), flush=True)
    cache = training_cache(model, data, used, device)
    print(json.dumps({'cached': len(cache), 'seconds': round(time.monotonic() - start_time, 1)}), flush=True)
    heads, history = step_learned(LEARNED, data, annotation, cache, batches, directory, device)
    del cache
    protocol = {'steps': args.steps, 'batch': args.batch, 'training_examples': len(used), 'shortlist': TOP,
                'window': WINDOW, 'checkpoint': str(prior.SOURCE), 'frozen_baseline': True,
                'extra_params': {k: sum(p.numel() for p in head.parameters()) for k, head in heads.items()}}
    report = {'protocol': protocol, 'history': history}
    if not args.smoke:
        bank, views, landmarks = prior.eval_bank(base, device)
        report['landmarks'] = geometry(model, heads, bank, landmarks, device)
        evidence_bank = graph.GraphBank()
        for condition, indices in views.items():
            metrics, cases, cpu = rank(model, heads, bank, indices, evidence_bank, device)
            report[condition] = metrics
            summary = {k: v['reranked_top1'] for k, v in metrics.items()}
            expected = 215 if condition == 'full' else 271
            assert summary['initial'] == expected, summary
            print(json.dumps({'condition': condition, 'top1': summary}), flush=True)
            (directory / f'{condition.upper()}_ROWS.json').write_text(json.dumps(cases), encoding='utf-8')
            (directory / 'PROGRESS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        report['cpu_4_threads_8_candidates_ms'] = benchmark(heads, cpu)
        print(json.dumps(report['cpu_4_threads_8_candidates_ms']), flush=True)
    report['seconds'] = round(time.monotonic() - start_time, 1)
    (directory / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=80)
    parser.add_argument('--batch', type=int, default=64)
    parser.add_argument('--smoke', action='store_true')
    main(parser.parse_args())
