#!/usr/bin/env python3
"""Train a BQ feature pyramid conditioned at each stage on the current template bank."""

import copy
import json
import math
import time

import torch
from torch import nn
from torch.nn import functional as F

import train_bq_same_outline as prior


post, trial, rec = prior.post, prior.trial, prior.rec
OUT = prior.OUT.parent / 'bq_template_context_200'
STEPS = 200
WIDTH = 32
HEADS = 4
TEMPLATE_SIDE = 4
QUERY_SIDE = 8
ARMS = ('template_local', 'template_interaction')


def spatial_tokens(feature, side):
    return F.adaptive_avg_pool2d(feature, (side, side)).flatten(2).transpose(1, 2)


class TemplateConditioning(nn.Module):
    def __init__(self, channels):
        super().__init__()
        self.template_projection = nn.Linear(channels, WIDTH)
        self.query_projection = nn.Linear(channels, WIDTH)
        self.position = nn.Linear(2, WIDTH, bias=False)
        self.template_attention = nn.MultiheadAttention(WIDTH, HEADS, batch_first=True)
        self.template_norm = nn.LayerNorm(WIDTH)
        self.query_key = nn.Linear(WIDTH, WIDTH)
        self.query_value = nn.Linear(WIDTH, WIDTH)
        self.residual = nn.Linear(WIDTH, channels)
        nn.init.zeros_(self.residual.weight)
        nn.init.zeros_(self.residual.bias)
        self.query_weight = nn.Linear(WIDTH, 1)
        self.template_weight = nn.Linear(WIDTH, 1)

    def positions(self, side, device):
        return self.position(rec.base.unit_grid(side, side, 1, device).flatten(1, 2))

    def heads(self, tokens):
        return tokens.unflatten(-1, (HEADS, WIDTH // HEADS)).transpose(1, 2)

    def prepare(self, raw_templates, across_templates):
        sets, count, sites, _ = raw_templates.shape
        local = self.template_projection(raw_templates) + self.positions(TEMPLATE_SIDE, raw_templates.device)
        if across_templates:
            tokens = local.flatten(1, 2)
        else:
            tokens = local.flatten(0, 1)
        attended, _ = self.template_attention(tokens, tokens, tokens, need_weights=False)
        tokens = self.template_norm(tokens + attended).reshape(sets, count, sites, WIDTH)
        flattened = tokens.flatten(1, 2)
        keys = self.heads(self.query_key(flattened))
        values = self.heads(self.query_value(flattened))
        weights = self.template_weight(tokens).squeeze(-1).softmax(-1)
        return tokens, keys, values, weights

    def forward(self, feature, bank):
        templates, keys, values, tw = bank
        side = min(QUERY_SIDE, *feature.shape[-2:])
        query = self.query_projection(spatial_tokens(feature, side)) + self.positions(side, feature.device)
        keys = keys.expand(len(feature), -1, -1, -1)
        values = values.expand(len(feature), -1, -1, -1)
        attended = F.scaled_dot_product_attention(self.heads(query), keys, values)
        update = self.residual(attended.transpose(1, 2).flatten(2)).transpose(1, 2)
        gain = F.interpolate(update.unflatten(2, (side, side)), size=feature.shape[-2:],
                             mode='bilinear', align_corners=False)
        feature = feature * (1 + gain.tanh())

        query = self.query_projection(spatial_tokens(feature, side))
        qw = self.query_weight(query).squeeze(-1).softmax(-1)
        cosine = torch.einsum('bpd,bntd->bnpt', F.normalize(query, dim=-1), F.normalize(templates, dim=-1))
        coverage = (cosine.amax(-1) * qw[:, None]).sum(-1)
        support = (cosine.amax(-2) * tw).sum(-1)
        q_summary = (query * qw[..., None]).sum(1)[:, None]
        t_summary = (templates * tw[..., None]).sum(2)
        comparison = ((q_summary - t_summary).abs(), q_summary * t_summary,
                      coverage[..., None], support[..., None])
        return feature, torch.cat(comparison, dim=-1)


class ContextMatcher(nn.Module):
    def __init__(self, bq, across_templates):
        super().__init__()
        self.stem = copy.deepcopy(bq.stem)
        self.stages = copy.deepcopy(bq.stages)
        self.levels = nn.ModuleList(TemplateConditioning(cross.channels) for cross in bq.cross)
        self.across_templates = across_templates
        self.readout = nn.Sequential(nn.Linear(len(self.levels) * (2 * WIDTH + 2), 128),
                                     nn.SiLU(), nn.Linear(128, 1))

    def prepare(self, templates, ids):
        return [layer.prepare(raw[ids], self.across_templates) for layer, raw in zip(self.levels, templates)]

    def forward(self, query, prepared):
        feature = self.stem(query)
        evidence = []
        for stage, layer, bank in zip(self.stages, self.levels, prepared):
            feature, local = layer(stage(feature, None), bank)
            evidence.append(local)
        return self.readout(torch.cat(evidence, dim=-1)).squeeze(-1)


@torch.inference_mode()
def template_features(encoder, masks):
    batches = [[spatial_tokens(level, TEMPLATE_SIDE) for level in encoder.encode(batch.float(), None)]
               for batch in masks.split(32)]
    # These features are later consumed by trainable projections.
    return [torch.cat(levels, dim=0) for levels in zip(*batches)]


def fit_step(model, optimizer, scaler, data, templates, examples, training_bank, device):
    model.train()
    optimizer.zero_grad(set_to_none=True)
    total = 0.
    ordinary = post.frozen.grouped_batches(data, examples[:prior.BATCH // 2], prior.MICROBATCH)
    synthetic = post.frozen.grouped_batches(data, examples[prior.BATCH // 2:], prior.MICROBATCH)
    for part in ordinary + synthetic:
        query = prior.images(data, part, device)
        ids = torch.tensor([ids for _, ids, _ in part], device=device)
        if 'family' in data['rows'][part[0][0]]:
            target = torch.tensor([target for _, _, target in part], device=device)
        else:
            target = (ids[:, :1] == training_bank).float()
            ids = training_bank
        with torch.autocast(device_type='cuda', dtype=torch.float16):
            logits = model(query, model.prepare(templates, ids))
            loss = prior.objective(logits, target)
        if not torch.isfinite(loss):
            raise ValueError('Non-finite ranking loss')
        share = len(part) / len(examples)
        scaler.scale(loss * share).backward()
        total += float(loss.detach()) * share
    scaler.unscale_(optimizer)
    norm = torch.nn.utils.clip_grad_norm_(model.parameters(), 5.)
    scaler.step(optimizer)
    scaler.update()
    return total, bool(norm.isfinite())


@torch.inference_mode()
def preflight(model, data, templates, device):
    query = prior.images(data, [prior.pairs(data, 0, 'hard_ambiguity')[0]], device)
    ids = torch.arange(5, device=device)[None]
    permutation = torch.tensor([4, 0, 2, 3, 1], device=device)
    reference = model(query, model.prepare(templates, ids))
    shuffled = model(query, model.prepare(templates, ids[:, permutation]))
    torch.testing.assert_close(shuffled, reference[:, permutation], rtol=1e-5, atol=1e-6)
    resized = model(query, model.prepare(templates, ids[:, :3]))
    if resized.shape != (1, 3) or not torch.isfinite(resized).all():
        raise ValueError('Invalid variable-bank scores')
    across = model.prepare(templates, ids)[0][0][:, 0]
    reduced = model.prepare(templates, ids[:, :3])[0][0][:, 0]
    if torch.allclose(across, reduced):
        raise ValueError('First template does not receive evidence from other candidates')


@torch.inference_mode()
def same_outline(models, data, templates, device):
    lookup = data['templates_by_family']
    rows = data['rows']
    items = [(i, [lookup[rows[i]['family'], side] for side in ('a', 'b')])
             for i in data['partitions']['test']]
    details = {name: [] for name in models}
    for part in post.frozen.grouped_batches(data, items, prior.MICROBATCH):
        query = prior.images(data, part, device)
        ids = torch.tensor([ids for _, ids in part], device=device)
        for name, model in models.items():
            values = model(query, model.prepare(templates, ids)).tolist()
            for (i, _), (a, b) in zip(part, values):
                row = rows[i]
                details[name].append({**{k: row[k] for k in ('family', 'source_case', 'resolution', 'variant')},
                                      'logit_a': a, 'logit_b': b})
    result = {}
    for name, predictions in details.items():
        trial.probe.write_csv(OUT / f'PAIRS_{name}.csv', predictions)
        result[name] = {**prior.summarize(predictions), **paired_outlines(predictions)}
    return result


def paired_outlines(predictions):
    groups = {}
    for row in predictions:
        cases = groups.setdefault(row['source_case'], {})
        if row['variant'] in cases:
            raise ValueError('Repeated same-outline variant')
        cases[row['variant']] = float(row['logit_a']) - float(row['logit_b'])
    if any(set(cases) != {'a', 'b', 'missing'} for cases in groups.values()):
        raise ValueError('Incomplete same-outline comparison')
    return {'paired_sources': len(groups),
            'both_clear_variants_correct': sum(cases['a'] > 0 > cases['b'] for cases in groups.values())}


@torch.inference_mode()
def rank(models, data, templates, indices, label, device):
    ids = torch.arange(len(data['names']), device=device)[None]
    banks = {name: model.prepare(templates, ids) for name, model in models.items()}
    items = [(i, [data['name_index'][data['rows'][i]['symbol']]]) for i in indices]
    details = {name: [] for name in models}
    for part in post.frozen.grouped_batches(data, items, 16):
        query = prior.images(data, part, device)
        for name, model in models.items():
            scores = model(query, banks[name]).argsort(dim=1, descending=True).tolist()
            for (i, [truth]), order in zip(part, scores):
                row = data['rows'][i]
                details[name].append({'case_index': i, 'symbol': row['symbol'],
                                      'resolution': row['resolution'], 'angle': row['angle'],
                                      'rank': order.index(truth) + 1, 'predicted_symbol': data['names'][order[0]]})
    result = {}
    for name, predictions in details.items():
        trial.probe.write_csv(OUT / f'{label}_{name}.csv', predictions)
        ranks = [row['rank'] for row in predictions]
        result[name] = {'cases': len(ranks), 'candidates': ids.shape[1],
                        'top1': sum(pos == 1 for pos in ranks), 'top3': sum(pos <= 3 for pos in ranks)}
    return result


def save_report(report):
    path = OUT / 'COMPARISON.json'
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(report, indent=2), encoding='utf-8')
    temp.replace(path)


def main():
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    trial.CAP.base.previous.seed_everything(prior.SEED)
    device = torch.device('cuda')
    if (OUT / 'COMPARISON.json').exists():
        raise FileExistsError(OUT / 'COMPARISON.json')
    OUT.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    old, data = prior.load_corpus(device)
    encoder = prior.checkpoint_model(device).bq.eval().requires_grad_(False)
    # Merge the cached inference tensors into normal tensors for autograd.
    templates = [level.clone() for level in template_features(encoder, data['target_masks'])]
    initial = ContextMatcher(encoder, across_templates=False).to(device).requires_grad_(True)
    models = {name: copy.deepcopy(initial) for name in ARMS}
    models['template_interaction'].across_templates = True
    preflight(models['template_interaction'].eval(), data, templates, device)
    parameters = sum(p.numel() for p in initial.parameters())
    print(json.dumps({'preflight': 'variable candidate count; permutation equivariant; actual template interaction',
                      'parameters_per_arm': parameters}), flush=True)
    optimizers = {name: torch.optim.AdamW(model.parameters(), lr=4e-4, weight_decay=post.WD)
                  for name, model in models.items()}
    scalers = {name: torch.amp.GradScaler('cuda') for name in ARMS}
    history = []
    updates = {name: 0 for name in ARMS}
    training_bank = torch.tensor([[old['name_index'][n] for n in old['split']['train']]], device=device)
    for step in range(STEPS):
        items = prior.pairs(data, step, 'hard_ambiguity')
        row = {'step': step + 1}
        for name, model in models.items():
            rate = 5e-5 + 3.5e-4 * min(1., (step + 1) / 10) * .5 * (1 + math.cos(math.pi * step / STEPS))
            optimizers[name].param_groups[0]['lr'] = rate
            for _ in range(8):
                row[name], updated = fit_step(model, optimizers[name], scalers[name], data, templates,
                                              items, training_bank, device)
                if updated:
                    updates[name] += 1
                    break
            else:
                raise RuntimeError(f'AMP did not stabilize: {name}')
        if (step + 1) % 25 == 0:
            history.append(row)
            print(json.dumps({**row, 'train_seconds': round(time.monotonic() - start, 1)}), flush=True)
    report = {'protocol': {'steps': updates, 'batch': prior.BATCH,
                           'training_candidates': {'ordinary': training_bank.shape[1], 'same_outline': prior.CANDIDATES},
                           'initial_bq': str(prior.SOURCE), 'parameters_per_arm': parameters,
                           'template_views_per_candidate': 1, 'template_grid': TEMPLATE_SIDE,
                           'query_grid_max': QUERY_SIDE, 'input': 'native raw raster, no liquid resampling',
                           'control': 'same architecture, intra-template attention before joint query conditioning',
                           'trained': 'query tower and template interaction, frozen template tower'},
              'history': history}
    for name, model in models.items():
        model.eval()
        if any(not layer.residual.weight.detach().abs().any() for layer in model.levels):
            raise ValueError(f'Query conditioning did not learn at every level: {name}')
        torch.save({'model': model.state_dict(), 'step': STEPS}, OUT / f'{name}.pt')
    report['same_outline'] = same_outline(models, data, templates, device)
    save_report(report)
    print(json.dumps({'same_outline': report['same_outline']}), flush=True)
    reserved = set(post.subset(old, old['split']['val'], 32, post.SEED + 9))
    indices = [i for n in old['split']['val'] for i in old['groups'][n] if i not in reserved]
    if len(indices) != 1160:
        raise ValueError('Unexpected validation corpus')
    old_features = [level[:len(old['names'])] for level in templates]
    report['heldout_70'] = rank(models, old, old_features, indices, 'HELDOUT_70', device)
    save_report(report)
    print(json.dumps({'heldout_70': report['heldout_70']}), flush=True)
    reused = post.load_reused_test(old, device)
    reused_features = template_features(encoder, reused['target_masks'])
    report['old_test_88'] = rank(models, reused, reused_features, range(len(reused['rows'])), 'TEST_88', device)
    report['seconds'] = round(time.monotonic() - start, 1)
    save_report(report)
    print(json.dumps({'old_test_88': report['old_test_88'], 'seconds': report['seconds']}), flush=True)


if __name__ == '__main__':
    main()
