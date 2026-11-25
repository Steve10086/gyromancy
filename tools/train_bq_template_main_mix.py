#!/usr/bin/env python3
"""Compare S200 and S200-plus-old templates with matched full-project training."""

import argparse
import copy
import json
import math
import time
from collections import defaultdict

import numpy as np
import torch
from torch.nn import functional as F

import topo_bq_sync_pretrain as sync
import topo_bq_sync_pretrain_corpus_symbolic as symbolic
import train_bq_template_main as main


post, prior, trial, transfer = main.post, main.prior, main.trial, main.transfer
OUT = main.OUT.parent / 'bq_template_main_s200_mix_400'
SEED = main.SEED + 19
STEPS = 400
PROJECT_PER_STEP = 24
SYNTHETIC_PER_STEP = 12
SIBLING_SOURCES_PER_STEP = 4
NEGATIVES = 7
ARMS = ('s200', 's200_plus_old')


def load_corpus(path, device):
    saved_root = sync.corpus.OUT
    try:
        sync.corpus.OUT = path
        data = sync.load_data(device)
    finally:
        sync.corpus.OUT = saved_root
    if post.sha(path / 'manifest.tsv') != json.loads((path / 'AUDIT.json').read_text())['manifest_sha256']:
        raise ValueError(f'Changed manifest: {path}')
    return data


def epoch_stream(items, seed):
    rng = np.random.default_rng(seed)
    while True:
        for index in rng.permutation(len(items)):
            yield items[index]


class Synthetic:
    def __init__(self, base, device):
        s200 = load_corpus(symbolic.ARMS['S200'], device)
        old = load_corpus(symbolic.EXISTING, device)
        self.categories = {'branch': [n for n in s200['split']['train'] if n.startswith('b')],
                           'symbolic': [n for n in s200['split']['train'] if n.startswith('sy')],
                           'old_graph': [n for n in old['split']['train'] if n.startswith('s')]}
        if any(len(group) != 160 for group in self.categories.values()):
            raise ValueError('Expected 160 training templates in each unique family')
        if set(self.categories['branch']) != {n for n in old['split']['train'] if n.startswith('b')}:
            raise ValueError('The shared branch split differs between corpora')
        self.records = {}
        names, masks = [], []
        for category, group in self.categories.items():
            source = old if category == 'old_graph' else s200
            for name in group:
                rows = source['groups'][name]
                paths = [(source['corpus'] / source['rows'][i]['image_path']).resolve() for i in rows]
                if len(paths) != 144 or any(source['rows'][i]['split'] != 'train' for i in rows):
                    raise ValueError('Unexpected synthetic source split')
                mask = source['target_masks'][source['name_index'][name]]
                if category == 'branch':
                    before = [(old['corpus'] / old['rows'][i]['image_path']).resolve() for i in old['groups'][name]]
                    if paths != before or not mask.equal(old['target_masks'][old['name_index'][name]]):
                        raise ValueError('Branch templates are not identical')
                self.records[name] = paths
                names.append(name)
                masks.append(mask)
        if len(names) != len(set(names)):
            raise ValueError('The synthetic bank contains duplicate templates')
        self.ids = {name: i for i, name in enumerate(names)}
        self.masks = torch.stack(masks)
        self.device = device
        self.selector = main.distill.selector_for(base, self.masks)
        self.selector.render_local = False
        self.neighbors = self.build_neighbors()
        self.exposure = {arm: defaultdict(set) for arm in ARMS}

    def build_neighbors(self):
        masks = F.adaptive_avg_pool2d(self.masks.float(), (16, 16))
        bank = F.normalize(masks.flatten(1), dim=1)
        all_cos = torch.stack([bank @ F.normalize(masks.rot90(k, (-2, -1)).flatten(1), dim=1).T
                               for k in range(4)]).amax(0).cpu().numpy()
        groups = self.categories
        neighbors = {}
        for name, index in self.ids.items():
            family = 'old_graph' if name in groups['old_graph'] else 'symbolic'
            bank_ids = [self.ids[other] for other in groups['branch'] + groups[family] if other != name]
            ordered = sorted(bank_ids, key=lambda other: (-all_cos[index, other], other))
            neighbors[name] = (ordered[:24], ordered[24:])
        return neighbors

    def examples(self, names, seed):
        rng = np.random.default_rng(seed)
        result = []
        for name in names:
            near, random = self.neighbors[name]
            candidates = [self.ids[name], *rng.choice(near, 3, replace=False).tolist(),
                          *rng.choice(random, NEGATIVES - 3, replace=False).tolist()]
            path = self.records[name][int(rng.integers(len(self.records[name])))]
            result.append((name, path, candidates))
        return result

    @torch.no_grad()
    def prepare(self, samples):
        grouped = defaultdict(list)
        for _, path, ids in samples:
            frame = main.local.rec.base.load_frame(str(path))
            grouped[frame.shape].append((frame, ids))
        result = []
        for items in grouped.values():
            frames, ids = zip(*items)
            query = torch.from_numpy(np.stack(frames)).to(self.device).float()[:, None]
            ids = torch.tensor(ids, device=self.device)
            self.selector.align(query, self.selector.query_tokens(query), ids)
            projected = transfer.project(self.masks[ids], self.selector.poses, query.shape[-1])
            result.append((query, projected))
        return result

    def record(self, arm, samples):
        for name, path, _ in samples:
            self.exposure[arm][name].add(path)

    def audit(self, arm):
        return {category: {'eligible_templates': len(names) if arm != 's200' or category != 'old_graph' else 0,
                           'seen_templates': sum(name in self.exposure[arm] for name in names),
                           'distinct_cases_seen': sum(len(self.exposure[arm].get(name, ())) for name in names)}
                for category, names in self.categories.items()}


