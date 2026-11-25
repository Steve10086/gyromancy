"""Match sparse junction anchors across a native input and learn when to abstain."""

import hashlib
import json
import math

import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

import bq_posttrain_anchor_labels as geometry
import train_bq_posttrain_junction_refiner as trial


OUT = geometry.OUT
STEPS = 300
CHANNELS = 24
HIT_RADIUS = 1.
AMBIGUOUS_PEAK_RADIUS = 2.


class Labels:
    def __init__(self, data, device):
        with np.load(geometry.CACHE, allow_pickle=False) as saved:
            digest = hashlib.sha256((data['corpus'] / 'manifest.tsv').read_bytes()).hexdigest()
            if saved['manifest_sha256'].item() != digest:
                raise ValueError('anchor cache and corpus manifest differ')
            self.values = tuple(torch.from_numpy(saved[key]).to(device) for key in ('template', 'query', 'state', 'internal'))

    def batch(self, items):
        indices = torch.tensor([i for i, _ in items], device=self.values[0].device)
        return tuple(value[indices] for value in self.values)


class SpatialBlock(nn.Module):
    def __init__(self, dilation):
        super().__init__()
        self.layers = nn.Sequential(nn.Conv2d(CHANNELS, CHANNELS, 3, padding=dilation, dilation=dilation, groups=CHANNELS),
                                    nn.Conv2d(CHANNELS, CHANNELS, 1), nn.GroupNorm(4, CHANNELS), nn.SiLU())

    def forward(self, features):
        return features + self.layers(features)


class AnchorMatcher(nn.Module):
    def __init__(self):
        super().__init__()
        self.encoder = nn.Sequential(nn.Conv2d(1, CHANNELS, 3, padding=1), nn.GroupNorm(4, CHANNELS), nn.SiLU(),
                                     *(SpatialBlock(rate) for rate in (1, 2, 4, 6)), nn.Conv2d(CHANNELS, CHANNELS, 1))
        self.log_scale = nn.Parameter(torch.tensor(math.log(14.)))
        self.accept = nn.Sequential(nn.Linear(3 * CHANNELS + 5, 48), nn.SiLU(), nn.Linear(48, 1))

    def template_tokens(self, template, anchors):
        encoded = self.encoder(template)
        samples = F.grid_sample(encoded, anchors[:, :, None], align_corners=False, padding_mode='border')
        return F.normalize(samples[..., 0].transpose(1, 2), dim=-1)

    def match(self, query, template_tokens):
        query_map = self.encoder(query)
        native = query_map.flatten(2).transpose(1, 2)
        keys = F.normalize(native, dim=-1)
        raw = (template_tokens @ keys.transpose(1, 2)).float()
        scale = self.log_scale.exp().clamp(1, 45)
        valid = F.max_pool2d(query, 3, stride=1, padding=1).flatten(1) > 0
        logits = (scale * raw).masked_fill(~valid[:, None], -1e4)
        with torch.no_grad():
            grid = trial.rec.base.unit_grid(*query.shape[-2:], len(query), query.device).reshape(len(query), -1, 2)
            best = logits.argmax(-1)
            positions = grid.gather(1, best[..., None].expand(-1, -1, 2))
            distance = (grid[:, None] - positions[..., None, :]).norm(dim=-1) * (query.shape[-1] / 2)
            rival = logits.masked_fill(distance <= AMBIGUOUS_PEAK_RADIUS, -1e4).amax(-1)
            peak = logits.amax(-1)
            gap = (peak - rival).clamp(max=25)
            probabilities = logits.softmax(dim=-1)
            nearby_p = (probabilities * (distance <= HIT_RADIUS)).sum(-1)
            entropy = -(probabilities * probabilities.clamp_min(1e-7).log()).sum(-1)
            peak_features = keys.gather(1, best[..., None].expand(-1, -1, CHANNELS))
            context = F.normalize((native * valid[..., None]).sum(1), dim=-1)[:, None].expand_as(template_tokens)
            features = torch.cat((template_tokens, peak_features, context,
                                  torch.stack((peak / scale, gap / scale, nearby_p, entropy / 8,
                                               valid.float().mean(1)[:, None].expand_as(peak)), dim=-1)), dim=-1)
        confidence = self.accept(features).squeeze(-1).float()
        return logits, valid, grid, positions, gap, confidence

    def forward(self, query, template, anchors):
        return self.match(query, self.template_tokens(template, anchors))


