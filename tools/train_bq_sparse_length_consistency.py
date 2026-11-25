"""Continue the template-anchored BQ reader on matched length perturbations."""

import argparse
from collections import Counter, defaultdict
import copy
import hashlib
import json
import time

import numpy as np
import torch
from PIL import Image
from torch import nn
from torch.nn import functional as F

import s200_edit_warp_targets as edits
import train_bq_local_connectivity as replay
import train_bq_sparse_readout as sparse


original, trial, reference, local = sparse.original, sparse.trial, sparse.reference, sparse.local
START = sparse.OUT / 'kept120' / 'CHECKPOINT.pt'
OUT = sparse.OUT / 'length_consistency'
NOMINAL_SIDES = (16, 24, 32, 48)
SEED = 27631
LR = .0008
WEIGHT = .30
SLACK = .35
MAX_TEACHER_MARGIN = 2.


def visible_edit(edit, canonical, full, full_labels, clean, clean_labels):
    points, expected, changed, _ = edit
    if not (canonical.shape == full_labels.shape == clean_labels.shape):
        return False
    valid = changed.copy()
    coordinates = []
    for image, labels in ((full, full_labels), (clean, clean_labels)):
        normalized = edits.mapped_points(canonical, labels, points)
        placed = (normalized + 1) * (image.shape[0] / 2)
        actual = edits.sample(image, placed)
        valid &= (np.abs(normalized) < 1.).all(-1) & (np.abs(actual - expected[0]) <= .30)
        coordinates.append(np.floor(placed).astype(np.int32))
    return bool(valid.any() and all(len(np.unique(cells[valid], axis=0)) >= 2 for cells in coordinates))


def pair_pool(data, labels, start, plan):
    views = reference.views
    protected = set(local.previous.oracle.read(views.LABELS / 'SUMMARY.json')['protected_groups'])
    atlas = edits.EditAtlas()
    targets, observed, counts = (item.cpu().numpy() for item in (labels.target, labels.query, labels.count))
    unique = {}
    for step in plan:
        for index, ids in step:
            if index >= start:
                unique.setdefault(index, ids)
    pool = defaultdict(list)
    counts_by_status = Counter()
    for index, ids in unique.items():
        row = data['rows'][index]
        name = row['structure']
        if row['split'] != 'train' or row['source_case'] in protected:
            raise ValueError('A held-out view entered the training plan')
        if row['length_applied'] != '1' or int(row['jitter_attempt']) < 0:
            counts_by_status['no_length_change'] += 1
            continue
        visible = set(row['visible_family_negatives'].split(','))
        valid = [(offset, atlas.pair(name[2:], data['names'][identity][2:]))
                 for offset, identity in enumerate(ids[1:], 1) if data['names'][identity] in visible]
        valid = [(offset, marker) for offset, marker in valid if marker is not None]
        if not valid:
            counts_by_status['no_atlas_contrast'] += 1
            continue
        side = int(row['resolution'])
        raster, landmarks = replay.render(atlas.templates[name[2:]], dict(row, structure=name[2:]))
        with Image.open(row['image_path']) as image:
            stored = np.asarray(image.convert('L'))
        if replay.labels.filt.topology(raster, side) != replay.labels.filt.topology(stored, side):
            counts_by_status['topology_differs'] += 1
            continue
        clean, current = replay.native(raster), replay.native(stored)
        if np.array_equal(clean, current):
            counts_by_status['same_raster'] += 1
            continue
        size = counts[ids[0]]
        canonical = targets[ids[0], :size]
        for offset, marker in valid:
            if visible_edit(marker, canonical, current, observed[index, :size], clean, landmarks):
                pool[side].append((index, ids, offset, row['source_case'], clean, current))
                break
        else:
            counts_by_status['edit_not_visible_in_both'] += 1
    return pool, dict(counts_by_status)


def schedule(plan, pool, start, batch):
    # Half the images are the sampled original S200 views. The other half are verified pairs,
    # balanced across native resolutions and drawn from distinct source groups in each update.
    rng = np.random.default_rng(SEED)
    per_side = batch // 16
    for side in NOMINAL_SIDES:
        assert len({item[3] for item in pool[side]}) >= per_side, (side, len(pool[side]))
    batches = []
    for items in plan:
        ordinary = [(index, ids) for index, ids in items if index < start]
        assert len(ordinary) == batch // 2
        pairs = []
        for side in NOMINAL_SIDES:
            used = set()
            for index in rng.permutation(len(pool[side])):
                entry = pool[side][index]
                if entry[3] not in used:
                    pairs.append(entry)
                    used.add(entry[3])
                if len(used) == per_side:
                    break
        assert len(ordinary) + 2 * len(pairs) == batch
        batches.append((ordinary, pairs))
    return batches


@torch.no_grad()
def frozen_inputs(model, bank, query, ids):
    state = model.encode_query(query)
    turns, coords, mask, pose, _, _ = bank.pose(query, state, ids)
    return state[0][1:3], turns, coords, mask, pose, query.shape[-1]


