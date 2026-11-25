"""Check transfer of the frozen outline pose on the real-template shortlist."""

import json

import numpy as np
import torch
import torch.nn.functional as F

import diagnose_bq_outline_pose as outline


OUT = outline.OUT
ref, prior, trial, rec = outline.reference, outline.prior, outline.trial, outline.rec
K = 8
BLENDS = (0., .25, .5, .75, 1.)


def propose(query, templates, ids, mode, margin):
    signatures = [outline.describe(bitmap, mode) for bitmap in query[:, 0].cpu().numpy() > .5]
    proposals = [[outline.match(templates[j], q) for j in row] for row, q in zip(ids.cpu().tolist(), signatures)]
    poses = query.new_tensor([[item[0] for item in row] for row in proposals])
    scores = query.new_tensor([[item[1:] for item in row] for row in proposals])
    return poses, (scores[..., 0] >= margin) & (scores[..., 1] >= .45), scores


def similarity_output(query, pose):
    parallel = pose.shape[1]
    coords = rec.base.unit_grid(32, 32, len(query) * parallel, query.device)
    return F.grid_sample(query.repeat_interleave(parallel, 0), ref.similarity_grid(pose.flatten(0, 1), coords), align_corners=False)


def score(which, frames, target, ids):
    encoded = which.encode(frames, None)
    t = [level[ids.flatten()] for level in target]
    return which.score_maps(encoded, None, t, None).reshape_as(ids)


@torch.inference_mode()
def rank_candidates(model, selector, data, indices, mode, margin, device):
    templates = data['target_masks'].float()
    encoded = [model.bq.encode(x, None) for x in templates.split(24)]
    tm = [torch.cat(t) for t in zip(*encoded)]
    supports = [outline.describe(x, mode) for x in templates[:, 0].cpu().numpy() > .5] if mode else None
    examples = [(i, [data['name_index'][data['rows'][i]['symbol']]]) for i in indices]
    pooled = {key: [] for key in ('truth', 'ids', 'base', 'aux_estimated', 'aux_outline', 'accepted')}
    for part in prior.post.frozen.grouped_batches(data, examples, 8):
        query = prior.images(data, part, device)
        token = selector.query_tokens(query)
        logits, poses = [], []
        for group in torch.arange(len(templates), device=device).split(14):
            ids = group[None].expand(len(query), -1)
            warped, _ = selector.align(query, token, ids)
            logits.append(score(model.bq, warped, tm, ids))
            poses.append(selector.poses)
        raw, ids = torch.cat(logits, dim=1).topk(K, dim=1)
        predicted = torch.cat(poses, dim=1).gather(1, ids[..., None].expand(-1, -1, 4))
        estimated = score(model.bq, similarity_output(query, predicted), tm, ids)
        if supports is None:
            active = torch.zeros_like(ids, dtype=torch.bool)
            geometry = raw
        else:
            proposal, active, _ = propose(query, supports, ids, mode, margin)
            geometry = torch.where(active, score(model.bq, similarity_output(query, proposal), tm, ids), raw)
        truth = torch.tensor([answer[0] for _, answer in part])
        for key, value in zip(pooled, (truth, ids, raw, estimated, geometry, active)):
            pooled[key].append(value.cpu())
    return {key: torch.cat(value) for key, value in pooled.items()}


def evaluate(data, name, coefficient):
    combine = (1 - coefficient) * data['base'] + coefficient * data[name]
    top = data['ids'].gather(1, combine.argsort(1, descending=True))
    hits = top == data['truth'][:, None]
    return {'cases': len(top), 'top1': int(hits[:, 0].sum()), 'top3': int(hits[:, :3].any(1).sum()),
            'top8': int(hits.any(1).sum())}


@torch.inference_mode()
def game(model, selector, mode, margin, device):
    results, images = [], []
    for info in sorted((trial.post.ROOT / 'run/debug/gyromancy/bq-liquid').glob('*/info.txt')):
        meta = dict(line.split('=', 1) for line in info.read_text(encoding='utf8').splitlines() if '=' in line)
        name = meta.get('matched_template', '').split(':')[-1]
        if name not in ('wind', 'star') or name != meta.get('mainline'):
            continue
        q, t = [trial.probe.read_mask(info.parent / filename, device) for filename in ('input.png', 'template.png')]
        selector.cache_templates(t)
        ids = torch.zeros((1, 1), device=device, dtype=torch.long)
        raw, _ = selector.align(q, selector.query_tokens(q), ids)
        predicted = similarity_output(q, selector.poses)
        supports = [outline.describe(t[0, 0].cpu().numpy() > .5, mode)]
        proposal, active, strength = propose(q, supports, ids, mode, margin)
        guess = similarity_output(q, proposal)
        variants = {'liquid': raw, 'estimated_similarity': predicted, 'outline_similarity': guess}
        metrics = trial.fp_audit.stage_metrics(list(variants.values()), t, stages=tuple(variants))
        regions = trial.fp_audit.region_counts(list(variants.values()), t, stages=tuple(variants))
        results.append({'symbol': name, 'case': info.parent.name, 'outline_accepted': bool(active.item()),
                        'outline_margin_and_peak': strength.flatten().cpu().tolist(),
                        'variants': {key: {**{k: int(metrics[key][k]) for k in ('fp', 'fn')}, **regions[key]}
                                     for key in variants}})
        images.append((q, *variants.values(), t))
    return results, images


def main():
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    decision = json.loads((OUT / 'COMPARISON.json').read_text(encoding='utf8'))['chosen']
    mode, margin = decision['mode'], float(decision['threshold'])
    model = prior.checkpoint_model(device).eval()
    data = trial.post.load_data(trial.post.MAIN_DATA, device)
    selector = ref.partial.PoseWarp(model.aligner.refiner).to(device).eval()
    selector.render_local = True
    selector.cache_templates(data['target_masks'])
    dev_ids = trial.post.subset(data, data['split']['val'], 32, trial.post.SEED + 9)
    excluded = set(dev_ids)
    rng = np.random.default_rng(11931)
    held_ids = [int(i) for label in sorted(data['split']['val']) for i in rng.choice(
        [i for i in data['groups'][label] if i not in excluded], 32, replace=False)]
    dev = rank_candidates(model, selector, data, dev_ids, mode, margin, device)
    held = rank_candidates(model, selector, data, held_ids, mode, margin, device)
    ranking = {'baseline': evaluate(held, 'aux_estimated', 0.),
               'outline_accepted_candidate_pairs': int(held['accepted'].sum())}
    for method in ('aux_estimated', 'aux_outline'):
        choices = {str(w): evaluate(dev, method, w) for w in BLENDS}
        chosen = max(BLENDS, key=lambda w: (choices[str(w)]['top1'], choices[str(w)]['top3'], -w))
        ranking[method] = {'dev': choices, 'chosen_weight': chosen, 'heldout': evaluate(held, method, chosen),
                           'heldout_equal_weight': evaluate(held, method, .5)}
    replays, images = game(model, selector, mode, margin, device)
    report = {'outline_mode': mode, 'outline_confidence_margin': margin, 'rank': ranking, 'game': replays}
    (OUT / 'TRANSFER.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    trial.fp_audit.preview(replays, images, labels=('Input', 'Original liquid', 'Estimated similarity',
                           'Outline similarity', 'Template'), output=OUT / 'GAME_POSE_OVERLAY.png')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    main()
