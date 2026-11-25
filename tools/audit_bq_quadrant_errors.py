#!/usr/bin/env python3
"""Audit S200 confusion and test whether interior strokes improve selection."""

import argparse
from collections import Counter, defaultdict
import csv
import json

import numpy as np
from PIL import Image, ImageDraw, ImageOps
import torch
from torch.nn import functional as F

import train_bq_integrated_quadrant_correction as correction


trial = correction.trial
OUT = correction.OUT / 'error_audit'
OLD_WEIGHT = 64


def radial_window(device):
    axis = (torch.arange(correction.SIDE, device=device) + .5) * (2. / correction.SIDE) - 1
    return torch.exp(-5. * (axis[:, None].square() + axis[None, :].square())).flatten()


def interior(tokens, window):
    near, broad = (tokens.unflatten(-1, (2, len(window))) * window).unbind(-2)
    return torch.cat((.8 * F.normalize(near, dim=-1), .6 * F.normalize(broad, dim=-1)), -1)


def angles(query, cache, interior_cache=None, window=None):
    tokens = correction.descriptor(correction.normalized_raster(query.float()))
    whole = correction.descriptor_scores(tokens, cache)
    inside = None if interior_cache is None else correction.descriptor_scores(interior(tokens, window), interior_cache)
    return whole, inside


def orientation_score(whole, inside, interior_gain, contrast_gain):
    blend = whole + interior_gain * inside
    curve = blend.unflatten(-1, (4, correction.PER_QUARTER))
    contrast = curve - curve.mean(-2, keepdim=True)
    return (curve + contrast_gain * contrast).flatten(-2)


def phase_gains(data, dev, bank, inner, window, orders, device):
    configs = [(a, b) for a in (0., .25, .5, 1.) for b in (0., .25, .75)]
    counts = dict.fromkeys(configs, 0)
    items = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in dev]
    with torch.inference_mode():
        for part in trial.main.post.frozen.grouped_batches(data, items, 32):
            query = trial.original.previous.batch_queries(data, part, device)
            names = torch.tensor([t[0] for _, t in part], device=device)
            whole, inside = angles(query, bank[names, None], inner[names, None], window)
            allowed = trial.equivalent(torch.zeros_like(names), orders[names])
            for params in configs:
                choices = correction.raster_vote(orientation_score(whole, inside, *params))
                counts[params] += int(allowed.gather(1, choices).sum())
    return max(counts, key=counts.get), [{'interior': a, 'contrast': b, 'correct': count}
                                        for (a, b), count in counts.items()]


def choose_angles(cache, inner=None, window=None, gains=(0., 0.)):
    def choose(query, _):
        whole, inside = angles(query, cache, inner, window)
        curves = whole if inside is None else orientation_score(whole, inside, *gains)
        evidence = whole.amax(-1)
        if inside is not None:
            evidence = (evidence, inside.amax(-1))
        return correction.raster_vote(curves), evidence

    return choose


def old_rank(logits, whole):
    return {'calibrated_rank': logits + OLD_WEIGHT * whole}


def standardize(rows, orders):
    for row in rows:
        row['rank'] = row.pop('calibrated_rank')
        row['prediction'] = row.pop('calibrated_rank_template')
    return correction.annotate(rows, orders)


def detail(rows, oracle):
    by_template = defaultdict(Counter)
    directions = defaultdict(Counter)
    for row in rows:
        name = row['structure']
        c = by_template[name]
        oracle_good = oracle.get((row['index'], row['rotation'])) == 1
        c['cases'] += 1
        c['oracle_errors'] += not oracle_good
        if row['rank'] == 1:
            continue
        c['errors'] += 1
        c['wrong_phase'] += not row['quarter_correct']
        c['outside_top3'] += row['rank'] > 3
        directions[name][row['prediction']] += 1
    return [{'template': name, 'cases': c['cases'], 'errors': c['errors'], 'wrong_phase': c['wrong_phase'],
             'oracle_errors': c['oracle_errors'], 'outside_top3': c['outside_top3'],
             'mistaken_for': dict(directions[name].most_common())}
            for name, c in sorted(by_template.items(), key=lambda item: -item[1]['errors'])]


