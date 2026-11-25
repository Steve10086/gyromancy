#!/usr/bin/env python3
"""Replay S200 negative sampling and measure retrieval without internal ink."""

from collections import Counter, defaultdict
import argparse
import csv
import hashlib
import json
import time

import numpy as np
from PIL import Image, ImageDraw
from scipy.spatial import ConvexHull, QhullError
import torch

import audit_bq_controlled_shape as controlled


trial, original, correction = controlled.trial, controlled.original, controlled.correction
OUT = controlled.OUT / 'data_shortcut_audit'
TRAIN_REPLAY_STEPS = tuple(range(0, original.STEPS, 25))
NEAREST = (1, 5, 10, 20)


def hull_mask(mask):
    y, x = np.nonzero(mask)
    if len(x) < 3:
        return mask
    points = np.column_stack((x, y))
    # Raster training data can contain a straight stroke at very low resolution.
    try:
        vertices = ConvexHull(points).vertices
    except QhullError:
        return mask
    canvas = Image.new('1', (mask.shape[1], mask.shape[0]))
    ImageDraw.Draw(canvas).polygon([tuple(point) for point in points[vertices].tolist()], fill=1)
    return np.asarray(canvas, dtype=np.uint8)


def hull_batches(masks, device):
    return torch.from_numpy(np.stack([hull_mask(mask) for mask in masks.detach().cpu().numpy()[:, 0]])[:, None]).to(device)


def ranks(scores, ids):
    return (scores.argsort(1, descending=True).eq(ids[:, None]).int().argmax(1) + 1).tolist()


def template_neighbors(mask, bank):
    likeness = correction.raster_scores(mask.float(), bank).amax(-1)
    likeness.fill_diagonal_(-torch.inf)
    return likeness.argsort(1, descending=True)


def replay_sampler(data, bank_ids, hull_neighbors, ink_neighbors):
    global_to_local = {idx: offset for offset, idx in enumerate(bank_ids)}
    hit = {'hull': Counter(), 'ink': Counter()}
    replay, total = [], 0
    for step in range(original.STEPS):
        examples = original.protocol.sample_queries(data, step)
        translated = [(ix, [global_to_local[j] for j in candidates]) for ix, candidates in examples]
        if step in TRAIN_REPLAY_STEPS:
            replay.extend(translated)
        candidates = np.asarray([ids for _, ids in translated])
        positive, negative = candidates[:, 0], candidates[:, 1:]
        for label, lookups in (('hull', hull_neighbors), ('ink', ink_neighbors)):
            for count in NEAREST:
                match = (negative[:, :, None] == lookups[positive, None, :count]).any(-1)
                hit[label][f'any_top_{count}'] += int(match.any(-1).sum())
                hit[label][f'negatives_in_top_{count}'] += int(match.sum())
        total += len(examples)
    return replay, {'query_exposures': total, 'negative_exposures': total * (len(candidates[0]) - 1),
                    'nearest_hits': hit}


def frozen_ranking(model, query, state, views, ids):
    tensors = [level[ids, 0] for level in views]
    projected, _, residual = model.compare(state, tensors, 1.)
    return model.score(query, state, projected, residual)


@torch.inference_mode()
def retrieval(model, data, items, bank_ids, hulls, inks, device, *, natural_negatives=None):
    rows = []
    fixed_views = None
    if natural_negatives is not None:
        fixed_views = trial.bank_views(model, data['target_masks'][bank_ids])
    for part in trial.main.post.frozen.grouped_batches(data, items, 24):
        query = original.previous.batch_queries(data, part, device)
        target = torch.tensor([t[0] for _, t in part], device=device)
        hull = correction.raster_scores(hull_batches(query, device), hulls).amax(-1)
        ink = correction.raster_scores(query, inks).amax(-1)
        result = {'hull_all': ranks(hull, target), 'ink_all': ranks(ink, target)}
        if natural_negatives is not None:
            random = torch.tensor([t for _, t in part], device=device)
            hard = torch.cat((target[:, None], natural_negatives[target, :random.shape[1] - 1]), 1)
            state = model.encode_query(query)
            for label, bank in (('sampled', random), ('nearest', hard)):
                zero = torch.zeros_like(target)
                result[f'hull_{label}'] = ranks(hull.gather(1, bank), zero)
                result[f'ink_{label}'] = ranks(ink.gather(1, bank), zero)
                result[f'checkpoint_{label}'] = ranks(frozen_ranking(model, query, state, fixed_views, bank), zero)
        for offset, (index, _) in enumerate(part):
            example = data['rows'][index]
            rows.append({'index': index, 'structure': example['structure'], 'resolution': int(example['resolution']),
                         **{key: values[offset] for key, values in result.items()}})
    return rows


def summarize(rows):
    return {'cases': len(rows), **{key: {'top1': sum(r[key] == 1 for r in rows),
                                        'top3': sum(r[key] <= 3 for r in rows)}
                                   for key in rows[0] if key not in ('index', 'structure', 'resolution')}}


