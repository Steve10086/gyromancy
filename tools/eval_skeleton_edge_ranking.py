"""Compare learned and fixed edge costs in synthetic template-level recognition."""
import argparse
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image
import torch

import train_skeleton_edge_cost as edge


OUTPUT = edge.OUTPUT / 'template_ranking'
FAMILY = edge.ROUND / 's200_family_corpus_v1'
MATRICES = ('original', 'fixed', 'learned')
# Used only to explain Java's recorded rejections.
DEFAULT_THRESHOLDS = {'segment': .70, 'length': .55, 'turning': .70, 'endpointAngle': .70, 'edit': .40}


def load_json(path):
    return json.loads(path.read_text(encoding='utf8'))


def image_key(path, *, rotations):
    with Image.open(path) as file:
        pixels = np.asarray(file.convert('L')) < 128
    yy, xx = np.nonzero(pixels)
    pixels = pixels[yy.min():yy.max() + 1, xx.min():xx.max() + 1] if len(xx) else pixels
    turns = range(4) if rotations else range(1)
    return min((p.shape, hashlib.sha256(p.tobytes()).hexdigest()) for p in (np.rot90(pixels, k) for k in turns))


def deduplicate(templates, samples):
    equivalents, seen = defaultdict(list), defaultdict(list)
    for name, item in templates.items():
        equivalents[image_key(item['path'], rotations=True)].append(name)
    ambiguous = {n for names in equivalents.values() if len(names) > 1 for n in names}
    for row in samples:
        if row['truth'] not in ambiguous:
            seen[image_key(row['path'], rotations=False)].append(row)
    selected = []
    conflicts = 0
    duplicates = 0
    for rows in seen.values():
        if len({r['truth'] for r in rows}) > 1:
            conflicts += len(rows)
        else:
            selected.append(rows[0])
            duplicates += len(rows) - 1
    info = {'rotation_equivalent_templates': sorted(ambiguous), 'conflicting_cases': conflicts,
            'same_label_duplicates': duplicates}
    return {k: v for k, v in templates.items() if k not in ambiguous}, selected, info


def prepare(output):
    source, digest = edge.manifest()
    split = load_json(edge.OUTPUT / 'SPLIT.json')
    holdout = set(split['structures']['test'])
    live = load_json(edge.OUTPUT / 'production_validation/SPLIT.json')
    if digest != split['manifest_sha256'] or digest != live['manifest_sha256']:
        raise ValueError('the held-out S200 split changed')
    banks = {'s200': {}, 'family': {}}
    groups = {'s200': [], 'family': []}
    for i in live['indices']['test']:
        row = source[i]
        name = row['structure']
        if name not in holdout:
            raise ValueError(f'non-held-out S200 structure {name}')
        banks['s200'][name] = {'path': str((edge.CORPUS / row['template_path']).resolve(strict=True)), 'parent': name}
        groups['s200'].append({'truth': name, 'parent': name, 'source': i, 'angle': float(row['angle']),
                             'length_applied': int(row['length_applied']), 'resolution': int(row['resolution']),
                             'path': str((edge.CORPUS / row['image_path']).resolve(strict=True))})
    with (FAMILY / 'FILTER.tsv').open(encoding='utf8', newline='') as f:
        eligible = [r for r in csv.DictReader(f, delimiter='\t')
                    if r['status'] == 'kept' and r['parent'] in holdout and r['split'] == 'val']
    strata = defaultdict(list)
    for row in eligible:
        name = row['structure']
        banks['family'][name] = {'path': str((FAMILY / row['template_path']).resolve(strict=True)), 'parent': row['parent']}
        strata[name, int(row['resolution'])].append(row)
    rng = np.random.default_rng(edge.SEED + 3)
    for (_, resolution), rows in sorted(strata.items()):
        row = rows[int(rng.integers(len(rows)))]
        groups['family'].append({'truth': row['structure'], 'parent': row['parent'], 'source': row['image_path'],
                               'angle': float(row['angle']), 'length_applied': int(row['length_applied']),
                               'resolution': resolution, 'path': str((FAMILY / row['image_path']).resolve(strict=True))})
    info = {}
    for bank in banks:
        banks[bank], groups[bank], info[bank] = deduplicate(banks[bank], groups[bank])
    cases = [dict(r, id=i, bank=bank) for i, (bank, r) in enumerate((b, r) for b in groups for r in groups[b])]
    output.mkdir(parents=True, exist_ok=True)
    lines = [f'{b}\t{n}\t{row["path"]}' for b, names in banks.items() for n, row in sorted(names.items())]
    (output / 'BANKS.tsv').write_text('\n'.join(lines) + '\n', encoding='utf8')
    (output / 'CASES.tsv').write_text('\n'.join(f'{r["id"]}\t{r["bank"]}\t{r["path"]}' for r in cases) + '\n', encoding='utf8')
    (output / 'DATA.json').write_text(json.dumps({'banks': banks, 'cases': cases, 'deduplication': info}, indent=2), encoding='utf8')
    print(json.dumps({k: {'templates': len(v), 'cases': len(groups[k]), **info[k]} for k, v in banks.items()}), flush=True)