def train_step(model, optimizer, project_batches, synthetic_batches, sibling_batches):
    model.train()
    optimizer.zero_grad(set_to_none=True)
    summary = {'project': 0., 'synthetic': 0., 'same_outline': 0.}
    for _, query, masks, truth in project_batches:
        logits, _ = model(query, masks)
        loss = F.cross_entropy(logits, truth)
        share = len(query) / PROJECT_PER_STEP
        (loss * .5 * share).backward()
        summary['project'] += float(loss.detach()) * share
    for query, masks in synthetic_batches:
        logits, _ = model(query, masks)
        truth = torch.zeros(len(query), dtype=torch.long, device=query.device)
        loss = F.cross_entropy(logits, truth)
        share = len(query) / SYNTHETIC_PER_STEP
        (loss * .25 * share).backward()
        summary['synthetic'] += float(loss.detach()) * share
    for query, masks, labels in sibling_batches:
        logits, _ = model(query, masks)
        loss = prior.objective(logits, labels)
        share = len(query) / (3 * SIBLING_SOURCES_PER_STEP)
        (loss * .25 * share).backward()
        summary['same_outline'] += float(loss.detach()) * share
    torch.nn.utils.clip_grad_norm_(model.parameters(), 5., error_if_nonfinite=True)
    optimizer.step()
    return summary


@torch.no_grad()
def prepare_siblings(data, groups, poses, device):
    masks = data['target_masks']
    rows = []
    for names, ids, variants in trial.batches(data, groups, device):
        query = variants.flatten(0, 1)
        pose = main.local.known_poses(poses, names, device)[:, None].expand(-1, 2, -1)
        projected = transfer.project(masks[ids].repeat_interleave(3, 0), pose, query.shape[-1])
        labels = query.new_tensor(((1., 0.), (0., 1.), (.5, .5))).repeat(len(variants), 1)
        rows.append((query, projected, labels))
    return rows


def choose_splits(ordinary, device):
    train = [i for name in ordinary['split']['train'] for i in ordinary['groups'][name]]
    bank = [ordinary['name_index'][name] for name in ordinary['split']['train']]
    reserve = post.subset(ordinary, ordinary['split']['val'], 32, post.SEED + 9)
    dev = reserve[::4]
    excluded = set(reserve)
    valid = [i for name in ordinary['split']['val'] for i in ordinary['groups'][name] if i not in excluded]
    reused = post.load_reused_test(ordinary, device)
    old = list(range(len(reused['rows'])))
    return {'train': main.PoseCache(ordinary, train, bank, 'FULL_PROJECT_60', device),
            'dev': main.PoseCache(ordinary, dev, range(len(ordinary['names'])), 'DEV_70', device),
            'heldout_70': main.PoseCache(ordinary, valid, range(len(ordinary['names'])), 'HELDOUT_70', device),
            'old_test_88': main.PoseCache(reused, old, range(len(reused['names'])), 'OLD_TEST_88', device)}


