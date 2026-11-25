"""Fine-tune the in-game skeleton models on the existing round-7 template corpus."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image
import torch
from torch.nn import functional as F

import eval_skeleton_edge_ranking as ranking
import train_skeleton_edits as edits
import train_skeleton_edge_cost as edge
import train_skeleton_match_verifier as verifier
from export_learned_skeleton_game import BranchExport, EdgeCompare, EdgeEncoder, VerifyEnsemble
from train_skeleton_short_branches import OUT as DETECTOR, ShortBranchDetector


ROOT = edge.ROOT
ROUND = edge.ROUND
CORPUS = ROUND / 'corpus_train_angle0_90_balanced'
TEST = ROOT / 'build/topo_vector_calibration_round7/corpus_test'
OUT = ROUND / 'learned_skeleton_posttrain_v1'
LABELS = ROUND / 'bq_posttrain_junction_refiner_150/JUNCTION_LABELS.npz'
ASSETS = ROOT / 'src/main/resources/assets/gyromancy/ml/learned_skeleton'
SEED = 4517


def read_manifest(folder):
    with (folder / 'manifest.tsv').open(encoding='utf8', newline='') as stream:
        return list(csv.DictReader(stream, delimiter='\t'))


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2), encoding='utf8')


def prepare(output):
    output.mkdir(parents=True, exist_ok=True)
    banks = {}
    cases = []
    for folder in (CORPUS, TEST):
        local = {}
        for index, row in enumerate(read_manifest(folder)):
            train_corpus = folder == CORPUS
            template = row['template_path' if train_corpus else 'template'].replace('\\', '/')
            query = row['image_path' if train_corpus else 'path'].replace('\\', '/')
            name = row['symbol'].split(':')[-1]
            path = str((folder / template).resolve(strict=True))
            datum = dict(path=path, template_id=row['template_id'], parent=name)
            if name not in local or datum['template_id'] < local[name]['template_id']:
                local[name] = datum
            cases.append(dict(truth=name, split=row['split'], index=index, resolution=int(row['resolution']),
                              angle=float(row['angle' if train_corpus else 'rotation']),
                              source_case=row['source_case'] if train_corpus else query,
                              length_applied=int(row['length_applied']),
                              path=str((folder / query).resolve(strict=True))))
        if local.keys() & banks.keys():
            raise ValueError('Independent test templates overlap the fit corpus')
        banks.update(local)
    banks, cases, audit = ranking.deduplicate(banks, cases)
    if not cases or {r['split'] for r in cases} != {'train', 'val', 'test'}:
        raise ValueError('Incomplete post-training split')
    cases = [dict(row, id=i) for i, row in enumerate(cases)]
    if any(len({row['split'] for row in cases if row['truth'] == name}) != 1 for name in banks):
        raise ValueError('One template group spans multiple splits')
    write_json(output / 'DATA.json', dict(cases=cases, banks=banks, deduplication=audit))
    (output / 'BANK.tsv').write_text(''.join(f'{name}\t{r["path"]}\n' for name, r in sorted(banks.items())),
                                    encoding='utf8')
    (output / 'CASES.tsv').write_text(''.join(f'{r["id"]}\t{r["path"]}\n' for r in cases), encoding='utf8')
    (output / 'INPUTS.tsv').write_text(''.join(f'{r["id"]}\t{r["path"]}\n' for r in cases if r['split'] != 'test'),
                                      encoding='utf8')
    print('prepared', dict(Counter(r['split'] for r in cases)), 'banks', len(banks), audit, flush=True)


def setup():
    torch.set_num_threads(2)
    torch.manual_seed(SEED)
    return torch.device('cuda' if torch.cuda.is_available() else 'cpu')


def export(model, path, values, names, dynamic):
    torch.onnx.export(model.cpu().eval(), values, path, input_names=names, output_names=['output'],
                      dynamic_axes=dynamic, opset_version=17, dynamo=False)


def state(model):
    return {name: value.detach().cpu().clone() for name, value in model.state_dict().items()}


def train_steps(model, optimizer, count, loss_at_step, assess):
    best_key, best_state, history = None, state(model), []
    for step in range(count + 1):
        if step:
            model.train()
            optimizer.zero_grad(set_to_none=True)
            loss_at_step().backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 4., error_if_nonfinite=True)
            optimizer.step()
        if step in (0, count // 4, count // 2, count):
            model.eval()
            key, metrics = assess()
            row = dict(step=step, **metrics)
            history.append(row)
            print(json.dumps(row), flush=True)
            if best_key is None or key > best_key:
                best_key, best_state, chosen = key, state(model), step
    model.load_state_dict(best_state)
    return chosen, history


def vector_rows(output):
    cases = {r['id']: r for r in ranking.load_json(output / 'DATA.json')['cases'] if r['split'] != 'test'}
    with np.load(LABELS, allow_pickle=False) as data:
        digest = hashlib.sha256((CORPUS / 'manifest.tsv').read_bytes()).hexdigest()
        if data['manifest_sha256'].item() != digest:
            raise ValueError('Post-training vector labels and raster manifest differ')
        coords, count = data['query_edges'], data['edge_count']
    seen = set()
    for raw in ranking.read_lines(output / 'GRAPHS.jsonl'):
        case = cases[raw['id']]
        seen.add(case['id'])
        i = case['index']
        yield case, raw, coords[i, :count[i]]
    if seen != cases.keys():
        raise ValueError('Incomplete Java graph export')


def train_branch(output, steps):
    data = defaultdict(list)
    for case, raw, paths in vector_rows(output):
        for key, shape, patch in edits.proposals(raw, case, paths, branches_only=True):
            target, prior = key[-2:]
            if target >= 0:
                data[case['split']].append((patch, shape, target, prior))
    if any(not rows for rows in (data['train'], data['val'])):
        raise ValueError('Missing reliable short-branch labels')
    device = setup()
    rng = np.random.default_rng(SEED)
    model = ShortBranchDetector().to(device)
    checkpoint = torch.load(DETECTOR / 'SHORT_BRANCH.pt', map_location='cpu', weights_only=True)
    model.load_state_dict(checkpoint['model'])
    batches = {split: tuple(torch.from_numpy(np.asarray(x)).to(device)
                            for x in zip(*items, strict=True)) for split, items in data.items()}
    low, high = checkpoint['low'], checkpoint['high']

    def loss_at_step():
        x, g, y, _ = batches['train']
        ix = rng.integers(len(y), size=128)
        return F.binary_cross_entropy_with_logits(model(x[ix], g[ix]), y[ix].float())

    @torch.inference_mode()
    def assess():
        x, g, y, prior = batches['val']
        logits = torch.cat([model(a,b) for a,b in zip(x.split(512), g.split(512), strict=True)])
        pred = edits.policy(0, logits.sigmoid().cpu().numpy(), prior.cpu().numpy(), low, high)
        metrics = edits.confusion(pred, y.bool().cpu().numpy())
        tp, fp, fn = (metrics[k] for k in ('tp', 'fp', 'fn'))
        bce = float(F.binary_cross_entropy_with_logits(logits, y.float()))
        return (2 * tp / max(2 * tp + fp + fn, 1), -bce), dict(validation=metrics, bce=bce)

    chosen, history = train_steps(model, torch.optim.AdamW(model.parameters(), lr=2e-4), steps, loss_at_step, assess)
    arm = output / 'branch'
    arm.mkdir(exist_ok=True)
    torch.save(dict(model=state(model), low=low, high=high, step=chosen), arm / 'SHORT_BRANCH.pt')
    export(BranchExport(model), arm / 'branch.onnx', (torch.zeros(3, 2, 13, 13), torch.zeros(3, 11)),
           ['patch', 'geometry'], {k: {0: 'branches'} for k in ('patch', 'geometry', 'output')})
    write_json(arm / 'RESULTS.json', dict(best_step=chosen, labels={k: len(v) for k, v in data.items()}, history=history))


def edge_graph(row, raw):
    origin = np.array([row['x0'], row['y0']]) + .5
    paths = []
    for stroke in row['mainEdges']:
        xy = (np.asarray(stroke['path']).reshape(-1, 2) + origin) / row['scale']
        if not len(xy):
            path = np.zeros((33, 2))
        else:
            arc = edits.arc(xy)
            sample = np.linspace(0., arc[-1], 33)
            path = np.column_stack([np.interp(sample, arc, xy[:, axis]) for axis in range(2)])
        paths.append(dict(stroke, path=path.tolist()))
    with Image.open(raw) as image:
        w, h = image.size
    return dict(edges=paths, width=w, height=h, reliableFrame=row['reliableFrame'])


def edge_examples(output):
    groups, pairs = defaultdict(list), defaultdict(list)
    for case, raw, paths in vector_rows(output):
        if len(raw['mainEdges']) < 2 or len(paths) == 0:
            continue
        graph = edge_graph(raw, case['path'])
        intervals = edge.source_intervals(graph, paths)
        if sum(part is not None for part in intervals) < 2:
            continue
        groups[case['split'], case['truth'], case['source_case']].append((case, edge.features(graph), intervals))
    for (split, _, _), group in groups.items():
        # Both images share the exact replayed source drawing and have independent angles.
        for i, (query, q, qi) in enumerate(group):
            if len(group) < 2:
                break
            for _, t, ti in group[i + 1:] + group[:i]:
                mates, reverse, flips = edge.match_intervals(ti, qi)
                if (mates >= 0).sum() < 2:
                    continue
                pairs[split].append(dict(index=query['id'], template=query['truth'], t=t, q=q, mates=mates,
                                         reverse=reverse, flips=flips, old=edge.fixed_geometry_cost(t, q),
                                         exact_baseline=None, main=True, resolution=query['resolution']))
                break
    return pairs


def train_edge(output, steps):
    data = edge_examples(output)
    if not data['train'] or not data['val']:
        raise ValueError('Missing reliable edge correspondence')
    device = setup()
    rng = np.random.default_rng(SEED)
    model = edge.EdgeCost().to(device)
    checkpoint = torch.load(edge.OUTPUT / 'BEST.pt', map_location='cpu', weights_only=True)
    model.load_state_dict(checkpoint['model'])

    def loss_at_step():
        items = [data['train'][i] for i in rng.choice(len(data['train']), min(48, len(data['train'])), replace=False)]
        return edge.loss(model, edge.pack(items, device))

    def assess():
        metrics = edge.assess(model, data['val'], device, include_rows=False)['all']
        return (metrics['learned'], metrics['learned_with_direction']), dict(validation=metrics)

    chosen, history = train_steps(model, torch.optim.AdamW(model.parameters(), lr=1e-4), steps, loss_at_step, assess)
    arm = output / 'edge'
    arm.mkdir(exist_ok=True)
    torch.save(dict(model=state(model), step=chosen), arm / 'BEST.pt')
    export(EdgeEncoder(model), arm / 'edge_encoder.onnx', (torch.zeros(3, 2, 8, 33), torch.zeros(3, 2, 23)),
           ['paths', 'context'], {k: {0: 'edges'} for k in ('paths', 'context', 'output')})
    export(EdgeCompare(model), arm / 'edge_cost.onnx', (torch.zeros(3, 2, 80), torch.zeros(4, 2, 80)),
           ['template', 'query'], {'template': {0: 'tpl'}, 'query': {0: 'qry'}, 'output': {0: 'tpl', 1: 'qry'}})
    write_json(arm / 'RESULTS.json', dict(best_step=chosen, labelled_pairs={k: len(v) for k, v in data.items()},
                                         history=history))


def load_evidence(output, arm, *, features=False):
    meta = ranking.load_json(output / 'DATA.json')['cases']
    rows = []
    for row in ranking.read_lines(output / f'{arm}_EVIDENCE.jsonl'):
        if row['id'] != len(rows):
            raise ValueError(f'Missing or unordered evidence in {arm}')
        item = dict(meta[row['id']], candidates=row['candidates'])
        for c in item['candidates']:
            if features:
                c['features'] = np.asarray(c['features'], dtype=np.float32).reshape(-1, 38)
                n = len(c['features'])
                c['links'] = np.asarray(c['links'], dtype=np.float32).reshape(2, n, n)
                c['info'] = np.asarray(c['info'], dtype=np.float32)
                c['parent'] = c['name']
            else:
                for k in ('features', 'links', 'info'):
                    c.pop(k)
        rows.append(item)
    if len(rows) != len(meta):
        raise ValueError(f'Incomplete evidence in {arm}')
    return rows


def records(rows, values=None):
    if values is None:
        values = ([c['strict'] for c in r['candidates']] for r in rows)
    out = []
    for row, scores in zip(rows, values, strict=True):
        truth = row['truth']
        pairs = list(zip(scores, (c['name'] for c in row['candidates']), strict=True))
        winner, best = None, None
        if pairs:
            best, winner = max(pairs, key=lambda pair: pair[0])
        wrong = max((s for s, name in pairs if name != truth), default=None)
        out.append(dict(id=row['id'], split=row['split'], resolution=row['resolution'], truth=truth, winner=winner,
                        margin=best, withheld_best=wrong, available=any(t == truth for _, t in pairs)))
    return out


def metrics(rows, cutoff):
    passed = [r for r in rows if r['margin'] is not None and r['margin'] >= cutoff]
    correct = Counter(r['truth'] for r in passed if r['winner'] == r['truth'])
    total = Counter(r['truth'] for r in rows)
    return dict(cases=len(rows), templates=len(total), correct=sum(correct.values()),
                wrong_accepted=len(passed) - sum(correct.values()), rejected=len(rows) - len(passed),
                top1_without_reject=sum(r['winner'] == r['truth'] for r in rows),
                truth_in_candidates=sum(r['available'] for r in rows),
                false_accepted_with_truth_removed=sum(r['withheld_best'] is not None and r['withheld_best'] >= cutoff
                                                      for r in rows),
                macro_accuracy=float(np.mean([correct[k] / n for k, n in total.items()])) if total else None)


def cutoff(rows, budget):
    candidates = [r['withheld_best'] for r in rows if r['withheld_best'] is not None]
    if not candidates:
        return 0.
    if budget <= 0:
        return max(candidates) + 1e-5
    return verifier.threshold(candidates, min(len(candidates), budget))


@torch.inference_mode()
def predict_game(model, rows, device):
    for i in range(0, len(rows), 96):
        batch = rows[i:i + 96]
        packed = verifier.pack(batch, device)
        if packed is None:
            yield from ([[]] * len(batch))
            continue
        inputs, _, _, sizes = packed
        yield from (part.tolist() for part in model(*inputs)[:, 1].cpu().split(sizes))


def train_verifier(output, steps):
    arms = load_evidence(output, 'frozen', features=True)
    fit_names = {r['truth'] for r in arms if r['split'] == 'train'}
    lookup = {name: i for i, name in enumerate(sorted(fit_names), 1)}
    training = [dict(r, candidates=[c for c in r['candidates'] if c['name'] in fit_names])
                for r in arms if r['split'] == 'train']
    training = [r for r in training if r['candidates']]
    validation = [r for r in arms if r['split'] == 'val']
    budgets = metrics(records(validation), 0.)
    budget = budgets['false_accepted_with_truth_removed']
    device = setup()
    rng = np.random.default_rng(SEED)
    levels = ranking.load_json(ASSETS / 'config.json')['fold_cutoffs']
    readers = []
    for i in range(1, len(levels) + 1):
        reader = verifier.Verifier(True)
        reader.load_state_dict(torch.load(verifier.OUTPUT / f'fold{i}_graph.pt', map_location='cpu', weights_only=True))
        readers.append(reader)
    model = VerifyEnsemble(readers, levels).to(device).eval()
    check = records(validation[:96], predict_game(model, validation[:96], device))
    java = records(validation[:96])
    differences = [abs(a['margin'] - b['margin']) for a, b in zip(check, java, strict=True) if a['margin'] is not None]
    if not differences or max(differences) > .005 or any(a['winner'] != b['winner'] for a, b in zip(check, java)):
        raise ValueError('Frozen ONNX and PyTorch verifier disagree on the Java evidence')

    def loss_at_step():
        batch = [training[i] for i in rng.choice(len(training), 96, replace=False)]
        inputs, (case_ix, _), _, _ = verifier.pack(batch, device)
        template_ix = torch.tensor([lookup[c['name']] for r in batch for c in r['candidates']], device=device)
        evidence = model(*inputs)[:, 1]
        indices = case_ix * (1 + len(lookup)) + template_ix
        grouped = evidence.new_full((len(batch) * (1 + len(lookup)),), -torch.inf)
        grouped = grouped.scatter_reduce(0, indices, evidence, reduce='amax').reshape(len(batch), -1)
        truth = torch.tensor([lookup[r['truth']] for r in batch], device=device)
        has_truth = torch.isfinite(grouped.gather(1, truth[:, None]).squeeze(1))
        target = torch.where(has_truth, truth, 0)
        logits = torch.cat((evidence.new_zeros(len(batch), 1), grouped[:, 1:]), dim=1)
        wrong = grouped.scatter(1, truth[:, None], -torch.inf).amax(1)
        withheld_loss = (F.softplus(wrong) * has_truth).sum() / has_truth.sum().clamp_min(1)
        return F.cross_entropy(logits, target) + .35 * withheld_loss

    def assess():
        scores = records(validation, predict_game(model, validation, device))
        cut = cutoff(scores, budget)
        matched = metrics(scores, cut)
        fixed = metrics(scores, 0.)
        strict_cut = cutoff(scores, int(.05 * len(scores)))
        strict = metrics(scores, strict_cut)
        return (strict['macro_accuracy'], -strict['wrong_accepted'], matched['macro_accuracy']), dict(
            validation_matched=matched, validation_fixed=fixed, validation_cutoff=cut,
            validation_five_percent=strict, validation_strict_cutoff=strict_cut)

    chosen, history = train_steps(model, torch.optim.AdamW(model.parameters(), lr=1e-4), steps, loss_at_step, assess)
    arm = output / 'verifier'
    arm.mkdir(exist_ok=True)
    torch.save(dict(model=state(model), step=chosen, cutoffs=levels), arm / 'VERIFIER.pt')
    export(model, arm / 'verifier.onnx', (torch.zeros(2, 11), torch.zeros(2, 5, 38), torch.zeros(2, 2, 5, 5),
                                           torch.ones(2, 5)), ['info', 'edges', 'links', 'mask'],
           {'info': {0: 'candidates'}, 'edges': {0: 'candidates', 1: 'edges_count'},
            'links': {0: 'candidates', 2: 'edges_count', 3: 'edges_count'},
            'mask': {0: 'candidates', 1: 'edges_count'}, 'output': {0: 'candidates'}})
    write_json(arm / 'RESULTS.json', dict(best_step=chosen, fit_cases=len(training),
                                        max_frozen_java_margin_error=max(differences), history=history))


def report(output):
    data = ranking.load_json(output / 'DATA.json')
    models = ['frozen', 'branch', 'edge', 'verifier']
    baseline = records(load_evidence(output, 'frozen'))
    val = [r for r in baseline if r['split'] == 'val']
    baseline_budget = metrics(val, 0.)['false_accepted_with_truth_removed']
    strict_calibration_size = int(.05 * len(val))
    baseline_strict = cutoff(val, strict_calibration_size)
    test_diagnostic_budget = metrics([r for r in baseline if r['split'] == 'test'],
                                     baseline_strict)['false_accepted_with_truth_removed']
    outcomes = {}
    for arm in models:
        rows = baseline if arm == 'frozen' else records(load_evidence(output, arm))
        with (output / f'{arm}_PREDICTIONS.jsonl').open('w', encoding='utf8') as stream:
            for row in rows:
                stream.write(json.dumps(row, separators=(',', ':')) + '\n')
        dev = [r for r in rows if r['split'] == 'val']
        cuts = {'fixed': 0., 'matched': cutoff(dev, baseline_budget), 'five_percent': cutoff(dev, strict_calibration_size)}
        stats = {}
        for mode, threshold in cuts.items():
            stats[mode] = {'cutoff': threshold}
            for split in ('train', 'val', 'test'):
                scoped = [r for r in rows if r['split'] == split]
                stats[mode][split] = metrics(scoped, threshold)
                if split == 'test':
                    stats[mode]['test_by_resolution'] = {
                        n: metrics([r for r in scoped if r['resolution'] == n], threshold)
                        for n in sorted({r['resolution'] for r in scoped})}
        test = [r for r in rows if r['split'] == 'test']
        diagnostic_cut = cutoff(test, test_diagnostic_budget)
        stats['test_matched_diagnostic'] = dict(cutoff=diagnostic_cut, **metrics(test, diagnostic_cut))
        outcomes[arm] = stats
        print(arm, json.dumps({mode: stats[mode]['test'] for mode in cuts}), flush=True)
    write_json(output / 'RESULTS.json', dict(
        posttrain_manifest_sha256=hashlib.sha256((CORPUS / 'manifest.tsv').read_bytes()).hexdigest(),
        test_manifest_sha256=hashlib.sha256((TEST / 'manifest.tsv').read_bytes()).hexdigest(),
        bank_size=len(data['banks']), deduplication=data['deduplication'],
        validation_withheld_baseline_budget=baseline_budget,
        test_diagnostic_budget=test_diagnostic_budget,
        test_diagnostic_protocol='Threshold fitted on test only for a matched-error curve comparison',
        negative_protocol='Remove all hypotheses for the true template from each labelled case',
        models=outcomes))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('prepare', 'branch', 'edge', 'verifier', 'report'))
    parser.add_argument('--out', type=Path, default=OUT)
    parser.add_argument('--steps', type=int, default=240)
    args = parser.parse_args()
    if args.stage in ('prepare', 'report'):
        {'prepare': prepare, 'report': report}[args.stage](args.out)
    else:
        {'branch': train_branch, 'edge': train_edge, 'verifier': train_verifier}[args.stage](args.out, args.steps)
