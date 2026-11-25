#!/usr/bin/env python3
"""Continue on the same templates and candidates with more independent kept views."""

import argparse
import csv
import json
import random
import time
from collections import Counter, defaultdict
from multiprocessing import Pool

import numpy as np
import torch

import s200_family_train_labels as labeller
import train_bq_verified_family_ranking as reference


kept, edited, trial, original = reference.kept, reference.edited, reference.trial, reference.original
OUT = reference.OUT.parent / 'bq_verified_kept_views_120'
LABELS = OUT / 'labels'
EXTRA_GROUPS = 2


def read_table(path, delimiter='\t'):
    with path.open(newline='', encoding='utf8') as file:
        return list(csv.DictReader(file, delimiter=delimiter))


def key(row):
    return row['structure'], int(row['resolution'])


def heldout_groups(kept_rows, original_rows, templates):
    # Reconstruct the historical train-bank row order without loading mask tensors.
    parents = sorted({t['family_parent'] for t in templates.values() if t['family_split'] == 'train'})
    selected = set(random.Random(5).sample(parents, 80))
    existing = {r['source_case'] for r in original_rows}
    rows = [r for r in kept_rows if r['parent'] in selected and r['source_case'] not in existing]
    source_manifest = labeller.corpus.R11 / 'corpus_pretrain_postrules_symbolic_S200' / 'manifest.tsv'
    with source_manifest.open(encoding='utf8') as file:
        source_count = sum(1 for _ in file) - 1
    groups = set()
    for prediction in read_table(reference.OUT / 'OTHER_TRAIN_GROUPS_CONTROL.csv', ','):
        row = rows[int(prediction['index']) - source_count]
        if ('K:' + row['structure'] != prediction['structure'] or
                abs(float(row['angle']) - float(prediction['true_angle'])) > 1e-8):
            raise ValueError('Could not recover the previous holdout group')
        groups.add(row['source_case'])
    return groups


def profile(row):
    ratios = [float(value) for value in row['length_ratios'].split(',') if value]
    return np.log(np.asarray(ratios + [float(row['stroke_width_32'])]))


def replay_plan(rows, original_rows, protected):
    baseline = {key(r): r for r in original_rows if reference.verified(r) and r['visible_family_negatives']}
    excluded = protected | {r['source_case'] for r in original_rows}
    groups = defaultdict(list)
    for row in rows:
        if (key(row) in baseline and row['source_case'] not in excluded and
                int(row['jitter_attempt']) >= 0 and reference.verified(row)):
            groups[(*key(row), int(row['group']))].append(row)

    options = defaultdict(list)
    for group, cases in sorted(groups.items()):
        options[group[:2]].append((group, profile(cases[0])))

    selected = {}
    for identity, choices in options.items():
        profiles = [profile(baseline[identity])]
        if any(candidate.shape != profiles[0].shape for _, candidate in choices):
            raise ValueError(f'Length labels changed for {identity}')
        for _ in range(min(EXTRA_GROUPS, len(choices))):
            i = max(range(len(choices)), key=lambda j: min(np.linalg.norm(choices[j][1] - v) for v in profiles))
            group, vector = choices.pop(i)
            selected[group] = groups[group]
            profiles.append(vector)
    return selected


def prepare(workers):
    LABELS.mkdir(parents=True, exist_ok=False)
    begin = time.monotonic()
    templates = json.loads((labeller.corpus.TEMPLATES / 'templates.json').read_text(encoding='utf8'))
    failed = set(json.loads((labeller.corpus.TEMPLATES / 'ROUNDTRIP.json').read_text(encoding='utf8'))['summary']['failed'])
    templates = {n: t for n, t in templates.items() if n not in failed}
    rows = [r for r in read_table(kept.CORPUS / 'FILTER.tsv') if r['status'] == 'kept' and r['split'] == 'train']
    previous_rows = read_table(kept.LABELS / 'CASES.tsv')
    protected = heldout_groups(rows, previous_rows, templates)
    plan = replay_plan(rows, previous_rows, protected)
    family = defaultdict(list)
    for name, template in templates.items():
        family[template['family_parent']].append(name)
    print(json.dumps({'groups_to_replay': len(plan), 'protected_holdout_groups': len(protected),
                      'new_candidate_views': sum(map(len, plan.values()))}), flush=True)

    with np.load(kept.LABELS / 'LABELS.npz', allow_pickle=False) as previous:
        names, target, count, query = (previous[k] for k in ('names', 'target', 'edges', 'query'))
    if len(query) != len(previous_rows):
        raise ValueError('Original label rows do not match the archive')
    edges = dict(zip(names, count))

    new, stats = [], Counter()
    with Pool(workers, initializer=labeller.init, initargs=(templates, plan, family)) as pool:
        for i, (outputs, counts) in enumerate(pool.imap(labeller.job, sorted(plan), chunksize=4), 1):
            stats.update(counts)
            for row, points in outputs:
                if len(points) != edges[row['structure']]:
                    stats['target_stroke_count_mismatch'] += 1
                elif row['visible_family_negatives']:
                    new.append((row, points))
            if i % 500 == 0:
                print(json.dumps({'replayed_groups': i, 'valid_views_so_far': len(new),
                                  'seconds': round(time.monotonic() - begin, 1)}), flush=True)
    previous_paths = {r['image_path'] for r in previous_rows}
    new_rows = [row for row, _ in new]
    if (not new or len({r['image_path'] for r in new_rows} - previous_paths) != len(new) or
            any(r['source_case'] in protected for r in new_rows)):
        raise ValueError('Expanded views are empty, duplicated, or overlap the holdout')
    extra = np.zeros((len(new), *query.shape[1:]), dtype=query.dtype)
    for i, (_, points) in enumerate(new):
        extra[i, :len(points)] = points
    with (LABELS / 'CASES.tsv').open('w', newline='', encoding='utf8') as file:
        writer = csv.DictWriter(file, fieldnames=list(previous_rows[0]), delimiter='\t')
        writer.writeheader()
        writer.writerows([*previous_rows, *new_rows])
    np.savez_compressed(LABELS / 'LABELS.npz', names=names, target=target, edges=count,
                        query=np.concatenate((query, extra)))
    summary = {'new_views': len(new), 'new_groups': len({r['source_case'] for r in new_rows}),
               'resolutions': dict(Counter(r['resolution'] for r in new_rows)), 'planned_groups': len(plan),
               'protected_groups': sorted(protected), 'replay_stats': dict(stats),
               'seconds': round(time.monotonic() - begin, 1)}
    (LABELS / 'SUMMARY.json').write_text(json.dumps(summary, indent=2), encoding='utf8')
    print(json.dumps({k: v for k, v in summary.items() if k != 'protected_groups'}), flush=True)


