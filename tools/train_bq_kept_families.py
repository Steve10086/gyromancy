#!/usr/bin/env python3
"""Continue the integrated S200 model with the filtered family corpus (kept cases).

Protocol = train_bq_audited_families (bq_s200_audited_families_100): same init (integrated
step 400 + its optimizer), 100 updates, same LR, 128 S200 cases (same candidate bans) +
128 hard cases per batch (per resolution 8 parent cases + 24 child cases from distinct
families), same candidate count. Evaluation is the audited run's, on the untouched
catalogue: original bank (80 templates, 5120 cases) and expanded bank (320 templates,
1280 old views, allowlist margins); the s200_control / previous_mixed / audited
checkpoints are re-evaluated (must reproduce their stored scores) and compared paired.

Only the hard cases differ. They come from s200_family_corpus_v1 (official S200
perturbation, topology-filtered, train split), with labels from
s200_family_corpus_v1/train_labels_v1. Their templates enter training as separate
classes 'K:<name>' (v2 converted templates, rendered as in the corpus), so the
evaluation bank is unchanged. Family negatives = family members whose canonical topology
differs from the case at the same view; same-topology members are never candidates.
Cross-parent negatives: 2 of the 8 nearest K templates of other families (raster bank).

    python tools/train_bq_kept_families.py
"""
from collections import Counter, defaultdict
import csv
import json
import time

import numpy as np
import torch
from torch.nn import functional as F

import train_bq_audited_families as audited

edited = audited.edited
trial, original, inputs = edited.trial, edited.original, edited.inputs
CORPUS = edited.OUT.parent / 's200_family_corpus_v1'
LABELS = CORPUS / 'train_labels_v1'
OUT = edited.OUT.parent / 'bq_s200_kept_families_100'
RESOLUTIONS = audited.RESOLUTIONS


def pad(x, size):
    return F.pad(x, (0, 0, 0, 0, 0, size - x.shape[1]))


def names(value):
    return [x for x in value.split(',') if x]


def consistent_16px(case):
    """16 px case keeps the template's ink / background region counts (structural_counts)."""
    from PIL import Image
    import s200_family_topology_filter as filt
    if int(case['resolution']) != 16:
        return True
    read = lambda p: np.asarray(Image.open(CORPUS / p).convert('L'))
    return filt.topology(read(case['image_path']), 16) == filt.topology(read(case['template_path']), 32)


def extend(combined, labels, device, case_filter=None, *, labels_dir=LABELS):
    """Training view: combined + K templates and kept cases (combined itself is not modified).
    case_filter(row) -> bool drops training cases (and their label rows)."""
    stored = np.load(labels_dir / 'LABELS.npz', allow_pickle=False)
    base_names = stored['names'].tolist()
    k_names = ['K:' + n for n in base_names]
    templates = json.loads((CORPUS.parent / 's200_family_templates_v2/templates.json').read_text(encoding='utf8'))
    native = [trial.base.load_frame(str(CORPUS / f'templates/{n}_template.png')) for n in base_names]
    k_templates = torch.from_numpy(np.stack(native)[:, None]).to(device)
    k_targets = torch.tensor(np.stack([inputs.variants.resize32_aspect(b) for b in native]), device=device)[:, None]
    with open(labels_dir / 'CASES.tsv', encoding='utf8', newline='') as f:
        cases = list(csv.DictReader(f, delimiter='\t'))
    keep = [case_filter is None or case_filter(r) for r in cases]
    cases = [r for r, k in zip(cases, keep) if k]
    stored = {**stored, 'query': stored['query'][np.flatnonzero(keep)]}
    start = len(combined['rows'])
    rows = [{**r, 'structure': 'K:' + r['structure'], 'parent': 'K:' + r['parent'],
             'image_path': str((CORPUS / r['image_path']).resolve()),
             'visible_family_negatives': ','.join('K:' + x for x in names(r['visible_family_negatives'])),
             'ambiguous_templates': ','.join('K:' + x for x in names(r['ambiguous_templates']))} for r in cases]
    all_names = [*combined['names'], *k_names]
    data = {**combined, 'rows': [*combined['rows'], *rows], 'names': all_names,
            'name_index': {n: i for i, n in enumerate(all_names)},
            'parents': {**combined['parents'], **{'K:' + n: 'K:' + templates[n]['family_parent'] for n in base_names}},
            'templates': torch.cat((combined['templates'], k_templates)),
            'target_masks': torch.cat((combined['target_masks'], k_targets)),
            'split': {'train': [*combined['split']['train'], *k_names], 'val': list(combined['split']['val'])}}
    frame = original.template_label_frame(k_templates, torch.from_numpy(stored['target']).to(device))
    query = torch.from_numpy(stored['query']).to(device)
    size = max(labels.size, frame.shape[1], query.shape[1])
    if labels.query.shape[0] != start:
        raise ValueError('Label queries do not line up with the catalogue rows')
    labels.original, labels.target = pad(labels.original, size), torch.cat((pad(labels.target, size), pad(frame, size)))
    labels.query = torch.cat((pad(labels.query, size), pad(query, size)))
    labels.count = torch.cat((labels.count, torch.from_numpy(stored['edges']).to(device)))
    labels.size, labels.edge_ids = size, torch.arange(size, device=device)
    orders = labels.orders.tolist() + [1] * (len(all_names) - len(labels.orders))
    for n in base_names:  # K parents keep the S200 symmetry order of their source template
        if n in combined['name_index'] and combined['name_index'][n] < len(labels.orders):
            orders[data['name_index']['K:' + n]] = int(labels.orders[combined['name_index'][n]])
    labels.orders = torch.tensor(orders, device=device)
    return data, start


