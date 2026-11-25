#!/usr/bin/env python3
"""Preserve visible S200 family edits directly in the projected template masks."""

from collections import Counter, defaultdict
import json
import time

import numpy as np
import torch

import s200_edit_warp_targets as targets
import train_bq_verified_kept_views as views


reference, kept, edited = views.reference, views.kept, views.edited
trial, original, replay = views.trial, views.original, targets.replay
OUT = views.OUT.parent / 'bq_verified_edit_warp_120'
WEIGHT = .65


def collect_holdout(atlas, bank, indices, device):
    family = defaultdict(list)
    for full in bank['split']['val']:
        name = full[2:]
        family[atlas.templates[name]['family_parent']].append(name)
    jobs = defaultdict(list)
    for i in indices:
        raw = bank['rows'][i]
        name, parent, side = raw['structure'][2:], raw['parent'][2:], int(raw['resolution'])
        if any(other != name and atlas.pair(name, other) is not None for other in family[parent]):
            row = {**raw, 'structure': name, 'parent': parent, 'index': i}
            jobs[name, side, int(raw['group'])].append(row)
    replay.init(atlas.templates, jobs, family)
    local, stats, canonical = {}, Counter(), {}
    for key, _ in jobs.items():
        rows, _ = replay.job(key)
        for row, observed in rows:
            name = row['structure']
            if name not in canonical:
                template = bank['name_index']['K:' + name]
                points = torch.from_numpy(replay.target_labels(atlas.templates[name])).to(device)
                canonical[name] = original.template_label_frame(bank['templates'][template:template + 1], points[None])[0].cpu().numpy()
            if len(canonical[name]) != len(observed):
                continue
            mask = trial.base.load_frame(row['image_path'])
            for rival in sorted(filter(None, row['visible_family_negatives'].split(','))):
                atlas_pair = atlas.pair(name, rival)
                if atlas_pair is None:
                    continue
                contrast = targets.local_target(atlas_pair, canonical[name], observed, mask)
                if contrast is not None:
                    local[row['index']] = (rival, contrast)
                    stats.update(contrast[-1])
                    break
    return local, stats


@torch.inference_mode()
def local_report(model, data, records, device):
    model.eval()
    all_rows = []
    items = [(i, [data['name_index'][data['rows'][i]['structure']], data['name_index']['K:' + n]])
             for i, (n, _) in records.items()]
    for part in original.main.post.frozen.grouped_batches(data, items, 12):
        query = original.previous.batch_queries(data, part, device)
        ids = torch.tensor([ids for _, ids in part], device=device)
        used, restore = torch.unique(ids, return_inverse=True)
        templates = tuple(t[restore] for t in model.template_state(data['target_masks'][used].float()))
        _, coarse, residual = model.compare(model.encode_query(query), templates, 1.)
        for j, (index, _) in enumerate(part):
            xy, expected, _, count, _ = records[index][1]
            points = torch.from_numpy(xy).to(device)[None]
            pred = targets.project(data['target_masks'][ids[j:j + 1]].float(), coarse[j:j + 1], residual[j:j + 1], points)[0]
            observed = pred.cpu().numpy()
            error = np.abs(observed - expected)
            delta = observed[0, :count] - observed[1, :count]
            sign = expected[0, :count] - expected[1, :count]
            all_rows.append((float(error[:, :count].mean()), float(error[:, count:].mean()),
                             float((delta * sign).mean()), float((delta * sign > .25).mean()), count))
    a = np.array(all_rows)
    return {'cases': len(a), 'edit_mae': float(a[:, 0].mean()), 'anchor_mae': float(a[:, 1].mean()),
            'signed_edit_contrast': float(a[:, 2].mean()), 'preserved_edit_fraction': float(a[:, 3].mean()),
            'edit_points': int(a[:, 4].sum())}


