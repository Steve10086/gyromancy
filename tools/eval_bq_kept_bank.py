#!/usr/bin/env python3
"""Evaluate integrated checkpoints on the kept validation bank (next-generation S200).

Bank = every non-failed s200_family_templates_v2 template of a validation family
(S200 validation parents + their edited children), as 'K:<name>' masks from
s200_family_corpus_v1/templates. Probe = kept validation cases (official S200
perturbation, topology filter), one per (template, resolution), sector rotated as in
train_bq_edited_families.heldout_groups. Same evaluator/chooser as the audited run
(quarter 0, raster quadrant chooser, symmetry-standardized ranks).

Checkpoints: integrated step 400, s200_control, previous_mixed, audited, kept.
Writes bq_kept_bank_eval/RESULTS.json and one CSV per checkpoint.

    python tools/eval_bq_kept_bank.py
"""
from collections import Counter, defaultdict
import csv
import argparse
import json
import random
import time

import numpy as np
import torch

import train_bq_audited_families as audited
import train_bq_kept_families as kept

edited = audited.edited
trial, original = edited.trial, edited.original
CORPUS = kept.CORPUS
OUT = edited.OUT.parent / 'bq_kept_bank_eval'


def bank_data(base, device, split='val', families=0, pool=None):
    """Bank = templates of `split` families (a seeded sample of `families` if > 0); pool filters cases."""
    templates = json.loads((CORPUS.parent / 's200_family_templates_v2/templates.json').read_text(encoding='utf8'))
    failed = set(json.loads((CORPUS.parent / 's200_family_templates_v2/ROUNDTRIP.json').read_text(encoding='utf8'))['summary']['failed'])
    val = sorted(n for n, t in templates.items() if t['family_split'] == split and n not in failed)
    if families:
        chosen = set(random.Random(5).sample(sorted({templates[n]['family_parent'] for n in val}), families))
        val = [n for n in val if templates[n]['family_parent'] in chosen]
    members = set(val)
    native = [trial.base.load_frame(str(CORPUS / f'templates/{n}_template.png')) for n in val]
    masks = torch.from_numpy(np.stack(native)[:, None]).to(device)
    targets = torch.tensor(np.stack([edited.inputs.variants.resize32_aspect(b) for b in native]), device=device)[:, None]
    with open(CORPUS / 'FILTER.tsv', encoding='utf8', newline='') as f:
        cases = [r for r in csv.DictReader(f, delimiter='\t') if r['status'] == 'kept' and r['split'] == split
                 and r['structure'] in members and (pool is None or pool(r))]
    start = len(base['rows'])
    rows = [{**r, 'structure': 'K:' + r['structure'], 'parent': 'K:' + r['parent'],
             'image_path': str((CORPUS / r['image_path']).resolve())} for r in cases]
    k_names = ['K:' + n for n in val]
    names = [*base['names'], *k_names]
    data = {**base, 'rows': [*base['rows'], *rows], 'names': names, 'name_index': {n: i for i, n in enumerate(names)},
            'parents': {**{n: n for n in base['names']}, **{'K:' + n: 'K:' + templates[n]['family_parent'] for n in val}},
            'templates': torch.cat((base['templates'], masks)), 'target_masks': torch.cat((base['target_masks'], targets)),
            'split': {'train': list(base['split']['train']), 'val': k_names}}
    bucket = defaultdict(list)
    for i in range(start, len(data['rows'])):
        r = data['rows'][i]
        bucket[r['structure'], int(r['resolution'])].append(i)
    probe = []
    for k, key in enumerate(sorted(bucket)):
        views = sorted(bucket[key], key=lambda i: (int(data['rows'][i]['sector']), i))
        probe.append(views[k % len(views)])
    return data, probe


