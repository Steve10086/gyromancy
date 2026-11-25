"""Fit each failing positive pair with the deployed field, bypassing parameter prediction."""

import json
import time

import numpy as np
import torch
from torch.nn import functional as F

import diag_bq_edit_position_oracle as oracle
import s200_edit_warp_targets as targets


original, trial, graph = oracle.original, oracle.trial, oracle.graph
OUT = oracle.OUT / 'FIELD_CAPACITY.json'
STEPS = 360


@torch.inference_mode()
def predict(model, bank, cases, device):
    branch = graph.topology.edited
    cache = branch.correction.validation_bank(bank, branch.correction.build_raster_bank(bank['target_masks']))
    choose = branch.audit.choose_angles(cache)
    names = sorted(bank['split']['val'])
    result = []
    for case in cases:
        query = torch.as_tensor(case['image'], dtype=torch.float32, device=device)[None, None]
        state = model.encode_query(query)
        phase, _ = choose(query, state)
        quarter = int(phase[0, names.index(case['truth'])])
        idx = bank['name_index'][case['truth']]
        mask = bank['target_masks'][idx:idx + 1].float().rot90(-quarter, (-2, -1))
        candidate = tuple(value.unsqueeze(1) for value in model.template_state(mask))
        _, coarse, residual = model.compare(state, candidate, 1.)
        result.append((quarter, coarse[0, 0], residual[0, 0]))
    return result


def pad(values, device):
    count = max(len(row) for row in values)
    padded = torch.zeros(len(values), count, 1, 2, device=device)
    valid = torch.zeros(len(values), count, 1, device=device)
    for j, row in enumerate(values):
        padded[j, :len(row), 0] = torch.as_tensor(row, device=device)
        valid[j, :len(row)] = 1.
    return padded, valid


def similarity(source, query, valid):
    weight = valid[..., None]
    total = weight.sum(1, keepdim=True)
    src = (source * weight).sum(1, keepdim=True) / total
    dst = (query * weight).sum(1, keepdim=True) / total
    x, y = (source - src).unbind(-1)
    u, v = (query - dst).unbind(-1)
    norm = ((x.square() + y.square()) * valid).sum(1, keepdim=True).clamp_min(1e-6)
    c = ((x * u + y * v) * valid).sum(1, keepdim=True) / norm
    s = ((x * v - y * u) * valid).sum(1, keepdim=True) / norm
    return src, dst, c, s


def apply_similarity(xy, state):
    source, query, a, b = state
    x, y = (xy - source).unbind(-1)
    return torch.stack((a * x - b * y, b * x + a * y), dim=-1) + query


def fit_field(src, observed, valid, scales, coarse, residual):
    head = coarse.detach().clone().requires_grad_()
    angle = residual[:, :2].detach()
    controls = (residual[:, 2:] / .20).clamp(-.99999, .99999).atanh().detach().requires_grad_()
    opt = torch.optim.Adam([head, controls], lr=.04)
    best = torch.full((len(head),), torch.inf, device=head.device)
    best_head, best_local = head.detach().clone(), controls.detach().clone()
    for k in range(STEPS):
        if k in (160, 270):
            opt.param_groups[0]['lr'] *= .45
        opt.zero_grad(set_to_none=True)
        fitted = original.compose(head, torch.cat((angle, .20 * controls.tanh()), dim=1), src)
        error = (fitted - observed) * scales
        loss = (F.smooth_l1_loss(error, torch.zeros_like(error), reduction='none', beta=.75).sum(-1) * valid)
        by_case = loss.sum((1, 2)) / valid.sum((1, 2))
        with torch.no_grad():
            update = by_case < best
            best[update] = by_case[update]
            best_head[update] = head[update]
            best_local[update] = controls[update]
        by_case.mean().backward()
        opt.step()
    return best_head, torch.cat((angle, .20 * best_local.tanh()), dim=1), best


