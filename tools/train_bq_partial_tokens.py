"""Test score-level partial matching on frozen, unwarped BQ pyramid features."""

import json
import math

import numpy as np
from scipy.ndimage import binary_fill_holes, distance_transform_edt
import torch
from torch import nn
import torch.nn.functional as F

import train_bq_same_outline as prior


OUT = prior.OUT.parent / 'bq_partial_tokens_200'
TRIAL, post, rec = prior.trial, prior.post, prior.rec
ARMS = ('dense', 'partial', 'dense_spatial', 'partial_spatial')
LEVELS = (2, 3)
WIDTHS = (96, 128)
PROJ = 24
SHORTLIST = 8
STEPS = 200
SINKHORN_STEPS = 8
MIX = (0., .25, .5, .75, 1., 2.)


class PoseWarp(TRIAL.rigid.local.RefinedWarp):
    render_local = False

    def finish_views(self, q, ids, params, warped, targets, selected):
        index = torch.arange(len(selected), device=q.device) * 4 + selected
        directions = q.new_tensor(((1, 0), (0, -1), (-1, 0), (0, 1)))[selected]
        params, coarse, template = params[index], warped[index], targets[index]
        field_grid = rec.base.unit_grid(8, 8, len(params), q.device)
        points = TRIAL.rigid.velocity.rotate(field_grid, directions)
        grid = rec.field.field_points(params, points)
        origin = grid.mean((1, 2), keepdim=True)
        shift = TRIAL.rigid.ANGLE_LIMIT * self.refiner.angle_head(torch.cat((coarse, template), 1)).float().flatten().tanh()
        rolled = TRIAL.rigid.rigid_map(grid, origin, shift)
        self.poses = similarity_projection(field_grid, rolled).reshape(*ids.shape, 4)
        if not self.render_local:
            return coarse
        query = q.repeat_interleave(ids.shape[1], dim=0)
        features = self.canonical_descriptors[ids].flatten(0, 1)
        return self.refiner.refine(query, template, params, coarse, directions, features)[0]


def similarity_projection(source, mapped):
    origin = mapped.mean((1, 2))
    x, y = source.unbind(-1)
    u, v = (mapped - origin[:, None, None]).unbind(-1)
    total = (x.square() + y.square()).sum((1, 2))
    a = (x * u + y * v).sum((1, 2)) / total
    b = (x * v - y * u).sum((1, 2)) / total
    return torch.cat((a[:, None], b[:, None], origin), dim=-1)


def weights(mask, size):
    return F.adaptive_avg_pool2d(mask, size).flatten(1).sqrt()


def unit_mass(weight):
    return weight / weight.sum(-1, keepdim=True).clamp_min(1e-8)


def partial_plan(logit, query_mass, template_mass):
    # The added row and column allow either real side to leave evidence unused.
    matrix = F.pad(logit, (0, 1, 0, 1))
    q = F.pad(query_mass, (0, 1), value=1.)
    t = F.pad(template_mass, (0, 1), value=1.)
    target_q, target_t = q.clamp_min(1e-8).log(), t.clamp_min(1e-8).log()
    u, v = torch.zeros_like(target_q), torch.zeros_like(target_t)
    for _ in range(SINKHORN_STEPS):
        u = target_q - torch.logsumexp(matrix + v[:, None, :], dim=2)
        v = target_t - torch.logsumexp(matrix + u[:, :, None], dim=1)
    plan = (matrix + u[:, :, None] + v[:, None, :]).exp()[:, :-1, :-1]
    # Finite Sinkhorn iterations can leave excess row mass. A final downward
    # projection makes the real ink capacity exact without creating new matches.
    plan = plan * (query_mass / plan.sum(2).clamp_min(1e-8)).clamp(max=1.)[:, :, None]
    return plan * (template_mass / plan.sum(1).clamp_min(1e-8)).clamp(max=1.)[:, None, :]


def dense_plan(logit, query_mass, template_mass):
    return logit.masked_fill(query_mass[:, :, None] <= 0, -1e4).softmax(dim=1) * template_mass[:, None]


