#!/usr/bin/env python3
"""Check and extend the integrated S200 model to exact quarter-turn inputs."""

import argparse
import json
import math
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_integrated_s200 as original


s200, main, base = original.s200, original.main, original.base
OUT = original.OUT.parent / 'bq_integrated_quadrants_s200'
SEED = original.SEED
PER_STRUCTURE = 16
SELECTOR_STEPS = 350
SELECTOR_BATCH = 256
TRAIN_PER_STRUCTURE = 24


def prepare():
    torch.set_num_threads(1)
    main.transfer.trial.rigid.shared.configure()
    main.transfer.trial.staged.SWEEP.install_cache()
    base.previous.seed_everything(SEED)
    device = torch.device('cuda')
    data, audit = s200.load_s200(device)
    model = original.Integrated().to(device).eval()
    checkpoint = torch.load(original.OUT / 'BEST.pt', map_location=device, weights_only=True)
    model.load_state_dict(checkpoint['model'])
    return device, data, audit, model, checkpoint['step']


def split_probe(data):
    names = sorted(data['split']['val'])
    rng = np.random.default_rng(SEED)
    dev = [int(i) for name in names for i in rng.choice(data['groups'][name], 4, replace=False)]
    reserve = set(dev)
    rng = np.random.default_rng(SEED + 64)
    probe = [int(i) for name in names for i in rng.choice([j for j in data['groups'][name] if j not in reserve],
                                                        PER_STRUCTURE, replace=False)]
    if reserve & set(probe):
        raise ValueError('Quarter-turn probe overlaps checkpoint selection')
    return dev, probe


def summarize(rows):
    return {'cases': len(rows), 'top1': sum(row['rank'] == 1 for row in rows),
            'top3': sum(row['rank'] <= 3 for row in rows)}


@torch.inference_mode()
def bank_views(model, templates):
    rotations = []
    for quarter in range(4):
        masks = templates.float().rot90(-quarter, (-2, -1))
        parts = [model.template_state(part) for part in masks.split(40)]
        rotations.append([torch.cat(level) for level in zip(*parts)])
    return [torch.stack(level, dim=1) for level in zip(*rotations)]


def select_view(cache, quarter, count):
    lookup = torch.arange(cache[0].shape[0], device=cache[0].device)[None].expand(count, -1)
    if isinstance(quarter, int):
        return [level[:, quarter][None].expand(count, -1, *level.shape[2:]) for level in cache]
    return [level[lookup, quarter] for level in cache]


