"""Distill complementary alignment scores into an unchanged single-input BQ scorer."""

import argparse
import copy
import json
import math

import numpy as np
import torch
import torch.nn.functional as F

import eval_bq_outline_pose_transfer as pair


OUT = pair.OUT.parent.parent / 'bq_dual_score_distill_150'
prior, trial, rec = pair.prior, pair.trial, pair.rec
TEMPERATURE = 2.
DISTILL_WEIGHT = 1.
VIEWS = ('liquid', 'similarity')
ARMS = ('liquid_supervised', 'liquid_distill', 'similarity_supervised', 'similarity_distill')
TRAIN_PER_SYMBOL = 8
STEPS = 150
BATCH = 32
CANDIDATES = 4
SEED = 10378


def template_maps(model, masks):
    batches = [model.encode(item.float(), None) for item in masks.split(24)]
    return [torch.cat(level) for level in zip(*batches)]


def selector_for(model, masks):
    view = pair.ref.partial.PoseWarp(model.aligner.refiner).to(masks.device).eval()
    view.render_local = True
    view.cache_templates(masks)
    return view


@torch.inference_mode()
def build_cache(model, data, device):
    path = OUT / 'TRAIN_PAIRS.pt'
    if path.exists():
        return torch.load(path, map_location='cpu', weights_only=True)
    names = sorted(data['split']['train'])
    bank = torch.tensor([data['name_index'][n] for n in names], device=device)
    train = prior.post.subset(data, names, TRAIN_PER_SYMBOL, SEED)
    selector = selector_for(model, data['target_masks'])
    t = template_maps(model.bq, data['target_masks'])
    in_order = [(i, [data['name_index'][data['rows'][i]['symbol']]]) for i in train]
    pieces = {key: [] for key in ('case_indices', 'templates', 'liquid', 'similarity', 'teacher', 'teacher_liquid', 'teacher_similarity')}
    for part in prior.post.frozen.grouped_batches(data, in_order, 8):
        q = prior.images(data, part, device)
        tokens = selector.query_tokens(q)
        all_logits, all_liquid, all_poses = [], [], []
        for chunk in bank.split(14):
            ids = chunk[None].expand(len(q), -1)
            warped, _ = selector.align(q, tokens, ids)
            all_logits.append(pair.score(model.bq, warped, t, ids))
            all_liquid.append(warped.reshape(len(q), len(chunk), 1, 32, 32))
            all_poses.append(selector.poses)
        logits = torch.cat(all_logits, 1)
        truth = torch.tensor([ids[0] for _, ids in part], device=device)
        correct_index = (bank[None] == truth[:, None]).nonzero()[:, 1:]
        wrong_index = logits.masked_fill(bank[None] == truth[:, None], -torch.inf).topk(CANDIDATES - 1, dim=1).indices
        col = torch.cat((correct_index, wrong_index), dim=1)
        ids = bank[col]
        assert torch.equal(ids[:, 0], truth)
        row = torch.arange(len(q), device=device)[:, None]
        liquid = torch.cat(all_liquid, 1)[row, col]
        pose = torch.cat(all_poses, 1)[row, col]
        similarity = pair.similarity_output(q, pose).reshape_as(liquid)
        s_liquid = logits.gather(1, col)
        s_similarity = pair.score(model.bq, similarity.flatten(0, 1), t, ids)
        for key, value in zip(pieces, (torch.tensor([i for i, _ in part]), ids, liquid.half(), similarity.half(),
                                      (s_liquid + s_similarity) * .5, s_liquid, s_similarity)):
            pieces[key].append(value.cpu())
    result = {key: torch.cat(value) for key, value in pieces.items()}
    tmp = path.with_suffix('.tmp')
    torch.save(result, tmp)
    tmp.replace(path)
    print(json.dumps({'cached_cases': len(train), 'train_symbols': len(names), 'competing_templates': CANDIDATES,
                      'teacher_correct_on_mined_pairs': int((result['teacher'].argmax(1) == 0).sum()),
                      'liquid_correct_on_mined_pairs': int((result['teacher_liquid'].argmax(1) == 0).sum()),
                      'similarity_correct_on_mined_pairs': int((result['teacher_similarity'].argmax(1) == 0).sum())}), flush=True)
    return result


def loss_terms(logits, teacher):
    labels = torch.zeros_like(logits, dtype=torch.float32)
    labels[:, 0] = 1.
    d = F.kl_div(F.log_softmax(logits.float() / TEMPERATURE, -1),
                 F.softmax(teacher.float() / TEMPERATURE, -1), reduction='batchmean') * TEMPERATURE ** 2
    return prior.objective(logits, labels), d


