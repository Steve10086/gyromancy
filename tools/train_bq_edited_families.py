#!/usr/bin/env python3
"""Controlled S200 continuation with edited glyphs as distinct template classes."""

from collections import Counter, defaultdict
import csv
import json
import time

import numpy as np
import torch
from torch.nn import functional as F

import build_s200_edited_inputs as inputs
import train_bq_mistake_replay as baseline


trial, original = baseline.trial, baseline.original
correction, audit = baseline.correction, baseline.audit
OUT = inputs.OUT.parent / 'bq_s200_edited_families_100'
STEPS = 100
FAMILIES_PER_STEP = 32
REGULAR = 128
SEED = 840792


class MixedLabels(original.Labels):
    def __init__(self, prior, data, targets, queries, counts, old_case_count):
        device = queries.device
        self.old_case_count = old_case_count
        self.size = max(prior.target.shape[1], targets.shape[1])
        self.original = F.pad(prior.target, (0, 0, 0, 0, 0, self.size - prior.target.shape[1]))
        self.original_count = prior.count
        self.target = F.pad(targets, (0, 0, 0, 0, 0, self.size - targets.shape[1]))
        self.count = counts
        self.query = torch.cat((F.pad(prior.query, (0, 0, 0, 0, 0, self.size - prior.query.shape[1])),
                                F.pad(queries, (0, 0, 0, 0, 0, self.size - queries.shape[1]))))
        self.edge_ids = torch.arange(self.size, device=device)
        self.orders = F.pad(prior.orders, (0, len(data['names']) - len(prior.orders)), value=1)

    def batch(self, items):
        device = self.query.device
        case = torch.tensor([i for i, _ in items], device=device)
        template = torch.tensor([ids[0] for _, ids in items], device=device)
        new = case >= self.old_case_count
        old_index = template.clamp(max=len(self.original) - 1)
        target = torch.where(new[:, None, None, None], self.target[template], self.original[old_index])
        count = torch.where(new, self.count[template], self.original_count[old_index])
        return target, self.query[case], self.edge_ids[None] < count[:, None]


def catalogue(data, source_audit, device):
    manifest = inputs.OUT / 'manifest.tsv'
    metadata = inputs.variants.OUT / 'structures.json'
    source = json.loads((inputs.OUT / 'AUDIT.json').read_text(encoding='utf8'))
    if (inputs.variants.symbolic.sha256(manifest) != source['manifest_sha256'] or
            inputs.variants.symbolic.sha256(metadata) != source['source_sha256']):
        raise ValueError('Training image archive and edited metadata differ from the audit')
    records = json.loads(metadata.read_text(encoding='utf8'))
    rows = []
    with manifest.open(newline='', encoding='utf8') as f:
        for row in csv.DictReader(f, delimiter='\t'):
            rows.append({**row, 'image_path': str((inputs.OUT / row['image_path']).resolve())})
    children = [r['id'] for r in records]
    child_rows = {r['id']: r for r in records}
    names = [*data['names'], *children]
    if len(set(names)) != 1600:
        raise ValueError('Edited inventory collides with S200 names')
    name_index = {name: i for i, name in enumerate(names)}
    parents = {name: child_rows[name]['parent'] if name in child_rows else name for name in names}
    native = [trial.base.load_frame(str(inputs.variants.OUT / r['template_path'])) for r in records]
    child_masks = torch.from_numpy(np.stack(native)[:, None]).to(device)
    target_masks = [inputs.variants.resize32_aspect(bitmap) for bitmap in native]
    body = {
        **data, 'rows': [*data['rows'], *rows], 'names': names, 'name_index': name_index, 'parents': parents,
        'templates': torch.cat((data['templates'], child_masks)),
        'target_masks': torch.cat((data['target_masks'], torch.tensor(np.stack(target_masks), device=device)[:, None])),
        'split': {tag: [*data['split'][tag], *[r['id'] for r in records if r['split'] == tag]] for tag in ('train', 'val')},
    }
    if len(rows) != 38400 or (len(body['split']['train']), len(body['split']['val'])) != (1280, 320):
        raise ValueError('Edited family split is incomplete')
    parent_split = {name: tag for tag in ('train', 'val') for name in data['split'][tag]}
    if any(row['split'] != parent_split[parents[row['structure']]] for row in rows):
        raise ValueError('Parent and edited variants must stay in the same split')

    with np.load(inputs.OUT / 'EDGE_LABELS.npz', allow_pickle=False) as stored:
        if stored['manifest_sha256'].item() != source['manifest_sha256']:
            raise ValueError('Edited labels refer to a different manifest')
        positions = {name: i for i, name in enumerate(stored['names'].tolist())}
        order = [positions[name] for name in names]
        fresh = torch.from_numpy(stored['target'][order]).to(device)
        counts = torch.from_numpy(stored['edges'][order]).to(device)
        query = torch.from_numpy(stored['query']).to(device)
    prior = original.Labels(data, source_audit, device)
    labels = MixedLabels(prior, body, original.template_label_frame(body['templates'], fresh), query,
                         counts, len(data['rows']))
    groups = defaultdict(list)
    start = len(data['rows'])
    for index, row in enumerate(rows, start):
        groups[row['source_case']].append(index)
    if set(map(len, groups.values())) != {4}:
        raise ValueError('A rendered family view is missing a class')
    return body, labels, groups, source