@torch.no_grad()
def sample_project_batches(cache, indices, count, rng):
    data = cache.data
    bank = cache.bank.tolist()
    lookup = {candidate: offset for offset, candidate in enumerate(bank)}
    rows = {}
    for i in indices:
        positive = lookup[data['name_index'][data['rows'][i]['symbol']]]
        negatives = rng.choice(len(bank) - 1, count - 1, replace=False)
        negatives += negatives >= positive
        order = rng.permutation([positive, *negatives.tolist()])
        target = int((order == positive).nonzero()[0].item())
        rows[i] = (order.tolist(), target)

    masks = data['target_masks'][cache.bank]
    items = [(i, rows[i][0]) for i in indices]
    for part in post.frozen.grouped_batches(data, items, 12):
        query = prior.images(data, part, cache.device)
        candidates = torch.tensor([offsets for _, offsets in part], device=cache.device)
        case_rows = torch.tensor([cache.route[i] for i, _ in part], device=cache.device)
        poses = cache.poses[case_rows[:, None], candidates]
        projected = transfer.project(masks[candidates], poses, query.shape[-1])
        answers = torch.tensor([rows[i][1] for i, _ in part], device=cache.device)
        yield part, query, projected, answers


def save_state(model, optimizer, step, history, key, path):
    temp = path.with_suffix('.tmp')
    torch.save({'model': model.state_dict(), 'optimizer': optimizer.state_dict(), 'step': step,
                'history': history, 'key': key}, temp)
    temp.replace(path)