def read_lines(path):
    with path.open(encoding='utf8') as f:
        for line in f:
            yield json.loads(line)


@torch.inference_mode()
def predict_costs(output):
    cases = {r['id']: r for r in load_json(output / 'DATA.json')['cases']}
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    torch.set_num_threads(2)
    checkpoint = torch.load(edge.OUTPUT / 'BEST.pt', map_location=device, weights_only=True)
    model = edge.EdgeCost().to(device).eval()
    model.load_state_dict(checkpoint['model'])

    def encode(graph):
        if not graph['edges']:
            return None
        raw = edge.features(graph)
        paths, context = (torch.from_numpy(v[None]).to(device) for v in raw)
        return raw, model.encode(paths, context)[0].cpu().numpy()

    templates = {(r['bank'], r['name']): encode(r['graph']) for r in read_lines(output / 'TEMPLATE_GRAPHS.jsonl')}
    count = 0
    with (output / 'COSTS.jsonl').open('w', encoding='utf8') as f:
        for index, row in enumerate(read_lines(output / 'CANDIDATE_GRAPHS.jsonl'), 1):
            selected = [(i, cand) for i, cand in enumerate(row['candidates']) if cand['template'] and cand['input']]
            pairs = [{'name': c['name'], 'fixed': [], 'learned': []} for c in row['candidates']]
            if selected:
                bank = cases[row['id']]['bank']
                q, q_encoded = encode(row['graph'])
                n = max(len(c['template']) for _, c in selected)
                m = max(len(c['input']) for _, c in selected)
                a = np.zeros((len(selected), n, *q_encoded.shape[1:]), dtype=np.float32)
                b = np.zeros((len(selected), m, *q_encoded.shape[1:]), dtype=np.float32)
                for k, (i, c) in enumerate(selected):
                    t, t_encoded = templates[bank, c['name']]
                    ti, qi = c['template'], c['input']
                    a[k, :len(ti)], b[k, :len(qi)] = t_encoded[ti], q_encoded[qi]
                    pairs[i]['fixed'] = edge.fixed_geometry_cost(tuple(v[ti] for v in t),
                                                                tuple(v[qi] for v in q)).tolist()
                values = model.compare_encoded(torch.from_numpy(a).to(device), torch.from_numpy(b).to(device))
                costs = (1 - values.amax(-1).sigmoid()).cpu().numpy()
                for matrix, (i, c) in zip(costs, selected):
                    pairs[i]['learned'] = matrix[:len(c['template']), :len(c['input'])].tolist()
            count += len(pairs)
            f.write(json.dumps({'id': row['id'], 'pairs': pairs}, separators=(',', ':')) + '\n')
            if index % 800 == 0 or index == len(cases):
                print(json.dumps({'cases': index, 'candidate_cost_matrices': count}), flush=True)
    print(json.dumps({'checkpoint_step': checkpoint['step'], 'candidate_matrices': count}), flush=True)


def order(candidates, arm, *, accepted_only):
    valid = [c for c in candidates if not accepted_only or c[arm]['accepted']]
    return sorted(valid, key=lambda c: float(np.float32(c[arm]['score']['combined'])), reverse=True)


def summary(rows):
    return {'cases': len(rows), 'truth_passed_hard_gate': sum(r['truth_passed_hard_gate'] for r in rows),
            'with_multiple_hard_candidates': sum(r['hard_candidates'] >= 2 for r in rows),
            **{arm: {'top1': sum(r[arm]['best'] == r['truth'] for r in rows),
                      'top3': sum(r['truth'] in r[arm]['top3'] for r in rows),
                      'pre_acceptance_top1': sum(r[arm]['pre_best'] == r['truth'] for r in rows),
                      'truth_accepted': sum(r[arm]['truth_accepted'] for r in rows),
                      'none': sum(r[arm]['best'] is None for r in rows),
                      'wrong_accepted': sum(r[arm]['best'] not in (None, r['truth']) for r in rows)}
               for arm in MATRICES}}