def rank_report(model, bank, indices, device, contrasts=None):
    if contrasts is None:
        return reference.evaluation.chooser(model, bank, indices, device)
    return edited.chooser(model, bank, indices, device, (0,), contrasts=contrasts)


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    begin = time.monotonic()
    old = json.loads((views.OUT / 'RESULTS.json').read_text(encoding='utf8'))
    archive = json.loads((views.LABELS / 'SUMMARY.json').read_text(encoding='utf8'))
    device, base, audit, model, _ = trial.prepare()
    combined, labels, _, _ = edited.catalogue(base, audit, device)
    data, start = kept.extend(combined, labels, device, reference.verified, labels_dir=views.LABELS)
    boundary = len(data['rows']) - archive['new_views']
    original_sampler = kept.KeptSampler(base, data, start, stop=boundary)
    sampler = views.MoreViews(original_sampler, data, start, boundary)
    source = torch.load(reference.SOURCE, map_location='cpu', weights_only=True)
    used = set()
    for k in range(reference.STEPS):
        items, _ = sampler.next(source['step'] + k)
        used.update(i for i, _ in items if i >= start)
    atlas = targets.EditAtlas()
    supervision = targets.OutputSupervision(atlas, data, labels, start, trial.base.load_frame, used)
    print(json.dumps({'kept_views_with_edit_labels': len(supervision.records), 'kept_views_seen': len(used),
                      'edit_operations_in_labels': dict(supervision.stats)}), flush=True)
    if len(supervision.records) < 400 or len(supervision.stats) < 3:
        raise ValueError('Too few visible edits to run the controlled experiment')
    exposure = Counter()

    def objective(part, coarse, residual):
        for index, ids in part:
            available = supervision.records.get(index, {})
            used = next((available[i] for i in ids[1:] if i in available), None)
            if used is not None:
                exposure['cases'] += 1
                exposure.update(used[-1])
        return WEIGHT * supervision.loss(part, coarse, residual)

    model.load_state_dict(source['model'])
    optimizer = edited.baseline.new_optimizer(model)
    optimizer.load_state_dict(source['optimizer'])
    training, _ = reference.train('edit_warp', model, optimizer, labels, data, sampler, device,
                                  source['step'], None, output=OUT, geometry_auxiliary=objective)
    if training['exposure'] != old['training']['exposure']:
        raise ValueError('Training batches differ from the no-auxiliary control')

    cohorts = reference.probes(base, device)
    bank, indices = cohorts['validation']
    labels_heldout, operations_heldout = collect_holdout(atlas, bank, indices, device)
    if not labels_heldout:
        raise ValueError('No local edit supervision was recovered on held-out families')
    contrasts = {'edit_margin': {i: ['K:' + record[0]] for i, record in labels_heldout.items()}}
    local = {}
    for name, checkpoint in [('control', views.OUT / 'MORE_VIEWS.pt'), ('edit_warp', OUT / 'EDIT_WARP.pt')]:
        model.load_state_dict(torch.load(checkpoint, map_location='cpu', weights_only=True)['model'])
        local[name] = local_report(model, bank, labels_heldout, device)
        comparison = rank_report(model, bank, indices, device, contrasts=contrasts)
        values = [r['edit_margin'] for r in comparison if r['edit_margin'] is not None]
        local[name]['positive_beats_edited_neighbor'] = sum(value > 0 for value in values)
        local[name]['median_score_margin'] = float(np.median(values))
        print(json.dumps({'local': name, **local[name]}), flush=True)
        if name == 'edit_warp':
            validation = comparison
        elif edited.expanded_report(comparison, bank) != old['evaluation']['validation']['more_views']:
            raise ValueError('The previous validation scores changed')

    result = {}
    for group, (bank, indices) in cohorts.items():
        observed = validation if group == 'validation' else rank_report(model, bank, indices, device)
        control = [{**r, 'index': int(r['index']), 'rank': int(r['rank'])}
                   for r in views.read_table(views.OUT / f'{group.upper()}_MORE_VIEWS.csv', ',')]
        edited.audit.save_csv(OUT / f'{group.upper()}_EDIT_WARP.csv', observed)
        row = {'control': old['evaluation'][group]['more_views'], 'edit_warp': edited.expanded_report(observed, bank),
               'paired': reference.paired(control, observed, bank)}
        result[group] = row
        print(json.dumps({'group': group, 'control': row['control']['all'], 'edit_warp': row['edit_warp']['all']}), flush=True)
    (OUT / 'RESULTS.json').write_text(json.dumps({'protocol': {**old['protocol'], 'local_weight': WEIGHT},
                                               'training': training, 'local_supervision_exposure': dict(exposure),
                                               'heldout_edit_operations': dict(operations_heldout), 'local': local,
                                               'evaluation': result, 'seconds': round(time.monotonic() - begin, 1)},
                                              indent=2), encoding='utf8')


if __name__ == '__main__':
    run()