def images(data, items, device):
    paths = [str(data['corpus'] / data['rows'][i]['image_path']) for i, _ in items]
    query = torch.stack([torch.from_numpy(trial.rec.base.load_frame(path).copy()) for path in paths]).to(device)[:, None].float()
    ids = torch.tensor([ids[0] for _, ids in items], device=device)
    return query, data['target_masks'][ids].float()


def errors(positions, truth, side):
    return (positions - truth).norm(dim=-1) * (side / 2)


def position_loss(logits, valid, grid, truth, reliable, side):
    distance = (grid[:, None] - truth[..., None, :]).abs() * (side / 2)
    votes = (1 - distance).clamp_min(0).prod(-1) * valid[:, None]
    mass = votes.sum(-1, keepdim=True)
    target = votes / mass.clamp_min(1e-8)
    use = reliable & (mass[..., 0] > 0)
    cost = -(target * logits.log_softmax(-1)).sum(-1)
    return (cost * use).sum() / use.sum().clamp_min(1)


def accept_loss(logit, enabled, correct):
    positive = enabled & correct
    negative = enabled & ~correct
    # Keep positives and negatives comparably weighted as hit rate improves.
    a = (F.softplus(-logit) * positive).sum() / positive.sum().clamp_min(1)
    b = (F.softplus(logit) * negative).sum() / negative.sum().clamp_min(1)
    return .5 * (a + b)


def train_step(model, data, labels, items, opt, device):
    model.train()
    opt.zero_grad(set_to_none=True)
    for _, part in trial.post.batching.split_batches(data, items):
        query, template = images(data, part, device)
        anchors, truth, state, _ = labels.batch(part)
        logits, valid, grid, predicted, _, confidence = model(query, template, anchors)
        reliable = state == geometry.RELIABLE
        correct = reliable & (errors(predicted, truth, query.shape[-1]) <= HIT_RADIUS)
        loc = position_loss(logits, valid, grid, truth, reliable, query.shape[-1])
        reject = accept_loss(confidence, state > 0, correct)
        ((loc + reject) * len(part) / len(items)).backward()
    torch.nn.utils.clip_grad_norm_(model.parameters(), 5., error_if_nonfinite=True)
    opt.step()


def top_three(logits, grid, truth, side):
    ranks = []
    remaining = logits.clone()
    for _ in range(3):
        top = remaining.argmax(-1)
        pos = grid.gather(1, top[..., None].expand(-1, -1, 2))
        ranks.append(errors(pos, truth, side) <= HIT_RADIUS)
        distance = (pos[:, :, None] - grid[:, None]).norm(dim=-1) * (side / 2)
        remaining.masked_fill_(distance <= AMBIGUOUS_PEAK_RADIUS, -1e4)
    return torch.stack(ranks).any(0)


