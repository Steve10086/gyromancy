#!/usr/bin/env python3
"""Evaluate a bounded topology penalty without changing the BQ projection or scorer."""

from collections import Counter
from functools import lru_cache
import json
import time

import numpy as np
from scipy.ndimage import generate_binary_structure, label
import torch

import s200_family_corpus as family_corpus
import s200_family_topology_filter as topology_filter
import topo_bq_sync_pretrain_corpus_symbolic as symbolic
import train_bq_verified_kept_views as views
from topo_vector_template import template_to_structure


reference, edited, trial = views.reference, views.edited, views.trial
OUT = views.OUT / 'soft_topology_rerank'
ANGLES = tuple(range(0, 90, 10))
WIDTHS = (1., 1.5, 2., 2.5, 3.)
STRENGTHS = (0., .25, .5, 1., 2., 4., 8.)
SHORTLIST = 32


def observations(mask, resolution):
    """Count ink regions and cavities, allowing an ambiguous tiny region either way."""
    ink, ink_count = label(mask, structure=generate_binary_structure(2, 2))
    background, _ = label(~np.pad(mask, 1), structure=generate_binary_structure(2, 1))
    areas = np.bincount(background.ravel())[2:]
    minimum = max(2, round(2 * (resolution / 32) ** 2))
    holes = int((areas >= minimum).sum())
    confident_holes = int((areas >= minimum + 1).sum())
    plausible_holes = int((areas >= minimum - 1).sum())
    strong_ink = int((np.bincount(ink.ravel())[1:] > 1).sum())
    plausible = {(c, h) for c in range(strong_ink, ink_count + 1)
                 for h in range(confident_holes, plausible_holes + 1)}
    return (int(ink_count), holes), plausible


class TopologyBank:
    """Cache candidate signatures from native renders, independent of the evaluated input."""

    def __init__(self):
        self.templates = json.loads((family_corpus.TEMPLATES / 'templates.json').read_text(encoding='utf8'))
        symbolic.sync.init_worker()
        symbolic.sync.STATE['old_data'].update(symbolic.load_templates())
        self.signatures = {}

    @lru_cache(maxsize=None)
    def geometry(self, name):
        if name.startswith('K:'):
            template = self.templates[name[2:]]
            return template_to_structure(template).paths, template
        return symbolic.sync.load_structure(name)[2], None

    def possible(self, name, side):
        key = name, side
        if key not in self.signatures:
            paths, template = self.geometry(name)
            if template is None:
                images = (symbolic.sync.raster.render(paths, a, side, w)[0] for a in ANGLES for w in WIDTHS)
            else:
                images = (family_corpus.draw(paths, template, a, side, w)[0] for a in ANGLES for w in WIDTHS)
            self.signatures[key] = {topology_filter.topology(img, side) for img in images}
        return self.signatures[key]


def penalty(plausible, possible, native_resolution):
    if not plausible.isdisjoint(possible):
        return 0.
    # One-cell features are much less stable at 16 px. Borderline cavities further downweight the vote.
    resolution_weight = .5 if native_resolution == 16 else 1.
    confidence = 1. if len(plausible) == 1 else .5
    return resolution_weight * confidence


def rerank(scores, penalties, strength):
    """Choose inside the existing shortlist. The fallback at zero weight is the original winner."""
    return int(np.argmax(scores - strength * penalties))


def evaluate(model, data, indices, device, *, quarters=(0,)):
    correction, audit = edited.correction, edited.audit
    cache = correction.validation_bank(data, correction.build_raster_bank(data['target_masks']))
    return trial.evaluate(model, None, data, indices, device, choose=audit.choose_angles(cache),
                          calibrate=audit.old_rank, quarters=quarters, shortlist=SHORTLIST)


def attach_penalties(topology, data, rows):
    @lru_cache(maxsize=None)
    def get_query(index):
        row = data['rows'][index]
        path = str(data['corpus'] / row['image_path'])
        mask = trial.base.load_frame(path).astype(bool)
        side = int(row['resolution'])
        observed, alternatives = observations(mask, side)
        if 'case_topology' in row and tuple(map(int, row['case_topology'].split('/'))) != observed:
            raise ValueError(f'Observed topology differs from the stored input at {index}')
        return side, observed, alternatives

    result = []
    for row in rows:
        side, observed, alternatives = get_query(row['index'])
        names, scores = zip(*row['shortlist'])
        possible = [topology.possible(name, side) for name in names]
        penalties = [penalty(alternatives, signatures, side) for signatures in possible]
        true_signatures = topology.possible(row['structure'], side)
        result.append({'index': row['index'], 'structure': row['structure'], 'rotation': row['rotation'], 'side': side,
                       'observed': observed, 'alternatives': sorted(alternatives), 'candidates': names, 'scores': scores,
                       'penalties': penalties, 'exact_unsupported': [not observed in s for s in possible],
                       'truth_unsupported': alternatives.isdisjoint(true_signatures)})
    return result


