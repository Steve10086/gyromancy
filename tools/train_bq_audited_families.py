#!/usr/bin/env python3
"""Continue S200 pretraining with structurally verified hard negatives."""

from collections import Counter, defaultdict
import csv
import json
import time

import numpy as np
import torch

import train_bq_edited_families as edited


inputs, trial, original = edited.inputs, edited.trial, edited.original
AUDIT = edited.OUT.parent / 's200_edited_hard_negative_audit_v1'
OUT = edited.OUT.parent / 'bq_s200_audited_families_100'
RESOLUTIONS = inputs.variants.RESOLUTIONS
MARGIN_FIELDS = ('family_margin', 'cross_parent_margin', 'hard_margin')


def read_table(path):
    with path.open(newline='', encoding='utf8') as file:
        yield from csv.DictReader(file, delimiter='\t')


def names(value):
    return tuple(filter(None, value.split(',')))


def load_allowlist(data, offset, input_audit):
    allowlist = AUDIT / 'APPROVED_HARD_NEGATIVES.tsv'
    report = json.loads((AUDIT / 'RESULTS.json').read_text(encoding='utf8'))
    digest = inputs.variants.symbolic.sha256
    if (report['allowlist_sha256'] != digest(allowlist) or
            report['input_manifest_sha256'] != input_audit['manifest_sha256'] or
            report['template_metadata_sha256'] != input_audit['source_sha256']):
        raise ValueError('The allowlist does not match the input or template archive')

    by_path = {str((inputs.OUT / row['image_path']).resolve()): row for row in read_table(allowlist)}
    if len(by_path) != len(data['rows']) - offset:
        raise ValueError('The allowlist does not cover every edited-corpus input')
    split = {name: tag for tag, roster in data['split'].items() for name in roster}
    parent = data['parents']
    allowed = {}
    for index, row in enumerate(data['rows'][offset:], offset):
        entry = by_path.pop(row['image_path'])
        if any(entry[key] != row[key] for key in ('structure', 'split', 'resolution', 'source_case')):
            raise ValueError(f'The allowlist entry changed identity for case {index}')
        family, cross = names(entry['family_negatives']), names(entry['cross_parent_negatives'])
        hard = (*family, *cross)
        if not hard:
            continue
        positive = row['structure']
        if (positive in hard or len(set(hard)) != len(hard) or set(hard) != set(json.loads(entry['witnesses'])) or
                any(split[name] != row['split'] for name in hard) or
                any(parent[name] != row['parent'] for name in family) or
                any(parent[name] == row['parent'] for name in cross) or
                set(hard).intersection(names(row['ambiguous_templates']))):
            raise ValueError(f'The allowlist gives invalid negatives for case {index}')
        allowed[index] = (family, cross)
    return allowed, report['allowlist_sha256']


def conflict_pairs():
    overlaps = defaultdict(set)
    close = defaultdict(set)
    for path, lookup in (('ROTATION_OVERLAPS.tsv', overlaps), ('TEMPLATE_PAIR_AUDIT.tsv', close)):
        for row in read_table(AUDIT / path):
            side = int(row['resolution'])
            first, second = row['template_a'], row['template_b']
            lookup[side, first].add(second)
            lookup[side, second].add(first)
    report = json.loads((inputs.variants.OUT / 'AUDIT.json').read_text(encoding='utf8'))
    aliases = defaultdict(set)
    for group in report['existing_source_conflicts']['metadata_conflicts']:
        for name in group:
            aliases[name].update(set(group) - {name})
    return overlaps, close, aliases