def score(reader, bank, ids, packet):
    levels, turns, coords, mask, pose, side = packet
    return reader(levels, bank.template_tokens(reader, ids, turns, coords), coords, mask, pose, side)[0]


def margin_loss(length, clean, rivals):
    changed = length[:, 0] - length.gather(1, rivals).squeeze(1)
    reference_gap = (clean[:, 0] - clean.gather(1, rivals).squeeze(1)).detach()
    wanted = reference_gap.clamp(0, MAX_TEACHER_MARGIN) - SLACK
    active = wanted > 0
    loss = ((wanted - changed).clamp_min(0) * active).sum()
    return loss, active.sum()


def make_bank(model, data, batches):
    ids = sorted({j for ordinary, pairs in batches for _, group, *_ in [*ordinary, *pairs] for j in group})
    return sparse.Bank(model, data, ids)


def paired_packets(model, bank, items, device):
    grouped = defaultdict(list)
    for item in items:
        grouped[item[-2].shape, item[-1].shape].append(item)
    for group in grouped.values():
        ids = bank.lookup_ids([(entry[0], entry[1]) for entry in group], device)
        pair_ids = torch.tensor([[item[2]] for item in group], device=device)
        clean, current = [torch.from_numpy(np.stack([item[offset] for item in group])[:, None])
                          .to(device=device, dtype=torch.float32) for offset in (-2, -1)]
        yield ids, pair_ids, frozen_inputs(model, bank, clean, ids), frozen_inputs(model, bank, current, ids)


def fit(model, arms, source, data, batches, out, device, *, bank=None):
    if bank is None:
        bank = make_bank(model, data, batches)
    optimizers = {key: torch.optim.AdamW(arm.parameters(), lr=LR) for key, arm in arms.items()}
    for name, optimizer in optimizers.items():
        key = name if name in source['optimizers'] else 'pose_read'
        optimizer.load_state_dict(copy.deepcopy(source['optimizers'][key]))
        for group in optimizer.param_groups:
            group['lr'] = LR
    history = []
    for step, (ordinary, pairs) in enumerate(batches, 1):
        counts = {name: np.zeros(4) for name in arms}
        batch = len(ordinary) + 2 * len(pairs)
        for optimizer in optimizers.values():
            optimizer.zero_grad(set_to_none=True)
        for part in original.main.post.frozen.grouped_batches(data, ordinary, 16):
            ids = bank.lookup_ids(part, device)
            packet = frozen_inputs(model, bank, original.previous.batch_queries(data, part, device), ids)
            truth = torch.zeros(len(part), dtype=torch.long, device=device)
            for name, arm in arms.items():
                logits = score(arm, bank, ids, packet)
                ce = F.cross_entropy(logits, truth, reduction='sum')
                (ce / batch).backward()
                counts[name] += (float(ce.detach()), int((logits.argmax(1) == 0).sum()), 0, 0)
        for ids, pair_ids, fixed_clean, fixed_full in paired_packets(model, bank, pairs, device):
            target = torch.zeros(2 * len(ids), dtype=torch.long, device=device)
            for name, arm in arms.items():
                a, b = score(arm, bank, ids, fixed_clean), score(arm, bank, ids, fixed_full)
                logits = torch.cat((a, b))
                ce = F.cross_entropy(logits, target, reduction='sum')
                extra, active = margin_loss(b, a, pair_ids)
                loss = ce / batch
                if name == 'paired_margin':
                    loss = loss + WEIGHT * extra / len(pairs)
                loss.backward()
                counts[name] += (float(ce.detach()), int((logits.argmax(1) == 0).sum()), float(extra.detach()), int(active))
        for name, optimizer in optimizers.items():
            nn.utils.clip_grad_norm_(arms[name].parameters(), 4., error_if_nonfinite=True)
            optimizer.step()
        stats = {'step': source['step'] + step, **{name: {'ce': float(v[0] / batch), 'correct': int(v[1]),
                                                        'aux': float(v[2] / len(pairs)), 'active_pairs': int(v[3])}
                                                 for name, v in counts.items()}}
        history.append(stats)
        if step == 1 or step % 20 == 0 or step == len(batches):
            print(json.dumps(stats), flush=True)
            temp = out / 'CHECKPOINT.tmp'
            torch.save({'step': stats['step'], 'heads': {key: arm.state_dict() for key, arm in arms.items()},
                        'optimizers': {key: optimizer.state_dict() for key, optimizer in optimizers.items()}}, temp)
            temp.replace(out / 'CHECKPOINT.pt')
    return history


