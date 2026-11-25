#!/usr/bin/env python3
"""Compare short mistake curricula that expose the same rival across poses and labels."""

from collections import Counter, defaultdict
import copy
import json
import time

import numpy as np
import torch

import train_bq_mistake_mix as previous


replay, trial, original = previous.replay, previous.trial, previous.original
audit, controlled, correction = previous.audit, previous.controlled, previous.correction
OUT = previous.OUT / 'transfer_rounds'
STEPS = previous.STEPS
SEED = 76821


def source_key(row):
    return row['structure'], row['source_case']


def angle_distance(data, left, right):
    return abs(float(data['rows'][left]['angle']) - float(data['rows'][right]['angle']))


def select_families(bank, data, scheduled):
    anchors = {row['index'] for row in bank}
    final = {row['sibling'] for row in bank if row['sibling'] is not None}
    groups = defaultdict(list)
    for index, row in enumerate(data['rows']):
        if row['split'] == 'train' and index not in anchors and index not in final:
            groups[source_key(row)].append(index)
    chosen = {}
    for entry in bank:
        index = entry['index']
        source = source_key(data['rows'][index])
        eligible = [j for j in groups[source] if j not in scheduled]
        if source not in chosen and eligible:
            chosen[source] = max(eligible, key=lambda j: angle_distance(data, index, j))
    development = [{**entry, 'sibling': chosen.get(source_key(data['rows'][entry['index']]))} for entry in bank]
    reserved = final | set(chosen.values())
    alternatives = {key: [index for index in values if index not in reserved] for key, values in groups.items()}
    return development, alternatives, reserved


def assign_rival(by_case, case, positive, rival):
    row = by_case.setdefault(case, {'index': case, 'positive': positive, 'rivals': []})
    if row['positive'] != positive or positive == rival:
        raise ValueError('A training case acquired the wrong positive label')
    if rival not in row['rivals'] and len(row['rivals']) < trial.base.N_CANDIDATES - 1:
        row['rivals'].append(rival)


def gather_pools(bank, data, alternatives, reserved, train_ids, model, device):
    rng = np.random.default_rng(SEED)
    anchors, related, reverse = {}, {}, {}
    pairs = set()
    for entry in bank:
        index = entry['index']
        positive, rival = entry['candidates'][0], entry['candidates'][entry['rival_position']]
        assign_rival(anchors, index, positive, rival)
        options = sorted(alternatives[source_key(data['rows'][index])],
                         key=lambda j: angle_distance(data, index, j), reverse=True)
        for other in options[:2]:
            assign_rival(related, other, positive, rival)
        pairs.add((rival, positive))
    # The reverse side uses independently generated source cases. Keep those on
    # which the original positive can still meaningfully compete with the rival.
    for positive, rival in sorted(pairs):
        name = data['names'][positive]
        options = [index for index in data['groups'][name]
                   if index not in reserved and index not in anchors and index not in related]
        # Keep low resolution in the mix while also showing a legible variant.
        ordered = []
        for resolution in (16, 24, 32, 48):
            group = [index for index in options if int(data['rows'][index]['resolution']) == resolution]
            if group:
                ordered.append(int(rng.choice(group)))
        for index in ordered:
            assign_rival(reverse, index, positive, rival)
    pools = {'anchor': anchors, 'related': related, 'reverse': reverse}
    items = [(index, previous.with_rivals(row['positive'], row['rivals'], train_ids, rng))
             for group in pools.values() for index, row in group.items()]
    for (index, candidates), scores in replay.score_from_bank(model, data, items, device):
        for group in pools.values():
            if index in group:
                row = group[index]
                rivals = sorted(row['rivals'], key=lambda j: scores[candidates.index(j)], reverse=True)
                row['rivals'] = rivals
                row['gap'] = scores[0] - scores[candidates.index(rivals[0])]
    # Give the reverse arm near misses as well as true mistakes. It needs a
    # positive example of either identity rather than another easy random pair.
    pools['reverse'] = {i: row for i, row in reverse.items() if row['gap'] < 3.}
    if set().union(*(set(pool) for pool in pools.values())) & reserved:
        raise ValueError('A reserved alternate image entered a hard-example pool')
    return pools