class AuditedSampler:
    def __init__(self, original_data, data, allowed):
        self.original = original_data
        self.data = data
        self.allowed = allowed
        self.index = data['name_index']
        self.overlaps, self.close, self.aliases = conflict_pairs()
        self.options = defaultdict(list)
        self.by_side = defaultdict(lambda: defaultdict(list))
        self.by_parent = defaultdict(set)
        for name, parent in data['parents'].items():
            self.by_parent[parent].add(name)
        self.original_names = sorted(original_data['split']['train'])
        self.train_names = sorted(data['split']['train'])
        for index, (family, cross) in self.allowed.items():
            row = data['rows'][index]
            name, parent, side = row['structure'], row['parent'], int(row['resolution'])
            if self.overlaps[side, name].intersection((*family, *cross)) or self.aliases[name].intersection((*family, *cross)):
                raise ValueError(f'An approved negative is a known alias for case {index}')
            if row['split'] == 'train':
                self.options[parent].append(index)
                self.by_side[side, name == parent][parent].append(index)
        self.eligible = sorted(self.options)
        self.side_quota = edited.FAMILIES_PER_STEP // len(RESOLUTIONS)

    def sample_cases(self, rng):
        used = set()
        for side in RESOLUTIONS:
            # Group by parent before sampling so dense families cannot dominate the batch.
            for is_parent, quota in ((True, self.side_quota), (False, 3 * self.side_quota)):
                pool = self.by_side[side, is_parent]
                parents = rng.choice(sorted(set(pool) - used), quota, replace=False)
                used.update(parents)
                for parent in parents:
                    yield int(rng.choice(pool[parent]))

    def sample_regular(self, rng, step):
        for index, ids in original.protocol.sample_queries(self.original, step)[:edited.REGULAR]:
            row = self.data['rows'][index]
            name, side = row['structure'], int(row['resolution'])
            banned = self.overlaps[side, name] | self.close[side, name] | self.aliases[name] | {name}
            retained = [i for i in ids[1:] if self.data['names'][i] not in banned]
            replaced = len(ids) - len(retained) - 1
            if replaced:
                taken = {self.data['names'][i] for i in retained}
                pool = [candidate for candidate in self.original_names if candidate not in banned and candidate not in taken]
                retained.extend(self.index[candidate] for candidate in rng.choice(pool, replaced, replace=False))
            yield (index, [ids[0], *retained]), replaced

    def next(self, step):
        rng = np.random.default_rng([edited.SEED, step])
        regular = list(self.sample_regular(rng, step))
        result = [item for item, _ in regular]
        info = Counter({'original_s200': len(regular), 'regular_candidates_replaced': sum(n for _, n in regular)})
        for index in self.sample_cases(rng):
            row = self.data['rows'][index]
            name, parent, side = row['structure'], row['parent'], int(row['resolution'])
            family, cross = self.allowed[index]
            cross_sample = rng.choice(cross, min(2, len(cross)), replace=False)
            used = (name, *family, *cross_sample)
            banned = (self.overlaps[side, name] | self.close[side, name] | self.aliases[name] |
                      self.by_parent[parent] | set(names(row['ambiguous_templates'])) | set(used))
            random_pool = [candidate for candidate in self.train_names if candidate not in banned]
            other = rng.choice(random_pool, trial.base.N_CANDIDATES - len(used), replace=False)
            result.append((index, [self.index[candidate] for candidate in (*used, *other)]))
            info['synthesized_parent' if name == parent else 'edited_positive'] += 1
            info['visible_family_negatives'] += len(family)
            info['cross_parent_neighbors'] += len(cross_sample)
            info[f'hard_cases_{side}'] += 1
            info[f'family_cases_{side}'] += bool(family)
            info[f'cross_parent_cases_{side}'] += bool(len(cross_sample))
        if (len(result) != original.protocol.BATCH or len({index for index, _ in result}) != len(result) or
                any(len(set(ids)) != trial.base.N_CANDIDATES or self.data['names'][ids[0]] != self.data['rows'][i]['structure']
                    for i, ids in result)):
            raise ValueError('Audited batch has repeated inputs or the wrong candidate roster')
        return result, info


def margin_report(rows, data):
    def counts(cases):
        result = {}
        for field in MARGIN_FIELDS:
            margins = [row[field] for row in cases if row[field] is not None]
            result[field.removesuffix('_margin')] = {
                'cases': len(margins), 'positive_wins': sum(value > 0 for value in margins),
                'ties': sum(value == 0 for value in margins),
                'median_margin': round(float(np.median(margins)), 4) if margins else None,
            }
        return result

    return {'all': counts(rows), 'by_resolution': {
        str(side): counts([row for row in rows if int(data['rows'][row['index']]['resolution']) == side])
        for side in RESOLUTIONS}}