@torch.inference_mode()
def predictions(model, data, labels, indices, device, *, field_model=None, occlusion=False):
    model.eval()
    collected = {name: [] for name in ('state', 'internal', 'distance', 'hit_top3', 'margin', 'accept', 'field_distance')}
    occluded = []
    for side, part in trial.post.batching.split_batches(data, trial.items_for(data, indices)):
        query, template = images(data, part, device)
        anchors, truth, state, inside = labels.batch(part)
        logits, _, grid, mapped, gap, confidence = model(query, template, anchors)
        present = state > 0
        values = (state, inside, errors(mapped, truth, side), top_three(logits, grid, truth, side), gap, confidence.sigmoid())
        for key, val in zip(('state', 'internal', 'distance', 'hit_top3', 'margin', 'accept'), values):
            collected[key].append(val[present].cpu().numpy())
        if field_model is not None:
            _, field, *_ = field_model(query, template)
            location = trial.edge.sample(field, anchors[:, None])[:, 0]
            collected['field_distance'].append(errors(location, truth, side)[present].cpu().numpy())
        if occlusion:
            available = (state == geometry.RELIABLE) & inside
            use = available.any(1)
            if not use.any():
                continue
            # One isolated intervention per pair. Evaluate only the targeted
            # anchor because nearby anchors may lose evidence at the same time.
            slot = available[use].to(torch.int64).argmax(1)
            n = torch.arange(int(use.sum()), device=device)
            point = truth[use][n, slot]
            radius = (grid[use] - point[:, None]).norm(dim=-1) * (side / 2)
            erased = query[use].masked_fill(radius.reshape(len(n), 1, side, side) <= 2.5, 0)
            _, _, _, proposed, _, final = model(erased, template[use], anchors[use][n, slot][:, None])
            before = confidence[use][n, slot].sigmoid()
            after = final[:, 0].sigmoid()
            shift = errors(mapped[use][n, slot], proposed[:, 0], side)
            after_error = errors(proposed[:, 0], point, side)
            occluded.append(torch.stack((before, after, shift, after_error), dim=1).cpu().numpy())
    result = {name: np.concatenate(parts) for name, parts in collected.items() if parts}
    if occluded:
        result['occluded'] = np.concatenate(occluded)
    return result


def metrics(result, accept):
    state = result['state']
    reliable = state == geometry.RELIABLE
    exact = reliable & (result['distance'] <= HIT_RADIUS)
    good = accept & exact
    unreliable = ~reliable
    selected = int(accept.sum())
    return {'anchors': len(state), 'accepted': selected, 'correct': int(good.sum()),
            'accepted_wrong': int((accept & reliable & ~exact).sum()), 'accepted_unreliable': int((accept & unreliable).sum()),
            'precision': float(good.sum() / max(1, selected)), 'coverage': float(accept.mean()),
            'reliable_recall': float(good.sum() / max(1, reliable.sum())),
            'rejection_changed': float(1 - accept[state == geometry.CHANGED_TOPOLOGY].mean()) if (state == geometry.CHANGED_TOPOLOGY).any() else None,
            'rejection_unresolved': float(1 - accept[state == geometry.UNRESOLVED].mean()) if (state == geometry.UNRESOLVED).any() else None}


def localize(result):
    visible = result['state'] == geometry.RELIABLE
    scores = {'reliable_anchors': int(visible.sum()), 'within_1px': int(((result['distance'] <= HIT_RADIUS) & visible).sum()),
              'within_1px_top3': int((result['hit_top3'] & visible).sum()), 'mean_error_px': float(result['distance'][visible].mean())}
    if 'field_distance' in result:
        scores['field_within_1px'] = int(((result['field_distance'] <= HIT_RADIUS) & visible).sum())
        scores['field_mean_error_px'] = float(result['field_distance'][visible].mean())
    return scores


def subset(result, keep):
    return {k: v[keep] for k, v in result.items() if k != 'occluded'}


def report_thresholds(dev, test):
    report = {}
    for mode in ('margin', 'accept'):
        entries = []
        for nominal in (.05, .1, .2, .35, .5, .75):
            limit = float(np.quantile(dev[mode], 1 - nominal))
            entries.append({'threshold': limit, 'dev': metrics(dev, dev[mode] >= limit),
                            'heldout': metrics(test, test[mode] >= limit),
                            'heldout_internal': metrics(subset(test, test['internal']), test[mode][test['internal']] >= limit)})
        report[mode] = entries
    threshold = report['accept'][2]['threshold']
    before, after, moved, err = test['occluded'].T
    before_accepted = before >= threshold
    report['occlusion'] = {'cases': len(before), 'nominal_dev_coverage': .2, 'threshold': threshold,
                           'accepted_before': int(before_accepted.sum()), 'accepted_after': int((after >= threshold).sum()),
                           'accepted_before_now_rejected': int((before_accepted & (after < threshold)).sum()),
                           'accepted_after_with_error_over_1px': int(((after >= threshold) & (err > HIT_RADIUS)).sum()),
                           'accepted_after_shift_at_least_2px': int(((after >= threshold) & (moved >= 2)).sum())}
    return report