class QuotaMix:
    def __init__(self, pools, quotas, train_ids):
        rng = np.random.default_rng(SEED + 8)
        self.train_ids = train_ids
        self.pools = {name: list(pools[name].values()) for name in quotas}
        self.order = {name: rng.permutation(len(self.pools[name])).tolist() for name in quotas}
        self.quotas = quotas
        self.counts = Counter()
        self.exact = Counter()

    def prepare(self, items):
        rng = np.random.default_rng([SEED + 9, self.step])
        chosen = {}
        for name, quota in self.quotas.items():
            order, pool = self.order[name], self.pools[name]
            if len(order) < quota:
                raise ValueError(f'Not enough independent cases for the {name} quota')
            for offset in range(quota):
                row = pool[order[(self.step * quota + offset) % len(order)]]
                chosen[row['index']] = (name, row)
        if len(chosen) != sum(self.quotas.values()):
            raise ValueError('Two replay streams selected the same input')
        regular = [(index, ids) for index, ids in items if index not in chosen]
        regular = regular[:len(items) - len(chosen)]
        self.current = {index: name for index, (name, _) in chosen.items()}
        self.observed = []
        hard = [(index, previous.with_rivals(row['positive'], row['rivals'], self.train_ids, rng))
                for index, (_, row) in chosen.items()]
        return regular + hard

    def observe(self, items, logits):
        for (index, _), scores in zip(items, logits.float().tolist()):
            if index in self.current:
                self.observed.append((self.current[index], scores[0] >= max(scores[1:])))

    def commit(self):
        if len(self.observed) != len(self.current):
            raise ValueError('A training update did not see its hard-case quota')
        self.counts.update(name for name, _ in self.observed)
        self.exact.update(name for name, correct in self.observed if correct)


def controls(model, device, corpus):
    templates, cases = corpus
    rows = [row for row in controlled.run_cases(model, cases, templates, device) if row['variant'] < 2]
    return controlled.report(rows)['automatic_liquid']['calibrated'] | {'cases': len(rows)}


def standard_eval(model, data, selection, choose, orders, device):
    rows = trial.evaluate(model, None, data, selection, device, choose=choose, calibrate=audit.old_rank,
                          include_predictions=True)
    return audit.standardize(rows, orders)


def development_stats(model, data, dev, bank, corpus, choose, orders, device):
    mistake = replay.evaluate_case_bank(model, data, bank, set(), device)
    rows = standard_eval(model, data, dev, choose, orders, device)
    return {'exact': replay.summarize_pair_rows(mistake['original']),
            'alternate_angle': replay.summarize_pair_rows(mistake['different_angle']),
            's200': correction.report(rows)['all'], 'connections': controls(model, device, corpus)}


def selection(stats, reference):
    fraction = lambda field, key: stats[field][key] / stats[field]['cases']
    base = reference['s200']['top1'] / reference['s200']['cases']
    ranked = fraction('s200', 'top1')
    # Keep the ordinary S200 task as a guard against adapting only to replay.
    return (ranked >= base - .005,
            .50 * fraction('alternate_angle', 'top1') + .30 * ranked + .20 * fraction('connections', 'correct'))


def fit(name, setup, pools, train_ids, common, start, rate, data, labels, device):
    model = original.Integrated().to(device)
    model.load_state_dict(common['model'])
    optimizer = replay.new_optimizer(model)
    optimizer.load_state_dict(copy.deepcopy(common['optimizer']))
    optimizer.param_groups[0]['lr'], optimizer.param_groups[1]['lr'] = .15 * rate, rate
    mix = QuotaMix(pools, setup, train_ids)
    history = []
    for step in range(STEPS):
        mix.step = step
        torch.manual_seed(previous.SEED + step)
        loss = original.train_step(model, labels, data, optimizer, start + step, device, feedback=mix)
        if (step + 1) % 5 == 0:
            history.append({'step': step + 1, 'losses': loss, 'exposures': dict(mix.counts)})
            print(json.dumps({'arm': name, **history[-1]}), flush=True)
    original.save_checkpoint(OUT / f'{name.upper()}.pt', model, optimizer, start + STEPS, history)
    return model.eval(), {'exposures': dict(mix.counts), 'correct_before_update': dict(mix.exact), 'training': history}


def load_model(path, device):
    checkpoint = torch.load(path, map_location=device, weights_only=True)
    net = original.Integrated().to(device).eval()
    net.load_state_dict(checkpoint['model'])
    return net


