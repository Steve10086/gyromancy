"""Train and cross-validate a verifier over frozen SkeletonMatcher assignments."""
import argparse
from collections import Counter
import itertools
import json
from pathlib import Path
import shutil

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import eval_skeleton_edge_ranking as ranking


OUTPUT = ranking.OUTPUT / 'learned_verifier'
SEED = 41
FOLDS = 5
TERMS = tuple(ranking.DEFAULT_THRESHOLDS)
THRESHOLDS = np.array(list(ranking.DEFAULT_THRESHOLDS.values()))


def prepare_replay(output, source):
    """Stage cached costs for the Java score and endpoint-score phases."""
    replay = output / 'replay'
    endpoint = Path('endpoint_variant')
    (replay / endpoint).mkdir(parents=True, exist_ok=True)
    data = ranking.load_json(source / 'DATA.json')
    probe_path = source / 'rejection_probe'
    probe = ranking.load_json(probe_path / 'DATA.json')
    assert data['banks']['s200'] == probe['banks']['s200']
    offset = len(data['cases'])
    cases = [dict(row, partition='broad') for row in data['cases']]
    cases.extend(dict(row, id=row['id'] + offset, partition='probe') for row in probe['cases'])
    shutil.copyfile(source / 'BANKS.tsv', replay / 'BANKS.tsv')
    (replay / 'DATA.json').write_text(json.dumps(dict(banks=data['banks'], cases=cases), indent=2), encoding='utf8')
    (replay / 'CASES.tsv').write_text(''.join(f'{r["id"]}\t{r["bank"]}\t{r["path"]}\n' for r in cases),
                                      encoding='utf8')
    for branch in (Path('.'), endpoint):
        with (replay / branch / 'COSTS.jsonl').open('w', encoding='utf8') as target:
            with (source / branch / 'COSTS.jsonl').open(encoding='utf8') as main:
                shutil.copyfileobj(main, target)
            for row in ranking.read_lines(probe_path / branch / 'COSTS.jsonl'):
                row['id'] += offset
                target.write(json.dumps(row, separators=(',', ':')) + '\n')
    print(f'Staged {len(cases)} inputs in {replay}', flush=True)


def describe(graph):
    edges = graph['edges']
    if not edges:
        return np.zeros((0, 9)), np.empty((0, 2)), np.empty((0, 2)), np.empty((0, 0))
    paths = [np.asarray(edge['path']) for edge in edges]
    endpoints = np.asarray([(edge['from'], edge['to']) for edge in edges])
    degrees = Counter(endpoints.ravel())
    pixels = np.concatenate(paths)
    scale = max(np.linalg.norm(np.ptp(pixels, axis=0)), 1.)
    origin = pixels.mean(axis=0)
    features, positions, directions = [], [], []
    for path, (a, b) in zip(paths, endpoints):
        steps = np.diff(path, axis=0)
        lengths = np.linalg.norm(steps, axis=1)
        directions_of_steps = steps[lengths > 1e-7] / lengths[lengths > 1e-7, None]
        turns = np.arccos(np.clip((directions_of_steps[1:] * directions_of_steps[:-1]).sum(1), -1, 1)) / np.pi
        center = (path.mean(axis=0) - origin) / scale
        chord = path[-1] - path[0]
        span = np.linalg.norm(chord)
        low_degree, high_degree = sorted((degrees[a], degrees[b]))
        features.append([lengths.sum() / scale, span / scale, span / max(lengths.sum(), 1e-7),
                         turns.mean() if turns.size else 0., turns.max(initial=0.),
                         low_degree / 4, high_degree / 4, np.linalg.norm(center), float(a == b)])
        positions.append(center)
        directions.append(chord / max(span, 1e-7))
    adjacency = (endpoints[:, None, :, None] == endpoints[None, :, None, :]).any(axis=(2, 3))
    np.fill_diagonal(adjacency, False)
    return np.asarray(features), np.asarray(positions), np.asarray(directions), adjacency