@torch.inference_mode()
def evaluate(model, selector, data, indices, device, *, choose=None, calibrate=None,
             include_predictions=False, force_positive_quarter=False, quarters=(0, 1, 2, 3), contrasts=None,
             shortlist=0):
    model.eval()
    names = sorted(data['split']['val'])
    positions = {name: j for j, name in enumerate(names)}
    ids = [data['name_index'][name] for name in names]
    cached = bank_views(model, data['target_masks'][ids])
    selector_cache = None if selector is None else selector.embed(cached[0])
    if calibrate is not None and choose is None:
        raise ValueError('Score calibration requires evidence from a quadrant chooser')
    if force_positive_quarter and choose is None:
        raise ValueError('The positive-quadrant audit requires predicted negative quarters')
    contrast_ids = {field: {i: [positions[name] for name in candidates] for i, candidates in cases.items()}
                    for field, cases in (contrasts or {}).items()}
    items = [(i, [positions[data['rows'][i]['structure']]]) for i in indices]
    result = []
    for quarter in quarters:
        for part in main.post.frozen.grouped_batches(data, items, 8):
            raw = original.previous.batch_queries(data, part, device)
            query = raw.rot90(-quarter, (-2, -1)).contiguous()
            state = model.encode_query(query)
            truth = torch.tensor([target[0] for _, target in part], device=device)
            if choose is not None:
                phases, evidence = choose(query, state)
            else:
                phases = quarter if selector is None else selector.score(state[1], selector_cache).argmax(-1)
            if force_positive_quarter:
                phases = phases.scatter(1, truth[:, None], quarter)
            pieces, residual = [], []
            for start in range(0, len(ids), 16):
                sliced = [level[start:start + 16] for level in cached]
                picked = phases if isinstance(phases, int) else phases[:, start:start + 16]
                view = select_view(sliced, picked, len(query))
                projected, _, fine = model.compare(state, view, 1.)
                pieces.append(projected)
                residual.append(fine)
            logits = model.score(query, state, torch.cat(pieces, dim=1), torch.cat(residual, dim=1))
            scores = {'rank': logits}
            if calibrate is not None:
                scores.update(calibrate(logits, evidence))
            ordering = {key: value.argsort(1, descending=True) for key, value in scores.items()}
            ranks = {key: (value.eq(truth[:, None]).int().argmax(1) + 1).tolist() for key, value in ordering.items()}
            predictions = {}
            if include_predictions:
                predictions = {f'{key}_template': [names[i] for i in value[:, 0].tolist()]
                               for key, value in ordering.items()}
            margins = [{} for _ in part]
            if shortlist:
                key = 'calibrated_rank' if 'calibrated_rank' in scores else 'rank'
                nearest = ordering[key][:, :shortlist]
                sorted_scores = scores[key].gather(1, nearest).tolist()
                for j, candidates in enumerate(nearest.tolist()):
                    margins[j]['shortlist'] = list(zip((names[k] for k in candidates), sorted_scores[j]))
            if contrast_ids:
                values = scores.get('calibrated_rank', logits).tolist()
                for j, (i, target) in enumerate(part):
                    for field, cases in contrast_ids.items():
                        rivals = cases.get(i)
                        margins[j][field] = values[j][target[0]] - max(values[j][k] for k in rivals) if rivals else None
            chosen = [quarter] * len(query) if isinstance(phases, int) else phases.gather(1, truth[:, None]).flatten().tolist()
            for j, ((i, _), phase) in enumerate(zip(part, chosen)):
                row = data['rows'][i]
                result.append({'index': i, 'structure': row['structure'], 'rotation': 90 * quarter,
                               'true_angle': float(row['angle']) + quarter * 90, 'positive_phase': phase,
                               **{key: values[j] for key, values in ranks.items()},
                               **{key: values[j] for key, values in predictions.items()}, **margins[j]})
        summary = summarize([row for row in result if row['rotation'] == quarter * 90])
        print(json.dumps({'mode': 'given_quadrant' if selector is None and choose is None else 'selected_quadrant',
                          'rotation': quarter * 90, **summary}), flush=True)
    if len(result) != len(quarters) * len(indices) or len({(row['index'], row['rotation']) for row in result}) != len(result):
        raise ValueError('The orientations do not use matched S200 examples')
    return result


def report(rows):
    return {'all': summarize(rows),
            'by_quadrant': {str(90 * q): summarize([row for row in rows if row['rotation'] == 90 * q])
                            for q in range(4)}}


def oracle():
    OUT.mkdir(parents=True, exist_ok=True)
    result_path = OUT / 'ORACLE_ORIGINAL.json'
    if result_path.exists():
        raise FileExistsError(result_path)
    start = time.monotonic()
    device, data, audit, model, step = prepare()
    _, probe = split_probe(data)
    rows = evaluate(model, None, data, probe, device)
    main.transfer.trial.probe.write_csv(OUT / 'ORACLE_ORIGINAL.csv', rows)
    result = {'manifest_sha256': audit['manifest_sha256'], 'initial_integrated_step': step,
              'probe_cases_per_quadrant': len(probe), 'candidate_templates': len(data['split']['val']),
              'protocol': 'same input cases, exact raster quarter-turns, same original trained weights',
              **report(rows), 'seconds': round(time.monotonic() - start, 1)}
    result_path.write_text(json.dumps(result, indent=2), encoding='utf-8')