def fixed_pair_metrics(full, clean, mapping):
    before, after = ({row['index']: row for row in rows} for rows in (clean, full))
    stats = {}
    for arm in full[0]['raw']:
        outcomes, shifts = Counter(), []
        for full_index, clean_index in mapping.items():
            a, b = before[clean_index], after[full_index]
            if a['candidates'] != b['candidates'] or a['structure'] != b['structure']:
                raise ValueError('Matched validation candidates differ')
            candidates = a['candidates']
            truth = a['structure']
            s, t = np.asarray(a['raw'][arm]), np.asarray(b['raw'][arm])
            outcomes[candidates[s.argmax()] == truth, candidates[t.argmax()] == truth] += 1
            if truth in candidates:
                j = candidates.index(truth)
                other = max((i for i in range(len(s)) if i != j), key=lambda i: b['raw']['initial_reader'][i])
                shifts.append(float((t[j] - t[other]) - (s[j] - s[other])))
        stats[arm] = {'jitter_correct': outcomes[True, True] + outcomes[True, False],
                      'length_correct': outcomes[True, True] + outcomes[False, True],
                      'correct_to_wrong': outcomes[True, False], 'wrong_to_correct': outcomes[False, True],
                      'median_gap_change': float(np.median(shifts))}
    return stats


def run(args):
    if args.batch < 16 or args.batch % 16:
        raise ValueError('Batch size must be a positive multiple of 16')
    started = time.monotonic()
    out = OUT / args.run
    out.mkdir(parents=True, exist_ok=False)
    device, base, audit, model, _ = trial.prepare()
    encoder_checkpoint = torch.load(reference.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(encoder_checkpoint['model'])
    model.eval().requires_grad_(False)
    source = torch.load(START, map_location='cpu', weights_only=True)
    views = reference.views
    combined, labels, _, _ = views.edited.catalogue(base, audit, device)
    data, start = views.kept.extend(combined, labels, device, views.reference.verified, labels_dir=views.LABELS)
    boundary = len(data['rows']) - local.previous.oracle.read(views.LABELS / 'SUMMARY.json')['new_views']
    sampler = views.MoreViews(views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    # Build the eligibility pool from the initial sampler exposure without using any evaluation examples.
    first_step = encoder_checkpoint['step'] + source['step']
    plan = local.previous.prior.batches_from(sampler, first_step, max(30, args.steps), args.batch)
    pool, rejected = pair_pool(data, labels, start, plan)
    batches = schedule(plan[:args.steps], pool, start, args.batch)
    protocol = {'reader': str(START), 'reader_steps': [source['step'], source['step'] + args.steps],
                'frozen_checkpoint': str(reference.SOURCE), 'steps': args.steps, 'batch_images': args.batch,
                'pairs_per_step': args.batch // 4, 'eligible_pairs': {side: len(pool[side]) for side in NOMINAL_SIDES},
                'filtered': rejected, 'margin_weight': WEIGHT, 'allowed_margin_drop': SLACK,
                'max_teacher_margin': MAX_TEACHER_MARGIN, 'learning_rate': LR,
                'schedule_sha256': hashlib.sha256(json.dumps([(a, [x[:3] for x in p]) for a,p in batches]).encode()).hexdigest()}
    print(json.dumps(protocol), flush=True)
    arms = {name: sparse.Reader(False).to(device) for name in ('paired_ce', 'paired_margin')}
    for arm in arms.values():
        arm.load_state_dict(source['heads']['pose_read'])
    report = {'protocol': protocol, 'history': fit(model, arms, source, data, batches, out, device)}
    del data, combined, labels, sampler, pool, batches
    if not args.smoke:
        validation, matched, landmarks = reference.eval_bank(base, device)
        rivals = {r['index']: r['rival'] for r in landmarks}
        arms['initial_reader'] = sparse.Reader(False).to(device)
        arms['initial_reader'].load_state_dict(source['heads']['pose_read'])
        saved = {tag: local.previous.oracle.read(local.RECORDED / f'{tag.upper()}_ROWS.json')['fixed_shortlist']['initial']
                 for tag in ('full', 'jitter')}
        mapping = dict(zip(matched['full'], matched['jitter']))
        saved['jitter_matched_candidates'] = [dict(row, index=mapping[row['index']]) for row in saved['full']
                                              if row['index'] in mapping]
        report['evaluation'] = {}
        all_rows = {}
        for tag, rows in saved.items():
            ranked, _ = sparse.evaluate(model, arms, validation, rows, device)
            group = sparse.summarize(ranked, rivals)
            if tag in ('full', 'jitter'):
                assert (group['initial_reader']['raw_top1'], group['liquid']['raw_top1']) == (
                    (227, 215) if tag == 'full' else (234, 242))
            all_rows[tag] = ranked
            report['evaluation'][tag] = {'overall': group, 'by_resolution': {
                side: sparse.summarize([row for row in ranked if row['side'] == side], rivals) for side in NOMINAL_SIDES}}
            print(json.dumps({'evaluation': tag, 'summary': group}), flush=True)
            (out / f'{tag.upper()}_ROWS.json').write_text(json.dumps(ranked), encoding='utf-8')
        report['matched_length_ranking'] = fixed_pair_metrics(all_rows['full'], all_rows['jitter_matched_candidates'], mapping)
        print(json.dumps({'matched_length_ranking': report['matched_length_ranking']}), flush=True)
    report['seconds'] = round(time.monotonic() - started, 1)
    (out / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--batch', type=int, default=64)
    parser.add_argument('--smoke', action='store_true')
    run(parser.parse_args())