def run(project_candidates=None):
    torch.set_num_threads(1)
    transfer.trial.rigid.shared.configure()
    transfer.trial.staged.SWEEP.install_cache()
    transfer.trial.CAP.base.previous.seed_everything(SEED)
    device = torch.device('cuda')
    arms = ARMS if project_candidates is None else ('s200_plus_old',)
    out = OUT if project_candidates is None else OUT.parent / f'{OUT.name}_random_project_{project_candidates}'
    out.mkdir(parents=True, exist_ok=True)
    path = out / 'RESULTS.json'
    if path.exists():
        raise FileExistsError(path)
    start = time.monotonic()
    ordinary, siblings = prior.load_corpus(device)
    base = prior.checkpoint_model(device).eval()
    initial = main.Matcher(base.bq).to(device)
    models = {arm: copy.deepcopy(initial) for arm in arms}
    optimizers = {arm: torch.optim.AdamW(model.parameters(), lr=4e-4, weight_decay=post.WD)
                  for arm, model in models.items()}
    caches = choose_splits(ordinary, device)
    if project_candidates is not None and not 2 <= project_candidates < len(caches['train'].bank):
        raise ValueError('Random project candidate count must be at least 2 and below the full bank size')
    previous_out = main.OUT
    main.OUT = OUT
    try:
        caches['train'].build(base)
    finally:
        main.OUT = previous_out
    caches['dev'].build(base)
    synth = Synthetic(base, device)
    paired = trial.sources(siblings, 'train')
    reference = json.loads((main.local.outline.reference.OUT / 'VERIFIED_POSES.json').read_text())
    project_stream = epoch_stream(list(caches['train'].route), SEED + 1)
    streams = {category: epoch_stream(group, SEED + 10 + i) for i, (category, group) in enumerate(synth.categories.items())}
    rng = np.random.default_rng(SEED + 21)
    candidate_rng = np.random.default_rng(SEED + 33)
    history = {arm: [] for arm in arms}
    best = {arm: (-1, -1) for arm in arms}
    visited_project = set()
    for step in range(STEPS):
        project = [next(project_stream) for _ in range(PROJECT_PER_STEP)]
        visited_project.update(project)
        branch = [next(streams['branch']) for _ in range(6)]
        symbols = [next(streams['symbolic']) for _ in range(6)]
        graphs = [next(streams['old_graph']) for _ in range(3)]
        chosen_pairs = [paired[i] for i in rng.choice(len(paired), SIBLING_SOURCES_PER_STEP, replace=False)]
        if project_candidates is None:
            raw_project = list(caches['train'].batches(project, 12))
        else:
            raw_project = list(sample_project_batches(caches['train'], project, project_candidates, candidate_rng))
        raw_siblings = prepare_siblings(siblings, chosen_pairs, reference, device)
        common_samples = synth.examples(branch + symbols[:3], [SEED, step, 1])
        common = synth.prepare(common_samples)
        for arm in arms:
            extra = symbols[3:] if arm == 's200' else graphs
            addition = synth.examples(extra, [SEED, step, 2])
            synth.record(arm, common_samples + addition)
            rate = 6e-5 + 3.4e-4 * min(1., (step + 1) / 20) * .5 * (1 + math.cos(math.pi * step / STEPS))
            opt = optimizers[arm]
            opt.param_groups[0]['lr'] = rate
            losses = train_step(models[arm], opt, raw_project, common + synth.prepare(addition), raw_siblings)
            if (step + 1) % 50 == 0:
                dev = main.rank(models[arm], caches['dev'], list(caches['dev'].route))['new_main']
                key = (dev['top1'], dev['top3'])
                stats = {'step': step + 1, 'loss': losses, 'dev': dev, 'seconds': round(time.monotonic() - start, 1)}
                history[arm].append(stats)
                if key > best[arm]:
                    best[arm] = key
                    save_state(models[arm], opt, step + 1, history[arm], key, out / f'{arm}_BEST.pt')
                save_state(models[arm], opt, step + 1, history[arm], key, out / f'{arm}_LAST.pt')
                print(json.dumps({'arm': arm, **stats}), flush=True)
    if visited_project != set(caches['train'].route):
        raise ValueError('The full project training epoch was not covered')
    for label in ('heldout_70', 'old_test_88'):
        caches[label].build(base)
    training_probe = post.subset(ordinary, ordinary['split']['train'], 16, SEED + 30)
    report = {'steps': STEPS, 'batch': PROJECT_PER_STEP + SYNTHETIC_PER_STEP + 3 * SIBLING_SOURCES_PER_STEP,
              'project_candidates': project_candidates or len(caches['train'].bank),
              'sampling': 'full training bank' if project_candidates is None else 'positive plus online uniform negatives',
              'project_unique_cases': len(visited_project), 'project_probe_cases': len(training_probe),
              'synthetic_draws_per_arm': STEPS * SYNTHETIC_PER_STEP,
              'synthetic_mix': {'s200': '6 branch + 6 symbolic', 's200_plus_old': '6 branch + 3 symbolic + 3 old graph'},
              'heldout_protocol': 'same original project splits and candidate banks', 'arms': {}}
    if project_candidates is not None and (OUT / 'RESULTS.json').exists():
        baseline = json.loads((OUT / 'RESULTS.json').read_text(encoding='utf-8'))
        report['fixed_project_reference'] = baseline['arms']['s200_plus_old']['metrics']
    for arm in arms:
        entry = {'exposure': synth.audit(arm), 'history': history[arm], 'metrics': {}}
        for kind in ('BEST', 'LAST'):
            checkpoint = torch.load(out / f'{arm}_{kind}.pt', map_location=device, weights_only=True)
            model = models[arm]
            model.load_state_dict(checkpoint['model'])
            metrics = {'step': checkpoint['step'],
                       'training_probe': main.rank(model, caches['train'], training_probe)['new_main']}
            for label in ('heldout_70', 'old_test_88'):
                cache = caches[label]
                metrics[label] = main.rank(model, cache, list(cache.route))['new_main']
            entry['metrics'][kind] = metrics
            print(json.dumps({'arm': arm, 'checkpoint': kind, **metrics}), flush=True)
        report['arms'][arm] = entry
    report['seconds'] = round(time.monotonic() - start, 1)
    path.write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-candidates', type=int,
                        help='Train the mixed arm using an online subset of this size for project cases')
    run(parser.parse_args().project_candidates)
