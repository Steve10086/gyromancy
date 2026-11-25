#!/usr/bin/env python3
"""Test explicit junction correspondence on the existing frozen BQ shortlist."""

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
import json
import time

import networkx as nx
import numpy as np
from scipy.optimize import linear_sum_assignment
from scipy.spatial.distance import cdist
import torch

import eval_bq_stroke_graph_rerank as prior


OUT = prior.OUT.parent / 'bq_junction_assignment'
WEIGHTS = (0., 2., 4., 8., 16., 32.)


@dataclass
class Skeleton:
    summary: tuple
    roles: np.ndarray
    neighbors: np.ndarray
    edges: np.ndarray
    hops: np.ndarray
    layout: np.ndarray


def describe(mask, side):
    skeleton = prior.skeleton
    graph = skeleton.prune(skeleton.collapse(skeleton.pixel_graph(mask)), max(1.5, side / 20))
    nodes = sorted(graph)
    count = len(nodes)
    order = {v: i for i, v in enumerate(nodes)}
    edge = nx.to_numpy_array(graph, nodelist=nodes, weight=None).clip(0, 2) / 2
    bridge = {frozenset(e) for e in nx.bridges(graph)}
    cycles = Counter()
    for a, b in graph.edges():
        if frozenset((a, b)) not in bridge:
            cycles.update((a, b))
    roles = np.asarray([(min(graph.degree(n), 5), min(cycles[n], 4)) for n in nodes], np.float32).reshape(-1, 2)
    neighbors = np.zeros((count, 6), dtype=np.float32)
    for i, node in enumerate(nodes):
        for v in graph[node]:
            neighbors[i, int(roles[order[v], 0])] += graph.number_of_edges(node, v)
    neighbors /= np.maximum(neighbors.sum(-1, keepdims=True), 1.)
    hops = np.ones((count, count), np.float32)
    for node, dist in nx.all_pairs_shortest_path_length(graph, cutoff=5):
        for other, value in dist.items():
            hops[order[node], order[other]] = value / 6.
    positions = np.asarray(nodes, np.float32).reshape(-1, 2)
    layout = cdist(positions, positions).astype(np.float32)
    if count:
        layout /= max(1., float(layout.max()))
    return Skeleton(prior.describe_graph(graph), roles, neighbors, edge, hops, layout)


def correspondence(query, candidate):
    a, b = len(query.roles), len(candidate.roles)
    if min(a, b) == 0:
        return 0.
    diff = np.abs(query.roles[:, None] - candidate.roles)
    neighbor = .5 * cdist(query.neighbors, candidate.neighbors, metric='cityblock')
    unary = .54 * (diff[:, :, 0] / 3).clip(0, 1) + .23 * (diff[:, :, 1] / 2).clip(0, 1) + .23 * neighbor
    unmatched = .65 * abs(a - b) / max(a, b)

    def neighbor_error(r, c):
        hops = np.abs(query.hops[:, None, r] - candidate.hops[None, :, c])
        edges = np.abs(query.edges[:, None, r] - candidate.edges[None, :, c])
        layout = (np.abs(query.layout[:, None, r] - candidate.layout[None, :, c]) / .4).clip(0, 1)
        return (.50 * hops + .40 * edges + .10 * layout).mean(-1)

    r, c = linear_sum_assignment(unary)
    best = 1.
    for _ in range(4):
        relation = neighbor_error(r, c)
        best = min(best, float((.55 * unary[r, c] + .45 * relation[r, c]).mean()) + unmatched)
        next_r, next_c = linear_sum_assignment(.55 * unary + .45 * relation)
        if np.array_equal(c, next_c) and np.array_equal(r, next_r):
            break
        r, c = next_r, next_c
    return float(1 - best)


class Bank:
    def __init__(self):
        self.source = prior.topology.TopologyBank()

    @lru_cache(maxsize=None)
    def graphs(self, name, side):
        paths, record = self.source.geometry(name)
        images = (prior.topology.family_corpus.draw(paths, record, a, side, w)[0]
                  for a in prior.ANGLES for w in prior.WIDTHS)
        return [describe(image < 128, side) for image in images]

    def compare(self, query, name, side):
        variants = self.graphs(name, side)
        scores = np.array([prior.similarity(query.summary, candidate.summary) for candidate in variants])
        # Check explicit correspondences on the four most promising native renders.
        order = np.argsort(-scores[:, 1], kind='stable')[:4]
        pair_scores = sorted(correspondence(query, variants[i]) for i in order)
        return np.sort(scores, axis=0)[-2:, 1].mean(), float(np.mean(pair_scores[-2:]))


