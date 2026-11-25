"""Test local stroke connectivity and paired length ranking on verified S200 views."""

import argparse
import copy
import json
import random
import time
from collections import Counter, defaultdict

import numpy as np
import torch
from PIL import Image
from torch import nn
from torch.nn import functional as F

import eval_bq_stroke_graph_rerank as graph
import s200_family_train_labels as labels
from s200_ink_geodesic import InkDistances
from train_bq_verified_family_ranking import verified


OUT = graph.views.OUT.parent / 'bq_local_connectivity'
SOURCE = graph.views.OUT / 'MORE_VIEWS.pt'
corpus, original, trial = labels.corpus, graph.reference.original, graph.trial
SEED = 23118
PAIR_COUNT = 8


def render(template, row, jitter=True):
    angle, side, width = float(row['angle']), int(row['resolution']), float(row['stroke_width_32'])
    structure = corpus.template_to_structure(template)
    paths = structure.paths
    if jitter and int(row['jitter_attempt']) >= 0:
        seed = corpus.det(row['structure'], side, int(row['group']), 'jitter', int(row['jitter_attempt']))
        paths = corpus.case_paths_with_jitter(structure, random.Random(seed), .018, .12, .12)
    return labels.labelled(labels.cut(paths, template, angle, side, width), angle, side, width)


def connectivity(mask, points, rng):
    """Balance local ink routes and near misses at comparable endpoint distances."""
    ink = InkDistances.from_mask(mask.astype(bool))
    side = mask.shape[0]
    locations = np.floor((points.reshape(-1, 2) + 1) * side / 2).astype(int).clip(0, side - 1)
    distances = ((locations[:, None] - ink.cells[None, :, ::-1]) ** 2).sum(-1)
    nearest = distances.argmin(1)
    usable = distances[np.arange(len(locations)), nearest] <= 1
    coords = ink.cells[nearest, ::-1]
    a, b = np.triu_indices(len(coords), 1)
    norm = np.linalg.norm(coords[a] - coords[b], axis=-1)
    route = ink.paths[nearest[a], nearest[b]]
    same_stroke = a // points.shape[1] == b // points.shape[1]
    valid = usable[a] & usable[b] & (norm >= 3) & (norm <= 9)
    positive = np.flatnonzero(valid & same_stroke & (route <= 1.35 * norm + .5))
    # A break can lie within one vector path after rasterization. Reject the ambiguous band.
    negative = np.flatnonzero(valid & (route >= 1.85 * norm + 1))
    if not len(positive) or not len(negative):
        return None
    order = rng.permutation(negative)
    chosen = order[:PAIR_COUNT] if len(order) >= PAIR_COUNT else rng.choice(order, PAIR_COUNT, replace=True)
    closest = np.argmin(np.abs(norm[chosen, None] - norm[positive]) + rng.uniform(0, .05, (len(chosen), len(positive))), axis=1)
    indices = np.ravel(np.column_stack((positive[closest], chosen)))
    endpoints = np.stack((coords[a[indices]], coords[b[indices]]), 1)
    w = np.linspace(0, 1, 5)[None, :, None]
    xy = endpoints[:, :1] * (1 - w) + endpoints[:, 1:] * w
    return ((xy + .5) * (2. / side) - 1.).astype(np.float32)


def native(image):
    return trial.base.native_square((image < 128).astype(np.uint8))


def make_example(templates, row, points, index, candidates, rng):
    with Image.open(row['image_path']) as image:
        full = np.asarray(image.convert('L'))
    jitter, anchors = render(templates[candidates[0][2:]], row)
    side = int(row['resolution'])
    if labels.filt.topology(jitter, side) != labels.filt.topology(full, side):
        return None
    masks = [native(jitter), native(full)]
    coordinates = [connectivity(masks[0], anchors, rng), connectivity(masks[1], points, rng)]
    return (index, [candidates, candidates], masks, coordinates)


def edit_pair(templates, row, candidates, rng):
    rendered = [render(templates[n[2:]], row, jitter=False) for n in candidates[:2]]
    topology = [labels.filt.topology(mask, int(row['resolution'])) for mask, _ in rendered]
    if topology[0] == topology[1] or any(t[0] != 1 for t in topology):
        return None
    masks = [native(image) for image, _ in rendered]
    points = [connectivity(mask, anchors, rng) for mask, (_, anchors) in zip(masks, rendered)]
    return ([candidates, [candidates[1], candidates[0], *candidates[2:]]], masks, points)