def aligned_graph(a, b, ti, qi, cost, assignment):
    pairs = [(ti[i], qi[j], cost[i][j]) for i, j in enumerate(assignment)
             if i < len(ti) and j < len(qi)]
    matched_a = {i for i, _, _ in pairs}
    matched_b = {j for _, j, _ in pairs}
    pairs.extend((i, -1, 0.) for i in range(len(a[0])) if i not in matched_a)
    pairs.extend((-1, j, 0.) for j in range(len(b[0])) if j not in matched_b)
    if not pairs:
        return np.zeros((1, 38), dtype=np.float32), np.zeros((2, 1, 1), dtype=np.float32)
    left, right, costs = np.asarray(pairs).T
    present_a, present_b = left >= 0, right >= 0
    left, right = left.astype(int), right.astype(int)

    def expand(graph, index, present):
        traits, position, direction, adjacency = graph
        size = len(present)
        values, distances, parallel = np.zeros((size, 9)), np.zeros((size, size)), np.zeros((size, size))
        links = np.zeros((size, size))
        index = index[present]
        valid = np.ix_(present, present)
        values[present] = traits[index]
        links[valid] = adjacency[np.ix_(index, index)]
        distances[valid] = np.linalg.norm(position[index, None] - position[None, index], axis=-1)
        parallel[valid] = np.abs(direction[index] @ direction[index].T)
        return values, links, distances, parallel

    av, aa, ad, ap = expand(a, left, present_a)
    bv, ba, bd, bp = expand(b, right, present_b)
    both = present_a & present_b
    comparable = both[:, None] & both[None, :]
    np.fill_diagonal(comparable, False)
    denom = comparable.sum(1).clip(min=1)
    distance_diff = np.abs(ad - bd) * comparable
    parallel_diff = np.abs(ap - bp) * comparable
    extra = np.column_stack([present_a, present_b, np.isin(left, ti), np.isin(right, qi), costs,
                             aa.sum(1) / 4, ba.sum(1) / 4, np.abs(aa - ba).sum(1) / 4,
                             distance_diff.sum(1) / denom, distance_diff.max(1),
                             parallel_diff.sum(1) / denom])
    result = np.column_stack([av, bv, np.abs(av - bv) * both[:, None], extra])
    return result.astype(np.float32), np.stack([aa, ba]).astype(np.float32)


def load_candidates(replay, source):
    cases = ranking.load_json(replay / 'DATA.json')['cases']
    templates = ranking.load_json(replay / 'DATA.json')['banks']
    probe_offset = sum(case['partition'] == 'broad' for case in cases)
    rows = [[] for _ in cases]
    for branch in (Path('.'), Path('endpoint_variant')):
        graphs = {(r['bank'], r['name']): describe(r['graph'])
                  for r in ranking.read_lines(source / 'TEMPLATE_GRAPHS.jsonl')}
        original_runs = [source, source / 'rejection_probe']
        files = [replay / branch / 'RANKINGS.jsonl', replay / branch / 'COSTS.jsonl']
        frozen = itertools.chain.from_iterable(ranking.read_lines(p / branch / 'RANKINGS.jsonl') for p in original_runs)
        input_graphs = itertools.chain.from_iterable(ranking.read_lines(p / branch / 'CANDIDATE_GRAPHS.jsonl')
                                                     for p in original_runs)
        for scored, costs, reference, input_row in zip(*(ranking.read_lines(f) for f in files), frozen, input_graphs,
                                                       strict=True):
            case = cases[scored['id']]
            assert scored['id'] == costs['id'] == case['id']
            local_id = case['id'] - (probe_offset if case['partition'] == 'probe' else 0)
            assert reference['id'] == input_row['id'] == local_id
            cand = scored['candidates']
            if not cand:
                assert not (costs['pairs'] or reference['candidates'] or input_row['candidates'])
                continue
            b = describe(input_row['graph'])
            for score, cost, old, graph in zip(cand, costs['pairs'], reference['candidates'], input_row['candidates'],
                                                strict=True):
                name = score['name']
                assert name == cost['name'] == old['name'] == graph['name']
                evidence = score['learned']
                assignment = evidence['assignment']
                frozen_evidence = old['learned']
                assert {k: v for k, v in evidence.items() if k != 'assignment'} == frozen_evidence
                a = graphs[case['bank'], name]
                ti, qi = graph['template'], graph['input']
                features, relations = aligned_graph(a, b, ti, qi, cost['learned'], assignment)
                scores = evidence['score']
                terms = [scores[key] for key in TERMS]
                info = np.array([*terms, scores['combined'], evidence['templateCoverage'], evidence['inputCoverage'],
                                 min(len(ti), 20) / 20, min(len(qi), 20) / 20, branch != Path('.')], dtype=np.float32)
                assert evidence['accepted'] == (min(np.asarray(terms) - THRESHOLDS) >= 0)
                rows[case['id']].append(dict(name=name, parent=templates[case['bank']][name]['parent'],
                                             features=features, links=relations, info=info,
                                             baseline_score=float(np.float32(scores['combined'])),
                                             baseline_margin=min(np.asarray(terms) - THRESHOLDS),
                                             baseline_accept=evidence['accepted']))
    for case, candidates in zip(cases, rows, strict=True):
        assert len({c['name'] for c in candidates}) == len(candidates)
        case['candidates'] = candidates
    return cases