def chooser(model, data, indices, device, force_positive_quarter=False):
    """force_positive_quarter: the true template is scored in its true quadrant (pose oracle for the positive)."""
    cache = edited.correction.validation_bank(data, edited.correction.build_raster_bank(data['target_masks']))
    rows = trial.evaluate(model, None, data, indices, device, choose=edited.audit.choose_angles(cache),
                          calibrate=edited.audit.old_rank, include_predictions=True, quarters=(0,),
                          force_positive_quarter=force_positive_quarter)
    groups = json.loads((original.s200.ROOT / 'pretrain_templates_symbolic_v1/GENERATION.json').read_text())['per_template']
    orders = {name: {'C4': 4, 'r180': 2, 'D2': 2}.get(groups.get(name[2:] if name.startswith('K:') else name, {}).get('group'), 1)
              for name in data['names']}
    return edited.audit.standardize(rows, orders)


def run_train():
    """Fit check: 80 training families (bank about the size of the validation bank).
    'seen' = cases of the training pool (train_labels_v1/CASES.tsv), 'unseen' = other kept views."""
    out = OUT.parent / 'bq_kept_bank_eval_train'
    out.mkdir(parents=True, exist_ok=False)
    begin = time.monotonic()
    device, base, _, model, _ = trial.prepare()
    with open(kept.LABELS / 'CASES.tsv', encoding='utf8', newline='') as f:
        seen = {r['image_path'] for r in csv.DictReader(f, delimiter='\t')}
    checkpoints = {'integrated_400': (original.OUT / 'BEST.pt', lambda c: c['model']),
                   's200_control': (edited.baseline.OUT / 'PROGRESS.pt', lambda c: c['arms']['random']['model']),
                   'audited': (audited.OUT / 'PROGRESS.pt', lambda c: c['model']),
                   'kept': (kept.OUT / 'PROGRESS.pt', lambda c: c['model'])}
    result = {}
    for probe_name, pool in (('seen', lambda r: r['image_path'] in seen), ('unseen', lambda r: r['image_path'] not in seen)):
        data, probe = bank_data(base, device, 'train', 80, pool)
        result[probe_name] = {'bank_templates': len(data['split']['val']), 'probe_cases': len(probe)}
        for name, (path, pick) in checkpoints.items():
            model.load_state_dict(pick(torch.load(path, map_location='cpu', weights_only=True)))
            rows = chooser(model, data, probe, device)
            edited.audit.save_csv(out / f'{probe_name.upper()}_{name.upper()}.csv', rows)
            result[probe_name][name] = edited.expanded_report(rows, data)
            print(json.dumps({probe_name: {name: result[probe_name][name]['all']}}), flush=True)
    result['elapsed_seconds'] = round(time.monotonic() - begin, 1)
    (out / 'RESULTS.json').write_text(json.dumps(result, indent=1) + '\n', encoding='utf8')