def summarize(rows, weight, parent=None):
    counts = Counter()
    for row in rows:
        scores = np.asarray(row['scores'])
        penalty_values = np.asarray(row['penalties'])
        labels = row['candidates']
        a = labels[0]
        b = labels[rerank(scores, penalty_values, weight)]
        c = next((n for n, blocked in zip(labels, row['exact_unsupported']) if not blocked), a)
        truth = row['structure']
        counts.update({'cases': 1, 'baseline_top1': int(a == truth), 'reranked_top1': int(b == truth),
                       'exact_filter_top1': int(c == truth), 'changed_winner': int(a != b),
                       'newly_correct': int(b == truth and a != truth), 'newly_wrong': int(a == truth and b != truth),
                       'positive_penalized': int(row['truth_unsupported']), 'truth_retrieved': int(truth in labels)})
        if parent is not None:
            counts['baseline_family_mistakes'] += a != truth and parent[a] == parent[truth]
            counts['reranked_family_mistakes'] += b != truth and parent[b] == parent[truth]
    return dict(counts)


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    start = time.monotonic()
    device, base, _, model, _ = trial.prepare()
    model.load_state_dict(torch.load(views.OUT / 'MORE_VIEWS.pt', map_location='cpu', weights_only=True)['model'])
    topology = TopologyBank()
    cohorts = reference.probes(base, device)
    bank, validation_indices = cohorts['validation']
    development, development_indices = cohorts['other_train_groups']
    native_dev, native_test = trial.split_probe(base)

    conditions = {'kept_dev': (development, development_indices, (0,)), 's200_dev': (base, native_dev, (0,)),
                  'kept_heldout': (bank, validation_indices, (0,)), 's200_original': (base, native_test, (0, 1, 2, 3))}
    factor = json.loads((OUT.parents[1] / 'bq_kept_verified_review' / 'FACTORS.json').read_text(encoding='utf8'))
    length_bank = {**bank, 'rows': list(bank['rows'])}
    perturbed = []
    for key in factor['matched_ranks']['full']:
        perturbed.append(len(length_bank['rows']))
        frame = OUT.parents[1] / 'bq_kept_factor_diag' / 'cases' / 'length' / 'true' / f'{key}.png'
        length_bank['rows'].append(dict(bank['rows'][int(key)], image_path=str(frame.resolve())))
    conditions['kept_length_only'] = length_bank, perturbed, (0,)

    records = {}
    for name, (data, indices, quarters) in conditions.items():
        records[name] = attach_penalties(topology, data, evaluate(model, data, indices, device, quarters=quarters))
        print(json.dumps({'collected': name, 'cases': len(records[name]), 'cached_candidate_sizes': len(topology.signatures)}), flush=True)

    if summarize(records['kept_heldout'], 0.)['baseline_top1'] != 291:
        raise ValueError('The strict kept cohort does not reproduce the stored baseline')
    development_names = ('kept_dev', 's200_dev')
    calibration = {weight: {name: summarize(records[name], weight) for name in development_names} for weight in STRENGTHS}
    chosen = max(STRENGTHS, key=lambda weight: sum(r['reranked_top1'] / r['cases'] for r in calibration[weight].values()))
    evaluations = {}
    for name, rows in records.items():
        parent = conditions[name][0].get('parents')
        evaluations[name] = {'all': summarize(rows, chosen, parent), 'by_resolution': {
            str(side): summarize([r for r in rows if r['side'] == side], chosen, parent)
            for side in (16, 24, 32, 48)}}
        print(json.dumps({'split': name, 'selected_penalty': chosen, 'metrics': evaluations[name]['all']}), flush=True)
    result = {'protocol': {'checkpoint': str(views.OUT / 'MORE_VIEWS.pt'), 'angles': ANGLES, 'widths': WIDTHS,
                           'shortlist': SHORTLIST, 'selected_penalty': chosen,
                           'calibration': 'mean of kept_dev and s200_dev Top-1'},
              'calibration': calibration, 'evaluation': evaluations, 'seconds': round(time.monotonic() - start, 1)}
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    (OUT / 'CANDIDATE_SIGNATURES.json').write_text(json.dumps({f'{name}|{side}': sorted(values)
        for (name, side), values in topology.signatures.items()}, indent=2), encoding='utf8')


if __name__ == '__main__':
    run()