def training_pool(templates, limit):
    rows = graph.views.read_table(graph.views.LABELS / 'CASES.tsv')
    with np.load(graph.views.LABELS / 'LABELS.npz', allow_pickle=False) as archive:
        names, counts, points = (archive[k] for k in ('names', 'edges', 'query'))
    sizes = dict(zip(names, counts))
    failed = set(json.loads((corpus.TEMPLATES / 'ROUNDTRIP.json').read_text())['summary']['failed'])
    connected = {n for n in templates if templates[n]['family_split'] == 'train'
                 and n not in failed
                 and graph.reference.canonical_counts(f'templates/{n}_template.png').startswith('1/')}
    rng = np.random.default_rng(SEED)
    options = defaultdict(list)
    for i, row in enumerate(rows):
        name = row['structure']
        if name in connected and row['length_applied'] == '1' and int(row['jitter_attempt']) >= 0 and verified(row):
            rivals = [n for n in row['visible_family_negatives'].split(',')
                      if n in connected and ((name == row['parent']) != (n == row['parent']))]
            if rivals:
                options[(name, row['resolution'])].append((i, rivals))
    roster = sorted(connected)
    output, interventions, used, counters = [], [], set(), set()
    keys = list(options)
    for position in rng.permutation(len(keys)):
        name, side = keys[position]
        for i, rivals in sorted(options[name, side], key=lambda option: rng.random()):
            row = rows[i]
            if row['source_case'] in used:
                continue
            rival = str(rng.choice(rivals))
            distractors = rng.choice([n for n in roster if templates[n]['family_parent'] != row['parent']], 2, replace=False)
            candidates = ['K:' + n for n in (name, rival, *distractors)]
            row = dict(row, image_path=str(corpus.OUT / row['image_path']))
            item = make_example(templates, row, points[i, :sizes[name]], i, candidates, rng)
            if item is not None:
                output.append(item)
                used.add(row['source_case'])
                pair_key = (*sorted(candidates[:2]), side)
                if len(interventions) < limit // 6 and pair_key not in counters:
                    reversal = edit_pair(templates, row, candidates, rng)
                    if reversal is not None:
                        interventions.append(('edit', *reversal))
                        counters.add(pair_key)
                break
        if len(output) == limit:
            break
    if len(output) < limit:
        raise ValueError(f'Only {len(output)} matched training inputs for limit {limit}')
    return output + interventions


def training_masks(examples, device):
    names = sorted({name for _, candidates, _, _ in examples for view in candidates for name in view})
    masks = np.stack([graph.topology.edited.inputs.variants.resize32_aspect(
        trial.base.load_frame(str(corpus.OUT / 'templates' / f'{n[2:]}_template.png'))) for n in names])
    return {name: i for i, name in enumerate(names)}, torch.as_tensor(masks[:, None], device=device, dtype=torch.float32)


class ConnectivityHead(nn.Module):
    def __init__(self):
        super().__init__()
        self.mlp = nn.Sequential(nn.Linear(5 * original.main.FEATURES_PER_LEVEL, 48), nn.SiLU(), nn.Linear(48, 1))

    def forward(self, projection, xy):
        route = F.grid_sample(projection.float(), xy, align_corners=False)
        forward = route.permute(0, 2, 3, 1).flatten(2)
        reverse = route.flip(-1).permute(0, 2, 3, 1).flatten(2)
        return .5 * (self.mlp(forward) + self.mlp(reverse)).squeeze(-1)


def observation(model, head, levels, xy, detach_projection=False):
    available = [j for j, points in enumerate(xy) if points is not None]
    if not available:
        return None
    target = torch.tensor(np.stack([xy[j] for j in available]), device=levels.device)
    projection = model.feature_projection[0](levels[available])
    return head(projection.detach() if detach_projection else projection, target)


def target(logits):
    return (torch.arange(logits.shape[-1], device=logits.device) % 2 == 0).expand_as(logits)