def paired_report(baseline, treatment):
    comparison = {}
    if {row['index'] for row in baseline} != {row['index'] for row in treatment}:
        raise ValueError('Evaluation cases do not match')
    earlier = {row['index']: row for row in baseline}
    for key in ('rank', *MARGIN_FIELDS):
        flips = Counter()
        for current in treatment:
            previous = earlier[current['index']][key]
            score = current[key]
            if score is None or previous is None:
                if score is not None or previous is not None:
                    raise ValueError('Negative cohorts do not match')
                continue
            old_good, new_good = (previous == 1, score == 1) if key == 'rank' else (previous > 0, score > 0)
            flips['improved'] += new_good and not old_good
            flips['regressed'] += old_good and not new_good
        comparison[key] = dict(flips)
    return comparison


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    begin = time.monotonic()
    device, base, source_audit, model, source_step = trial.prepare()
    combined, labels, groups, input_audit = edited.catalogue(base, source_audit, device)
    allowed, allowlist_sha256 = load_allowlist(combined, len(base['rows']), input_audit)
    previous = json.loads((edited.OUT / 'RESULTS.json').read_text(encoding='utf8'))
    if (source_step != previous['from_step'] or edited.STEPS != previous['updates'] or
            input_audit['manifest_sha256'] != previous['edited_input_manifest_sha256'] or
            source_audit['manifest_sha256'] != previous['s200_manifest_sha256']):
        raise ValueError('The previous arms are incompatible with the continuation protocol')
    sampler = AuditedSampler(base, combined, allowed)
    _, exposure = sampler.next(source_step)
    print(json.dumps({'first_batch': dict(exposure), 'allowlist_sha256': allowlist_sha256}), flush=True)
    history = edited.train(model, combined, labels, sampler, device, source_step, output=OUT)

    probe = edited.heldout_groups(combined, groups)
    contrasts = {field: {} for field in MARGIN_FIELDS}
    for index in probe:
        if index in allowed:
            family, cross = allowed[index]
            for field, rivals in zip(MARGIN_FIELDS, (family, cross, (*family, *cross))):
                if rivals:
                    contrasts[field][index] = rivals

    _, plain_probe = trial.split_probe(base)
    treatment = edited.chooser(model, combined, probe, device, (0,), contrasts=contrasts)
    edited.audit.save_csv(OUT / 'AUDITED_EXPANDED.csv', treatment)
    plain = edited.chooser(model, base, plain_probe, device, (0, 1, 2, 3))
    edited.audit.save_csv(OUT / 'AUDITED_S200.csv', plain)

    reference = original.Integrated().to(device)
    comparisons, expanded, margins = {}, {}, {}
    for name, path in (('s200_control', edited.baseline.OUT / 'PROGRESS.pt'), ('previous_mixed', edited.OUT / 'PROGRESS.pt')):
        checkpoint = torch.load(path, map_location='cpu', weights_only=True)
        if checkpoint['step'] != source_step + edited.STEPS:
            raise ValueError(f'The {name} checkpoint ends at an incompatible step')
        state = checkpoint['arms']['random']['model'] if name == 's200_control' else checkpoint['model']
        reference.load_state_dict(state)
        rows = edited.chooser(reference, combined, probe, device, (0,), contrasts=contrasts)
        edited.audit.save_csv(OUT / f'{name.upper()}_EXPANDED.csv', rows)
        expanded[name] = edited.expanded_report(rows, combined)
        margins[name] = margin_report(rows, combined)
        comparisons[name] = paired_report(rows, treatment)
        expected = previous['expanded_bank']['control' if name == 's200_control' else 'edited']['all']
        if expanded[name]['all'] != expected:
            raise ValueError(f'The repeated {name} scores differ from the original report')

    expanded['audited'] = edited.expanded_report(treatment, combined)
    margins['audited'] = margin_report(treatment, combined)
    result = {
        'protocol': {'from_step': source_step, 'to_step': source_step + edited.STEPS, 'batch': original.protocol.BATCH,
                     'candidates_per_case': trial.base.N_CANDIDATES, 's200_cases_per_batch': edited.REGULAR,
                     'audited_cases_per_resolution': 4 * sampler.side_quota, 'allowlist_sha256': allowlist_sha256,
                     'input_manifest_sha256': input_audit['manifest_sha256'], 's200_manifest_sha256': source_audit['manifest_sha256']},
        'history': history,
        'original_bank': {'templates': 80, 's200_control': previous['original_bank']['control'],
                          'previous_mixed': previous['original_bank']['edited'], 'audited': edited.correction.report(plain)},
        'expanded_bank': {'templates': 320, 'angle_range': '[0,90)', **expanded},
        'hard_negative_margins': margins, 'paired_improvements': comparisons,
        'elapsed_seconds': round(time.monotonic() - begin, 1),
    }
    inputs.variants.write_json(OUT / 'RESULTS.json', result)
    print(json.dumps({'expanded': {key: value['all'] for key, value in expanded.items()},
                      'hard': {key: value['all'] for key, value in margins.items()},
                      'elapsed_seconds': result['elapsed_seconds']}), flush=True)


if __name__ == '__main__':
    run()
