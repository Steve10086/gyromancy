#!/usr/bin/env python3
"""Continue S200 with an explicit quota for previously mistaken pairs."""

from collections import Counter, defaultdict
import copy
import json
import time

import numpy as np
import torch

import train_bq_mistake_replay as replay


trial, original = replay.trial, replay.original
audit, controlled, correction = replay.audit, replay.controlled, replay.correction
OUT = replay.OUT / 'mixed_20'
STEPS = 20
HARD = 64
SEED = 96583


def with_rivals(positive, rivals, train_ids, rng):
    if positive in rivals or not 0 < len(rivals) < trial.base.N_CANDIDATES:
        raise ValueError('A stored mistake must be a negative in the original candidate budget')
    other = [key for key in train_ids if key != positive and key not in rivals]
    remaining = trial.base.N_CANDIDATES - 1 - len(rivals)
    return [positive, *rivals, *map(int, rng.choice(other, remaining, replace=False))]


class Mix:
    def __init__(self, bank, train_ids):
        self.bank = {entry['index']: entry for entry in bank}
        self.train_ids = train_ids
        rng = np.random.default_rng(SEED + 5)
        order = list(map(int, rng.permutation(list(self.bank))))
        if len(order) < HARD:
            raise ValueError('Mistake pool is too small for the chosen per-batch quota')
        self.schedule = [
            [order[(step * HARD + offset) % len(order)] for offset in range(HARD)] for step in range(STEPS)]
        self.count = Counter()
        self.seen = Counter()

    def prepare(self, items):
        rng = np.random.default_rng([SEED, self.step])
        ids = self.schedule[self.step]
        self.current = set(ids)
        ordinary = [(idx, candidates) for idx, candidates in items if idx not in self.current]
        ordinary = ordinary[:len(items) - HARD]
        hard = [(i, with_rivals(self.bank[i]['candidates'][0], self.bank[i]['rivals'], self.train_ids, rng)) for i in ids]
        batch = ordinary + hard
        if len(batch) != len(items) or len({idx for idx, _ in batch}) != len(batch):
            raise ValueError('Hard examples must replace ordinary cases one for one')
        self.observed = []
        return batch

    def observe(self, items, logits):
        for (idx, _), scores in zip(items, logits.float().tolist()):
            if idx in self.current:
                self.observed.append((idx, scores[0] >= max(scores[1:])))

    def commit(self):
        if len(self.observed) != HARD:
            raise ValueError('The completed update did not see the required mistakes')
        self.seen.update(idx for idx, _ in self.observed)
        self.count['exposures'] += len(self.observed)
        self.count['correct_before_update'] += sum(ok for _, ok in self.observed)


