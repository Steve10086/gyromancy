"""Evaluate learned short branches with the frozen edge cost and graph verifier."""
import argparse
from collections import defaultdict
import itertools
import json
from pathlib import Path
import shutil

import numpy as np
import torch

import eval_skeleton_edge_ranking as ranking
import train_skeleton_edits as edits
import train_skeleton_match_verifier as verifier
from train_skeleton_short_branches import OUT as DETECTOR, ShortBranchDetector


OUT = DETECTOR / 'template_ranking'
OLD = verifier.OUTPUT
ARMS = ('previous', 'replace', 'alternative')


def prepare(output):
    output.mkdir(parents=True, exist_ok=True)
    for name in ('BANKS.tsv', 'CASES.tsv', 'DATA.json'):
        shutil.copyfile(OLD / 'replay' / name, output / name)
    data = ranking.load_json(output / 'DATA.json')
    paths = dict.fromkeys([r['path'] for r in data['cases']] +
                         [r['path'] for bank in data['banks'].values() for r in bank.values()])
    (output / 'INPUTS.tsv').write_text(''.join(f'{i}\t{p}\n' for i, p in enumerate(paths)), encoding='utf8')


@torch.inference_mode()
def branch_decisions(output):
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    torch.set_num_threads(2)
    checkpoint = torch.load(DETECTOR / 'SHORT_BRANCH.pt', map_location=device, weights_only=True)
    model = ShortBranchDetector().to(device).eval()
    model.load_state_dict(checkpoint['model'], strict=True)
    paths = dict(line.split('\t', 1) for line in (output / 'INPUTS.tsv').read_text(encoding='utf8').splitlines())
    choices = {int(i): [] for i in paths}
    proposals = []
    for row in ranking.read_lines(output / 'GRAPHS.jsonl'):
        proposals.extend(edits.proposals(row, {'path': paths[str(row['id'])]}, None, branches_only=True))
    for i in range(0, len(proposals), 2048):
        keys, shapes, patches = zip(*proposals[i:i+2048], strict=True)
        x, g = (torch.from_numpy(np.stack(a)).to(device) for a in (patches, shapes))
        scores = model(x, g).sigmoid().cpu().numpy()
        prior = np.asarray([r[-1] for r in keys])
        observed = edits.policy(0, scores, prior, checkpoint['low'], checkpoint['high'])
        for (n, _, _, leaf, _, before), after in zip(keys, observed, strict=True):
            if after != before:
                choices[n].append(dict(leaf=int(leaf), remove=not bool(after)))
    output.joinpath('BRANCH_EDITS.tsv').write_text(
        ''.join(f'{paths[str(i)]}\t{json.dumps(value,separators=(",", ":"))}\n' for i, value in choices.items()), encoding='utf8')
    # The original 80-template replay used the identical detector checkpoint and proposal geometry.
    previous_meta = ranking.load_json(DETECTOR / 'METADATA.json')['rows']
    previous = {previous_meta[str(v['id'])]['path']: v['branches']
                for v in ranking.read_lines(DETECTOR / 'PLANS.jsonl')}
    checks = 0
    for i, value in choices.items():
        path = paths[str(i)]
        if path in previous:
            assert previous[path] == value, path
            checks += 1
    print('images', len(choices), 'edited', sum(map(bool, choices.values())), 'previous plans verified', checks, flush=True)


def candidates_from_replay(output, cases):
    data = ranking.load_json(output / 'DATA.json')
    banks = data['banks']
    template = {(r['bank'], r['name']): verifier.describe(r['graph'])
                for r in ranking.read_lines(output / 'TEMPLATE_GRAPHS.jsonl')}
    mapping = {line.split('\t', 1)[0]: bool(json.loads(line.split('\t', 1)[1]))
               for line in (output / 'BRANCH_EDITS.tsv').read_text(encoding='utf8').splitlines()}
    sources = (ranking.read_lines(output / f) for f in ('CANDIDATE_GRAPHS.jsonl', 'COSTS.jsonl', 'RANKINGS.jsonl'))
    for case, graph, costs, results in zip(cases, *sources, strict=True):
        assert case['id'] == graph['id'] == costs['id'] == results['id']
        bank, path = case['bank'], case['path']
        b = verifier.describe(graph['graph'])
        candidates = []
        for raw, matrix, rated in zip(graph['candidates'], costs['pairs'], results['candidates'], strict=True):
            name = raw['name']
            assert name == matrix['name'] == rated['name']
            ev = rated['learned']
            ti, qi = raw['template'], raw['input']
            features, links = verifier.aligned_graph(template[bank, name], b, ti, qi, matrix['learned'], ev['assignment'])
            s = ev['score']
            terms = [s[k] for k in verifier.TERMS]
            info = np.asarray([*terms, s['combined'], ev['templateCoverage'], ev['inputCoverage'],
                               min(len(ti), 20)/20, min(len(qi), 20)/20, 0], dtype=np.float32)
            candidates.append(dict(name=name, features=features, links=links, info=info,
                                   changed=mapping[path] or mapping[banks[bank][name]['path']],
                                   parent=banks[bank][name]['parent'], baseline_accept=ev['accepted'],
                                   baseline_margin=min(np.asarray(terms) - verifier.THRESHOLDS),
                                   baseline_score=float(np.float32(s['combined']))))
        yield dict(case, candidates=candidates)


