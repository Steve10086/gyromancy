"""Measure whether learned local refinement improves actual BQ predictions."""

import json
from time import perf_counter

import numpy as np
import torch
import torch.nn.functional as F

import eval_bq_velocity_field as standard
import probe_bq_velocity_field as probe
import topo_bq_local_refiner as local
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec
import train_bq_local_refiner as trial
import train_bq_velocity_field as shared


def make_warp(name, field, device):
    if name == 'refiner':
        return local.RefinedWarp(field).to(device).eval()
    return standard.make_warp(name, field, device)


def summarize(rows):
    keys = ('coupling_dice', 'refiner_dice', 'coupling_hard_iou', 'refiner_hard_iou',
            'coupling_angle_error', 'refiner_angle_error', 'refiner_fallback')
    return {'cases': len(rows), **{key: float(np.mean([r[key] for r in rows])) for key in keys}}


def compare_reconstruction(model, device):
    data = post.load_data(post.FIELD_DATA, device)
    selection = set(post.subset(data, data['split']['val'], 16, post.SEED + 9))
    chosen = [i for name in data['split']['val'] for i in data['groups'][name] if i not in selection]
    items = [(i, [data['field_target_index'][data['rows'][i]['template_id']]]) for i in chosen]
    rows = []
    with torch.inference_mode():
        for _, part in post.batching.split_batches(data, items):
            query, _, template, _ = rec.make_batch(data, part, device)
            out, grid, coarse_params, _, _, valid = model(query, template)
            points = rec.base.unit_grid(32, 32, len(part), device)
            base_grid = rec.field.field_points(coarse_params, points)
            base_output = F.grid_sample(query, base_grid, align_corners=False)
            angle = torch.tensor([float(data['rows'][i]['angle']) for i, _ in part], device=device)
            old = shared.case_metrics(base_output, template, base_grid, angle)
            new = shared.case_metrics(out, template, grid, angle)
            metrics = torch.stack((*old, *new, (~valid).float())).T.cpu().tolist()
            for (i, _), (od, oi, oe, nd, ni, ne, fallback) in zip(part, metrics):
                row = data['rows'][i]
                rows.append(dict(case=row['image_path'], symbol=row['symbol'], angle=float(row['angle']),
                                 resolution=int(row['resolution']), coupling_dice=od, coupling_hard_iou=oi,
                                 coupling_angle_error=oe, refiner_dice=nd, refiner_hard_iou=ni,
                                 refiner_angle_error=ne, refiner_fallback=fallback))
    probe.write_csv(trial.OUT / 'HELDOUT_PREDICTIONS.csv', rows)
    return {'all': summarize(rows),
            'by_angle': {str(a): summarize([r for r in rows if a <= r['angle'] < a + 15]) for a in range(0, 90, 15)},
            'by_resolution': {str(side): summarize([r for r in rows if r['resolution'] == side])
                              for side in (16, 24, 32, 48)},
            'by_symbol': {name: summarize([r for r in rows if r['symbol'] == name]) for name in data['split']['val']}}


def benchmark(arms):
    cpu = torch.device('cpu')
    data = post.load_data(post.FIELD_DATA, cpu)
    candidates = data['target_masks'][:64].float()
    item = next(i for i in data['groups'][data['split']['val'][0]] if int(data['rows'][i]['resolution']) == 32)
    query = rec.base.get_query(data, item, cpu)
    aligners = {name: make_warp(name, field.cpu(), cpu) for name, field in arms.items()}
    result = {'protocol': 'single-thread PyTorch CPU, 32px query, four views, cached templates, no BQ scoring'}
    with torch.inference_mode():
        for aligner in aligners.values():
            aligner.cache_templates(candidates)
        for count in (1, 64):
            ids = torch.arange(count)[None]
            elapsed = {name: [] for name in aligners}
            for index in range(20):
                order = list(aligners) if index % 2 else list(reversed(aligners))
                for name in order:
                    aligner = aligners[name]
                    start = perf_counter()
                    aligner.align(query, aligner.query_tokens(query), ids)
                    if index >= 4:
                        elapsed[name].append(1000 * (perf_counter() - start))
            result[str(count)] = {name: float(np.median(times)) for name, times in elapsed.items()}
    return result