def interior_ink(templates):
    results = []
    for item in templates[:, 0].cpu().numpy() >= .5:
        exterior = ~binary_fill_holes(np.pad(item, 1))
        distance = distance_transform_edt(~exterior)[1:-1, 1:-1]
        results.append(item & (distance >= 2.))
    return torch.as_tensor(np.stack(results), device=templates.device)[:, None].float()


class RawEvidence:
    """Shared frozen features and view selection for both experimental arms."""
    def __init__(self, data, device):
        self.original = prior.checkpoint_model(device).eval().requires_grad_(False)
        self.pose_warp = PoseWarp(self.original.aligner.refiner).to(device).eval()
        self.masks = data['target_masks']
        self.t = []
        self.cache()

    @torch.no_grad()
    def cache(self):
        self.pose_warp.cache_templates(self.masks)
        inside = interior_ink(self.masks)
        batches = [self.original.bq.encode(batch, None) for batch in self.masks.split(32)]
        for index in LEVELS:
            maps = torch.cat([b[index] for b in batches])
            size = maps.shape[-2:]
            value = weights(self.masks, size)
            fraction = (F.adaptive_avg_pool2d(inside, size) / F.adaptive_avg_pool2d(self.masks, size).clamp_min(1e-8)).flatten(1)
            coordinates = rec.base.unit_grid(*size, 1, maps.device).flatten(1, 2)[0]
            self.t.append((maps.flatten(2).transpose(1, 2), unit_mass(value), fraction, coordinates))

    @torch.no_grad()
    def queries(self, q):
        raw = self.original.bq.encode(q, None)
        maps = []
        for i in LEVELS:
            size = raw[i].shape[-2:]
            coords = rec.base.unit_grid(*size, 1, q.device).flatten(1, 2)[0]
            maps.append((raw[i].flatten(2).transpose(1, 2), unit_mass(weights(q, size)), coords))
        return maps

    @torch.no_grad()
    def pose(self, q, ids, synthetic_shared):
        self.pose_warp.align(q, self.pose_warp.query_tokens(q), ids if synthetic_shared is None else synthetic_shared)
        return self.pose_warp.poses