def final_stats(name, path, data, device, bank, probe, choose, orders, corpus):
    model = load_model(path, device)
    pairs = replay.evaluate_case_bank(model, data, bank, set(), device)
    for key, rows in pairs.items():
        audit.save_csv(OUT / f'{name.upper()}_{key.upper()}.csv', rows)
    rows = standard_eval(model, data, probe, choose, orders, device)
    audit.save_csv(OUT / f'{name.upper()}_HELDOUT.csv', rows)
    return {'mistakes': {key: replay.summarize_pair_rows(rows) for key, rows in pairs.items()},
            'heldout': correction.report(rows), 'connections': controls(model, device, corpus)}


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    start_time = time.monotonic()
    device, data, provenance, base, _ = trial.prepare()
    source = torch.load(replay.OUT / 'PROGRESS.pt', map_location=device, weights_only=True)
    step, common = source['step'], source['arms']['random']
    base.load_state_dict(common['model'])
    bank = json.loads((previous.OUT / 'MISTAKE_BANK.json').read_text(encoding='utf-8'))
    prior = json.loads((previous.OUT / 'RESULTS.json').read_text(encoding='utf-8'))
    if prior['manifest_sha256'] != provenance['manifest_sha256'] or prior['start'] != step:
        raise ValueError('The baseline and mistake bank belong to different training data')
    labels = original.Labels(data, provenance, device)
    ids = [data['name_index'][name] for name in sorted(data['split']['train'])]
    scheduled = {index for i in range(step, step + STEPS) for index, _ in original.protocol.sample_queries(data, i)}
    development, alternatives, reserved = select_families(bank, data, scheduled)
    pools = gather_pools(bank, data, alternatives, reserved, ids, base, device)
    print(json.dumps({'pools': {name: len(rows) for name, rows in pools.items()},
                      'reserved_development_or_test_angles': len(reserved), 'rate': prior['lr']}), flush=True)
    dev, probe = trial.split_probe(data)
    raster = correction.validation_bank(data, correction.build_raster_bank(data['target_masks']))
    choose = audit.choose_angles(raster)
    orders = dict(zip(data['names'], labels.orders.tolist()))
    dev_corpus = controlled.connections('dev')
    baseline_paths = {name: previous.OUT / f'{name.upper()}.pt' for name in ('random', 'mixed')}
    reference = {name: development_stats(load_model(path, device), data, dev, development, dev_corpus,
                                          choose, orders, device) for name, path in baseline_paths.items()}
    experiments = {}
    for name, quotas in (('multiview', {'anchor': 32, 'related': 32}),
                         ('bidirectional', {'anchor': 16, 'related': 24, 'reverse': 24})):
        net, stats = fit(name, quotas, pools, ids, common, step, prior['lr'], data, labels, device)
        stats.update(quota=quotas, dev=development_stats(net, data, dev, development, dev_corpus, choose, orders, device))
        experiments[name] = stats
        print(json.dumps({'arm': name, 'development': stats['dev']}), flush=True)
    winner = max(experiments, key=lambda name: selection(experiments[name]['dev'], reference['random']))
    selected_dev = experiments[winner]['dev']
    if selected_dev['s200']['top1'] < reference['random']['s200']['top1'] or \
            selected_dev['alternate_angle']['top1'] > reference['mixed']['alternate_angle']['top1']:
        name, third_pools = 'lower_quota', pools
        quotas = {key: value // 2 for key, value in experiments[winner]['quota'].items()}
    else:
        name, quotas = 'boundary_pairs', {'anchor': 16, 'related': 16, 'reverse': 16}
        third_pools = {key: {idx: row for idx, row in group.items() if -1.5 <= row['gap'] <= 2.}
                       for key, group in pools.items()}
    net, stats = fit(name, quotas, third_pools, ids, common, step, prior['lr'], data, labels, device)
    stats.update(quota=quotas, dev=development_stats(net, data, dev, development, dev_corpus, choose, orders, device))
    experiments[name] = stats
    print(json.dumps({'arm': name, 'development': stats['dev']}), flush=True)
    chosen = max(experiments, key=lambda key: selection(experiments[key]['dev'], reference['random']))
    test_corpus = controlled.connections()
    final = final_stats(chosen, OUT / f'{chosen.upper()}.pt', data, device, bank, probe, choose, orders, test_corpus)
    for key, path in baseline_paths.items():
        reference[key]['final'] = prior['arms'][key]
    result = {'manifest_sha256': provenance['manifest_sha256'], 'from_step': step, 'steps': STEPS,
              'lr': prior['lr'], 'references': reference, 'rounds': experiments, 'selected': chosen,
              'selected_test': final, 'seconds': round(time.monotonic() - start_time, 1)}
    previous.write_json(OUT / 'RESULTS.json', result)
    print(json.dumps({'selected': chosen, 'heldout': final['heldout']['all'], 'connections': final['connections'],
                      'mistakes': final['mistakes'], 'seconds': result['seconds']}), flush=True)


if __name__ == '__main__':
    run()