class MoreViews:
    def __init__(self, sampler, data, start, boundary):
        self.sampler, self.start, self.boundary = sampler, start, boundary
        self.rows, self.names = data['rows'], data['names']
        self.options = defaultdict(list)
        for i in range(boundary, len(self.rows)):
            row = self.rows[i]
            self.options[key(row)].append((i, set(kept.names(row['visible_family_negatives']))))

    def next(self, step):
        items, info = self.sampler.next(step)
        rng = np.random.default_rng([labeller.SEED, step])
        substituted = []
        for i, candidates in items:
            if i >= self.start:
                row = self.rows[i]
                family = set(kept.names(row['visible_family_negatives']))
                required = {self.names[c] for c in candidates[1:]} & family
                compatible = [j for j, negatives in self.options.get(key(row), ()) if required <= negatives]
                if compatible and rng.random() < .5:
                    i = int(rng.choice(compatible))
                    info['substituted_views'] += 1
                    info[f"substituted_{row['resolution']}px"] += 1
            substituted.append((i, candidates))
        return substituted, info


def run():
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    begin = time.monotonic()
    pool = json.loads((LABELS / 'SUMMARY.json').read_text(encoding='utf8'))
    device, base, audit, model, _ = trial.prepare()
    combined, labels, _, _ = edited.catalogue(base, audit, device)
    data, start = kept.extend(combined, labels, device, reference.verified, labels_dir=LABELS)
    boundary = len(data['rows']) - pool['new_views']
    original_sampler = kept.KeptSampler(base, data, start, stop=boundary)
    if boundary - start != 7056 or sum(map(len, original_sampler.options.values())) != 6567:
        raise ValueError('The old training pool differs from the control')
    sampler = MoreViews(original_sampler, data, start, boundary)
    source = torch.load(reference.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(source['model'])
    optimizer = edited.baseline.new_optimizer(model)
    optimizer.load_state_dict(source['optimizer'])
    history, used = reference.train('more_views', model, optimizer, labels, data, sampler, device,
                                    source['step'], None, output=OUT)
    new_cases = {i for i in used if i >= boundary}
    history['distinct_new_views'] = len(new_cases)
    history['distinct_new_groups'] = len({data['rows'][i]['source_case'] for i in new_cases})
    protected = set(pool['protected_groups'])

    report = {}
    old = json.loads((reference.OUT / 'RESULTS.json').read_text(encoding='utf8'))
    for group, (bank, indices) in reference.probes(base, device).items():
        if group == 'other_train_groups' and {bank['rows'][i]['source_case'] for i in indices} != protected:
            raise ValueError('The evaluation holdout differs from the label-stage holdout')
        past = {}
        for name in ('initial', 'control'):
            past[name] = [{**r, 'index': int(r['index']), 'rank': int(r['rank'])}
                          for r in read_table(reference.OUT / f'{group.upper()}_{name.upper()}.csv', ',')]
            if {r['index'] for r in past[name]} != set(indices):
                raise ValueError('The stored evaluation views differ from the current evaluation')
        observed = reference.evaluation.chooser(model, bank, indices, device)
        edited.audit.save_csv(OUT / f'{group.upper()}_MORE_VIEWS.csv', observed)
        stats = {'initial': old['evaluation'][group]['initial'], 'control': old['evaluation'][group]['control'],
                 'more_views': edited.expanded_report(observed, bank)}
        for name, previous in past.items():
            stats[f'more_views_vs_{name}'] = reference.paired(previous, observed, bank)
        report[group] = stats
        print(json.dumps({'group': group, **{n: stats[n]['all'] for n in ('initial', 'control', 'more_views')}}), flush=True)
    protocol = {'steps': reference.STEPS, 'batch': original.protocol.BATCH, 'source': str(reference.SOURCE),
                'peak_lr_fraction': reference.PEAK, 'warmup': reference.WARMUP}
    result = {'protocol': protocol, 'training': history, 'evaluation': report,
              'seconds': round(time.monotonic() - begin, 1)}
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--workers', type=int, default=10)
    args = parser.parse_args()
    prepare(args.workers) if args.prepare else run()