def run_rewarm():
    """Re-warmed arms vs start: kept val bank, train-family fit (seen/unseen), S200 original bank."""
    import train_bq_kept_rewarm as rewarm
    out = OUT.parent / 'bq_kept_bank_eval_rewarm'
    out.mkdir(parents=True, exist_ok=False)
    begin = time.monotonic()
    device, base, _, model, _ = trial.prepare()
    with open(kept.LABELS / 'CASES.tsv', encoding='utf8', newline='') as f:
        seen = {r['image_path'] for r in csv.DictReader(f, delimiter='\t')}
    checkpoints = {'integrated_400': (original.OUT / 'BEST.pt', lambda c: c['model']),
                   'kept_100': (kept.OUT / 'PROGRESS.pt', lambda c: c['model']),
                   'control_rewarm': (rewarm.OUTS['control'] / 'PROGRESS.pt', lambda c: c['model']),
                   'kept_rewarm': (rewarm.OUTS['kept'] / 'PROGRESS.pt', lambda c: c['model'])}
    banks = {'val': bank_data(base, device)}
    for probe_name, pool in (('train_seen', lambda r: r['image_path'] in seen), ('train_unseen', lambda r: r['image_path'] not in seen)):
        banks[probe_name] = bank_data(base, device, 'train', 80, pool)
    _, plain_probe = trial.split_probe(base)
    result, ranks = {k: {} for k in (*banks, 's200_original')}, {}
    for name, (path, pick) in checkpoints.items():
        model.load_state_dict(pick(torch.load(path, map_location='cpu', weights_only=True)))
        for bank, (data, probe) in banks.items():
            rows = chooser(model, data, probe, device)
            edited.audit.save_csv(out / f'{bank.upper()}_{name.upper()}.csv', rows)
            result[bank][name] = edited.expanded_report(rows, data)
            ranks[bank, name] = {r['index']: r['rank'] for r in rows}
            print(json.dumps({bank: {name: result[bank][name]['all']}}), flush=True)
        plain = edited.chooser(model, base, plain_probe, device, (0, 1, 2, 3))
        result['s200_original'][name] = edited.correction.report(plain)['all']
        print(json.dumps({'s200_original': {name: result['s200_original'][name]['top1']}}), flush=True)
    result['paired_kept_rewarm_vs_control_rewarm'] = {
        bank: {'kept_right_control_wrong': sum(ranks[bank, 'kept_rewarm'][i] == 1 and ranks[bank, 'control_rewarm'][i] != 1 for i in probe),
               'kept_wrong_control_right': sum(ranks[bank, 'kept_rewarm'][i] != 1 and ranks[bank, 'control_rewarm'][i] == 1 for i in probe)}
        for bank, (_, probe) in banks.items()}
    result['elapsed_seconds'] = round(time.monotonic() - begin, 1)
    (out / 'RESULTS.json').write_text(json.dumps(result, indent=1) + '\n', encoding='utf8')
    print(json.dumps(result['paired_kept_rewarm_vs_control_rewarm']), flush=True)


def run_kept16():
    """kept16 re-warm arm on the --rewarm banks; compared with the stored --rewarm CSVs (same probe indices).
    Also reports the val bank without 16 px cases whose region counts differ from the template."""
    import train_bq_kept_rewarm as rewarm
    from PIL import Image
    import s200_family_topology_filter as filt
    previous = OUT.parent / 'bq_kept_bank_eval_rewarm'
    out = OUT.parent / 'bq_kept_bank_eval_rewarm16'
    out.mkdir(parents=True, exist_ok=False)
    device, base, _, model, _ = trial.prepare()
    with open(kept.LABELS / 'CASES.tsv', encoding='utf8', newline='') as f:
        seen = {r['image_path'] for r in csv.DictReader(f, delimiter='\t')}
    banks = {'val': bank_data(base, device)}
    for probe_name, pool in (('train_seen', lambda r: r['image_path'] in seen), ('train_unseen', lambda r: r['image_path'] not in seen)):
        banks[probe_name] = bank_data(base, device, 'train', 80, pool)
    model.load_state_dict(torch.load(rewarm.OUTS['kept16'] / 'PROGRESS.pt', map_location='cpu', weights_only=True)['model'])
    names = ('integrated_400', 'kept_100', 'control_rewarm', 'kept_rewarm', 'kept16_rewarm')
    read = lambda p: np.asarray(Image.open(p).convert('L'))
    result = {}
    for bank, (data, probe) in banks.items():
        rows = chooser(model, data, probe, device)
        edited.audit.save_csv(out / f'{bank.upper()}_KEPT16_REWARM.csv', rows)
        ranks = {'kept16_rewarm': {r['index']: int(r['rank']) for r in rows}}
        for name in names[:-1]:
            with open(previous / f'{bank.upper()}_{name.upper()}.csv', encoding='utf8', newline='') as f:
                ranks[name] = {int(r['index']): int(r['rank']) for r in csv.DictReader(f)}
        if set(ranks['kept16_rewarm']) != set(ranks['control_rewarm']):
            raise ValueError(f'{bank}: probe differs from the stored --rewarm evaluation')
        subsets = {'all': probe}
        if bank == 'val':
            ok = [i for i in probe if int(data['rows'][i]['resolution']) != 16 or
                  filt.topology(read(data['rows'][i]['image_path']), 16) ==
                  filt.topology(read(CORPUS / f"templates/{data['rows'][i]['structure'][2:]}_template.png"), 32)]
            subsets['16px_consistent_only'] = ok
        result[bank] = {s: {'cases': len(ix), **{n: sum(ranks[n][i] == 1 for i in ix) for n in names},
                            'kept16_vs_control': [sum(ranks['kept16_rewarm'][i] == 1 and ranks['control_rewarm'][i] != 1 for i in ix),
                                                  sum(ranks['kept16_rewarm'][i] != 1 and ranks['control_rewarm'][i] == 1 for i in ix)],
                            'kept16_vs_kept': [sum(ranks['kept16_rewarm'][i] == 1 and ranks['kept_rewarm'][i] != 1 for i in ix),
                                               sum(ranks['kept16_rewarm'][i] != 1 and ranks['kept_rewarm'][i] == 1 for i in ix)]}
                        for s, ix in subsets.items()}
        result[bank]['kept16_by_resolution'] = edited.expanded_report(rows, data)['by_resolution']
        print(json.dumps({bank: {s: v for s, v in result[bank].items() if s != 'kept16_by_resolution'}}), flush=True)
    _, plain_probe = trial.split_probe(base)
    result['s200_original_kept16'] = edited.correction.report(edited.chooser(model, base, plain_probe, device, (0, 1, 2, 3)))['all']
    print(json.dumps({'s200_original_kept16': result['s200_original_kept16']['top1']}), flush=True)
    (out / 'RESULTS.json').write_text(json.dumps(result, indent=1) + '\n', encoding='utf8')


