"""Isolate the effect of same-outline negatives and missing-evidence targets."""

import csv
import hashlib
import json
import math

import numpy as np
import torch
import torch.nn.functional as F

import bq_same_outline_corpus as corpus
import train_bq_posttrain_junction_refiner as trial


OUT = corpus.OUT
post, rec = trial.post, trial.rec
SOURCE = OUT.parent / 'bq_quadrant_posttrain_symbolic_S200' / 'MAIN_SELECTION_BEST.pt'
FIELD = trial.OUT / 'pixel.pt'
ARMS = ('random', 'hard_forced', 'hard_ambiguity')
STEPS = 150
BATCH = 32
MICROBATCH = 8
CANDIDATES = 4
SEED = 63819


def checkpoint_model(device):
    scorer = post.Matcher().to(device)
    state = trial.staged.read(SOURCE)['model']
    scorer.bq.load_state_dict({key.removeprefix('bq.'): value for key, value in state.items() if key.startswith('bq.')}, strict=True)
    field = trial.staged.load_model(trial.staged.read(FIELD), device).eval().requires_grad_(False)
    scorer.aligner = trial.rigid.local.RefinedWarp(field).to(device).eval()
    return scorer


def load_corpus(device):
    old = post.load_data(post.MAIN_DATA, device)
    records = json.loads((corpus.CORPUS / 'templates.json').read_text(encoding='utf8'))
    count = len(old['target_masks'])
    templates = {(item['family'], item['variant']): count + i for i, item in enumerate(records)}
    generated = torch.from_numpy(np.stack([post.resize32_aspect(rec.base.load_frame(str(corpus.CORPUS / item['path'])))
                                          for item in records])).to(device)[:, None].float()
    for item in records[::3]:
        name = item['family']
        a, b, common = [generated[templates[name, kind] - count, 0].cpu().numpy() > 0 for kind in ('a', 'b', 'common')]
        if not corpus.matched_outline((a, b, common)):
            raise ValueError(f'BQ preprocessing changed a matched outline: {name}')
    with (corpus.CORPUS / 'manifest.tsv').open(newline='', encoding='utf8') as file:
        rows = list(csv.DictReader(file, delimiter='\t'))
    offset = len(old['rows'])
    partitions = {p: [offset + i for i, row in enumerate(rows) if row['split'] == p] for p in corpus.FAMILIES}
    old_train = [i for symbol in old['split']['train'] for i in old['groups'][symbol]]
    real_rows = [{**row, 'image_path': str((old['corpus'] / row['image_path']).resolve())} for row in old['rows']]
    new_rows = [{**row, 'image_path': str((corpus.CORPUS / row['image_path']).resolve())} for row in rows]
    data = {'rows': real_rows + new_rows, 'corpus': rec.base.ROOT, 'templates_by_family': templates,
            'target_masks': torch.cat((old['target_masks'].float(), generated)), 'partitions': partitions,
            'old_train': old_train, 'old_indices': old['name_index'], 'old_names': sorted(old['split']['train']),
            'new_names': sorted({row['family'] for row in rows if row['split'] == 'train'})}
    return old, data