class FamilySampler:
    def __init__(self, original_data, combined, groups):
        self.original = original_data
        self.data = combined
        self.train_names = sorted(combined['split']['train'])
        self.train_ids = [combined['name_index'][name] for name in self.train_names]
        self.index = combined['name_index']
        self.parent = combined['parents']
        self.options = defaultdict(list)
        self.by_resolution = defaultdict(lambda: defaultdict(list))
        for items in groups.values():
            rows = [combined['rows'][index] for index in items]
            if rows[0]['split'] != 'train':
                continue
            if all(row['visible_family_negatives'] and not row['ambiguous_templates'] for row in rows):
                self.options[rows[0]['parent']].append(items)
                self.by_resolution[int(rows[0]['resolution'])][rows[0]['parent']].append(items)
        self.eligible = sorted(self.options)
        if len(self.eligible) < FAMILIES_PER_STEP:
            raise ValueError('Too few families have a visible distinction in all four views')
        # The source audit found an equivalence between these S200 IDs.
        known = json.loads((inputs.variants.OUT / 'AUDIT.json').read_text(encoding='utf8'))
        self.aliases = {name: set(group) - {name} for group in known['existing_source_conflicts']['metadata_conflicts']
                        for name in group}
        self.neighbors = self.build_neighbors(combined['target_masks'][self.train_ids])

    @torch.inference_mode()
    def build_neighbors(self, masks):
        bank = correction.build_raster_bank(masks)
        result = {}
        for start in range(0, len(masks), 48):
            scores = correction.raster_scores(masks[start:start + 48], bank).amax(-1)
            for offset, values in enumerate(scores.argsort(descending=True).tolist(), start):
                name = self.train_names[offset]
                candidates = [self.train_names[i] for i in values if self.parent[self.train_names[i]] != self.parent[name]
                              and self.train_names[i] not in self.aliases.get(name, ())]
                result[name] = candidates[:18]
        return result

    def next(self, step):
        rng = np.random.default_rng([SEED, step])
        regular = original.protocol.sample_queries(self.original, step)[:REGULAR]
        result = list(regular)
        info = Counter({'original_s200': len(regular)})
        chosen = []
        used_parents = set()
        quota = FAMILIES_PER_STEP // len(inputs.variants.RESOLUTIONS)
        for resolution in inputs.variants.RESOLUTIONS:
            possible = self.by_resolution[resolution]
            parents = rng.choice(sorted(set(possible) - used_parents), quota, replace=False)
            used_parents.update(parents)
            for parent in parents:
                options = possible[parent]
                chosen.append((parent, options[int(rng.integers(len(options)))]))
        for parent, group in chosen:
            for index in group:
                row = self.data['rows'][index]
                name = row['structure']
                family = row['visible_family_negatives'].split(',')
                banned = set(filter(None, row['ambiguous_templates'].split(','))) | self.aliases.get(name, set())
                banned.update(x for x in self.train_names if self.parent[x] == parent and x not in family)
                near = [x for x in self.neighbors[name] if x not in banned]
                cross = [near[i] for i in rng.choice(min(8, len(near)), 2, replace=False)]
                used = {name, *family, *cross}
                pool = sorted(set(self.train_names) - banned - used)
                others = rng.choice(pool, trial.base.N_CANDIDATES - len(used), replace=False)
                labels = [self.index[x] for x in (name, *family, *cross, *others)]
                if len(set(labels)) != trial.base.N_CANDIDATES:
                    raise ValueError('A mixed query got the wrong number of candidates')
                result.append((index, labels))
                info['synthesized_parent' if name == parent else 'edited_positive'] += 1
                info['visible_family_negatives'] += len(family)
                info['cross_parent_neighbors'] += len(cross)
        if len(result) != original.protocol.BATCH or len({i for i, _ in result}) != len(result):
            raise ValueError('Mixed S200 batch changed size or repeated a query')
        return result, info