class Score(nn.Module):
    def __init__(self, partial_matching, spatial_readout=False):
        super().__init__()
        self.project = nn.ModuleList(nn.Linear(w, PROJ) for w in WIDTHS)
        self.orient = nn.ModuleList(nn.Linear(w, 2 * PROJ, bias=False) for w in WIDTHS)
        self.spatial_readout = spatial_readout
        features = len(LEVELS) * 8
        if spatial_readout:
            self.patches = nn.ModuleList(nn.Sequential(nn.Conv2d(2 * PROJ + 7, 16, 3, padding=1),
                                                       nn.GroupNorm(4, 16), nn.SiLU(), nn.Conv2d(16, 8, 1),
                                                       nn.SiLU(), nn.Flatten()) for _ in LEVELS)
            features += 8 * (8 ** 2 + 4 ** 2)
        self.scorer = nn.Sequential(nn.Linear(features, 48), nn.LayerNorm(48), nn.SiLU(), nn.Linear(48, 1))
        self.plan = partial_plan if partial_matching else dense_plan

    def forward(self, queries, templates, ids, poses):
        batch, count = ids.shape
        a, b, x, y = poses.reshape(-1, 4).unbind(-1)
        scale = (a.square() + b.square()).sqrt().clamp_min(1e-4)
        co, si = a / scale, b / scale
        summaries, spatial = [], []
        matched_inside = []
        for level, ((q, qm, qpos), (t, tm, inside, tpos), linear, orient) in enumerate(zip(queries, templates, self.project, self.orient)):
            q_vec = linear(q).repeat_interleave(count, 0)
            cos_part, sin_part = orient(q).repeat_interleave(count, 0).chunk(2, dim=-1)
            correct_q = F.normalize(q_vec + (co[:, None, None] - 1) * cos_part + si[:, None, None] * sin_part, dim=-1)
            t_vec = F.normalize(linear(t[ids.flatten()]), dim=-1)
            cosine = correct_q @ t_vec.transpose(1, 2)
            px, py = tpos.unbind(-1)
            expected = torch.stack((a[:, None] * px - b[:, None] * py + x[:, None],
                                    b[:, None] * px + a[:, None] * py + y[:, None]), dim=-1)
            # A bounded location prior does not forbid long-distance matches.
            distance = (qpos[None, :, None, :] - expected[:, None]).norm(dim=-1).clamp(max=1.5)
            q_mass = qm.repeat_interleave(count, 0)
            t_mass = tm[ids.flatten()]
            assignment = self.plan(7 * (cosine - .35) - 1.8 * distance, q_mass, t_mass)
            masks = inside[ids.flatten()]
            if self.spatial_readout:
                supply = t_mass.clamp_min(1e-8)
                plan = assignment.transpose(1, 2) / supply[..., None]
                seen = plan.sum(-1)
                query_feature = plan @ correct_q
                delta = plan @ qpos - seen[..., None] * expected
                values = torch.stack((seen, (assignment * cosine).sum(1) / supply,
                                      (assignment * distance).sum(1) / supply, masks, t_mass.sqrt()), dim=-1)
                per_token = torch.cat((query_feature * t_vec, (query_feature - seen[..., None] * t_vec).abs(),
                                       values, delta), dim=-1)
                side = math.isqrt(tpos.shape[0])
                spatial.append(self.patches[level](per_token.transpose(1, 2).reshape(len(t_vec), -1, side, side)))
            for region in (masks, 1 - masks):
                support = (t_mass * region).sum(-1).clamp_min(1e-6)
                mass = assignment * region[:, None]
                use = mass.sum((1, 2)) / support
                agreement = (mass * cosine).sum((1, 2)) / support
                disagreement = (mass * distance).sum((1, 2)) / support
                summaries.extend((use, agreement, disagreement, (t_mass * region).sum(-1)))
                if region is masks:
                    matched_inside.append(use)
        scores = self.scorer(torch.cat((torch.stack(summaries, dim=-1), *spatial), dim=-1)).reshape(batch, count)
        return scores, torch.stack(matched_inside, dim=-1).reshape(batch, count, len(LEVELS))


def shared_pose_ids(data, batch, candidate):
    result = candidate.clone()
    for i, (index, ids, *_) in enumerate(batch):
        row = data['rows'][index]
        if 'family' in row:
            result[i, :2] = data['templates_by_family'][row['family'], 'common']
    return result


def train(model, evidence, data, device, arm):
    path = OUT / f'{arm}.pt'
    if path.exists():
        state = torch.load(path, map_location=device, weights_only=True)
        if state['step'] == STEPS:
            model.load_state_dict(state['model'])
            return
    optimizer = torch.optim.AdamW(model.parameters(), lr=.001, weight_decay=.0001)
    for step in range(STEPS):
        for group in optimizer.param_groups:
            group['lr'] = .00012 + .00088 * min(1., (step + 1) / 10) * .5 * (1 + math.cos(math.pi * step / STEPS))
        batch = prior.pairs(data, step, 'hard_ambiguity')
        optimizer.zero_grad(set_to_none=True)
        current = 0.
        for part in post.frozen.grouped_batches(data, batch, prior.MICROBATCH):
            q = prior.images(data, part, device)
            ids = torch.tensor([p[1] for p in part], device=device)
            target = torch.tensor([p[2] for p in part], device=device)
            poses = evidence.pose(q, ids, shared_pose_ids(data, part, ids))
            logits, _ = model(evidence.queries(q), evidence.t, ids, poses)
            loss = prior.objective(logits, target)
            if not torch.isfinite(loss):
                raise ValueError('non-finite partial-match training loss')
            (loss * len(part) / len(batch)).backward()
            current += float(loss.detach()) * len(part) / len(batch)
        torch.nn.utils.clip_grad_norm_(model.parameters(), 5., error_if_nonfinite=True)
        optimizer.step()
        if (step + 1) % 50 == 0:
            tmp = path.with_suffix('.tmp')
            torch.save({'model': model.state_dict(), 'step': step + 1}, tmp)
            tmp.replace(path)
            print(json.dumps({'arm': arm, 'step': step + 1, 'train_loss': current}), flush=True)