@torch.no_grad()
def cache_training(model, examples, masks, name_index, device):
    groups = defaultdict(list)
    for j, (_, candidates, pair, xy) in enumerate(examples):
        for variant, image in enumerate(pair):
            groups[image.shape[0]].append((j, variant, image, xy[variant], candidates[variant]))
    states = [torch.cat(part) for part in zip(*(model.template_state(m) for m in masks.split(48)))]
    cached = [None] * len(examples)
    for records in groups.values():
        for start in range(0, len(records), 24):
            part = records[start:start + 24]
            q = torch.tensor(np.stack([v[2] for v in part])[:, None], dtype=torch.float32, device=device)
            indices = torch.tensor([[name_index[n] for n in v[4]] for v in part], device=device)
            state = model.encode_query(q)
            projected, _, residual = model.compare(state, [v[indices] for v in states], 0.)
            for j, (case, variant, _, coordinates, _) in enumerate(part):
                if cached[case] is None:
                    cached[case] = [None, None]
                cached[case][variant] = (q[j], tuple(level[j].half() for level in state[0]), state[2][j].half(),
                                         projected[j].half(), residual[j], coordinates)
    return cached


def fit(model, head, source, head_state, cache, steps, batch, scheme, lr):
    model.load_state_dict(source)
    model.eval().requires_grad_(False)
    model.feature_projection.requires_grad_(True)
    model.gates.requires_grad_(True)
    model.scorer.requires_grad_(True)
    model.log_geom_gain.requires_grad_(True)
    head.load_state_dict(head_state)
    parameters = [p for p in model.parameters() if p.requires_grad] + list(head.parameters())
    optimizer = torch.optim.AdamW(parameters, lr=lr)
    rng = np.random.default_rng(SEED)
    history = []
    for step in range(1, steps + 1):
        optimizer.zero_grad(set_to_none=True)
        groups = defaultdict(list)
        for i in rng.choice(len(cache), batch, replace=False):
            pair = cache[i]
            groups[tuple(v[0].shape[-1] for v in pair)].append(pair)
        metrics = Counter()
        for group in groups.values():
            both, aux = [], []
            for view in zip(*group):
                q, levels, detail, projected, residual, xy = zip(*view)
                q = torch.stack(q)
                levels = [torch.stack(level).float() for level in zip(*levels)]
                logits = model.score(q, (levels, None, torch.stack(detail).float()),
                                     torch.stack(projected).float(), torch.stack(residual))
                both.append(logits)
                # Control probes learn to read each arm's feature maps independently.
                signal = observation(model, head, levels[0], xy, detach_projection=scheme != 'paired_connectivity')
                if signal is not None:
                    aux.append(F.binary_cross_entropy_with_logits(signal, target(signal).float()))
            logits = torch.cat(both)
            truth = torch.zeros_like(logits)
            truth[:, 0] = 1.
            rank = original.main.prior.objective(logits, truth)
            gaps = torch.stack([view[:, 0] - view[:, 1] for view in both])
            margin = F.softplus(.5 - gaps)
            pair_loss = margin.mean() if scheme == 'control' else margin.amax(0).mean()
            objective = rank + .5 * pair_loss
            auxiliary = torch.stack(aux).mean() if aux else logits.new_zeros(())
            loss = objective + auxiliary
            share = len(group) / batch
            (loss * share).backward()
            metrics.update(ranking=float(rank.detach()) * share, paired=float(pair_loss.detach()) * share,
                           connectivity=float(auxiliary.detach()) * share)
        nn.utils.clip_grad_norm_(parameters, 5., error_if_nonfinite=True)
        optimizer.step()
        if step == 1 or step % 20 == 0 or step == steps:
            history.append({'step': step, **metrics})
            print(json.dumps({'arm': scheme, **history[-1]}), flush=True)
    return history