def paired_links():
    triplets = defaultdict(dict)
    with (controlled.OUT / 'CASES.csv').open(newline='', encoding='utf-8') as f:
        for row in csv.DictReader(f):
            if row['group'] == 'connections':
                triplets[row['sample']][int(row['variant'])] = row
    if not all(set(variants) == {0, 1, 2} for variants in triplets.values()):
        raise ValueError('The equal-outline intervention needs complete A/B/erased triplets')
    result = {'triplets': len(triplets), 'by_readout': {}}
    for key in ('shape_prior', 'automatic_liquid_dice', 'automatic_liquid_scorer', 'automatic_liquid_calibrated'):
        counts = Counter()
        clear, removed = [], []
        for cases in triplets.values():
            a, b, missing = [float(cases[v][key]) for v in (0, 1, 2)]
            # A and B margins are recorded relative to the true label.
            counts['both_links_correct'] += a > 0 and b > 0
            counts['same_preference_after_swap'] += a * b < 0
            counts['both_links_wrong'] += a < 0 and b < 0
            counts['tie_in_clear_inputs'] += a == 0 or b == 0
            counts['erased_prefers_a'] += missing > 0
            counts['erased_abs_gap_greater_than_either_clear'] += abs(missing) >= max(abs(a), abs(b))
            clear.extend((abs(a), abs(b)))
            removed.append(abs(missing))
        result['by_readout'][key] = {**counts, 'mean_abs_gap_clear': float(np.mean(clear)),
                                    'mean_abs_gap_erased': float(np.mean(removed))}
    return result


def collision_audit():
    """Find conflicting labels with identical native binary observations."""
    OUT.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    data, provenance = original.s200.load_s200(torch.device('cpu'))
    groups = {'exact': defaultdict(list), 'up_to_quarter_turn': defaultdict(list)}
    for index, row in enumerate(data['rows']):
        mask = trial.base.load_frame(str(data['corpus'] / row['image_path']))
        views = [np.rot90(mask, k).tobytes() for k in range(4)]
        groups['exact'][hashlib.blake2b(views[0], digest_size=16).digest()].append(index)
        groups['up_to_quarter_turn'][hashlib.blake2b(min(views), digest_size=16).digest()].append(index)
    measures = {}
    for name, groups_at_mode in groups.items():
        affected = Counter()
        ambiguous = 0
        for indices in groups_at_mode.values():
            rows = [data['rows'][i] for i in indices]
            if len({r['structure'] for r in rows}) < 2:
                continue
            ambiguous += 1
            affected.update((r['split'], int(r['resolution'])) for r in rows)
        measures[name] = {'ambiguous_groups': ambiguous, 'affected_cases': sum(affected.values()),
                          'affected_by_split_and_resolution': {f'{s}_{r}': n for (s, r), n in sorted(affected.items())}}
    result = {'manifest_sha256': provenance['manifest_sha256'], 'cases': len(data['rows']), **measures,
              'seconds': round(time.monotonic() - start, 1)}
    (OUT / 'COLLISIONS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result), flush=True)


@torch.inference_mode()
def run():
    OUT.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    device, data, provenance, model, step = trial.prepare()
    _, probe = trial.split_probe(data)
    masks = data['target_masks']
    convex = hull_batches(masks, device)
    train_ids = [data['name_index'][name] for name in sorted(data['split']['train'])]
    val_names = sorted(data['split']['val'])
    val_ids = [data['name_index'][name] for name in val_names]
    hull_bank = correction.build_raster_bank(convex)
    ink_bank = correction.build_raster_bank(masks)
    hull_neighbors = template_neighbors(convex[train_ids], hull_bank[train_ids])
    ink_neighbors = template_neighbors(masks[train_ids], ink_bank[train_ids])
    replay, sampling = replay_sampler(data, train_ids, hull_neighbors.cpu().numpy(), ink_neighbors.cpu().numpy())
    print(json.dumps({'sampling': sampling}), flush=True)
    train_rows = retrieval(model, data, replay, train_ids, hull_bank[train_ids], ink_bank[train_ids], device,
                           natural_negatives=hull_neighbors)
    val_lookup = {name: offset for offset, name in enumerate(val_names)}
    val_items = [(i, [val_lookup[data['rows'][i]['structure']]]) for i in probe]
    val_rows = retrieval(model, data, val_items, val_ids, hull_bank[val_ids], ink_bank[val_ids], device)
    controlled.warp.audit.save_csv(OUT / 'TRAIN_REPLAY.csv', train_rows)
    controlled.warp.audit.save_csv(OUT / 'UNSEEN_RETRIEVAL.csv', val_rows)
    result = {'manifest_sha256': provenance['manifest_sha256'], 'checkpoint_step': step,
              'sampling': sampling, 'replayed_steps_for_scoring': TRAIN_REPLAY_STEPS,
              'train': summarize(train_rows), 'unseen': summarize(val_rows),
              'unseen_by_resolution': {side: summarize([r for r in val_rows if r['resolution'] == side])
                                       for side in sorted({r['resolution'] for r in val_rows})},
              'paired_links': paired_links(), 'seconds': round(time.monotonic() - start, 1)}
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({key: result[key] for key in ('train', 'unseen', 'paired_links', 'seconds')}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--collisions', action='store_true')
    if parser.parse_args().collisions:
        collision_audit()
    else:
        run()
