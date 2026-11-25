"""Move candidate interaction into the field predictor and compare to a matched control."""

import argparse
import copy
import hashlib
import json
import math
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import compare_bq_local_correspondence as local


prior, original, trial, graph, oracle = local.prior, local.original, local.trial, local.graph, local.oracle
OUT = local.OUT.parent / 'bq_early_template_fusion'
ARMS = ('independent', 'early_fusion')
MODES = ('initial', *ARMS)
CONTEXT_WIDTH = 48


class ResponseContext(nn.Module):
    """Attend to other candidate responses at the same input feature position."""
    def __init__(self, channels, across_templates):
        super().__init__()
        self.across_templates = across_templates
        self.down = nn.Sequential(nn.LayerNorm(channels), nn.Linear(channels, CONTEXT_WIDTH))
        self.attention = nn.MultiheadAttention(CONTEXT_WIDTH, 4, batch_first=True)
        self.update = nn.Sequential(nn.Linear(2 * CONTEXT_WIDTH, CONTEXT_WIDTH), nn.SiLU(),
                                    nn.Linear(CONTEXT_WIDTH, channels, bias=False))
        nn.init.zeros_(self.update[-1].weight)

    def forward(self, responses):
        count = responses.shape[1]
        reduced = self.down(responses)
        if self.across_templates:
            # The positions come from the queries, so positions already refer to a common input grid.
            sequences = reduced.transpose(1, 2).flatten(0, 1)
        else:
            sequences = reduced.flatten(0, 1)
        attended, _ = self.attention(sequences, sequences, sequences, need_weights=False)
        if self.across_templates:
            attended = attended.unflatten(0, (len(reduced), reduced.shape[2])).transpose(1, 2)
        else:
            attended = attended.unflatten(0, (len(reduced), count))
        # Keep each candidate's own spatial evidence and expose how it differs from its context.
        return responses + self.update(torch.cat((reduced, reduced - attended), dim=-1))


class CandidateAligner(nn.Module):
    def __init__(self, model, across_templates):
        super().__init__()
        self.base = copy.deepcopy(model).eval().requires_grad_(False)
        self.context = ResponseContext(self.base.encoder.field_cross.embed_dim, across_templates)
        for module in (self.base.encoder.field_cross, self.base.encoder.field_head, self.base.refiner):
            module.requires_grad_(True)

    def fields(self, query_tokens, query_detail, template_tokens, template_detail):
        responses = self.base.pair_responses(query_tokens, template_tokens)
        return self.base.fields_from_responses(query_tokens, query_detail, template_detail, self.context(responses))