def heldout(templates, base, device, directory):
    bank, probe = graph.reference.evaluation.bank_data(base, device)
    active = {n for n in bank['split']['val'] if graph.canonical_topology(n)[0] == 1}
    bank['split']['val'] = sorted(active)
    known = json.loads((OUT.parent / 'bq_kept_verified_review' / 'FACTORS.json').read_text())['matched_ranks']['full']
    indices = [i for i in probe if str(i) in known and bank['rows'][i]['structure'] in active]
    assert len(indices) == 320 and len(active) == 210
    bank = dict(bank, rows=list(bank['rows']))
    renders = OUT.parent / 'bq_kept_factor_diag' / 'cases' / 'jitter' / 'true'
    views = {'jitter': {}, 'full': {i: i for i in indices}}
    relations, jobs, family, pairs = {}, defaultdict(list), defaultdict(list), {}
    for name in sorted(active):
        t = templates[name[2:]]
        family[t['family_parent']].append(name[2:])
    rng = np.random.default_rng(SEED + 9)
    for i in indices:
        row = bank['rows'][i]
        n, parent = row['structure'][2:], row['parent'][2:]
        jitter_index = len(bank['rows'])
        before = renders / f'{i}.png'
        bank['rows'].append(dict(row, image_path=str(before)))
        views['jitter'][i] = jitter_index
        image, anchors = render(templates[n], dict(row, structure=n))
        with Image.open(before) as expected:
            assert np.array_equal(image, np.asarray(expected)), i
        relations[jitter_index] = connectivity(native(image), anchors, rng)
        jobs[n, int(row['resolution']), int(row['group'])].append(
            dict(row, structure=n, parent=parent, index=i))
    labels.init(templates, jobs, family)
    for key in jobs:
        replayed, _ = labels.job(key)
        for row, anchor in replayed:
            index = row['index']
            mask = trial.base.load_frame(row['image_path'])
            relations[index] = connectivity(mask, anchor, rng)
    edits = {}
    structures = OUT.parent / 's200_local_template_variants_v1' / 'structures.json'
    for variant in json.loads(structures.read_text(encoding='utf-8')):
        edits[variant['id']] = {edit['operation'] for edit in variant['edits']}

    # Paired canonical render of parent and edited child at the same input pose.
    edit_dir = directory / 'edit_views'
    edit_dir.mkdir(exist_ok=True)
    seen = set()
    for i in indices:
        row = bank['rows'][i]
        child, parent = row['structure'][2:], row['parent'][2:]
        operations = edits.get(child, set())
        key = child, row['resolution']
        if ('K:' + parent not in active or key in seen or
                not operations.intersection({'remove_short_edge', 'cut_edge_middle', 'open_closed_outline'})):
            continue
        rendered = [render(templates[n], dict(row, structure=n), jitter=False)[0] for n in [parent, child]]
        topology = [labels.filt.topology(mask, int(row['resolution'])) for mask in rendered]
        if topology[0] == topology[1] or any(t[0] != 1 for t in topology):
            continue
        seen.add(key)
        pair = []
        for n, mask in zip([parent, child], rendered):
            case_id = len(bank['rows'])
            path = edit_dir / f'{case_id}.png'
            Image.fromarray(mask).save(path)
            bank['rows'].append(dict(row, structure='K:' + n, image_path=str(path)))
            pair.append(case_id)
        pairs[i] = pair
    return bank, views, relations, pairs


@torch.inference_mode()
def relation_probe(model, head, bank, relations, device):
    items = [(i, ()) for i, xy in relations.items() if xy is not None]
    stats = defaultdict(list)
    for part in original.main.post.frozen.grouped_batches(bank, items, 24):
        q = original.previous.batch_queries(bank, part, device)
        signal = observation(model, head, model.features(q)[0], [relations[i] for i, _ in part])
        correct = (signal > 0) == target(signal)
        logits = signal.cpu().numpy()
        for j, (i, _) in enumerate(part):
            values = (int(correct[j].sum()), len(correct[j]), i, (logits[j, 0::2] > logits[j, 1::2]).sum())
            stats['all'].append(values)
            stats[str(bank['rows'][i]['resolution'])].append(values)
    return {k: {'cases': len(v), 'correct': sum(r[0] for r in v), 'labels': sum(r[1] for r in v),
                'correct_distance_matched_pairs': int(sum(r[3] for r in v))}
            for k, v in stats.items()}


