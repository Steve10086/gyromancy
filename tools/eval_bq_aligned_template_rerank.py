#!/usr/bin/env python3
"""Replay the local template gate on ordinary BQ shortlists and held-out banks."""

import copy
import json
import time

import torch
from torch.nn import functional as F

import train_bq_aligned_template_gate as local
import train_bq_dual_score_distill as distill


prior, trial, pair, post = distill.prior, distill.trial, distill.pair, distill.prior.post
OUT = local.OUT.parent / 'bq_aligned_template_rerank'
SHORTLIST = 4
COEFFICIENTS = (0., .25, .5, 1., 2., 4.)


def project(masks, poses, side):
    """Project each candidate separately, using one output grid in query space."""
    batch, count = poses.shape[:2]
    coords = local.rec.base.unit_grid(side, side, batch * count, masks.device)
    a, b, x, y = poses.flatten(0, 1)[:, None, None].unbind(-1)
    u, v = coords[..., 0] - x, coords[..., 1] - y
    scale2 = (a.square() + b.square()).clamp_min(1e-8)
    grid = torch.stack(((a * u + b * v) / scale2, (-b * u + a * v) / scale2), dim=-1)
    return F.grid_sample(masks.reshape(batch * count, 1, 32, 32).float(), grid,
                         align_corners=False).reshape(batch, count, side, side)


def compare_candidates(masks):
    """Average pairwise exclusive support so unrelated candidates cannot erase it."""
    count = masks.shape[1]
    first, second = masks[:, :, None], masks[:, None, :]
    exclusive = (first - second).clamp_min(0).sum(2) / (count - 1)
    pairs = torch.triu_indices(count, count, offset=1, device=masks.device)
    common = torch.minimum(masks[:, pairs[0]], masks[:, pairs[1]]).mean(1, keepdim=True)
    return exclusive, common


@torch.inference_mode()
def preflight(device):
    masks = torch.zeros((1, 2, 32, 32), device=device)
    masks[0, 0, 5:17, 12] = 1
    masks[0, 1, 9:17, 12] = 1
    masks[0, 1, 20:24, 15] = 1
    pose = masks.new_tensor([[0., 1., 0., 0.]])
    projected = project(masks[:, :, None], pose[:, None].expand(-1, 2, -1), 32)
    torch.testing.assert_close(projected, torch.rot90(masks, -1, (-2, -1)))
    a, b = compare_candidates(projected)
    reference = local.align_maps(masks, pose, 32)
    torch.testing.assert_close(a, reference[0])
    torch.testing.assert_close(b, reference[1])
    expanded = torch.cat((masks, masks[:, :1].rot90(1, (-2, -1))), 1)
    perm = [2, 0, 1]
    base, common = compare_candidates(expanded)
    reordered, other = compare_candidates(expanded[:, perm])
    torch.testing.assert_close(base[:, perm], reordered)
    torch.testing.assert_close(common, other)


@torch.inference_mode()
def extract(initial, base, model, data, indices, label, device):
    targets = data['target_masks']
    selector = distill.selector_for(initial, targets)
    encoded = distill.template_maps(base, targets)
    items = [(i, [data['name_index'][data['rows'][i]['symbol']]]) for i in indices]
    columns = {key: [] for key in ('cases', 'truth', 'shortlist', 'base', 'local', 'ungated', 'tail')}
    seen = 0
    for part in post.frozen.grouped_batches(data, items, 8):
        q = prior.images(data, part, device)
        tokens = selector.query_tokens(q)
        all_scores, all_poses = [], []
        for chunk in torch.arange(len(targets), device=device).split(14):
            ids = chunk[None].expand(len(q), -1)
            liquid, _ = selector.align(q, tokens, ids)
            all_scores.append(pair.score(base, liquid, encoded, ids))
            all_poses.append(selector.poses)
        scores = torch.cat(all_scores, 1)
        order = scores.argsort(1, descending=True)
        ids = order[:, :SHORTLIST]
        poses = torch.cat(all_poses, 1).gather(1, ids[..., None].expand(-1, -1, 4))
        active = project(targets[ids], poses, q.shape[-1])
        exclusive, common = compare_candidates(active)
        local_logits, _ = model(q, exclusive, common)
        disabled, _ = model(q, exclusive, common, gated=False)
        record = {'cases': torch.tensor([i for i, _ in part]), 'truth': torch.tensor([ids[0] for _, ids in part]),
                  'shortlist': ids, 'base': scores.gather(1, ids), 'local': local_logits, 'ungated': disabled,
                  'tail': order[:, SHORTLIST:]}
        if not all(torch.isfinite(values).all() for values in record.values()):
            raise ValueError('Non-finite scores or poses')
        for key, values in record.items():
            columns[key].append(values.cpu())
        seen += len(q)
        if seen // 240 != (seen - len(q)) // 240:
            print(json.dumps({'split': label, 'scored': seen, 'total': len(items)}), flush=True)
    packed = {key: torch.cat(value) for key, value in columns.items()}
    if set(packed['cases'].tolist()) != set(indices) or len(packed['cases']) != len(indices):
        raise ValueError(f'Case coverage changed: {label}')
    torch.save(packed, OUT / f'SCORES_{label}.pt')
    return packed