class KeptSampler:
    def __init__(self, original_data, data, start, *, stop=None):
        self.original, self.data, self.index = original_data, data, data['name_index']
        self.overlaps, self.close, self.aliases = audited.conflict_pairs()
        self.original_names = sorted(original_data['split']['train'])
        self.k_names = sorted(n for n in data['names'] if n.startswith('K:'))
        self.by_parent = defaultdict(set)
        for n in self.k_names:
            self.by_parent[data['parents'][n]].add(n)
        self.by_side = defaultdict(lambda: defaultdict(list))
        for index in range(start, len(data['rows']) if stop is None else stop):
            row = data['rows'][index]
            if row['visible_family_negatives']:
                self.by_side[int(row['resolution']), row['structure'] == row['parent']][row['parent']].append(index)
        self.options = defaultdict(list)  # read by edited.train for its log line
        for (_, _), pool in self.by_side.items():
            for parent, cases in pool.items():
                self.options[parent].extend(cases)
        self.eligible = sorted(self.options)
        self.side_quota = edited.FAMILIES_PER_STEP // len(RESOLUTIONS)
        self.neighbors = self.build_neighbors()

    def banned_base(self, side, name):
        base = name[2:]
        return {'K:' + x for x in self.overlaps[side, base] | self.close[side, base] | self.aliases[base]}

    @torch.inference_mode()
    def build_neighbors(self):
        ids = [self.index[n] for n in self.k_names]
        masks = self.data['target_masks'][ids]
        bank = edited.correction.build_raster_bank(masks)
        result = {}
        for begin in range(0, len(masks), 48):
            scores = edited.correction.raster_scores(masks[begin:begin + 48], bank).amax(-1)
            for offset, order in enumerate(scores.argsort(descending=True).tolist(), begin):
                name = self.k_names[offset]
                result[name] = [self.k_names[i] for i in order if self.data['parents'][self.k_names[i]] != self.data['parents'][name]][:24]
        return result

    def sample_cases(self, rng):
        used = set()
        for side in RESOLUTIONS:
            for is_parent, quota in ((True, self.side_quota), (False, 3 * self.side_quota)):
                pool = self.by_side[side, is_parent]
                parents = rng.choice(sorted(set(pool) - used), quota, replace=False)
                used.update(parents)
                for parent in parents:
                    yield int(rng.choice(pool[parent]))

    def next(self, step):
        rng = np.random.default_rng([edited.SEED, step])
        regular = list(audited.AuditedSampler.sample_regular(self, rng, step))
        result = [item for item, _ in regular]
        info = Counter({'original_s200': len(regular), 'regular_candidates_replaced': sum(n for _, n in regular)})
        for index in self.sample_cases(rng):
            row = self.data['rows'][index]
            name, parent, side = row['structure'], row['parent'], int(row['resolution'])
            family = names(row['visible_family_negatives'])
            banned = self.banned_base(side, name) | self.by_parent[parent] | set(names(row['ambiguous_templates'])) | {name}
            near = [x for x in self.neighbors[name] if x not in banned][:8]
            cross = list(rng.choice(near, min(2, len(near)), replace=False))
            used = (name, *family, *cross)
            pool = [x for x in self.k_names if x not in banned and x not in used]
            other = rng.choice(pool, trial.base.N_CANDIDATES - len(used), replace=False)
            result.append((index, [self.index[x] for x in (*used, *other)]))
            info['synthesized_parent' if name == parent else 'edited_positive'] += 1
            info['visible_family_negatives'] += len(family)
            info['cross_parent_neighbors'] += len(cross)
            info[f'hard_cases_{side}'] += 1
        if (len(result) != original.protocol.BATCH or len({i for i, _ in result}) != len(result) or
                any(len(set(ids)) != trial.base.N_CANDIDATES or self.data['names'][ids[0]] != self.data['rows'][i]['structure']
                    for i, ids in result)):
            raise ValueError('Kept batch has repeated inputs or the wrong candidate roster')
        return result, info


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    begin = time.monotonic()
    device, base, source_audit, model, source_step = trial.prepare()
    combined, labels, groups, input_audit = edited.catalogue(base, source_audit, device)
    allowed, allowlist_sha256 = audited.load_allowlist(combined, len(base['rows']), input_audit)
    previous = json.loads((audited.OUT / 'RESULTS.json').read_text(encoding='utf8'))
    if previous['protocol']['from_step'] != source_step:
        raise ValueError('The audited run started from a different step')
    data, start = extend(combined, labels, device)
    sampler = KeptSampler(base, data, start)
    _, exposure = sampler.next(source_step)
    print(json.dumps({'first_batch': dict(exposure), 'kept_cases': len(data['rows']) - start,
                      'pools': {f'{s}_{"parent" if p else "child"}': len(v) for (s, p), v in sampler.by_side.items()}}), flush=True)
    history = edited.train(model, data, labels, sampler, device, source_step, output=OUT)

    probe = edited.heldout_groups(combined, groups)
    contrasts = {field: {} for field in audited.MARGIN_FIELDS}
    for index in probe:
        if index in allowed:
            family, cross = allowed[index]
            for field, rivals in zip(audited.MARGIN_FIELDS, (family, cross, (*family, *cross))):
                if rivals:
                    contrasts[field][index] = rivals
    _, plain_probe = trial.split_probe(base)
    treatment = edited.chooser(model, combined, probe, device, (0,), contrasts=contrasts)
    edited.audit.save_csv(OUT / 'KEPT_EXPANDED.csv', treatment)
    plain = edited.chooser(model, base, plain_probe, device, (0, 1, 2, 3))
    edited.audit.save_csv(OUT / 'KEPT_S200.csv', plain)

    reference = original.Integrated().to(device)
    expanded, margins, comparisons = {}, {}, {}
    for name, path in (('s200_control', edited.baseline.OUT / 'PROGRESS.pt'), ('previous_mixed', edited.OUT / 'PROGRESS.pt'),
                       ('audited', audited.OUT / 'PROGRESS.pt')):
        checkpoint = torch.load(path, map_location='cpu', weights_only=True)
        reference.load_state_dict(checkpoint['arms']['random']['model'] if name == 's200_control' else checkpoint['model'])
        rows = edited.chooser(reference, combined, probe, device, (0,), contrasts=contrasts)
        expanded[name] = edited.expanded_report(rows, combined)
        margins[name] = audited.margin_report(rows, combined)
        comparisons[name] = audited.paired_report(rows, treatment)
        if expanded[name]['all'] != previous['expanded_bank'][name]['all']:
            raise ValueError(f'The repeated {name} scores differ from the audited report')
    expanded['kept'] = edited.expanded_report(treatment, combined)
    margins['kept'] = audited.margin_report(treatment, combined)
    result = {
        'protocol': {**previous['protocol'], 'hard_source': str(LABELS), 'kept_cases': len(data['rows']) - start},
        'history': history,
        'original_bank': {'templates': 80, **{k: previous['original_bank'][k] for k in ('s200_control', 'previous_mixed', 'audited')},
                          'kept': edited.correction.report(plain)},
        'expanded_bank': {'templates': 320, 'angle_range': '[0,90)', **expanded},
        'hard_negative_margins': margins, 'paired_vs_kept': comparisons,
        'elapsed_seconds': round(time.monotonic() - begin, 1)}
    inputs.variants.write_json(OUT / 'RESULTS.json', result)
    print(json.dumps({'original': {k: v.get('top1', v) if isinstance(v, dict) else v for k, v in result['original_bank'].items()},
                      'expanded': {k: v['all'] for k, v in expanded.items()},
                      'elapsed_seconds': result['elapsed_seconds']}), flush=True)


if __name__ == '__main__':
    run()