def contact_sheet(data, rows, details, device):
    width, panel_height = 760, 143
    image = Image.new('RGB', (width, 45 + panel_height * 10), '#f1f4f8')
    draw = ImageDraw.Draw(image)
    draw.text((19, 15), 'S200: most frequently missed validation templates', fill='#132335')
    for i, item in enumerate(details[:10]):
        actual = item['template']
        guessed, count = next(iter(item['mistaken_for'].items()))
        examples = [r for r in rows if r['structure'] == actual and r['prediction'] == guessed]
        row = min(examples, key=lambda r: (r['quarter_correct'] != (item['wrong_phase'] * 2 <= item['errors']), r['rank']))
        q = trial.base.get_query(data, row['index'], device)[0, 0].rot90(-row['rotation'] // 90)
        match = data['target_masks'][data['name_index'][guessed], 0]
        truth = data['target_masks'][data['name_index'][actual], 0]
        y = 45 + i * panel_height
        draw.rectangle((11, y, width - 11, y + panel_height - 7), fill='#ffffff')
        draw.text((22, y + 16), f"{actual}: {item['errors']}/{item['cases']} wrong", fill='#132335')
        draw.text((22, y + 42), f"{item['wrong_phase']} errors had the wrong quadrant", fill='#385167')
        draw.text((22, y + 61), f'Confused with {guessed}: {count} times', fill='#385167')
        phase = row['positive_phase'] * 90
        draw.text((22, y + 80), f"Example angle {row['true_angle']:.1f} deg; selected sector {phase} deg", fill='#385167')
        for x, label, view in zip((362, 498, 634), ('Input', actual, guessed), (q, truth, match)):
            patch = Image.fromarray((view.float().clamp(0, 1) * 255).to(torch.uint8).cpu().numpy())
            patch = ImageOps.contain(ImageOps.invert(patch), (93, 93), Image.Resampling.NEAREST)
            image.paste(patch, (x + (93 - patch.width) // 2, y + 11 + (93 - patch.height) // 2))
            draw.text((x, y + 111), label, fill='#132335')
    image.save(OUT / 'MOST_CONFUSED.png')


def save_csv(path, rows):
    trial.main.transfer.trial.probe.write_csv(path, rows)


def run_audit():
    OUT.mkdir(parents=True, exist_ok=True)
    device, data, audit, model, _ = trial.prepare()
    _, probe = trial.split_probe(data)
    orders = trial.original.Labels(data, audit, device).orders.tolist()
    labels = dict(zip(data['names'], orders))
    cache = correction.validation_bank(data, correction.build_raster_bank(data['target_masks']))
    rows = trial.evaluate(model, None, data, probe, device, choose=choose_angles(cache), calibrate=old_rank,
                          include_predictions=True)
    standardize(rows, labels)
    with (trial.OUT / 'ORACLE_ORIGINAL.csv').open(newline='', encoding='utf-8') as f:
        oracle = {(int(r['index']), int(r['rotation'])): int(r['rank']) for r in csv.DictReader(f)}
    with (correction.OUT / 'CALIBRATED.csv').open(newline='', encoding='utf-8') as f:
        recorded = {(int(r['index']), int(r['rotation'])): int(r['rank']) for r in csv.DictReader(f)}
    if {(r['index'], r['rotation']): r['rank'] for r in rows} != recorded:
        raise ValueError('Audit replay did not reproduce the calibrated baseline')
    save_csv(OUT / 'BASELINE_PREDICTIONS.csv', rows)
    details = detail(rows, oracle)
    contact_sheet(data, rows, details, device)
    (OUT / 'CONFUSION.json').write_text(json.dumps(details, indent=2), encoding='utf-8')
    print(json.dumps({'most_confused': details[:10]}), flush=True)


def choose_fresh(data, reserved):
    rng = np.random.default_rng(trial.SEED + 164)
    return [int(i) for name in sorted(data['split']['val'])
            for i in rng.choice([j for j in data['groups'][name] if j not in reserved], 8, replace=False)]


def run_positive_oracle():
    device, data, _, model, _ = trial.prepare()
    _, probe = trial.split_probe(data)
    cache = correction.validation_bank(data, correction.build_raster_bank(data['target_masks']))
    with (OUT / 'BASELINE_PREDICTIONS.csv').open(newline='', encoding='utf-8') as f:
        baseline = {(int(r['index']), int(r['rotation'])): r for r in csv.DictReader(f)}
    affected = {j for (j, _), r in baseline.items() if r['quarter_correct'] == 'False'}
    indices = [j for j in probe if j in affected]
    rows = trial.evaluate(model, None, data, indices, device, choose=choose_angles(cache), calibrate=old_rank,
                          force_positive_quarter=True)
    counterfactual = [r for r in rows if baseline[r['index'], r['rotation']]['quarter_correct'] == 'False']
    results = Counter()
    by_template = defaultdict(Counter)
    for row in counterfactual:
        previous = baseline[row['index'], row['rotation']]['rank'] == '1'
        repaired = row['calibrated_rank'] == 1
        tag = 'recovered' if repaired else 'still_wrong'
        if previous:
            tag = 'still_correct' if repaired else 'regressed'
        results[tag] += 1
        by_template[row['structure']][tag] += 1
    n = sum(r['rank'] == '1' for r in baseline.values())
    result = {'cases': len(baseline), 'changed_quadrant': len(counterfactual), 'original_correct': n,
              'correct_with_true_template_quarter': n + results['recovered'] - results['regressed'],
              'outcomes': dict(results), 'by_template': by_template}
    (OUT / 'POSITIVE_ORACLE.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key != 'by_template'}), flush=True)


def run_interior():
    OUT.mkdir(parents=True, exist_ok=True)
    device, data, audit, model, _ = trial.prepare()
    dev, probe = trial.split_probe(data)
    fresh = choose_fresh(data, set(dev) | set(probe))
    orders = trial.original.Labels(data, audit, device).orders
    labels = dict(zip(data['names'], orders.tolist()))
    bank = correction.build_raster_bank(data['target_masks'])
    window = radial_window(device)
    inner = interior(bank, window)
    gains, phase_trials = phase_gains(data, dev, bank, inner, window, orders, device)
    print(json.dumps({'phase_trials': phase_trials, 'selected': gains}), flush=True)
    cache = correction.validation_bank(data, bank)
    inner_cache = correction.validation_bank(data, inner)
    chooser = choose_angles(cache, inner_cache, window, gains)
    weights = [(a, b) for a in (64, 48, 96, 128, 192) for b in (0, 8, 16, 32)]

    def evaluate_weights(logits, evidence):
        whole, inside = evidence
        return {f'weight_{a}_{b}': logits + a * whole + b * inside for a, b in weights}

    dev_rows = trial.evaluate(model, None, data, dev, device, choose=chooser, calibrate=evaluate_weights)
    counts = [{'whole': a, 'interior': b, 'top1': sum(r[f'weight_{a}_{b}'] == 1 for r in dev_rows)}
              for a, b in weights]
    best = max(counts, key=lambda row: row['top1'])
    print(json.dumps({'rank_trials': counts, 'selected': best}), flush=True)

    def calibrated(logits, evidence):
        whole, inside = evidence
        return {'calibrated_rank': logits + best['whole'] * whole + best['interior'] * inside}

    result = {'phase_gains': {'interior': gains[0], 'contrast': gains[1]}, 'phase_trials': phase_trials,
              'rank_weights': best, 'rank_trials': counts, 'manifest_sha256': audit['manifest_sha256']}
    for name, indices in (('probe', probe), ('fresh', fresh)):
        rows = trial.evaluate(model, None, data, indices, device, choose=chooser,
                              calibrate=calibrated, include_predictions=True)
        standardize(rows, labels)
        save_csv(OUT / f'INTERIOR_{name.upper()}.csv', rows)
        result[name] = {'interior': correction.report(rows)}
        if name == 'fresh':
            old = trial.evaluate(model, None, data, indices, device, choose=choose_angles(cache),
                                 calibrate=old_rank, include_predictions=True)
            result[name]['baseline'] = correction.report(standardize(old, labels))
            save_csv(OUT / 'BASELINE_FRESH.csv', old)
    (OUT / 'INTERIOR_TEST.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({key: {option: v['all'] for option, v in result[key].items()} for key in ('probe', 'fresh')}),
          flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    modes = {'audit': run_audit, 'interior': run_interior, 'positive-oracle': run_positive_oracle}
    parser.add_argument('mode', choices=modes)
    modes[parser.parse_args().mode]()