def ranking(data, name, coefficient):
    reranked = (data['base'] + coefficient * data[name]).argsort(1, descending=True)
    return torch.cat((data['shortlist'].gather(1, reranked), data['tail']), dim=1)


def accuracy(data, order):
    hit = order == data['truth'][:, None]
    return {'cases': len(hit), 'top1': int(hit[:, 0].sum()), 'top3': int(hit[:, :3].any(1).sum()),
            'top4_recall': int(hit[:, :4].any(1).sum())}


def summarize(data, name, coefficient):
    baseline = (data['shortlist'][:, 0] == data['truth'])
    order = ranking(data, name, coefficient)
    promoted = order[:, 0] == data['truth']
    return {**accuracy(data, order), 'wrong_to_correct': int((~baseline & promoted).sum()),
            'correct_to_wrong': int((baseline & ~promoted).sum())}


def choose_weight(dev, name):
    tried = {value: summarize(dev, name, value) for value in COEFFICIENTS}
    chosen = max(COEFFICIENTS, key=lambda weight: (tried[weight]['top1'], tried[weight]['top3'], -weight))
    return chosen, tried


def save_predictions(label, data, source, coefficient):
    best = ranking(data, 'local', coefficient)
    no_gate = ranking(data, 'ungated', coefficient)
    baseline = ranking(data, 'local', 0.)
    ranks = [(order == data['truth'][:, None]).int().argmax(1).add(1).tolist() for order in (baseline, best, no_gate)]
    rows = []
    for case, a, b, c in zip(data['cases'].tolist(), *ranks):
        row = source['rows'][case]
        rows.append({'case_index': case, 'symbol': row['symbol'], 'angle': row['angle'], 'resolution': row['resolution'],
                     'baseline_rank': a, 'local_rank': b, 'ungated_rank': c})
    trial.probe.write_csv(OUT / f'PREDICTIONS_{label}.csv', rows)


def main():
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    start = time.monotonic()
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    preflight(device)
    initial = prior.checkpoint_model(device).eval()
    base = copy.deepcopy(initial.bq).eval()
    base.load_state_dict(trial.staged.read(distill.OUT / 'liquid_distill.pt')['model'])
    local_model = local.Matcher(initial.bq).to(device).eval()
    local_model.load_state_dict(trial.staged.read(local.OUT / 'MODEL.pt')['model'])
    main = post.load_data(post.MAIN_DATA, device)
    reserve = post.subset(main, main['split']['val'], 32, post.SEED + 9)
    excluded = set(reserve)
    heldout = [i for n in main['split']['val'] for i in main['groups'][n] if i not in excluded]
    reused = post.load_reused_test(main, device)
    dev = extract(initial, base, local_model, main, reserve[::4], 'DEVELOPMENT_70', device)
    chosen, tried = choose_weight(dev, 'local')
    ungated_weight, ungated_grid = choose_weight(dev, 'ungated')
    print(json.dumps({'development_coefficient': chosen, 'development': tried}), flush=True)
    report = {'shortlist': SHORTLIST, 'base': 'single-score liquid_distill', 'head': 'frozen aligned-template gate',
              'poses': 'existing coarse BQ similarity for each candidate; never resample the query in the reranker',
              'development_grid': tried, 'chosen_coefficient': chosen,
              'ungated_development_grid': ungated_grid, 'ungated_coefficient': ungated_weight, 'test': {}}
    expected = {'HELDOUT_70': (790, 917), 'OLD_TEST_88': (423, 495)}
    for source, indices, label in [(main, heldout, 'HELDOUT_70'), (reused, range(len(reused['rows'])), 'OLD_TEST_88')]:
        data = extract(initial, base, local_model, source, indices, label, device)
        baseline = summarize(data, 'local', 0.)
        if (baseline['top1'], baseline['top3']) != expected[label]:
            raise ValueError(f'Prior baseline did not reproduce: {label}: {baseline}')
        entry = {'templates': len(source['names']), 'baseline': baseline,
                 'selected_local': summarize(data, 'local', chosen),
                 'same_weight_gate_disabled': summarize(data, 'ungated', chosen),
                 'calibrated_gate_disabled': summarize(data, 'ungated', ungated_weight),
                 'prespecified_half_weight': summarize(data, 'local', .5)}
        report['test'][label] = entry
        save_predictions(label, data, source, chosen)
        print(json.dumps({label: entry}), flush=True)
    report['seconds'] = round(time.monotonic() - start, 1)
    (OUT / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