class QuarterSelector(nn.Module):
    """Template-side cached 4x4 spatial correlation before either field runs."""

    def __init__(self):
        super().__init__()
        self.embedding = nn.Sequential(nn.LayerNorm(128), nn.Linear(128, 32))
        self.compatibility = nn.Sequential(nn.LayerNorm(16 * 16 + 16 * 3),
                                           nn.Linear(16 * 16 + 16 * 3, 96), nn.SiLU(),
                                           nn.Linear(96, 1))

    def forward(self, query, templates):
        return self.score(query, self.embed(templates))

    def embed(self, tokens):
        return F.normalize(self.embedding(tokens), dim=-1)

    def score(self, query, projected_templates):
        q = self.embed(query)
        t = projected_templates if projected_templates.ndim == 5 else projected_templates[None]
        correlations = torch.einsum('bpd,bnvtd->bnvpt', q, t)
        features = torch.cat((correlations.flatten(-2), correlations.amax(-1), correlations.amax(-2),
                              correlations.diagonal(dim1=-2, dim2=-1)), -1)
        return self.compatibility(features).squeeze(-1)


@torch.no_grad()
def selector_tokens(model, data, indices, device):
    items = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in indices]
    record = []
    for part in main.post.frozen.grouped_batches(data, items, 48):
        query = original.previous.batch_queries(data, part, device)
        names = [ids[0] for _, ids in part]
        for quarter in range(4):
            view = query.rot90(-quarter, (-2, -1)).contiguous()
            tokens = model.encoder.tokens(model.encoder.encode(view))
            record.append((tokens.half(), torch.tensor(names, device=device),
                           torch.full((len(view),), quarter, device=device, dtype=torch.long)))
    return tuple(torch.cat(col) for col in zip(*record))