def chooser(model, data, indices, device, quarters, *, contrasts=None):
    cache = correction.validation_bank(data, correction.build_raster_bank(data['target_masks']))
    rows = trial.evaluate(model, None, data, indices, device, choose=audit.choose_angles(cache), calibrate=audit.old_rank,
                          include_predictions=True, quarters=quarters, contrasts=contrasts)
    orders = {name: 1 for name in data['names']}
    labels = json.loads((original.s200.ROOT / 'pretrain_templates_symbolic_v1/GENERATION.json').read_text())['per_template']
    for name, group in labels.items():
        orders[name] = {'C4': 4, 'r180': 2, 'D2': 2}.get(group.get('group'), 1)
    return audit.standardize(rows, orders)


def heldout_groups(data, groups):
    chosen = []
    bucket = defaultdict(list)
    for group in groups.values():
        item = data['rows'][group[0]]
        if item['split'] == 'val':
            bucket[item['parent'], int(item['resolution'])].append(group)
    for k, (parent, side) in enumerate(sorted(bucket)):
        views = sorted(bucket[parent, side], key=lambda group: int(data['rows'][group[0]]['sector']))
        chosen.extend(views[k % len(views)])
    if len(chosen) != 1280 or len(set(chosen)) != 1280:
        raise ValueError('The expanded evaluation has the wrong number of balanced input views')
    return chosen


def expanded_report(rows, data):
    parent = data['parents']
    plain = [r for r in rows if parent[r['structure']] == r['structure']]
    edited = [r for r in rows if parent[r['structure']] != r['structure']]

    def summarize(values):
        return trial.summarize(values) | {
            'correct_parent_family': sum(parent[r['structure']] == parent[r['prediction']] for r in values),
            'wrong_within_parent_family': sum(r['rank'] != 1 and parent[r['structure']] == parent[r['prediction']] for r in values),
        }

    return {'all': summarize(rows), 'original_templates': summarize(plain), 'edited_templates': summarize(edited),
            'by_resolution': {str(side): summarize([r for r in rows if int(data['rows'][r['index']]['resolution']) == side])
                              for side in inputs.variants.RESOLUTIONS}}