class Verifier(nn.Module):
    def __init__(self, graph):
        super().__init__()
        self.use_graph = graph
        if graph:
            self.edge = nn.Sequential(nn.Linear(38, 32), nn.GELU())
            self.update = nn.Sequential(nn.Linear(96, 32), nn.LayerNorm(32), nn.GELU())
        self.score = nn.Sequential(nn.Linear(75 if graph else 11, 48), nn.LayerNorm(48), nn.GELU(),
                                   nn.Linear(48, 24), nn.GELU(), nn.Linear(24, 1))

    def forward(self, info, edges, links, mask):
        if self.use_graph:
            state = self.edge(edges)
            neighbours = torch.matmul(links, state[:, None])
            neighbours = neighbours / links.sum(-1, keepdim=True).clamp_min(1)
            state = state + self.update(torch.cat((state, neighbours[:, 0], neighbours[:, 1]), -1))
            maximum = state.masked_fill(~mask[..., None], -torch.inf).amax(1)
            average = (state * mask[..., None]).sum(1) / mask.sum(1, keepdim=True)
            info = torch.cat((info, maximum, average), -1)
        return self.score(info).squeeze(-1)


def pack(cases, device, excluded=()):
    candidates = [[c for c in row['candidates'] if c['parent'] not in excluded] for row in cases]
    flat = [c for group in candidates for c in group]
    if not flat:
        return None
    max_edges = max(len(c['features']) for c in flat)
    features = np.zeros((len(flat), max_edges, 38), dtype=np.float32)
    links = np.zeros((len(flat), 2, max_edges, max_edges), dtype=np.float32)
    mask = np.zeros((len(flat), max_edges), dtype=bool)
    for i, candidate in enumerate(flat):
        n = len(candidate['features'])
        features[i, :n] = candidate['features']
        links[i, :, :n, :n] = candidate['links']
        mask[i, :n] = True
    case_ix, choice_ix, labels = [], [], []
    for i, (row, group) in enumerate(zip(cases, candidates, strict=True)):
        case_ix.extend([i] * len(group))
        choice_ix.extend(range(1, len(group) + 1))
        labels.append(next((j for j, c in enumerate(group, 1) if c['name'] == row['truth']), 0))
    array = np.stack([c['info'] for c in flat])
    inputs = [torch.from_numpy(x).to(device) for x in (array, features, links, mask)]
    positions = tuple(torch.tensor(x, device=device) for x in (case_ix, choice_ix))
    return inputs, positions, torch.tensor(labels, device=device), [len(g) for g in candidates]


