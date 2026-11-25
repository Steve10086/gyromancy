#!/usr/bin/env python3
"""Compare the frozen S200 scorer with full and similarity-only alignment."""

from collections import Counter, defaultdict
import csv
import json

import torch
from torch.nn import functional as F

import audit_bq_quadrant_errors as audit


trial = audit.trial
original = trial.original
OUT = audit.OUT


def similarity_view(state, templates, coarse, residual, *, output_size=None):
    """Fit one similarity to the composed map and resample the original payload."""
    payload = templates[2]
    b, n = coarse.shape[:2]
    anchors = trial.base.unit_grid(8, 8, b * n, coarse.device)
    mapped = original.compose(coarse.flatten(0, 1), residual.flatten(0, 1), anchors)
    pose = original.previous.partial.similarity_projection(anchors, mapped)
    height, width = output_size or state[0][0].shape[-2:]
    grid = trial.base.unit_grid(height, width, b * n, coarse.device)
    a, c, tx, ty = pose[:, None, None, :].unbind(-1)
    x, y = grid.unbind(-1)
    dx, dy = x - tx, y - ty
    scale_square = (a.square() + c.square()).clamp_min(1e-6)
    inverse = torch.stack(((a * dx + c * dy) / scale_square, (a * dy - c * dx) / scale_square), -1)
    projected = F.grid_sample(payload.flatten(0, 1).float(), inverse, align_corners=False)
    return projected.unflatten(0, (b, n)), torch.zeros_like(residual)


class SimilarityOnly(original.Integrated):
    def compare(self, state, templates, scale, coarse_only=False):
        _, coarse, residual = super().compare(state, templates, scale, coarse_only)
        projected, no_residual = similarity_view(state, templates, coarse, residual)
        return projected, coarse, no_residual


@torch.inference_mode()
def pair_metrics(model, data, rows, chooser, bank, names, device):
    positions = {name: i for i, name in enumerate(names)}
    examples = defaultdict(list)
    for row in rows:
        if int(row['rank']) != 1:
            examples[row['structure'], row['prediction']].append(row)
    pairs = sorted(examples, key=lambda pair: len(examples[pair]), reverse=True)[:12]
    results = []
    for actual, mistaken in pairs:
        rows = examples[actual, mistaken]
        for row in rows:
            index = int(row['index'])
            query = trial.base.get_query(data, index, device).rot90(-int(row['rotation']) // 90, (-2, -1)).contiguous()
            state = model.encode_query(query)
            phases, _ = chooser(query, state)
            targets = [positions[actual], positions[mistaken]]
            cache = [level[targets] for level in bank]
            views = trial.select_view(cache, phases[:, targets], 1)
            full, coarse, residual = model.compare(state, views, 1.)
            rigid, _ = similarity_view(state, views, coarse, residual)
            values = {}
            for name, projected in (('similarity', rigid), ('liquid', full)):
                dice = original.rec.reconstruction_scores(projected[0, :, :1], query.expand(2, -1, -1, -1))[0]
                values.update({f'{name}_positive_dice': float(dice[0]), f'{name}_negative_dice': float(dice[1])})
            results.append({'index': index, 'structure': actual, 'prediction': mistaken,
                            'rotation': int(row['rotation']), 'quarter_correct': row['quarter_correct'], **values})
    summary = []
    for actual, mistaken in pairs:
        group = [r for r in results if (r['structure'], r['prediction']) == (actual, mistaken)]
        margin = lambda r, mode: r[f'{mode}_positive_dice'] - r[f'{mode}_negative_dice']
        summary.append({'structure': actual, 'prediction': mistaken, 'cases': len(group),
                        'similarity_dice_margin': sum(margin(r, 'similarity') for r in group) / len(group),
                        'liquid_dice_margin': sum(margin(r, 'liquid') for r in group) / len(group),
                        'liquid_reduces_dice_margin': sum(margin(r, 'liquid') < margin(r, 'similarity') for r in group)})
    return results, summary


def run():
    device, data, provenance, model, step = trial.prepare()
    _, probe = trial.split_probe(data)
    orders = trial.original.Labels(data, provenance, device).orders.tolist()
    labels = dict(zip(data['names'], orders))
    names = sorted(data['split']['val'])
    masks = data['target_masks'][[data['name_index'][name] for name in names]]
    bank = trial.bank_views(model, masks)
    raster = audit.correction.validation_bank(data, audit.correction.build_raster_bank(data['target_masks']))
    choose = audit.choose_angles(raster)
    with (OUT / 'BASELINE_PREDICTIONS.csv').open(newline='', encoding='utf-8') as f:
        full = list(csv.DictReader(f))
    pairs, pair_summary = pair_metrics(model, data, full, choose, bank, names, device)
    audit.save_csv(OUT / 'WARP_CONFUSION_DICE.csv', pairs)
    print(json.dumps({'pair_summary': pair_summary}), flush=True)

    limited = SimilarityOnly().to(device)
    limited.load_state_dict(model.state_dict())
    rows = trial.evaluate(limited, None, data, probe, device, choose=choose, calibrate=audit.old_rank,
                          include_predictions=True)
    rows = audit.standardize(rows, labels)
    baseline = {(int(r['index']), int(r['rotation'])): r for r in full}
    switches = Counter()
    for row in rows:
        reference = baseline[row['index'], row['rotation']]
        if row['positive_phase'] != int(reference['positive_phase']):
            raise ValueError('Quarter selection changed between warp ablations')
        old_ok, new_ok = int(reference['rank']) == 1, row['rank'] == 1
        if old_ok != new_ok:
            switches['recovered' if new_ok else 'regressed'] += 1
    result = {'protocol': 'same fixed S200 probe, quadrant choices, feature and ranking weights',
              'manifest_sha256': provenance['manifest_sha256'], 'checkpoint_step': step,
              'full_top1': sum(int(r['rank']) == 1 for r in full), 'similarity': audit.correction.report(rows),
              'switches': dict(switches), 'most_confused_pairs': pair_summary}
    audit.save_csv(OUT / 'SIMILARITY_PREDICTIONS.csv', rows)
    (OUT / 'WARP_EFFECT.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'most_confused_pairs'}), flush=True)


if __name__ == '__main__':
    run()