def overlap_ranking(arms, device):
    """Check whether local correction raises overlap for competing templates."""
    data = post.load_data(post.MAIN_DATA, device)
    exclude = set(post.subset(data, data['split']['val'], 32, post.SEED + 9))
    rng = np.random.default_rng(11931)
    selected = [int(i) for name in sorted(data['split']['val'])
                for i in rng.choice([i for i in data['groups'][name] if i not in exclude], 32, replace=False)[:16]]
    items = [(i, [data['name_index'][data['rows'][i]['symbol']]]) for i in selected]
    targets = data['target_masks']
    candidate = torch.arange(len(data['names']), device=device)
    results = {}
    with torch.inference_mode():
        for name, field in arms.items():
            aligner = make_warp(name, field, device)
            aligner.cache_templates(targets)
            records = []
            for _, group in post.batching.split_batches(data, items):
                for batch_start in range(0, len(group), 8):
                    batch = group[batch_start:batch_start + 8]
                    query = torch.cat([rec.base.get_query(data, i, device) for i, _ in batch])
                    tokens = aligner.query_tokens(query)
                    scores = []
                    for chunk in candidate.split(14):
                        ids = chunk[None].expand(len(query), -1)
                        output, _ = aligner.align(query, tokens, ids)
                        score = rec.reconstruction_scores(output, targets[ids.reshape(-1)])[0]
                        scores.append(score.reshape(len(query), len(chunk)))
                    values = torch.cat(scores, dim=1)
                    expected = torch.tensor([ids[0] for _, ids in batch], device=device)
                    positive = values.gather(1, expected[:, None]).flatten()
                    wrong = values.scatter(1, expected[:, None], -torch.inf).amax(1)
                    records.extend(torch.stack((positive, wrong), dim=1).cpu().tolist())
            positive, wrong = np.asarray(records).T
            results[name] = {'cases': len(records), 'correct_template_dice': float(positive.mean()),
                             'strongest_wrong_dice': float(wrong.mean()),
                             'mean_margin': float((positive - wrong).mean()), 'top1': int((positive > wrong).sum())}
    return results


def main():
    torch.set_num_threads(1)
    shared.configure()
    device = torch.device('cuda')
    model = trial.build(128).to(device)
    checkpoint = torch.load(trial.OUT / 'BEST.pt', map_location='cpu', weights_only=False)
    model.load_state_dict(checkpoint['model'], strict=True)
    model.eval()
    baseline = torch.load(trial.BASELINE, map_location='cpu', weights_only=False)['model']
    if not all(torch.equal(value.cpu(), baseline[k]) for k, value in model.coarse.state_dict().items()):
        raise ValueError('coarse model differs from its frozen reference')
    arms = {'coupling': model.coarse, 'refiner': model}
    path = trial.OUT / 'LEARNED_COMPARISON.json'
    report = {'coarse_checkpoint': str(trial.BASELINE), 'refinement_checkpoint_step': checkpoint['step'],
              'paired_reconstruction': compare_reconstruction(model, device),
              'game_agreed_template': standard.game_examples(arms, device, make_aligner=make_warp,
                  out=trial.OUT, second_key='refiner', second_label='Local refinement')}
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'heldout': report['paired_reconstruction']['all'],
                      'game': report['game_agreed_template']}), flush=True)
    report['frozen_main_ranking'] = standard.ranking(arms, device, make_aligner=make_warp, out=trial.OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    report['overlap_ranking'] = overlap_ranking(arms, device)
    report['cpu_ms'] = benchmark(arms)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'cpu_ms': report['cpu_ms']}), flush=True)


if __name__ == '__main__':
    main()
