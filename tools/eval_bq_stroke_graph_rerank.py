#!/usr/bin/env python3
"""Compare stroke relations in native masks, independently of BQ's warped pixels."""

from collections import Counter
from functools import lru_cache
import json
import math
import time

import networkx as nx
import numpy as np
import torch

import eval_bq_soft_topology_rerank as topology
import s200_glyph_topology as skeleton
import train_bq_local_candidate_reranker as local


views, trial, reference = local.views, local.trial, local.reference
OUT = local.OUT.parent / 'bq_stroke_graph_rerank'
ANGLES, WIDTHS = (0, 30, 60), (1., 2., 3.)
WEIGHTS = (0., 1., 2., 4., 8., 16.)


def graph_signature(mask, side):
    graph = skeleton.prune(skeleton.collapse(skeleton.pixel_graph(mask)), max(1.5, side / 20))
    return describe_graph(graph)


def describe_graph(graph):
    bridges = {frozenset(edge) for edge in nx.bridges(graph)}
    cycle_degree = Counter()
    for a, b in graph.edges():
        if frozenset((a, b)) not in bridges:
            cycle_degree.update((a, b))
    roles = {i: (min(graph.degree(i), 4), min(cycle_degree[i], 3)) for i in graph}
    relations, turns = Counter(), Counter()
    nodes = Counter(roles.values())
    for a, b in graph.edges():
        relations[('edge', *sorted((roles[a], roles[b])), frozenset((a, b)) in bridges)] += 1.
    for start, distances in nx.all_pairs_shortest_path_length(graph, cutoff=5):
        for end, hops in distances.items():
            if start < end and hops > 1:
                relations[('path', min(hops, 5), *sorted((roles[start], roles[end])))] += 1. / hops
    for origin, role in roles.items():
        neighbors = [n for n in graph[origin] if n != origin]
        if len(neighbors) < 3:
            continue
        angles = sorted(math.atan2(n[0] - origin[0], n[1] - origin[1]) for n in neighbors)
        wrap = [*angles[1:], angles[0] + 2 * math.pi]
        for a, b in zip(angles, wrap):
            x = (b - a) * (12 / (2 * math.pi))
            k = int(x)
            turns[role, k] += 1 - (x - k)
            turns[role, k + 1] += x - k
    return nodes, relations, turns


def agreement(a, b):
    norm = max(sum(a.values()), sum(b.values()))
    return sum((a & b).values()) / norm if norm else 1.


def similarity(query, template):
    nodes, relations, turns = (agreement(a, b) for a, b in zip(query, template))
    # Junction angles carry evidence when both graphs contain a junction with three distinct neighbors.
    score = .8 * relations + .2 * turns if query[2] and template[2] else relations
    return nodes, score


class GraphBank:
    def __init__(self):
        self.source = topology.TopologyBank()

    @lru_cache(maxsize=None)
    def signatures(self, name, side):
        paths, record = self.source.geometry(name)
        if record is None:
            images = (topology.symbolic.sync.raster.render(paths, a, side, w)[0] for a in ANGLES for w in WIDTHS)
        else:
            images = (topology.family_corpus.draw(paths, record, a, side, w)[0] for a in ANGLES for w in WIDTHS)
        return [graph_signature(image < 128, side) for image in images]

    def compare(self, query, name, side):
        scores = np.asarray([similarity(query, candidate) for candidate in self.signatures(name, side)])
        return np.sort(scores, axis=0)[-2:].mean(axis=0)