def diagnose(passed):
    result = {}
    for arm in MATRICES:
        blocked = [r[arm]['truth_evidence']['score'] for r in passed
                   if r[arm]['pre_best'] == r['truth'] and not r[arm]['truth_accepted']]
        failures = [[k for k, v in DEFAULT_THRESHOLDS.items() if values[k] < v] for values in blocked]
        if not all(failures):
            raise ValueError('diagnostic thresholds differ from the matcher')
        rivals = [r[arm] for r in passed if r[arm]['truth_accepted'] and r[arm]['best'] != r['truth']]
        def coverage(evidence):
            return min(evidence['inputCoverage'], evidence['templateCoverage'])
        result[arm] = {'truth_ranked_first_but_rejected': len(blocked),
                       'failed_by_threshold': {k: sum(k in f for f in failures) for k in DEFAULT_THRESHOLDS},
                       'failed_length_only': sum(f == ['length'] for f in failures),
                       'wrong_winner_and_truth_accepted': len(rivals),
                       'wrong_winner_coverage_at_least_5pp_lower': sum(
                           coverage(r['truth_evidence']) - coverage(r['winner_evidence']) >= .05 - 1e-9 for r in rivals)}
    return result


def analysis(output):
    metadata = load_json(output / 'DATA.json')
    cases = {r['id']: r for r in metadata['cases']}
    rows = []
    for r in read_lines(output / 'RANKINGS.jsonl'):
        item = dict(cases[r['id']])
        truth, bank, parent = item['truth'], item['bank'], item['parent']
        candidates = r['candidates']
        lookup = {c['name']: c for c in candidates}
        same_family = [n for n in lookup if n != truth and metadata['banks'][bank][n]['parent'] == parent]
        item.update(truth_passed_hard_gate=truth in lookup, hard_candidates=len(candidates),
                    same_family_rivals=same_family)
        for arm in MATRICES:
            pre = order(candidates, arm, accepted_only=False)
            after = [c for c in pre if c[arm]['accepted']]
            rival = next((c for c in pre if c['name'] != truth), None)
            top = after[0] if after else None
            item[arm] = {'best': top['name'] if top else None,
                         'top3': [c['name'] for c in after[:3]],
                         'pre_best': pre[0]['name'] if pre else None,
                         'truth_accepted': truth in lookup and lookup[truth][arm]['accepted'],
                         'truth_evidence': lookup[truth][arm] if truth in lookup else None,
                         'rival': rival['name'] if rival else None,
                         'rival_evidence': rival[arm] if rival else None,
                         'winner_evidence': top[arm] if top else None}
        rows.append(item)
    if len(rows) != len(cases) or {r['id'] for r in rows} != set(cases):
        raise ValueError('not all held-out queries were scored exactly once')
    result = {'protocol': {'checkpoint': str(edge.OUTPUT / 'BEST.pt'), 'deduplication': metadata['deduplication'],
                            'soft_gate': 'SkeletonMatcher.DEFAULT_THRESHOLDS for each synthetic template',
                            'variants_change': 'only Hungarian edge pairing cost'}, 'banks': {}}
    for bank, t in metadata['banks'].items():
        values = [r for r in rows if r['bank'] == bank]
        passed = [r for r in values if r['truth_passed_hard_gate']]
        multi = [r for r in passed if r['hard_candidates'] >= 2]
        same_family = [r for r in multi if r['same_family_rivals']]
        result['banks'][bank] = {'templates': len(t), 'all': summary(values), 'truth_passed_hard_gate': summary(passed),
                                 'truth_and_multiple_candidates': summary(multi),
                                 'truth_and_same_family_rival': summary(same_family),
                                 'failure_diagnostics': diagnose(passed),
                                 'by_resolution': {str(n): summary([r for r in values if r['resolution'] == n])
                                                   for n in edge.RESOLUTIONS},
                                 'multiple_by_resolution': {str(n): summary([r for r in multi if r['resolution'] == n])
                                                            for n in edge.RESOLUTIONS}}
    result['rows'] = rows
    print(json.dumps({b: {k: v for k, v in s.items() if k != 'by_resolution' and k != 'multiple_by_resolution'}
                      for b, s in result['banks'].items()}), flush=True)
    (output / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf8')


def endpoint_analysis(output, variant_name='endpoint_variant'):
    parent = load_json(output / 'RESULTS.json')
    metadata = load_json(output / 'DATA.json')
    variant = output / variant_name
    proposed = {r['id']: r for r in read_lines(variant / 'CANDIDATE_GRAPHS.jsonl')}
    scored = {r['id']: r for r in read_lines(variant / 'RANKINGS.jsonl')}
    expected = {r['id'] for r in parent['rows']}
    if set(proposed) != expected or set(scored) != expected:
        raise ValueError('endpoint evaluation does not exactly reproduce the original inputs')
    rows = []
    for old in parent['rows']:
        i, truth, bank = old['id'], old['truth'], old['bank']
        graph, evaluation = proposed[i], scored[i]['candidates']
        if [r['name'] for r in graph['candidates']] != [r['name'] for r in evaluation]:
            raise ValueError(f'incomplete candidate ranking for {i}')
        added = {r['name']: r for r in evaluation}
        accepted = order(evaluation, 'learned', accepted_only=True)
        alt = accepted[0] if accepted else None
        orig = old['learned']['best']
        if alt is not None:
            score = float(np.float32(alt['learned']['score']['combined']))
            base_score = (float(np.float32(old['learned']['winner_evidence']['score']['combined']))
                          if orig is not None else -np.inf)
            together = alt['name'] if score > base_score else orig
            fallback = alt['name'] if orig is None else orig
        else:
            together = fallback = orig
        rows.append({'id': i, 'bank': bank, 'truth': truth, 'parent': old['parent'], 'resolution': old['resolution'],
                     'kind': graph.get('kind'), 'witness': graph.get('witness'), 'baseline': orig, 'together': together,
                     'fallback': fallback, 'alt_best': alt['name'] if alt else None,
                     'base_candidates': old['hard_candidates'], 'new_candidates': len(evaluation),
                     'gold_hard_base': old['truth_passed_hard_gate'], 'gold_hard_variant': truth in added,
                     'gold_soft_variant': truth in added and added[truth]['learned']['accepted']})

    def summarize(group, bank):
        name_set = metadata['banks'][bank]
        def final(key):
            def family_error(r):
                return r[key] not in (None, r['truth']) and name_set[r[key]]['parent'] == r['parent']
            return {'correct': sum(r[key] == r['truth'] for r in group),
                    'none': sum(r[key] is None for r in group),
                    'wrong': sum(r[key] not in (None, r['truth']) for r in group),
                    'wrong_same_family': sum(family_error(r) for r in group),
                    'corrected': sum(r[key] == r['truth'] != r['baseline'] for r in group),
                    'regressed': sum(r[key] != r['truth'] == r['baseline'] for r in group)}
        return {'cases': len(group), 'with_variant': sum(r['kind'] is not None for r in group),
                'base_candidates': sum(r['base_candidates'] for r in group),
                'added_candidates': sum(r['new_candidates'] for r in group),
                'gold_admitted_base': sum(r['gold_hard_base'] for r in group),
                'gold_admitted_variant': sum(r['gold_hard_variant'] for r in group),
                'gold_accepted_variant': sum(r['gold_soft_variant'] for r in group),
                **{k: final(k) for k in ('baseline', 'together', 'fallback')}}
    banks = {}
    for bank in metadata['banks']:
        case = [r for r in rows if r['bank'] == bank]
        banks[bank] = {'all': summarize(case, bank),
                       'by_resolution': {str(n): summarize([r for r in case if r['resolution'] == n], bank)
                                         for n in edge.RESOLUTIONS},
                       'by_kind': {k: summarize([r for r in case if r['kind'] == k], bank)
                                   for k in ('restore', 'remove', 'unstable_remove')}}
    result = {'banks': banks, 'rows': rows}
    (variant / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print(json.dumps({k: v['all'] for k, v in banks.items()}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'costs', 'analysis', 'endpoint-analysis'))
    parser.add_argument('--out', type=Path, default=OUTPUT)
    parser.add_argument('--variant', choices=('endpoint_variant', 'endpoint_stability'), default='endpoint_variant')
    args = parser.parse_args()
    if args.phase == 'endpoint-analysis':
        endpoint_analysis(args.out, args.variant)
    else:
        {'prepare': prepare, 'costs': predict_costs, 'analysis': analysis}[args.phase](args.out)