def alternative(primary, updated):
    # The frozen verifier's last feature denotes a nonprimary skeleton hypothesis.
    original = [c for c in primary['candidates'] if c['info'][-1] == 0]
    present = {c['name']: c for c in original}
    candidates = list(original)
    for c in updated['candidates']:
        prior = present.get(c['name'])
        if prior is not None:
            if not c['changed']:
                continue
            if (c['features'].shape == prior['features'].shape
                    and np.array_equal(c['links'], prior['links'])
                    and np.allclose(c['features'], prior['features'], atol=2e-5)
                    and np.allclose(c['info'], prior['info'], atol=2e-5)):
                continue
        marked = c['info'].copy()
        marked[-1] = 1.
        candidates.append(dict(c, info=marked))
    return dict(updated, candidates=candidates)


def top(row, scores):
    if len(scores) == 0:
        return None, None
    j = int(np.argmax(scores))
    return row['candidates'][j]['name'], scores[j]


def threshold(margins, requested):
    cap = sum(x is not None for x in margins)
    return verifier.threshold(margins, min(cap, requested))


def summarize(predictions, family, key):
    def stat(rows, arm):
        prediction = [r['arms'][arm][key] for r in rows]
        correct = sum(p is not None and p == r['truth'] for p, r in zip(prediction, rows, strict=True))
        empty = prediction.count(None)
        return dict(cases=len(rows), correct=correct, rejected=empty, wrong=len(rows)-correct-empty,
                    true_candidate=sum(r['arms'][arm]['available'] for r in rows))
    return {label: {arm: stat(rows, arm) for arm in ARMS} for label, rows in family.items()}


def evaluate(output):
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    torch.set_num_threads(2)
    baseline = verifier.load_candidates(OLD / 'replay', ranking.OUTPUT)
    fresh = list(candidates_from_replay(output, baseline))
    choices = {'previous': baseline, 'replace': fresh,
               'alternative': [alternative(a, b) for a, b in zip(baseline, fresh, strict=True)]}
    folds = ranking.load_json(OLD / 'RESULTS.json')['folds']
    expected = {r['id']: r for r in ranking.read_lines(OLD / 'PREDICTIONS.jsonl')}
    predictions = {}
    for f, fold in enumerate(folds, 1):
        test_ids = [x['id'] for x in baseline if x['parent'] in fold['test']]
        cal_ids = [x['id'] for x in baseline if x['parent'] in fold['calibration'] and x['truth'] is None]
        model = verifier.Verifier(True).to(device).eval()
        model.load_state_dict(torch.load(OLD / f'fold{f}_graph.pt', map_location=device, weights_only=True))
        reference_cut = fold['cutoffs']['graph']
        for j in test_ids:
            r = baseline[j]
            predictions[j] = {k: r[k] for k in ('id', 'bank', 'partition', 'truth', 'parent', 'resolution')}
            predictions[j]['arms'] = {}
        for arm, rows in choices.items():
            test = [rows[i] for i in test_ids]
            cal = [rows[i] for i in cal_ids]
            maxima = [max(p, default=None) for p in verifier.predict(model, cal, device)]
            adjusted = threshold(maxima, fold['cal_baseline_accepted'])
            strict_cut = threshold(maxima, int(.05*len(cal)))
            if arm == 'previous':
                assert abs(reference_cut-adjusted) < 2e-5
            for row, scores in zip(test, verifier.predict(model, test, device), strict=True):
                winner, maximum = top(row, scores)
                r = predictions[row['id']]
                r['arms'][arm] = dict(best=winner, margin=None if maximum is None else maximum-adjusted,
                                      fixed=winner if maximum is not None and maximum >= reference_cut else None,
                                      calibrated=winner if maximum is not None and maximum >= adjusted else None,
                                      strict=winner if maximum is not None and maximum >= strict_cut else None,
                                      available=any(c['name'] == r['truth'] for c in row['candidates']),
                                      fixed_rules=verifier.take(row['candidates'], None, 0.))
                if arm == 'previous':
                    assert r['arms'][arm]['fixed'] == expected[row['id']]['calibrated']['graph']
        print('fold', f, 'verified', len(test_ids), flush=True)
    results = [predictions[i] for i in sorted(predictions)]
    buckets = {'s200': [r for r in results if r['partition'] == 'broad' and r['bank'] == 's200'],
               'family': [r for r in results if r['partition'] == 'broad' and r['bank'] == 'family'],
               'paired_valid': [r for r in results if r['partition'] == 'probe' and r['truth'] is not None],
               'edited': [r for r in results if r['truth'] is None]}
    budget = sum(r['arms']['previous']['fixed'] is not None for r in buckets['edited'])
    for arm in ARMS:
        cut = threshold([r['arms'][arm]['margin'] for r in buckets['edited']], budget)
        for row in results:
            item = row['arms'][arm]
            score = item['margin']
            item['matched'] = item['best'] if score is not None and score >= cut else None
    report = {key: summarize(results, buckets, key) for key in ('fixed', 'calibrated', 'matched', 'strict', 'fixed_rules')}
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    edits.write_lines(output / 'PREDICTIONS.jsonl', results)
    print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'branches', 'costs', 'evaluate'))
    parser.add_argument('--out', type=Path, default=OUT)
    args = parser.parse_args()
    {'prepare': prepare, 'branches': branch_decisions, 'costs': ranking.predict_costs, 'evaluate': evaluate}[args.phase](args.out)