def iter_batches_from(sampler, first_step, steps, batch):
    rng = np.random.default_rng(prior.SEED)
    for n in range(steps):
        choices, info = sampler.next(first_step + n)
        boundary = info['original_s200']
        regular = rng.choice(boundary, batch // 2, replace=False)
        edited = rng.choice(np.arange(boundary, len(choices)), batch - batch // 2, replace=False)
        yield [(int(choices[i][0]), [int(j) for j in choices[i][1]]) for i in np.r_[regular, edited]]


def batches_from(sampler, first_step, steps, batch):
    return list(iter_batches_from(sampler, first_step, steps, batch))


@torch.no_grad()
def encode_training(model, data, batches, device):
    used = sorted({i: members for batch in batches for i, members in batch}.items())
    ids = sorted({j for batch in batches for _, members in batch for j in members})
    position = {j: pos for pos, j in enumerate(ids)}
    parts = [model.template_state(chunk.float()) for chunk in data['target_masks'][ids].split(48)]
    candidates = [torch.cat(columns).half() for columns in zip(*parts)]
    cache = {}
    for part in original.main.post.frozen.grouped_batches(data, used, 24):
        images = original.previous.batch_queries(data, part, device)
        levels, qt, qd = model.encode_query(images)
        levels = [x.half() for x in levels]
        qt, qd = qt.half(), qd.half()
        for j, (index, _) in enumerate(part):
            cache[index] = (images[j], tuple(x[j] for x in levels), qt[j], qd[j])
    return cache, candidates, position


def select_training(cache, bank, lookup, part, device):
    q, levels, tokens, detail = zip(*(cache[i] for i, _ in part))
    ids = torch.tensor([[lookup[n] for n in members] for _, members in part], device=device)
    state = [torch.stack(values).float() for values in zip(*levels)], torch.stack(tokens).float(), torch.stack(detail).float()
    return torch.stack(q), state, [value[ids].float() for value in bank]


def fit(models, batches, cache, candidate_bank, lookup, data, labels, output, device):
    optimizer = {name: torch.optim.AdamW((p for p in m.parameters() if p.requires_grad), lr=2e-4)
                 for name, m in models.items()}
    history = []
    start = time.monotonic()
    for step, items in enumerate(batches, 1):
        lr = 2e-4 * (step / 8 if step <= 8 else .25 + .75 * .5 *
                     (1 + math.cos(math.pi * (step - 8) / max(1, len(batches) - 8))))
        for opt in optimizer.values():
            opt.zero_grad(set_to_none=True)
            opt.param_groups[0]['lr'] = lr
        metrics = {name: np.zeros(3) for name in models}
        for part in original.main.post.frozen.grouped_batches(data, items, 12):
            query, state, (tt, td, payload) = select_training(cache, candidate_bank, lookup, part, device)
            _, qt, qd = state
            native = original.base.unit_grid(query.shape[-2], query.shape[-1], len(part) * tt.shape[1], device)
            share = len(part) / len(items)
            for name, model in models.items():
                c, r = model.fields(qt, qd, tt, td)
                c_rank = original.scaled_gradient(c.flatten(0, 1), .2)
                r_rank = original.scaled_gradient(r.flatten(0, 1), .2)
                grid = original.compose(c_rank, r_rank, native, inverse=True)
                projected = F.grid_sample(payload.flatten(0, 1), grid, align_corners=False).unflatten(0, c.shape[:2])
                logits = model.base.score(query, state, projected, r_rank.unflatten(0, c.shape[:2]))
                expected = torch.zeros_like(logits)
                expected[:, 0] = 1.
                ranking = original.main.prior.objective(logits, expected)
                terms = original.geometry_losses(labels, data, part, query, c, r, .30)
                geometry = (terms * terms.new_tensor(prior.LOSS_WEIGHTS)).sum()
                ((ranking + geometry) * share).backward()
                metrics[name] += torch.stack((ranking, geometry, terms[2])).detach().cpu().numpy() * share
        for name, opt in optimizer.items():
            nn.utils.clip_grad_norm_(models[name].parameters(), 5., error_if_nonfinite=True)
            opt.step()
        if step == 1 or step % 20 == 0 or step == len(batches):
            row = {'step': step, 'seconds': round(time.monotonic() - start, 1), 'lr': lr,
                   'losses': {name: dict(zip(('ranking', 'geometry', 'stroke'), m.tolist())) for name, m in metrics.items()}}
            history.append(row)
            print(json.dumps(row), flush=True)
    for name, model in models.items():
        torch.save({'model': model.state_dict(), 'across_templates': model.context.across_templates},
                   output / f'{name.upper()}.pt')
    return history


class Ranking:
    modes = MODES

    def __init__(self, model, alternatives):
        self.model, self.alternatives = model, alternatives

    def cache_maps(self, model, masks):
        tokens, detail, _ = trial.bank_views(model, masks)
        return tokens, detail

    def grids(self, levels, query, template, c, r, locations):
        qt, qd = self.model.encoder.tokens(levels[-1]), self.model.detail(levels[2])
        result = {}
        for name, model in self.alternatives.items():
            c, r = model.fields(qt, qd, *template)
            c, r = c.flatten(0, 1), r.flatten(0, 1)
            result[name] = original.compose(c, r, locations, inverse=True), r
        return result


@torch.inference_mode()
def test_initialization(base, alternatives, cache, bank, lookup, data, first, device):
    part = original.main.post.frozen.grouped_batches(data, first, 5)[0]
    _, (_, qt, qd), (tt, td, _) = select_training(cache, bank, lookup, part, device)
    response = base.pair_responses(qt, tt)
    base_c, base_r = base.predict_fields(qt, qd, tt, td)
    for arm in alternatives.values():
        c, r = arm.fields(qt, qd, tt, td)
        torch.testing.assert_close(c, base_c)
        torch.testing.assert_close(r, base_r)
    # Exercise the attention interface with nonzero output weights to test permutation equivariance.
    context = copy.deepcopy(alternatives['early_fusion'].context)
    nn.init.normal_(context.update[-1].weight, std=.01)
    permutation = torch.arange(tt.shape[1] - 1, -1, -1, device=device)
    torch.testing.assert_close(context(response[:, permutation]), context(response)[:, permutation], atol=6e-6, rtol=1e-5)


@torch.inference_mode()
def geometry(model, alternatives, bank, landmarks, raw, device):
    names = sorted(bank['split']['val'])
    lookup = {n: j for j, n in enumerate(names)}
    mask = bank['target_masks'][[bank['name_index'][n] for n in names]]
    tc, tf, _ = trial.bank_views(model, mask)
    protocol = graph.topology.edited
    raster = protocol.correction.validation_bank(bank, protocol.correction.build_raster_bank(bank['target_masks']))
    choose = protocol.audit.choose_angles(raster)
    rows = []
    for case in landmarks:
        idx = case['index']
        shortlist = raw[idx]['candidates']
        ids = torch.tensor([[lookup[n] for n in shortlist]], device=device)
        positive = shortlist.index(case['truth'])
        query = torch.tensor(case['image'], device=device, dtype=torch.float32)[None, None]
        state = model.encode_query(query)
        phase, _ = choose(query, state)
        selected = phase.gather(1, ids)
        t = tc[ids, selected], tf[ids, selected]
        mark = torch.tensor(case['edit'], device=device)[None, :, None]
        quarter = int(selected[0, positive])
        mark = oracle.rotate(mark, quarter)
        actual = torch.tensor(case['query_edit'], device=device)
        def measure(coarse, residual):
            return original.compose(coarse[:, positive], residual[:, positive], mark)[0, :, 0]
        reference = measure(*model.predict_fields(state[1], state[2], *t))
        error = {'initial': float(((reference - actual).norm(dim=-1) * query.shape[-1] / 2).median())}
        peer_influence = {}
        for name, arm in alternatives.items():
            baseline = measure(*arm.fields(state[1], state[2], *t))
            error[name] = float(((baseline - actual).norm(dim=-1) * query.shape[-1] / 2).median())
            solo = arm.fields(state[1], state[2], *(tt[:, positive:positive + 1] for tt in t))
            predicted = original.compose(solo[0][:, 0], solo[1][:, 0], mark)[0, :, 0]
            peer_influence[name] = float(((predicted - baseline).norm(dim=-1) * query.shape[-1] / 2).median())
        rows.append({'index': idx, 'side': case['side'], 'edit_error_px': error, 'peer_influence_px': peer_influence})
    return {'cases': rows, 'median_edit_error_px': {n: float(np.median([r['edit_error_px'][n] for r in rows])) for n in MODES},
            'median_peer_influence_px': {n: float(np.median([r['peer_influence_px'][n] for r in rows])) for n in ARMS}}


def ranking_report(rows, base, subset=None):
    def wins(r):
        scores = np.asarray(r['scores']) + 8 * np.asarray(r['relations'])
        return r['candidates'][np.argmax(scores)] == r['structure']
    active = list(rows) if subset is None else sorted(subset)
    correct = {i: wins(rows[i]) for i in active}
    old = {i: wins(base[i]) for i in active}
    return {'cases': len(active), 'correct': sum(correct.values()),
            'gained': sum(correct[i] and not old[i] for i in active), 'lost': sum(not correct[i] and old[i] for i in active)}


def main(args):
    started = time.monotonic()
    output = OUT / args.run
    output.mkdir(parents=True, exist_ok=True)
    if (output / 'RESULTS.json').exists():
        raise FileExistsError(output / 'RESULTS.json')
    device, base, audit, model, _ = trial.prepare()
    source = torch.load(prior.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(source['model'])
    combined, annotation, _, _ = prior.views.edited.catalogue(base, audit, device)
    data, start = prior.views.kept.extend(combined, annotation, device, prior.views.reference.verified,
                                          labels_dir=prior.views.LABELS)
    extension = oracle.read(prior.views.LABELS / 'SUMMARY.json')['new_views']
    boundary = len(data['rows']) - extension
    sampler = prior.views.MoreViews(prior.views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    batches = batches_from(sampler, source['step'], args.steps, args.batch)
    cache, candidate_bank, lookup = encode_training(model, data, batches, device)
    models = {name: CandidateAligner(model, name == 'early_fusion').to(device) for name in ARMS}
    models['early_fusion'].load_state_dict(models['independent'].state_dict())
    test_initialization(model, models, cache, candidate_bank, lookup, data, batches[0], device)
    protocol = {'source': str(prior.SOURCE), 'steps': args.steps, 'batch': args.batch,
                'candidates_per_query': len(batches[0][0][1]), 'unique_training_inputs': len(cache),
                'frozen_encoder_features_and_scorer': True,
                'params': {k: sum(p.numel() for p in m.parameters() if p.requires_grad) for k, m in models.items()},
                'schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest()}
    print(json.dumps(protocol), flush=True)
    result = {'protocol': protocol,
              'history': fit(models, batches, cache, candidate_bank, lookup, data, annotation, output, device)}
    del cache, candidate_bank
    if not args.smoke:
        bank, indices, landmarks = prior.eval_bank(base, device)
        recorded = {r['index']: r for r in oracle.read(oracle.PRIOR / 'CONNECTED_ROWS.json')}
        assert len(recorded) == 393
        result['geometry'] = geometry(model, models, bank, landmarks, recorded, device)
        print(json.dumps({k: v for k, v in result['geometry'].items() if k != 'cases'}), flush=True)
        graph_bank = graph.GraphBank()
        report = {}
        for group, idxs in {'length_and_jitter': sorted(recorded), 'jitter': indices['jitter']}.items():
            _, rows, _ = local.rank(model, {}, bank, idxs, graph_bank, device, alternative=Ranking(model, models))
            report[group] = {kind: ranking_report(values, rows['initial']) for kind, values in rows.items()}
            if group == 'length_and_jitter':
                assert report[group]['initial']['correct'] == 266
                report['length_and_jitter_paired'] = {
                    kind: ranking_report(values, rows['initial'], set(indices['full'])) for kind, values in rows.items()}
                assert report['length_and_jitter_paired']['initial']['correct'] == 215
            else:
                assert report[group]['initial']['correct'] == 271
            (output / f'{group.upper()}_ROWS.json').write_text(json.dumps(rows), encoding='utf8')
            print(json.dumps({'group': group, 'results': report[group]}), flush=True)
        result['ranking'] = report
    result['seconds'] = round(time.monotonic() - started, 1)
    (output / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--batch', type=int, default=64)
    parser.add_argument('--smoke', action='store_true')
    main(parser.parse_args())