def train(training, excluded, device, *, graph, seed):
    rng = np.random.default_rng(seed)
    torch.manual_seed(seed)
    model = Verifier(graph).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=.002, weight_decay=.005)
    for epoch in range(20):
        rates = []
        for indices in np.array_split(rng.permutation(len(training)), (len(training) + 95) // 96):
            batch = [training[i] for i in indices]
            packed = pack(batch, device, excluded)
            if packed is None:
                continue
            inputs, positions, labels, sizes = packed
            evidence = model(*inputs)
            logits = evidence.new_full((len(batch), 1 + max(sizes)), -torch.inf)
            logits[:, 0] = 0.
            logits[positions] = evidence
            weights = evidence.new_tensor([3. if row['truth'] is None else 1. for row in batch])
            loss = (F.cross_entropy(logits, labels, reduction='none') * weights).sum() / weights.sum()
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()
            rates.append(loss.detach())
        if epoch in (0, 9, 19):
            print(f'  epoch {epoch + 1:2}: {torch.stack(rates).mean().item():.4f}', flush=True)
    return model.eval()


@torch.inference_mode()
def predict(model, cases, device):
    for i in range(0, len(cases), 96):
        batch = cases[i:i + 96]
        packed = pack(batch, device)
        if packed is None:
            yield from ([[]] * len(batch))
            continue
        inputs, _, _, sizes = packed
        yield from (part.tolist() for part in model(*inputs).cpu().split(sizes))


def threshold(margins, target):
    eligible = sorted((m for m in margins if m is not None), reverse=True)
    if not eligible:
        return 0. if not target else None
    if target <= 0:
        return float(np.nextafter(eligible[0], np.inf))
    if target >= len(eligible):
        return eligible[-1]
    low, high = eligible[target], eligible[target - 1]
    return (low + high) / 2


def take(candidates, scores, cutoff):
    eligible = [(c['baseline_score'] if scores is None else s, i, c['name'])
                for i, (c, s) in enumerate(zip(candidates, scores if scores is not None else
                                              [c['baseline_margin'] for c in candidates], strict=True)) if s >= cutoff]
    return max(eligible, key=lambda r: (r[0], -r[1]))[-1] if eligible else None


def apply_matched_rate(rows, method, budget):
    unknown = [r for r in rows if r['truth'] is None]
    def margin(row):
        return max(row['scores'][method], default=None)

    cutoff = threshold([margin(r) for r in unknown], budget)
    for row in rows:
        if method == 'fixed':
            passed = [(s, c) for s, c, m in zip(row['fixed_rank'], row['names'], row['scores'][method], strict=True)
                      if m >= cutoff]
            winner = max(passed, key=lambda x: x[0])[1] if passed else None
        else:
            best = margin(row)
            winner = row['names'][row['scores'][method].index(best)] if best is not None and best >= cutoff else None
        row['matched'][method] = winner
    return cutoff


def report(rows, key):
    subsets = {'s200': [r for r in rows if r['partition'] == 'broad' and r['bank'] == 's200'],
               'family': [r for r in rows if r['partition'] == 'broad' and r['bank'] == 'family'],
               'paired_valid': [r for r in rows if r['partition'] == 'probe' and r['truth'] is not None],
               'edited': [r for r in rows if r['truth'] is None]}
    out = {}
    for name, cases in subsets.items():
        table = {}
        for arm in ('baseline', 'fixed', 'aggregate', 'graph'):
            preds = [r['baseline'] if arm == 'baseline' else r[key][arm] for r in cases]
            table[arm] = dict(correct=sum(p is not None and p == r['truth'] for p, r in zip(preds, cases)),
                              none=preds.count(None), wrong=sum(p is not None and p != r['truth']
                                                              for p, r in zip(preds, cases)))
        out[name] = dict(cases=len(cases), available=sum(r['truth'] in r['names'] for r in cases), methods=table)
    return out


def run(output, source):
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    torch.set_num_threads(2)
    cases = load_candidates(output / 'replay', source)
    parents = sorted({r['parent'] for r in cases})
    buckets = [set(names) for names in np.array_split(np.random.default_rng(SEED).permutation(parents), FOLDS)]
    results, folds = [], []
    for fold, test_families in enumerate(buckets):
        cal_families = buckets[(fold + 1) % FOLDS]
        held = test_families | cal_families
        training = [r for r in cases if r['parent'] not in held and r['candidates'] and
                    not (r['partition'] == 'probe' and r['truth'] is not None)]
        cal = [r for r in cases if r['parent'] in cal_families and r['truth'] is None]
        test = [r for r in cases if r['parent'] in test_families]
        budget = sum(take(row['candidates'], None, 0.) is not None for row in cal)
        fixed_cutoff = threshold([max((c['baseline_margin'] for c in r['candidates']), default=None) for r in cal],
                                 budget)
        cutoffs = dict(fixed=fixed_cutoff)
        predictions = {}
        for arm in ('aggregate', 'graph'):
            print(f'fold {fold + 1}/{FOLDS} {arm} | train {len(training)} | test {len(test)}', flush=True)
            model = train(training, held, device, graph=arm == 'graph', seed=SEED + fold)
            cutoffs[arm] = threshold([max(scores, default=None) for scores in predict(model, cal, device)], budget)
            predictions[arm] = list(predict(model, test, device))
            torch.save(model.state_dict(), output / f'fold{fold + 1}_{arm}.pt')
        for i, row in enumerate(test):
            candidates = row['candidates']
            scores = dict(fixed=[float(c['baseline_margin']) for c in candidates],
                          aggregate=predictions['aggregate'][i], graph=predictions['graph'][i])
            baseline = take(candidates, None, 0.)
            decisions = {arm: take(candidates, None if arm == 'fixed' else values, cutoffs[arm])
                         for arm, values in scores.items()}
            shifted = {arm: [s - cutoffs[arm] for s in values] for arm, values in scores.items()}
            results.append(dict(id=row['id'], parent=row['parent'], partition=row['partition'],
                                bank=row['bank'], truth=row['truth'], resolution=row['resolution'], fold=fold + 1,
                                baseline=baseline, calibrated=decisions, matched={}, scores=shifted,
                                names=[c['name'] for c in candidates], fixed_rank=[c['baseline_score'] for c in candidates]))
        folds.append(dict(test=sorted(test_families), calibration=sorted(cal_families), train_queries=len(training),
                          cal_edited=len(cal), cal_baseline_accepted=budget, cutoffs=cutoffs))

    assert len(results) == len(cases) == len({r['id'] for r in results})
    results.sort(key=lambda r: r['id'])
    false_accepts = sum(r['truth'] is None and r['baseline'] is not None for r in results)
    diagnostic = {arm: apply_matched_rate(results, arm, false_accepts) for arm in ('fixed', 'aggregate', 'graph')}
    summary = dict(folds=folds, device=str(device), calibrated=report(results, 'calibrated'),
                   equal_edited_false_accepts_oracle=dict(offsets=diagnostic, **report(results, 'matched')))
    (output / 'RESULTS.json').write_text(json.dumps(summary, indent=2), encoding='utf8')
    with (output / 'PREDICTIONS.jsonl').open('w', encoding='utf8') as target:
        for row in results:
            target.write(json.dumps(row, separators=(',', ':')) + '\n')
    print(json.dumps({k: v for k, v in summary.items() if k != 'folds'}, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=OUTPUT)
    parser.add_argument('--source', type=Path, default=ranking.OUTPUT)
    parser.add_argument('--prepare', action='store_true', help='stage inputs for the Java ranking replay')
    args = parser.parse_args()
    action = prepare_replay if args.prepare else run
    action(args.out, args.source)