def student_step(model, data, cache, sample, view, distill, optimizer, scaler, device):
    model.train()
    trace = []
    for _ in range(16):
        optimizer.zero_grad(set_to_none=True)
        trace.clear()
        for small in sample.split(8):
            ids = cache['templates'][small].to(device)
            image = cache[view][small].to(device).float().flatten(0, 1)
            targets = data['target_masks'][ids.flatten()].float()
            with torch.autocast(device_type='cuda', dtype=torch.float16):
                q = model.encode(image, None)
                t = model.encode(targets, None)
                scores = model.score_maps(q, None, t, None).reshape_as(ids)
                supervised, kl = loss_terms(scores, cache['teacher'][small].to(device))
                loss = supervised + (DISTILL_WEIGHT * kl if distill else 0.)
            if not torch.isfinite(loss):
                raise ValueError('non-finite student loss')
            scaler.scale(loss * (len(small) / len(sample))).backward()
            trace.append((float(supervised.detach()), float(kl.detach())))
        scaler.unscale_(optimizer)
        norm = torch.nn.utils.clip_grad_norm_(model.parameters(), rec.base.previous.BQ_CLIP)
        if not torch.isfinite(norm):
            scaler.update(new_scale=scaler.get_scale() / 2)
            continue
        scaler.step(optimizer)
        scaler.update()
        return np.asarray(trace).mean(0)
    raise RuntimeError('student scaler did not stabilize')


def train(model, data, cache, arm, device):
    view, mode = arm.split('_')
    opt = torch.optim.AdamW(model.parameters(), lr=.00015, weight_decay=prior.post.WD)
    scaler = torch.amp.GradScaler('cuda')
    path = OUT / f'{arm}.pt'
    config = {'arm': arm, 'steps': STEPS, 'batch': BATCH, 'teacher_weights': str(prior.SOURCE),
              'frozen_alignment': str(prior.FIELD), 'temperature': TEMPERATURE,
              'distill_weight': DISTILL_WEIGHT if mode == 'distill' else 0., 'seed': SEED}
    history, start = [], 0
    if path.exists():
        state = trial.staged.read(path)
        if state['config'] != config:
            raise ValueError(f'student checkpoint schedule changed: {arm}')
        trial.CAP.restore(state, model, opt, scaler)
        start, history = state['step'], state['history']
    n = len(cache['case_indices'])
    for index in range(start, STEPS):
        for group in opt.param_groups:
            group['lr'] = .00002 + .00013 * min(1., (index + 1) / 10) * .5 * (1 + math.cos(math.pi * index / STEPS))
        rng = torch.Generator().manual_seed(SEED + index)
        sample = torch.randperm(n, generator=rng)[:BATCH]
        ce, kl = student_step(model, data, cache, sample, view, mode == 'distill', opt, scaler, device)
        if (index + 1) % 25 == 0:
            stat = {'step': index + 1, 'ce_bce': float(ce), 'teacher_kl': float(kl)}
            history.append(stat)
            print(json.dumps({'arm': arm, **stat}), flush=True)
            trial.CAP.save(path, model, opt, scaler, index + 1, history, None, index + 1, config)
    return history


@torch.inference_mode()
def evaluate(models, alignment, data, indices, device):
    view = selector_for(alignment, data['target_masks'])
    cache = {name: template_maps(model, data['target_masks']) for name, model in models.items()}
    raw = {name: [] for name in models}
    truths, source = [], []
    batches = [(i, [data['name_index'][data['rows'][i]['symbol']]]) for i in indices]
    for part in prior.post.frozen.grouped_batches(data, batches, 8):
        query = prior.images(data, part, device)
        tokens = view.query_tokens(query)
        pairs = {name: [] for name in models}
        for chunk in torch.arange(len(data['target_masks']), device=device).split(14):
            ids = chunk[None].expand(len(query), -1)
            liquid, _ = view.align(query, tokens, ids)
            similarity = pair.similarity_output(query, view.poses)
            for name, model in models.items():
                frame = liquid if name.startswith('liquid') else similarity
                pairs[name].append(pair.score(model, frame, cache[name], ids))
        for name, values in pairs.items():
            raw[name].append(torch.cat(values, 1).cpu())
        truths.extend(ids[0] for _, ids in part)
        source.extend(i for i, _ in part)
    return {name: torch.cat(values) for name, values in raw.items()}, torch.tensor(truths), source