def evaluate(model, data, views, edits, evidence_bank, device):
    results, rows = {}, {}
    topological = graph.topology.edited
    # Evaluate the exact existing BQ ranking and BQ + graph pipeline on the same bank.
    for condition, idx in views.items():
        ids = {case: key for key, case in idx.items()}
        evidence = graph.add_evidence(data, graph.base_shortlists(model, data, list(ids), device), evidence_bank)
        outcome = {}
        for row in evidence:
            scores, relations = np.array(row['scores']), np.array(row['relations'])
            guess = row['candidates'][np.argmax(scores + 8 * relations)]
            outcome[ids[row['index']]] = {'truth': row['structure'], 'bq': row['candidates'][0], 'bq_graph': guess,
                                         'retrieved': row['structure'] in row['candidates']}
        rows[condition] = outcome
        results[condition] = {'cases': len(outcome), 'retrieved': sum(r['retrieved'] for r in outcome.values())}
        for method in ('bq', 'bq_graph'):
            results[condition][method] = sum(r[method] == r['truth'] for r in outcome.values())
    results['flips'] = {}
    for method in ('bq', 'bq_graph'):
        clean = {i for i, row in rows['jitter'].items() if row[method] == row['truth']}
        altered = {i for i, row in rows['full'].items() if row[method] == row['truth']}
        results['flips'][method] = {'lost': len(clean - altered), 'gained': len(altered - clean)}

    edit_indices = [i for pair in edits.values() for i in pair]
    contrast = {i: [data['rows'][j]['structure']] for pair in edits.values() for i, j in [pair, pair[::-1]]}
    cache = topological.correction.validation_bank(data, topological.correction.build_raster_bank(data['target_masks']))
    altered = trial.evaluate(model, None, data, edit_indices, device, choose=topological.audit.choose_angles(cache),
                             calibrate=topological.audit.old_rank, quarters=(0,), contrasts={'edit_margin': contrast})
    margins = {r['index']: r['edit_margin'] for r in altered}
    results['edit_reversal'] = {'pairs': len(edits), 'both_signs_correct': sum(all(margins[i] > 0 for i in pair) for pair in edits.values()),
                                'correct_sides': sum(v > 0 for v in margins.values()), 'median_margin': float(np.median(list(margins.values())))}
    return results, rows


def run(args):
    started = time.monotonic()
    directory = OUT / args.run
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / 'RESULTS.json').exists():
        raise FileExistsError(directory / 'RESULTS.json')
    device, base, _, model, _ = trial.prepare()
    source = torch.load(SOURCE, map_location='cpu', weights_only=True)['model']
    model.load_state_dict(source)
    templates = json.loads((corpus.TEMPLATES / 'templates.json').read_text(encoding='utf-8'))
    examples = training_pool(templates, args.pool)
    name_index, masks = training_masks(examples, device)
    cache = cache_training(model, examples, masks, name_index, device)
    train_stats = {'groups': len(cache), 'edit_reversals': sum(example[0] == 'edit' for example in examples),
                   'images_with_relation_labels': sum(x[-1] is not None for pair in cache for x in pair)}
    print(json.dumps({'training_pool': train_stats}), flush=True)
    data, views, relations, edits = heldout(templates, base, device, directory) if not args.smoke else (None, None, None, None)
    head = ConnectivityHead().to(device)
    head_state = copy.deepcopy(head.state_dict())
    bank = graph.GraphBank()
    report = {'protocol': {'checkpoint': str(SOURCE), 'steps': args.steps, 'batch_pairs': args.batch,
                           'lr': args.lr, 'seed': SEED, 'training_pool': train_stats, 'frozen_shared_encoder_and_alignment': True,
                           'topology_loss_weight': 1., 'paired_rank_loss_weight': .5}}
    for kind in ('initial', 'control', 'paired', 'paired_connectivity'):
        history = []
        if kind != 'initial':
            history = fit(model, head, source, head_state, cache, args.steps, args.batch, kind, args.lr)
            torch.save({'model': model.state_dict(), 'connectivity_probe': head.state_dict()},
                       directory / (kind.upper() + '.pt'))
        elif args.smoke:
            continue
        if args.smoke:
            continue
        metrics, rows = evaluate(model, data, views, edits, bank, device)
        probe = relation_probe(model, head, data, relations, device) if kind != 'initial' else None
        report[kind] = {'ranking': metrics, 'probe': probe, 'training': history}
        (directory / (kind.upper() + '_ROWS.json')).write_text(json.dumps(rows), encoding='utf-8')
        (directory / 'PROGRESS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps({'arm': kind, 'ranking': metrics, 'probe': probe}), flush=True)
        if kind == 'initial':
            assert metrics['jitter']['bq_graph'] == 271 and metrics['full']['bq_graph'] == 215, metrics
    report['seconds'] = round(time.monotonic() - started, 1)
    (directory / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--pool', type=int, default=768)
    parser.add_argument('--batch', type=int, default=32)
    parser.add_argument('--lr', type=float, default=2e-4)
    parser.add_argument('--smoke', action='store_true')
    run(parser.parse_args())