def measure(cases, initial, device):
    quarter, coarse, residual = zip(*initial)
    coarse, residual = torch.stack(coarse).clone(), torch.stack(residual).clone()
    source = [oracle.rotate(torch.as_tensor(case['canonical']), q).numpy() for case, q in zip(cases, quarter)]
    query = [case['observed'] for case in cases]
    split = lambda rows, sl: pad([row[:, sl].reshape(-1, 2) for row in rows], device)
    src, valid = split(source, slice(None, None, 2))
    obs, _ = split(query, slice(None, None, 2))
    test, test_valid = split(source, slice(1, None, 2))
    test_truth, _ = split(query, slice(1, None, 2))
    scales = torch.tensor([case['image'].shape[0] / 2 for case in cases], device=device).view(-1, 1, 1, 1)
    sim = similarity(src, obs, valid)
    reset = torch.zeros_like(coarse)
    reset[:, :2] = torch.stack([x[:, 0, 0] for x in sim[2:]], dim=1)
    reset_residual = torch.zeros_like(residual)
    reset_residual[:, 0] = 1.
    head, local, loss = fit_field(src, obs, valid, scales, coarse, residual)
    head2, local2, loss2 = fit_field(src, obs, valid, scales, reset, reset_residual)
    take = (loss2 < loss)[:, None]
    head, local = torch.where(take, head2, head), torch.where(take, local2, local)
    predictions = {
        'network': original.compose(coarse, residual, test),
        'direct_similarity': apply_similarity(test, sim),
        'direct_existing_field': original.compose(head, local, test),
        'metadata_interpolation_reference': torch.zeros_like(test)
    }
    for j, (a, b) in enumerate(zip(source, query)):
        expected = targets.mapped_points(a[:, ::2], b[:, ::2], a[:, 1::2].reshape(-1, 2))
        predictions['metadata_interpolation_reference'][j, :len(expected), 0] = torch.as_tensor(expected, device=device)
    rows = []
    for j, case in enumerate(cases):
        info = {k: case[k] for k in ('index', 'truth', 'rival', 'side', 'condition')}
        info['test_landmarks'] = int(test_valid[j].sum())
        info['metrics'] = {}
        for mode, predicted in predictions.items():
            delta = ((predicted[j] - test_truth[j]) * scales[j]).norm(dim=-1)[test_valid[j].bool()].detach().cpu().numpy()
            info['metrics'][mode] = {'median_px': float(np.median(delta)), 'p90_px': float(np.quantile(delta, .9)),
                                     'within_1px': int((delta <= 1.).sum())}
        rows.append(info)
    return rows


def summarize(rows):
    return {mode: {'case_median_of_median_px': float(np.median([v['metrics'][mode]['median_px'] for v in rows])),
                   'case_median_of_p90_px': float(np.median([v['metrics'][mode]['p90_px'] for v in rows])),
                   'fraction_of_landmarks_within_1px': sum(v['metrics'][mode]['within_1px'] for v in rows) /
                   sum(v['test_landmarks'] for v in rows),
                   'cases_with_p90_within_1px': sum(v['metrics'][mode]['p90_px'] <= 1. for v in rows)}
            for mode in rows[0]['metrics']}


def main():
    start = time.monotonic()
    previous = oracle.read(oracle.OUT / 'RESULTS.json')['source']['cases']
    ids = {(row['index'], row['condition']) for row in previous}
    device, base, _, model, _ = trial.prepare()
    model.load_state_dict(torch.load(oracle.connectivity.SOURCE, map_location='cpu', weights_only=True)['model'])
    bank, _ = graph.reference.evaluation.bank_data(base, device)
    bank['split']['val'] = sorted(n for n in bank['split']['val'] if graph.canonical_topology(n)[0] == 1)
    errors = oracle.read(oracle.PRIOR / 'ERRORS_BY_EDIT_AND_GEOMETRY.json')['cases']
    by_index = {r['index']: r for r in errors}
    atlas = targets.EditAtlas()
    cases = [oracle.prepare_case(atlas, bank, by_index[i], c, device) for i, c in sorted(ids)]
    assert len(cases) == 62 and all(isinstance(c, dict) for c in cases)
    init = predict(model, bank, cases, device)
    rows = measure(cases, init, device)
    summary = {c: summarize([r for r in rows if r['condition'] == c]) for c in ('jitter', 'full')}
    result = {'protocol': {'pairs': len(cases) // 2, 'optimizer_steps_each_start': STEPS,
                           'fit': 'even-numbered stroke samples', 'evaluation': 'odd-numbered stroke samples on same strokes',
                           'params': 'existing coarse field and bounded residual, no updates to the network'},
              'summary': summary, 'rows': rows, 'seconds': round(time.monotonic() - start, 2)}
    OUT.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == '__main__':
    main()