def evidence(data, rows, bank):
    enriched = []
    for j, row in enumerate(rows, 1):
        image = data['corpus'] / data['rows'][row['index']]['image_path']
        side = row['side']
        query = describe(prior.trial.base.load_frame(str(image)).astype(bool), side)
        scores = np.asarray([bank.compare(query, template, side) for template in row['candidates']])
        enriched.append({**row, 'histogram': scores[:, 0].tolist(), 'assignment': scores[:, 1].tolist()})
        if j % 160 == 0 or j == len(rows):
            print(json.dumps({'assigned': j, 'cases': len(rows), 'cached_render_sets': bank.graphs.cache_info().currsize}), flush=True)
    return enriched


def summarize(rows, histogram_weight, assignment_weight):
    stats = Counter()
    by_side = {side: Counter() for side in (16, 24, 32, 48)}
    for row in rows:
        truth, names = row['structure'], row['candidates']
        total = np.asarray(row['scores']) + histogram_weight * np.asarray(row['histogram']) + assignment_weight * np.asarray(row['assignment'])
        original, winner = names[0], names[np.argmax(total)]
        same = original != truth and prior.canonical_topology(original) == prior.canonical_topology(truth) and prior.canonical_topology(truth)[0] == 1
        kept = truth in names
        old_wrong = kept and original != truth
        counts = {'cases': 1, 'truth_in_top8': int(kept), 'top1': int(winner == truth), 'original_top1': int(original == truth),
                  'retrieval_errors': int(not kept), 'ranking_errors': int(kept and winner != truth),
                  'fixed': int(original != truth and winner == truth), 'regressed': int(original == truth and winner != truth),
                  'same_signature_error_cases': int(same), 'same_signature_rescued': int(same and winner == truth),
                  'pair_evidence_prefers_truth': int(old_wrong and row['assignment'][names.index(truth)] > row['assignment'][0] + 1e-6)}
        stats.update(counts)
        by_side[row['side']].update(counts)
    return {'all': dict(stats), 'by_resolution': {k: dict(v) for k, v in by_side.items()}}


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    start = time.monotonic()
    device, base, _, model, _ = prior.trial.prepare()
    model.load_state_dict(torch.load(prior.local.SOURCE, map_location='cpu', weights_only=True)['model'])
    cohorts = prior.reference.probes(base, device)
    bank = Bank()
    development, dev = cohorts['other_train_groups']
    rows = evidence(development, prior.base_shortlists(model, development, dev, device), bank)
    calibration = {f'{a:g},{b:g}': summarize(rows, a, b)['all']['top1']
                   for a in (0., 4., 8.) for b in WEIGHTS}
    standalone = max(WEIGHTS, key=lambda b: calibration[f'0,{b:g}'])
    best = max(calibration, key=calibration.get)
    blend = tuple(map(float, best.split(',')))
    configurations = {'original': (0., 0.), 'histogram': (8., 0.), 'assignment': (0., standalone), 'blend': blend}
    print(json.dumps({'calibration_top1': calibration, 'configurations': configurations}), flush=True)

    val, indices = cohorts['validation']
    active = {n for n in val['split']['val'] if prior.canonical_topology(n)[0] == 1}
    connected = {**val, 'split': {**val['split'], 'val': sorted(active)}}
    connected_idx = [i for i in indices if val['rows'][i]['structure'] in active]
    connected_rows = prior.base_shortlists(model, connected, connected_idx, device)
    root = prior.views.OUT.parent / 'bq_kept_verified_review'
    factor = json.loads((root / 'FACTORS.json').read_text(encoding='utf8'))
    length = {**val, 'rows': list(val['rows'])}
    for i in factor['matched_ranks']['full']:
        image = root.parent / 'bq_kept_factor_diag' / 'cases' / 'length' / 'true' / f'{i}.png'
        length['rows'].append(dict(val['rows'][int(i)], image_path=str(image.resolve())))
    evaluation = {}
    for name, data, shortcuts in [('connected', connected, connected_rows),
                                  ('heldout', val, prior.existing_rows(val, 'heldout')),
                                  ('length_only', length, prior.existing_rows(length, 'length_only'))]:
        rows = evidence(data, shortcuts, bank)
        evaluation[name] = {key: summarize(rows, *weights) for key, weights in configurations.items()}
        (OUT / f'{name.upper()}_ROWS.json').write_text(json.dumps(rows, indent=2), encoding='utf8')
        print(json.dumps({'cohort': name, 'results': {key: value['all'] for key, value in evaluation[name].items()}}), flush=True)
    if evaluation['connected']['histogram']['all']['top1'] != 266 or evaluation['heldout']['histogram']['all']['top1'] != 346:
        raise ValueError('Historical graph histogram baselines did not reproduce')
    (OUT / 'RESULTS.json').write_text(json.dumps({'configurations': configurations, 'calibration': calibration,
                                               'evaluation': evaluation, 'seconds': round(time.monotonic() - start, 1)},
                                              indent=2), encoding='utf8')


if __name__ == '__main__':
    run()