def train(net, combined, labels, sampler, device, source_step, *, output=OUT):
    optimizer = baseline.new_optimizer(net)
    initial = torch.load(original.OUT / 'BEST.pt', map_location=device, weights_only=True)
    optimizer.load_state_dict(initial['optimizer'])
    path = output / 'PROGRESS.pt'
    step, history, exposures = source_step, [], Counter()
    if path.exists():
        recovered = torch.load(path, map_location=device, weights_only=True)
        net.load_state_dict(recovered['model'])
        optimizer.load_state_dict(recovered['optimizer'])
        step, history = recovered['step'], recovered['history']
        exposures.update(history[-1]['exposure'])
    begin = time.monotonic()
    print(json.dumps({'source_step': source_step, 'resuming_at': step, 'eligible_train_families': len(sampler.eligible),
                      'eligible_family_views': sum(map(len, sampler.options.values())), 'updates': STEPS}), flush=True)
    for index in range(step, source_step + STEPS):
        torch.manual_seed(original.SEED + index)
        rate = trial.base.previous.lr_at(index, original.protocol.SCHEDULE_STEPS, trial.base.previous.BQ_LR, original.protocol.WARMUP)
        optimizer.param_groups[0]['lr'], optimizer.param_groups[1]['lr'] = .15 * rate, rate
        items, info = sampler.next(index)
        loss = original.train_step(net, labels, combined, optimizer, index, device, items=items)
        exposures.update(info)
        if (index + 1 - source_step) % 10 == 0:
            record = {'step': index + 1, 'loss': loss, 'exposure': dict(exposures), 'seconds': round(time.monotonic() - begin, 1)}
            history.append(record)
            original.save_checkpoint(path, net, optimizer, index + 1, history)
            print(json.dumps(record), flush=True)
    return history


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    begin = time.monotonic()
    device, data, source_audit, model, source_step = trial.prepare()
    old_control = json.loads((baseline.OUT / 'RESULTS.json').read_text(encoding='utf8'))
    control = torch.load(baseline.OUT / 'PROGRESS.pt', map_location='cpu', weights_only=True)
    if (old_control['manifest_sha256'] != source_audit['manifest_sha256'] or old_control['from_step'] != source_step or
            old_control['updates_per_arm'] != STEPS or control['step'] != source_step + STEPS):
        raise ValueError('The old random-only control does not match the continuation protocol')
    combined, labels, groups, input_audit = catalogue(data, source_audit, device)
    sampler = FamilySampler(data, combined, groups)
    history = train(model, combined, labels, sampler, device, source_step)

    _, original_probe = trial.split_probe(data)
    expanded_probe = heldout_groups(combined, groups)
    # The random-only checkpoint was trained from the same initial weights and
    # optimizer for the same 100 S200 updates in the earlier controlled run.
    old = original.Integrated().to(device)
    old.load_state_dict(control['arms']['random']['model'])
    expanded_baseline = chooser(old, combined, expanded_probe, device, (0,))
    audit.save_csv(OUT / 'CONTROL_EXPANDED.csv', expanded_baseline)
    expanded_treatment = chooser(model, combined, expanded_probe, device, (0,))
    audit.save_csv(OUT / 'EDITED_EXPANDED.csv', expanded_treatment)
    plain_treatment = chooser(model, data, original_probe, device, (0, 1, 2, 3))
    audit.save_csv(OUT / 'EDITED_S200.csv', plain_treatment)
    result = {'s200_manifest_sha256': source_audit['manifest_sha256'], 'edited_input_manifest_sha256': input_audit['manifest_sha256'],
              'from_step': source_step, 'updates': STEPS, 'history': history,
              'eligible_train_families': len(sampler.eligible), 'eligible_family_views': sum(map(len, sampler.options.values())),
              'original_bank': {'templates': 80, 'control': old_control['arms']['random']['heldout'],
                                'edited': correction.report(plain_treatment)},
              'expanded_bank': {'templates': 320, 'angle_range': '[0,90)',
                                'control': expanded_report(expanded_baseline, combined),
                                'edited': expanded_report(expanded_treatment, combined)},
              'elapsed_seconds': round(time.monotonic() - begin, 1)}
    inputs.variants.write_json(OUT / 'RESULTS.json', result)
    print(json.dumps({key: result[key] for key in ('original_bank', 'expanded_bank', 'elapsed_seconds')}), flush=True)


if __name__ == '__main__':
    run()