def pairs(data, iteration, arm):
    rng = np.random.default_rng([SEED, iteration])
    ordinary = rng.choice(data['old_train'], size=BATCH // 2, replace=False)
    synthetic = rng.choice(data['partitions']['train'], size=BATCH // 2, replace=False)
    result = []
    for i in ordinary:
        name = data['rows'][i]['symbol']
        other = rng.choice([name2 for name2 in data['old_names'] if name2 != name], CANDIDATES - 1, replace=False)
        ids = [data['old_indices'][kind] for kind in (name, *other)]
        result.append((int(i), ids, (1., 0., 0., 0.)))
    names = data['templates_by_family']
    for i in synthetic:
        sample = data['rows'][i]
        family, variant = sample['family'], sample['variant']
        # Use the same hidden side and random candidates for all arms.
        hidden = rng.choice(('a', 'b'))
        positive = hidden if variant == 'missing' else variant
        sibling = 'a' if positive == 'b' else 'b'
        other = rng.choice([family2 for family2 in data['new_names'] if family2 != family], CANDIDATES - 1, replace=False)
        kinds = rng.choice(('a', 'b'), size=CANDIDATES - 1)
        randoms = [names[f, v] for f, v in zip(other, kinds)]
        negatives = randoms if arm == 'random' else [names[family, sibling], *randoms[1:]]
        target = (.5, .5, 0., 0.) if arm == 'hard_ambiguity' and variant == 'missing' else (1., 0., 0., 0.)
        result.append((int(i), [names[family, positive], *negatives], target))
    return result


def objective(logits, target):
    logits = logits.float()
    ce = -(target * logits.log_softmax(-1)).sum(-1).mean()
    return ce + .5 * F.binary_cross_entropy_with_logits(logits, target)


def images(data, batch, device):
    return torch.cat([rec.base.get_query(data, i, device) for i, *_ in batch])


def train_step(model, data, batch, opt, scaler, device):
    chunks = post.frozen.grouped_batches(data, batch, MICROBATCH)
    for _ in range(16):
        model.train()
        opt.zero_grad(set_to_none=True)
        total = 0.
        for part in chunks:
            query = images(data, part, device)
            ids = torch.tensor([ids for _, ids, _ in part], device=device)
            targets = torch.tensor([target for _, _, target in part], device=device)
            with torch.autocast(device_type='cuda', dtype=torch.float16):
                logits, _ = model.score_pairs(query, ids, data['target_masks'])
                loss = objective(logits, targets)
            if not torch.isfinite(loss):
                raise ValueError('non-finite BQ loss')
            share = len(part) / len(batch)
            scaler.scale(loss * share).backward()
            total += float(loss.detach()) * share
        scaler.unscale_(opt)
        norm = torch.nn.utils.clip_grad_norm_(model.bq.parameters(), rec.base.previous.BQ_CLIP)
        if not torch.isfinite(norm):
            scaler.update(new_scale=scaler.get_scale() / 2)
            continue
        scaler.step(opt)
        scaler.update()
        return total
    raise RuntimeError('AMP did not stabilize')


def summarize(records):
    clean = [row for row in records if row['variant'] != 'missing']
    missing = [row for row in records if row['variant'] == 'missing']
    margins = [row['logit_a'] - row['logit_b'] if row['variant'] == 'a' else row['logit_b'] - row['logit_a'] for row in clean]
    absent = np.abs([row['logit_a'] - row['logit_b'] for row in missing])
    return {'clear_cases': len(clean), 'clear_correct': sum(m > 0 for m in margins),
            'clear_margin': float(np.mean(margins)), 'clear_pair_probability': float(np.mean([stable_prob(m) for m in margins])),
            'missing_cases': len(missing), 'missing_abs_margin': float(absent.mean()),
            'missing_more_than_1_logit_gap': int((absent > 1).sum()),
            'missing_pair_confidence': float(np.mean([stable_prob(m) for m in absent]))}


def stable_prob(logit):
    return 1 / (1 + math.exp(-max(-60., min(60., logit))))


@torch.inference_mode()
def hard_evaluate(model, data, split, device, *, shared=False, csv_path=None):
    model.eval()
    lookup = data['templates_by_family']
    rows = data['rows']
    items = [(i, [lookup[rows[i]['family'], side] for side in ('a', 'b')]) for i in data['partitions'][split]]
    details = []
    for part in post.frozen.grouped_batches(data, items, MICROBATCH):
        q = images(data, part, device)
        ids = torch.tensor([ids for _, ids in part], device=device)
        if not shared:
            logits, views = model.score_pairs(q, ids, data['target_masks'])
        else:
            source = torch.tensor([[lookup[rows[i]['family'], 'common']] for i, _ in part], device=device)
            aligned, views = model.aligner.align(q, model.aligner.query_tokens(q), source)
            qmaps = [m.repeat_interleave(2, dim=0) for m in model.bq.encode(aligned, None)]
            tmaps = model.bq.encode(data['target_masks'][ids.flatten()], None)
            logits = model.bq.score_maps(qmaps, None, tmaps, None).reshape(-1, 2)
        for ((i, _), (first, second), view) in zip(part, logits.cpu().tolist(), views.cpu().tolist()):
            row = rows[i]
            details.append({**{name: row[name] for name in ('family', 'source_case', 'resolution', 'angle', 'variant')},
                            'logit_a': first, 'logit_b': second, 'views': view})
    if csv_path:
        trial.probe.write_csv(csv_path, details)
    return {**summarize(details), 'by_resolution': {str(side): summarize([row for row in details if int(row['resolution']) == side])
                                                   for side in corpus.RESOLUTIONS}}


def ordinary_evaluate(model, data, device, name):
    avoid = set(post.subset(data, data['split']['val'], 32, post.SEED + 9))
    rng = np.random.default_rng(11931)
    indices = [int(i) for group in sorted(data['split']['val'])
               for i in rng.choice([i for i in data['groups'][group] if i not in avoid], 32, replace=False)]
    model.aligner.cache_templates(data['target_masks'])
    return post.main_evaluate(model, data, indices, device, query_batch=8, chunk=14, csv_path=OUT / f'ORDINARY_{name}.csv')


def preflight(model, data, device):
    a, b, c = [pairs(data, 0, arm) for arm in ARMS]
    assert [i for i, *_ in a] == [i for i, *_ in b] == [i for i, *_ in c]
    assert len(a) == BATCH and all(len(ids) == len(set(ids)) == CANDIDATES for i, ids, target in c)
    assert any(target[:2] == (.5, .5) for _, _, target in c)
    equal = torch.zeros((1, 4), device=device)
    separated = equal.new_tensor([[3., -3., 0., 0.]])
    mix = equal.new_tensor([[.5, .5, 0, 0]])
    assert objective(separated, mix) > objective(equal, mix)
    before = model.bq.relation[-1].weight.detach().clone()
    opt = torch.optim.AdamW(model.bq.parameters(), lr=1e-4)
    train_step(model, data, c, opt, torch.amp.GradScaler('cuda'), device)
    assert not torch.equal(before, model.bq.relation[-1].weight.detach())
    assert all(v.grad is None for v in model.aligner.parameters())
    print(json.dumps({'preflight': 'matched query batches, soft target prefers a tie, only scorer updated', 'batch': BATCH}), flush=True)


def train(model, data, device, arm):
    trial.CAP.base.previous.seed_everything(SEED)
    opt = torch.optim.AdamW(model.bq.parameters(), lr=1.5e-4, weight_decay=post.WD)
    scaler = torch.amp.GradScaler('cuda')
    path = OUT / f'{arm}.pt'
    config = {'arm': arm, 'steps': STEPS, 'batch': BATCH, 'microbatch': MICROBATCH, 'candidates': CANDIDATES,
              'field': str(FIELD), 'scorer': str(SOURCE), 'corpus_manifest': hashlib.sha256((corpus.CORPUS / 'manifest.tsv').read_bytes()).hexdigest()}
    history, current = [], 0
    if path.exists():
        saved = trial.staged.read(path)
        if saved['config'] != config:
            raise ValueError(f'checkpoint experiment changed: {arm}')
        trial.CAP.restore(saved, model, opt, scaler)
        current, history = saved['step'], saved['history']
    for index in range(current, STEPS):
        for group in opt.param_groups:
            group['lr'] = 2e-5 + 1.3e-4 * min(1., (index + 1) / 10) * .5 * (1 + math.cos(math.pi * index / STEPS))
        loss = train_step(model, data, pairs(data, index, arm), opt, scaler, device)
        if (index + 1) % 50 == 0:
            scores = hard_evaluate(model, data, 'dev', device)
            stats = {'step': index + 1, 'train_loss': loss, **{k: scores[k] for k in ('clear_correct', 'clear_cases', 'missing_abs_margin')}}
            history.append(stats)
            trial.CAP.save(path, model, opt, scaler, index + 1, history, None, index + 1, config)
            print(json.dumps({'arm': arm, **stats}), flush=True)
    return history


def main():
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    old, data = load_corpus(device)
    model = checkpoint_model(device)
    model.aligner.cache_templates(data['target_masks'])
    preflight(model, data, device)
    report = {'protocol': {'steps': STEPS, 'batch': BATCH, 'same_outline_fraction': .5, 'candidates': CANDIDATES,
                           'scorer': str(SOURCE), 'frozen_field': str(FIELD)}, 'arms': {}}
    path = OUT / 'COMPARISON.json'
    for arm in ('initial', *ARMS):
        model = checkpoint_model(device)
        model.aligner.cache_templates(data['target_masks'])
        history = [] if arm == 'initial' else train(model, data, device, arm)
        result = {'history': history, 'train': hard_evaluate(model, data, 'train', device),
                  'heldout': hard_evaluate(model, data, 'test', device, csv_path=OUT / f'PAIRS_{arm}.csv'),
                  'heldout_shared_warp': hard_evaluate(model, data, 'test', device, shared=True),
                  'ordinary': ordinary_evaluate(model, old, device, arm)}
        report['arms'][arm] = result
        path.write_text(json.dumps(report, indent=2), encoding='utf8')
        print(json.dumps({'arm': arm, 'clear_correct': result['heldout']['clear_correct'],
                          'clear_cases': result['heldout']['clear_cases'], 'missing_gap': result['heldout']['missing_abs_margin'],
                          'ordinary': result['ordinary']}), flush=True)


if __name__ == '__main__':
    main()