def preflight(model, data, labels, buckets, device):
    batch = trial.post.field_sample(data, buckets, data['split']['train'], 0, trial.post.SEED)
    pos_before = model.encoder[0].weight.detach().clone()
    reject_before = model.accept[-1].weight.detach().clone()
    train_step(model, data, labels, batch, torch.optim.AdamW(model.parameters(), lr=.0003), device)
    assert not torch.equal(model.encoder[0].weight, pos_before) and not torch.equal(model.accept[-1].weight, reject_before)
    print(json.dumps({'preflight': 'both the spatial matcher and separate acceptance predictor update', 'batch': len(batch)}), flush=True)


def main():
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    data = trial.post.load_data(trial.post.FIELD_DATA, device)
    labels = Labels(data, device)
    train_names = data['split']['train']
    buckets = trial.post.field_buckets(data, train_names)
    trial.CAP.base.previous.seed_everything(trial.CAP.SEED)
    preflight(AnchorMatcher().to(device), data, labels, buckets, device)
    trial.CAP.base.previous.seed_everything(trial.CAP.SEED)
    model = AnchorMatcher().to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=.0015, weight_decay=.0001)
    dev = trial.post.subset(data, data['split']['val'], 16, trial.post.SEED + 9)
    excluded = set(dev)
    heldout = [i for n in data['split']['val'] for i in data['groups'][n] if i not in excluded]
    path = OUT / 'CHECKPOINT.pt'
    history, current = [], 0
    if path.exists():
        saved = torch.load(path, map_location=device, weights_only=True)
        model.load_state_dict(saved['model'])
        opt.load_state_dict(saved['optimizer'])
        history, current = saved['history'], saved['step']
    for step in range(current, STEPS):
        fraction = step / STEPS
        for g in opt.param_groups:
            g['lr'] = .00015 + .00135 * min(1., (step + 1) / 12) * .5 * (1 + math.cos(math.pi * fraction))
        items = trial.post.field_sample(data, buckets, train_names, step, trial.post.SEED)
        train_step(model, data, labels, items, opt, device)
        if (step + 1) % 50 == 0:
            stats = {'step': step + 1, **localize(predictions(model, data, labels, dev, device))}
            history.append(stats)
            temporary = path.with_suffix('.tmp')
            torch.save({'model': model.state_dict(), 'optimizer': opt.state_dict(), 'history': history, 'step': step + 1}, temporary)
            temporary.replace(path)
            print(json.dumps(stats), flush=True)
    control = trial.staged.load_model(trial.staged.read(trial.OUT / 'pixel.pt'), device).eval()
    development = predictions(model, data, labels, dev, device, field_model=control)
    test = predictions(model, data, labels, heldout, device, field_model=control, occlusion=True)
    result = {'steps': STEPS, 'batch': 64, 'heldout_cases': len(heldout), 'history': history,
              'development_localization': localize(development), 'heldout_localization': localize(test),
              'heldout_internal_localization': localize(subset(test, test['internal'])),
              'forced': metrics(test, np.ones(len(test['state']), dtype=bool)),
              'thresholds': report_thresholds(development, test)}
    (OUT / 'COMPARISON.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print(json.dumps({key: result[key] for key in ('heldout_localization', 'heldout_internal_localization', 'forced')}), flush=True)


if __name__ == '__main__':
    main()