def equivalent(phases, order):
    return (torch.arange(4, device=phases.device)[None] - phases[:, None]) % (4 // order[:, None]) == 0


@torch.inference_mode()
def score_selector(selector, stored, targets, orders):
    selector.eval()
    tokens, names, phases = stored
    good, exact = 0, 0
    for ids in torch.arange(len(tokens), device=tokens.device).split(256):
        logits = selector(tokens[ids].float(), targets[names[ids], None]).squeeze(1)
        selected = logits.argmax(1)
        allowed = equivalent(phases[ids], orders[names[ids]])
        good += int(allowed.gather(1, selected[:, None]).sum())
        exact += int((selected == phases[ids]).sum())
    return {'cases': len(tokens), 'equivalent_correct': good, 'literal_correct': exact}


def fit_selector(selector, train, dev, targets, orders):
    optimizer = torch.optim.AdamW(selector.parameters(), lr=1e-3, weight_decay=1e-4)
    tokens, names, phases = train
    rng = torch.Generator(device=tokens.device).manual_seed(SEED + 97)
    history, best = [], -1
    for step in range(SELECTOR_STEPS):
        selector.train()
        sample = torch.randint(len(tokens), (SELECTOR_BATCH,), device=tokens.device, generator=rng)
        logits = selector(tokens[sample].float(), targets[names[sample], None]).squeeze(1)
        good = equivalent(phases[sample], orders[names[sample]])
        loss = -logits.log_softmax(1).masked_fill(~good, -torch.inf).logsumexp(1).mean()
        if not torch.isfinite(loss):
            raise ValueError('Non-finite quarter-selection loss')
        optimizer.param_groups[0]['lr'] = 1e-4 + 9e-4 * min(1., (step + 1) / 20) * .5 * (1 + math.cos(math.pi * step / SELECTOR_STEPS))
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        optimizer.step()
        if (step + 1) % 50 == 0:
            metrics = score_selector(selector, dev, targets, orders)
            metrics.update(step=step + 1, loss=float(loss.detach()))
            history.append(metrics)
            if metrics['equivalent_correct'] > best:
                best = metrics['equivalent_correct']
                torch.save({'model': selector.state_dict(), 'step': step + 1}, OUT / 'SELECTOR_BEST.pt')
            print(json.dumps({'stage': 'select_quadrant', **metrics}), flush=True)
    stored = torch.load(OUT / 'SELECTOR_BEST.pt', map_location=tokens.device, weights_only=True)
    selector.load_state_dict(stored['model'])
    return stored['step'], history


def run_selector():
    path = OUT / 'RESULTS.json'
    if path.exists():
        raise FileExistsError(path)
    start = time.monotonic()
    device, data, audit, model, step = prepare()
    baseline = json.loads((OUT / 'ORACLE_ORIGINAL.json').read_text(encoding='utf-8'))
    if baseline['manifest_sha256'] != audit['manifest_sha256'] or baseline['initial_integrated_step'] != step:
        raise ValueError('Oracle results do not match the checkpoint and S200 data')
    model.requires_grad_(False)
    dev, probe = split_probe(data)
    rng = np.random.default_rng(SEED + 91)
    train_ids = [int(i) for name in sorted(data['split']['train'])
                 for i in rng.choice(data['groups'][name], TRAIN_PER_STRUCTURE, replace=False)]
    if any(data['rows'][i]['split'] != 'train' for i in train_ids):
        raise ValueError('The selector saw a held-out template during training')
    template_tokens = bank_views(model, data['target_masks'])[0].clone()
    labels = original.Labels(data, audit, device)
    train = selector_tokens(model, data, train_ids, device)
    selection_set = selector_tokens(model, data, dev, device)
    print(json.dumps({'stage': 'cached', 'base_cases': len(train_ids), 'rotated_cases': len(train[0]),
                      'development': len(selection_set[0]), 'seconds': round(time.monotonic()-start, 1)}), flush=True)
    selector = QuarterSelector().to(device)
    best, history = fit_selector(selector, train, selection_set, template_tokens, labels.orders)
    selector.eval()
    rows = evaluate(model, selector, data, probe, device)
    orders = {name: int(labels.orders[i]) for name, i in data['name_index'].items()}
    for row in rows:
        actual = row['rotation'] // 90
        row['quarter_correct'] = (row['positive_phase'] - actual) % (4 // orders[row['structure']]) == 0
    selected = report(rows)
    for key, values in [('all', rows), *[(str(90 * k), [r for r in rows if r['rotation'] == 90 * k]) for k in range(4)]]:
        scope = selected['all'] if key == 'all' else selected['by_quadrant'][key]
        scope['equivalent_quarter_correct'] = sum(row['quarter_correct'] for row in values)
        scope['literal_quarter_correct'] = sum(row['positive_phase'] == row['rotation'] // 90 for row in values)
        scope['matching_if_quarter_correct'] = summarize([row for row in values if row['quarter_correct']])
        scope['matching_if_quarter_wrong'] = summarize([row for row in values if not row['quarter_correct']])
    main.transfer.trial.probe.write_csv(OUT / 'SELECTED_QUADRANT.csv', rows)
    result = {'protocol': {'corpus': 'S200 only, no posttraining', 'manifest_sha256': audit['manifest_sha256'],
                           'frozen_integrated': True, 'views_encoded_per_template': 4,
                           'input_encodings_per_query': 1, 'coarse_refine_score_paths_per_pair': 1,
                           'selector_steps': SELECTOR_STEPS, 'selector_batch': SELECTOR_BATCH,
                           'train_base_cases': len(train_ids), 'train_rotated_cases': len(train[0]),
                           'candidate_templates': len(data['split']['val'])},
              'oracle': baseline, 'predicted': selected, 'selector_best_step': best, 'history': history,
              'seconds': round(time.monotonic() - start, 1)}
    path.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({'predicted': selected, 'seconds': result['seconds']}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--train-selector', action='store_true')
    if parser.parse_args().train_selector:
        run_selector()
    else:
        oracle()