@torch.inference_mode()
def sibling_eval(models, evidence, data, indices, device, use_shared, split_name):
    keys, outcomes = data['templates_by_family'], {name: [] for name in models}
    rows = data['rows']
    items = [(i, [keys[rows[i]['family'], side] for side in ('a', 'b')]) for i in indices]
    for batch in post.frozen.grouped_batches(data, items, prior.MICROBATCH):
        q = prior.images(data, batch, device)
        ids = torch.tensor([p[1] for p in batch], device=device)
        pose_ids = shared_pose_ids(data, batch, ids) if use_shared else None
        poses = evidence.pose(q, ids, pose_ids)
        query_tokens = evidence.queries(q)
        for name, candidate in models.items():
            score, used = candidate(query_tokens, evidence.t, ids, poses)
            for (i, _), (a, b), (ma, mb) in zip(batch, score.cpu().tolist(), used.mean(-1).cpu().tolist()):
                outcomes[name].append({**{k: rows[i][k] for k in ('family', 'source_case', 'variant', 'resolution')},
                                       'logit_a': a, 'logit_b': b, 'inside_mass_a': ma, 'inside_mass_b': mb})
    result = {}
    for name, rows in outcomes.items():
        if split_name != 'dev':
            TRIAL.probe.write_csv(OUT / f'SIBLINGS_{split_name}_{name}.csv', rows)
        result[name] = {**prior.summarize(rows), 'inside_mass_clear': float(np.mean([
                            row[f'inside_mass_{row["variant"]}'] for row in rows if row['variant'] != 'missing'])),
                        'inside_mass_missing': float(np.mean([(row['inside_mass_a'] + row['inside_mass_b']) / 2 for row in rows
                                                               if row['variant'] == 'missing']))}
    return result


@torch.inference_mode()
def ordinary(models, evidence, data, indices, device):
    answers, baseline = [], []
    extras = {name: [] for name in models}
    item_ids = [(i, [data['name_index'][data['rows'][i]['symbol']]]) for i in indices]
    maps = [evidence.original.bq.encode(batch.float(), None) for batch in data['target_masks'].split(24)]
    cache = [torch.cat(level) for level in zip(*maps)]
    for batch in post.frozen.grouped_batches(data, item_ids, 8):
        q = prior.images(data, batch, device)
        qt = evidence.pose_warp.query_tokens(q)
        parts, poses = [], []
        evidence.pose_warp.render_local = True
        for group in torch.arange(len(data['names']), device=device).split(14):
            ids = group[None].expand(len(q), -1)
            warped, _ = evidence.pose_warp.align(q, qt, ids)
            query = evidence.original.bq.encode(warped, None)
            t = [layer[ids.flatten()] for layer in cache]
            parts.append(evidence.original.bq.score_maps(query, None, t, None).reshape_as(ids))
            poses.append(evidence.pose_warp.poses)
        evidence.pose_warp.render_local = False
        all_scores = torch.cat(parts, dim=1)
        shortlist = all_scores.topk(SHORTLIST, dim=1).indices
        all_poses = torch.cat(poses, dim=1)
        selected = all_poses.gather(1, shortlist[..., None].expand(-1, -1, 4))
        q_tokens = evidence.queries(q)
        for name, candidate in models.items():
            score, _ = candidate(q_tokens, evidence.t, shortlist, selected)
            extras[name].append(score.cpu())
        baseline.append((shortlist.cpu(), all_scores.gather(1, shortlist).cpu()))
        answers.extend(ids[0] for _, ids in batch)
    return torch.cat([b[0] for b in baseline]), torch.cat([b[1] for b in baseline]), torch.tensor(answers), {
        name: torch.cat(values) for name, values in extras.items()}


