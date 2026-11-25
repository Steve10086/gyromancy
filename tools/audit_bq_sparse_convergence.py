"""Resume both sparse length-consistency arms and measure their convergence on fixed views."""

import argparse
import hashlib
import json
import time

import numpy as np
import torch
from torch.nn import functional as F

import train_bq_sparse_length_consistency as length


ARMS = ('paired_ce', 'paired_margin')
PREVIOUS = length.OUT / 'kept120'


def schedule_hash(batches):
    manifest = [(ordinary, [p[:3] for p in pairs]) for ordinary, pairs in batches]
    return hashlib.sha256(json.dumps(manifest).encode()).hexdigest()


@torch.no_grad()
def training_packets(model, bank, data, batches, device):
    ordinary_packets, paired = [], []
    for ordinary, pairs in batches:
        for part in length.original.main.post.frozen.grouped_batches(data, ordinary, 16):
            ids = bank.lookup_ids(part, device)
            query = length.original.previous.batch_queries(data, part, device)
            ordinary_packets.append((ids, length.frozen_inputs(model, bank, query, ids)))
        paired.extend(length.paired_packets(model, bank, pairs, device))
    return ordinary_packets, paired


@torch.no_grad()
def training_fit(arms, bank, packets, device):
    ordinary, pairs = packets
    outputs = {}
    for name, arm in arms.items():
        regular_logits = [length.score(arm, bank, ids, packet) for ids, packet in ordinary]
        clean, full, rivals = zip(*[(length.score(arm, bank, ids, a), length.score(arm, bank, ids, b), rival)
                                   for ids, rival, a, b in pairs])
        count = sum(len(x) for x in clean)
        logits = torch.cat((*regular_logits, *clean, *full))
        target = torch.zeros(len(logits), dtype=torch.long, device=device)
        a, b, other = torch.cat(clean), torch.cat(full), torch.cat(rivals)
        loss, active = length.margin_loss(b, a, other)
        outputs[name] = {'images': len(logits), 'pairs': count, 'ce': float(F.cross_entropy(logits, target)),
                         'correct': int((logits.argmax(1) == 0).sum()), 'active_pairs': int(active),
                         'pair_gap_violation': float(loss / count)}
    return outputs


def heldout(model, arms, data, samples, mapping, rivals, device, output):
    all_rows, total = {}, {}
    for name, rows in samples.items():
        ranked, _ = length.sparse.evaluate(model, arms, data, rows, device)
        (output / f'{name.upper()}_ROWS.json').write_text(json.dumps(ranked), encoding='utf-8')
        all_rows[name] = ranked
        total[name] = length.sparse.summarize(ranked, rivals)
    assert total['full']['initial_reader']['raw_top1'] == 227
    assert total['jitter']['initial_reader']['raw_top1'] == 234
    matched = length.fixed_pair_metrics(all_rows['full'], all_rows['jitter_matched_candidates'], mapping)
    return {'evaluation': total, 'matched_length_ranking': matched}