def add_evidence(data, rows, bank, *, progress=True):
    n = len(rows)
    result = []

    @lru_cache(maxsize=None)
    def query_signature(index, side, rotation):
        image = str(data['corpus'] / data['rows'][index]['image_path'])
        mask = trial.base.load_frame(image).astype(bool)
        return graph_signature(np.rot90(mask, -(rotation // 90)), side)

    for offset, row in enumerate(rows, 1):
        index, side = row['index'], row['side']
        query = query_signature(index, side, row.get('rotation', 0))
        evidence = np.asarray([bank.compare(query, name, side) for name in row['candidates']])
        result.append({**row, 'nodes': evidence[:, 0].tolist(), 'relations': evidence[:, 1].tolist()})
        if progress and (offset % 160 == 0 or offset == n):
            print(json.dumps({'signatures_checked': offset, 'cases': n,
                              'candidate_resolution_pairs': bank.signatures.cache_info().currsize}), flush=True)
    return result


@lru_cache(maxsize=None)
def canonical_topology(name):
    path = views.kept.CORPUS / 'templates' / f'{name[2:]}_template.png'
    return topology.observations(trial.base.load_frame(str(path)).astype(bool), 32)[0]


def summarize(rows, key, weight, parent, get_topology=canonical_topology):
    result = Counter()
    for row in rows:
        names, truth = row['candidates'], row['structure']
        original = names[0]
        alternative = names[int(np.argmax(np.asarray(row['scores']) + weight * np.asarray(row[key])))]
        equal_connected = original != truth and get_topology(truth) == get_topology(original) and get_topology(truth)[0] == 1
        truth_available = truth in names
        pair_valid = bool(truth_available and original != truth)
        result.update({'cases': 1, 'truth_in_top8': int(truth_available), 'original_top1': int(original == truth),
                       'reranked_top1': int(alternative == truth), 'rescued': int(original != truth and alternative == truth),
                       'regressed': int(original == truth and alternative != truth),
                       'same_family_errors': int(alternative != truth and parent[truth] == parent[alternative]),
                       'equal_connected_error_cases': int(equal_connected),
                       'equal_connected_rescued': int(equal_connected and alternative == truth),
                       'wrong_with_truth_in_top8': int(pair_valid),
                       'evidence_prefers_truth': int(pair_valid and row[key][names.index(truth)] > row[key][0] + 1e-6)})
    return dict(result)


def existing_rows(data, name):
    rows = json.loads((local.OUT / f'{name.upper()}_ROWS.json').read_text(encoding='utf8'))
    for row in rows:
        item = data['rows'][row['index']]
        if row['structure'] != item['structure'] or row['side'] != int(item['resolution']):
            raise ValueError('Stored shortlist no longer matches the data')
    return rows


def base_shortlists(model, data, indices, device, *, quarters=(0,)):
    return [{'index': r['index'], 'structure': r['structure'], 'rotation': r['rotation'],
             'side': int(data['rows'][r['index']]['resolution']),
             'candidates': [n for n, _ in r['shortlist'][:8]], 'scores': [s for _, s in r['shortlist'][:8]]}
            for r in topology.evaluate(model, data, indices, device, quarters=quarters)]


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    begin = time.monotonic()
    device, base, _, model, _ = trial.prepare()
    model.load_state_dict(torch.load(local.SOURCE, map_location='cpu', weights_only=True)['model'])
    cohorts = reference.probes(base, device)
    dev, indices = cohorts['other_train_groups']
    dev_rows = base_shortlists(model, dev, indices, device)
    bank = GraphBank()
    evidence = add_evidence(dev, dev_rows, bank)
    keys = ('nodes', 'relations')
    calibration = {key: {w: summarize(evidence, key, w, dev['parents']) for w in WEIGHTS} for key in keys}
    weights = {key: max(WEIGHTS, key=lambda w: calibration[key][w]['reranked_top1']) for key in keys}
    print(json.dumps({'selected_weights': weights, 'development_top1': {
        key: {w: r['reranked_top1'] for w, r in calibration[key].items()} for key in keys}}), flush=True)

    heldout, _ = cohorts['validation']
    perturbed = {**heldout, 'rows': list(heldout['rows'])}
    factor_root = views.OUT.parent / 'bq_kept_verified_review'
    cases = json.loads((factor_root / 'FACTORS.json').read_text(encoding='utf8'))['matched_ranks']['full']
    for i in cases:
        image = factor_root.parent / 'bq_kept_factor_diag' / 'cases' / 'length' / 'true' / f'{i}.png'
        perturbed['rows'].append(dict(heldout['rows'][int(i)], image_path=str(image.resolve())))
    report = {}
    for name, data in [('heldout', heldout), ('length_only', perturbed)]:
        rows = add_evidence(data, existing_rows(data, name), bank)
        bank_parents = data['parents']
        report[name] = {key: {'all': summarize(rows, key, weights[key], bank_parents),
                              'by_resolution': {str(side): summarize([r for r in rows if r['side'] == side], key,
                                                                     weights[key], bank_parents)
                                                for side in (16, 24, 32, 48)},
                              'fixed_weight_4': summarize(rows, key, 4., bank_parents)} for key in keys}
        (OUT / f'{name.upper()}_ROWS.json').write_text(json.dumps(rows, indent=2), encoding='utf8')
        print(json.dumps({'cohort': name, 'metrics': {key: report[name][key]['all'] for key in keys}}), flush=True)
    stats = {'protocol': {'angles': ANGLES, 'widths': WIDTHS, 'weights': weights, 'checkpoint': str(local.SOURCE)},
             'calibration': calibration, 'evaluation': report, 'seconds': round(time.monotonic() - begin, 1)}
    (OUT / 'RESULTS.json').write_text(json.dumps(stats, indent=2), encoding='utf8')


if __name__ == '__main__':
    run()