def active_bank(model, data, pending, train_ids, start, device):
    rng = np.random.default_rng(SEED)
    train = set(train_ids)
    items = []
    for index, rivals in sorted(pending.items()):
        row = data['rows'][index]
        if row['split'] != 'train' or not set(rivals) <= train:
            raise ValueError('A held-out case or template entered the mistake pool')
        positive = data['name_index'][row['structure']]
        items.append((index, with_rivals(positive, list(rivals), train_ids, rng)))
    bank = []
    for (index, ids), scores in replay.score_from_bank(model, data, items, device):
        rivals = [j for j in pending[index] if scores[ids.index(j)] > scores[0]]
        if not rivals:
            continue
        position = ids.index(max(rivals, key=lambda j: scores[ids.index(j)]))
        bank.append({'index': index, 'candidates': ids, 'rivals': rivals, 'rival_position': position,
                     'initial_gap': scores[0] - scores[position]})
    exposed = {index for step in range(start, start + STEPS) for index, _ in original.protocol.sample_queries(data, step)}
    exposed.update(row['index'] for row in bank)
    alternatives = defaultdict(list)
    for index, row in enumerate(data['rows']):
        if row['split'] == 'train' and index not in exposed:
            alternatives[row['structure'], row['source_case']].append(index)
    for example in bank:
        row = data['rows'][example['index']]
        delta = lambda i: abs(float(row['angle']) - float(data['rows'][i]['angle']))
        example['sibling'] = max(alternatives[row['structure'], row['source_case']], key=delta, default=None)
    return bank


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2), encoding='utf-8')


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    clock = time.monotonic()
    device, data, provenance, model, _ = trial.prepare()
    saved = torch.load(replay.OUT / 'PROGRESS.pt', map_location=device, weights_only=True)
    start = saved['step']
    common = saved['arms']['random']
    models = {'random': model, 'mixed': original.Integrated().to(device)}
    optimizers = {name: replay.new_optimizer(net) for name, net in models.items()}
    for name, net in models.items():
        net.load_state_dict(common['model'])
        optimizers[name].load_state_dict(copy.deepcopy(common['optimizer']))
    train_ids = [data['name_index'][name] for name in sorted(data['split']['train'])]
    pending = saved['arms']['replay']['feedback']['pending']
    bank = active_bank(model, data, pending, train_ids, start, device)
    mix = Mix(bank, train_ids)
    labels = original.Labels(data, provenance, device)
    # The source schedule is exhausted at step 500. Use its earlier continuation
    # rate for both arms so this short comparison can still update the weights.
    rate = trial.base.previous.lr_at(start - replay.STEPS, original.protocol.SCHEDULE_STEPS,
                                    trial.base.previous.BQ_LR, original.protocol.WARMUP)
    initial = replay.evaluate_case_bank(model, data, bank, set(), device)
    write_json(OUT / 'MISTAKE_BANK.json', bank)
    print(json.dumps({'start': start, 'steps_per_arm': STEPS, 'per_batch': HARD, 'active_mistakes': len(bank),
                      'source_pending': len(pending), 'lr': rate}), flush=True)
    history = []
    for step in range(STEPS):
        mix.step = step
        losses = {}
        for name, net in models.items():
            torch.manual_seed(SEED + step)
            opt = optimizers[name]
            opt.param_groups[0]['lr'], opt.param_groups[1]['lr'] = .15 * rate, rate
            losses[name] = original.train_step(net, labels, data, opt, start + step, device,
                                               feedback=mix if name == 'mixed' else None)
        if (step + 1) % 5 == 0:
            record = {'step': step + 1, 'losses': losses, 'replay': dict(mix.count),
                      'seconds': round(time.monotonic() - clock, 1)}
            history.append(record)
            print(json.dumps(record), flush=True)
    for name, net in models.items():
        original.save_checkpoint(OUT / f'{name.upper()}.pt', net, optimizers[name], start + STEPS, history)
    _, probe = trial.split_probe(data)
    cache = correction.validation_bank(data, correction.build_raster_bank(data['target_masks']))
    choose = audit.choose_angles(cache)
    orders = dict(zip(data['names'], labels.orders.tolist()))
    templates, controls = controlled.connections()
    result = {'manifest_sha256': provenance['manifest_sha256'], 'start': start, 'steps_per_arm': STEPS,
              'batch': original.protocol.BATCH, 'hard_per_batch': HARD, 'active_mistakes': len(bank),
              'hard_exposures': dict(mix.count), 'exposure_histogram': dict(Counter(mix.seen.values())), 'lr': rate,
              'initial': {k: replay.summarize_pair_rows(v) for k, v in initial.items()}, 'history': history, 'arms': {}}
    for name, net in models.items():
        pairs = replay.evaluate_case_bank(net, data, bank, set(), device)
        links = [row for row in controlled.run_cases(net, controls, templates, device) if row['variant'] < 2]
        rows = trial.evaluate(net, None, data, probe, device, choose=choose, calibrate=audit.old_rank,
                              include_predictions=True)
        rows = audit.standardize(rows, orders)
        audit.save_csv(OUT / f'{name.upper()}_HELDOUT.csv', rows)
        for mode, records in pairs.items():
            audit.save_csv(OUT / f'{name.upper()}_{mode.upper()}.csv', records)
        stats = {'heldout': correction.report(rows), 'connections': controlled.report(links),
                 'mistakes': {key: replay.summarize_pair_rows(cases) for key, cases in pairs.items()}}
        result['arms'][name] = stats
        print(json.dumps({'arm': name, 'heldout': stats['heldout']['all'], 'mistakes': stats['mistakes']}), flush=True)
    result['seconds'] = round(time.monotonic() - clock, 1)
    write_json(OUT / 'RESULTS.json', result)


if __name__ == '__main__':
    run()