def rank(report, arm, mix, *, only_evidence=False):
    ids, base, true, extra = report
    normalized = (extra[arm] - extra[arm].mean(1, keepdim=True)) / extra[arm].std(1, keepdim=True).clamp_min(.3)
    scores = extra[arm] if only_evidence else base + mix * normalized
    order = ids.gather(1, scores.argsort(1, descending=True))
    hits = order == true[:, None]
    return {'cases': len(ids), 'top1': int(hits[:, 0].sum()), 'top3': int(hits[:, :3].any(1).sum()),
            'shortlist_recall': int(hits.any(1).sum())}


def preflight(device):
    logits = torch.tensor([[[5., 5.], [-8., -8.]]], device=device, requires_grad=True)
    weight = torch.full((1, 2), .5, device=device)
    dense = dense_plan(logits, weight, weight)
    sparse = partial_plan(logits, weight, weight)
    assert dense.sum(2).max() > .8 and sparse.sum(2).max() <= .50001
    assert .05 < sparse.sum() < .8
    sparse.square().mean().backward()
    assert torch.isfinite(logits.grad).all()
    coords = rec.base.unit_grid(8, 8, 1, device)
    transformed = TRIAL.rigid.velocity.rotate(coords, coords.new_tensor(((0, 1),))) * 1.2 + coords.new_tensor((.1, -.3))
    torch.testing.assert_close(similarity_projection(coords, transformed), coords.new_tensor(((0, 1.2, .1, -.3),)), atol=1e-6, rtol=0)
    print('Preflight passed: bounded token capacity, optional unmatched mass, finite gradients, correct pose direction.', flush=True)


def main():
    torch.set_num_threads(1)
    TRIAL.rigid.shared.configure()
    TRIAL.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    preflight(device)
    old, data = prior.load_corpus(device)
    OUT.mkdir(parents=True, exist_ok=True)
    evidence = RawEvidence(data, device)
    models = {}
    for arm in ARMS:
        TRIAL.CAP.base.previous.seed_everything(prior.SEED)
        models[arm] = Score(arm.startswith('partial'), arm.endswith('spatial')).to(device)
        train(models[arm], evidence, data, device, arm)
        models[arm].eval()
    test = data['partitions']['test']
    summary = {'steps': STEPS, 'shortlist': SHORTLIST, 'views': 'same frozen coarse pose selection, raw features per query',
               'same_outline_shared_pose': sibling_eval(models, evidence, data, test, device, True, 'shared'),
               'same_outline_candidate_pose': sibling_eval(models, evidence, data, test, device, False, 'candidate')}
    path = OUT / 'COMPARISON.json'
    path.write_text(json.dumps(summary, indent=2), encoding='utf8')
    print(json.dumps({'same_outline_shared_pose': summary['same_outline_shared_pose']}), flush=True)
    dev = post.subset(old, old['split']['val'], 32, post.SEED + 9)
    excluded = set(dev)
    rng = np.random.default_rng(11931)
    held = [int(i) for n in sorted(old['split']['val']) for i in rng.choice([i for i in old['groups'][n] if i not in excluded], 32, replace=False)]
    development = ordinary(models, evidence, old, dev, device)
    heldout = ordinary(models, evidence, old, held, device)
    comparisons = {}
    for name in ARMS:
        history = {str(m): rank(development, name, m) for m in MIX}
        chosen = max(MIX, key=lambda m: (history[str(m)]['top1'], history[str(m)]['top3'], -m))
        comparisons[name] = {'dev': history, 'mix': chosen, 'heldout': rank(heldout, name, chosen),
                             'heldout_only_new_score': rank(heldout, name, 0., only_evidence=True)}
    summary['ordinary'] = {'baseline': rank(heldout, ARMS[0], 0), 'rerank': comparisons}
    path.write_text(json.dumps(summary, indent=2), encoding='utf8')
    print(json.dumps(summary['ordinary']), flush=True)


if __name__ == '__main__':
    main()