def run():
    p = argparse.ArgumentParser()
    p.add_argument('--train', action='store_true', help='fit check on training families')
    p.add_argument('--rewarm', action='store_true', help='re-warmed arms on all banks')
    p.add_argument('--kept16', action='store_true', help='kept16 re-warm arm vs stored --rewarm results')
    args = p.parse_args()
    if args.kept16:
        return run_kept16()
    if args.rewarm:
        return run_rewarm()
    if args.train:
        return run_train()
    OUT.mkdir(parents=True, exist_ok=False)
    begin = time.monotonic()
    device, base, _, model, source_step = trial.prepare()
    data, probe = bank_data(base, device)
    print(json.dumps({'bank_templates': len(data['split']['val']), 'probe_cases': len(probe),
                      'by_resolution': dict(Counter(data['rows'][i]['resolution'] for i in probe))}), flush=True)
    checkpoints = {'integrated_400': None,
                   's200_control': (edited.baseline.OUT / 'PROGRESS.pt', lambda c: c['arms']['random']['model']),
                   'previous_mixed': (edited.OUT / 'PROGRESS.pt', lambda c: c['model']),
                   'audited': (audited.OUT / 'PROGRESS.pt', lambda c: c['model']),
                   'kept': (kept.OUT / 'PROGRESS.pt', lambda c: c['model'])}
    reports, ranks = {}, {}
    for name, source in checkpoints.items():
        if source is not None:
            path, pick = source
            model.load_state_dict(pick(torch.load(path, map_location='cpu', weights_only=True)))
        rows = chooser(model, data, probe, device)
        edited.audit.save_csv(OUT / f'{name.upper()}.csv', rows)
        reports[name] = edited.expanded_report(rows, data)
        ranks[name] = {r['index']: r['rank'] for r in rows}
        print(json.dumps({name: reports[name]['all']}), flush=True)
    paired = {}
    for name in checkpoints:
        if name == 'kept':
            continue
        better = sum(ranks['kept'][i] == 1 and ranks[name][i] != 1 for i in probe)
        worse = sum(ranks['kept'][i] != 1 and ranks[name][i] == 1 for i in probe)
        paired[f'kept_vs_{name}'] = {'kept_right_other_wrong': better, 'kept_wrong_other_right': worse}
    result = {'bank_templates': len(data['split']['val']), 'probe_cases': len(probe), 'source_step': source_step,
              'reports': reports, 'paired': paired, 'elapsed_seconds': round(time.monotonic() - begin, 1)}
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=1) + '\n', encoding='utf8')
    print(json.dumps(paired), flush=True)


if __name__ == '__main__':
    run()