def summarize(pack, shortlist):
    rows, truth, _ = pack
    base = rows['liquid_initial']
    ids = base.topk(shortlist, dim=1).indices
    fallback = base.argsort(1, descending=True)[:, shortlist:]

    def accuracy(order):
        correct = order == truth[:, None]
        return {'cases': len(correct), 'top1': int(correct[:, 0].sum()), 'top3': int(correct[:, :3].any(1).sum())}

    def prefix(logits):
        top = ids.gather(1, logits.gather(1, ids).argsort(1, descending=True))
        return torch.cat((top, fallback), 1)

    teacher = .5 * (rows['liquid_initial'] + rows['similarity_initial'])
    results = {name: {'single_score_all_templates': accuracy(logits.argsort(1, descending=True)),
                     'rerank_teacher_shortlist': accuracy(prefix(logits))} for name, logits in rows.items()}
    results['combined_teacher'] = {'all_templates': accuracy(teacher.argsort(1, descending=True)),
                                   'rerank_teacher_shortlist': accuracy(prefix(teacher))}
    results['teacher_shortlist_recall'] = int((ids == truth[:, None]).any(1).sum())
    teacher_changed = (base.argmax(1) != truth) & (prefix(teacher)[:, 0] == truth)
    for name, logits in rows.items():
        results[name]['teacher_repairs_recovered'] = int((teacher_changed & (logits.argmax(1) == truth)).sum())
    results['teacher_repairs'] = int(teacher_changed.sum())
    return results


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--stage', choices=('cache', 'fit', 'evaluate'), default=None)
    args = p.parse_args()
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    OUT.mkdir(parents=True, exist_ok=True)
    data = trial.post.load_data(trial.post.MAIN_DATA, device)
    initial = prior.checkpoint_model(device).eval().requires_grad_(False)
    cache = build_cache(initial, data, device)
    if args.stage == 'cache':
        return
    if not all(data['rows'][i]['split'] == 'train' for i in cache['case_indices'].tolist()):
        raise ValueError('teacher cache includes an excluded template split')
    models = {f'{v}_initial': initial.bq for v in VIEWS}
    history = {}
    for arm in ARMS:
        trial.CAP.base.previous.seed_everything(SEED)
        model = copy.deepcopy(initial.bq).requires_grad_(True)
        if args.stage == 'evaluate':
            saved = trial.staged.read(OUT / f'{arm}.pt')
            if saved['step'] != STEPS:
                raise ValueError(f'incomplete student checkpoints: {arm}')
            model.load_state_dict(saved['model'])
            history[arm] = saved['history']
        else:
            history[arm] = train(model, data, cache, arm, device)
        models[arm] = model.eval()
    if args.stage == 'fit':
        return
    pool = prior.post.subset(data, data['split']['val'], 32, prior.post.SEED + 9)
    excluded = set(pool)
    rng = np.random.default_rng(11931)
    heldout = [int(i) for name in sorted(data['split']['val']) for i in rng.choice(
        [i for i in data['groups'][name] if i not in excluded], 32, replace=False)]
    # Keep the same held-out 320 as the prior dual-score run. Draw the small
    # model selection subset from the already excluded development partition.
    dev = pool[::4]
    assert not set(dev) & set(heldout)
    selection = summarize(evaluate(models, initial, data, dev, device), 4)
    best = max(ARMS, key=lambda arm: (selection[arm]['single_score_all_templates']['top1'],
                                    selection[arm]['single_score_all_templates']['top3']))
    primary = summarize(evaluate(models, initial, data, heldout, device), 4)
    report = {'config': {'steps': STEPS, 'batch': BATCH, 'training_cases': len(cache['case_indices']),
                         'temperature': TEMPERATURE, 'distill_weight': DISTILL_WEIGHT, 'teacher_weights': [.5, .5]},
              'history': history, 'development': selection, 'chosen_student': best, 'heldout': primary}
    path = OUT / 'COMPARISON.json'
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'chosen': best, 'heldout': primary}), flush=True)
    old = prior.post.load_reused_test(data, device)
    selected = {name: model for name, model in models.items() if name in ('liquid_initial', 'similarity_initial', best)}
    report['reused_88_templates'] = summarize(evaluate(selected, initial, old, list(range(len(old['rows']))), device), 8)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'reused_88_templates': report['reused_88_templates']}), flush=True)


if __name__ == '__main__':
    main()