def run(args):
    started = time.monotonic()
    if args.steps <= 0 or args.every <= 0 or args.steps % args.every:
        raise ValueError('Additional steps must be a positive multiple of the evaluation interval')
    output = length.OUT / args.run
    output.mkdir(parents=True, exist_ok=False)
    old = json.loads((PREVIOUS / 'RESULTS.json').read_text(encoding='utf-8'))
    protocol = old['protocol']
    initial = torch.load(length.START, map_location='cpu', weights_only=True)
    source = torch.load(PREVIOUS / 'CHECKPOINT.pt', map_location='cpu', weights_only=True)
    previous_steps = source['step'] - initial['step']
    assert previous_steps == protocol['steps'] and protocol['learning_rate'] == length.LR
    device, base, audit, model, _ = length.trial.prepare()
    encoder = torch.load(length.reference.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(encoder['model'])
    model.eval().requires_grad_(False)
    views = length.reference.views
    combined, labels, _, _ = views.edited.catalogue(base, audit, device)
    data, start = views.kept.extend(combined, labels, device, views.reference.verified, labels_dir=views.LABELS)
    boundary = len(data['rows']) - length.local.previous.oracle.read(views.LABELS / 'SUMMARY.json')['new_views']
    sampler = views.MoreViews(views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    first = encoder['step'] + initial['step']
    batch = protocol['batch_images']
    plan = length.local.previous.prior.batches_from(sampler, first, previous_steps + args.steps, batch)
    pairs, filtered = length.pair_pool(data, labels, start, plan[:max(30, previous_steps)])
    pool_hash = {str(side): len(pairs[side]) for side in length.NOMINAL_SIDES}
    assert pool_hash == protocol['eligible_pairs'] and filtered == protocol['filtered']
    schedule = length.schedule(plan, pairs, start, batch)
    assert schedule_hash(schedule[:previous_steps]) == protocol['schedule_sha256'], 'Earlier batch sequence changed'
    probe_indices = np.linspace(0, previous_steps - 1, 4, dtype=int).tolist()
    probe_batches = [schedule[i] for i in probe_indices]
    continuation = schedule[previous_steps:]
    bank = length.make_bank(model, data, [*probe_batches, *continuation])
    train_cache = training_packets(model, bank, data, probe_batches, device)
    arms = {name: length.sparse.Reader(False).to(device) for name in ARMS}
    for name, arm in arms.items():
        arm.load_state_dict(source['heads'][name])
    truth_reader = length.sparse.Reader(False).to(device)
    truth_reader.load_state_dict(initial['heads']['pose_read'])
    validation, matching, marks = length.reference.eval_bank(base, device)
    rivals = {r['index']: r['rival'] for r in marks}
    matched = dict(zip(matching['full'], matching['jitter']))
    samples = {tag: length.local.previous.oracle.read(length.local.RECORDED / f'{tag.upper()}_ROWS.json')['fixed_shortlist']['initial']
               for tag in ('full', 'jitter')}
    samples['jitter_matched_candidates'] = [dict(row, index=matched[row['index']]) for row in samples['full']
                                           if row['index'] in matched]
    del combined, labels, pairs, sampler
    initial_step = source['step']
    configuration = {'continued_from': str(PREVIOUS / 'CHECKPOINT.pt'), 'reader_steps': [initial_step, initial_step + args.steps],
                     'batch_images': batch, 'pairs_per_step': protocol['pairs_per_step'], 'eligible_pairs': pool_hash,
                     'learning_rate': length.LR, 'margin_weight': length.WEIGHT, 'checkpoint_interval': args.every,
                     'old_schedule_verified': protocol['schedule_sha256'], 'schedule_sha256': schedule_hash(continuation),
                     'training_probe_updates_from_previous_run': [initial['step'] + i + 1 for i in probe_indices]}
    report = {'protocol': configuration, 'curve': {}, 'history': []}
    print(json.dumps(configuration), flush=True)

    def save_point(step, folder):
        train = training_fit(arms, bank, train_cache, device)
        answer = heldout(model, dict(arms, initial_reader=truth_reader), validation, samples, matched, rivals, device, folder)
        if step == initial_step:
            for tag in ('full', 'jitter'):
                assert all(answer['evaluation'][tag][name]['raw_top1'] == old['evaluation'][tag]['overall'][name]['raw_top1']
                           for name in ARMS), 'Starting validation scores changed'
        report['curve'][step] = {'train_probe': train, **answer}
        metric = {name: [answer['evaluation'][tag][name]['raw_top1'] for tag in ('full', 'jitter')] for name in ARMS}
        print(json.dumps({'checkpoint': step, 'train_probe': train, 'heldout_top1': metric}), flush=True)
        (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')

    starting_folder = output / f'step{initial_step}'
    starting_folder.mkdir()
    save_point(initial_step, starting_folder)
    for first_index in range(0, args.steps, args.every):
        stop = first_index + args.every
        step = initial_step + stop
        folder = output / f'step{step}'
        folder.mkdir()
        report['history'].extend(length.fit(model, arms, source, data, continuation[first_index:stop], folder, device, bank=bank))
        source = torch.load(folder / 'CHECKPOINT.pt', map_location='cpu', weights_only=True)
        assert source['step'] == step
        save_point(step, folder)
    report['seconds'] = round(time.monotonic() - started, 1)
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=360)
    parser.add_argument('--every', type=int, default=120)
    run(parser.parse_args())
