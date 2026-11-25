"""Verify the existing field's anchor proposals without relocating them."""

import json

import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

import train_bq_anchor_abstention as anchor


OUT = anchor.OUT / 'verify_existing_field'
PATCH_SIDE = 11
EPOCHS = 16
BATCH = 512
trial = anchor.trial


def frozen_field(model, query, template):
    params = model.coarse.field_parameters(query, template)
    points = trial.rec.base.unit_grid(32, 32, len(query), query.device)
    coarse = F.grid_sample(query, trial.rec.field.field_points(params, points), align_corners=False)
    return model.details(query, template, params, coarse)


def overlap(target, output):
    return 2 * (target * output).sum(-1) / (target.sum(-1) + output.sum(-1)).clamp_min(1e-6)


def describe(query, template, anchors, detail, *, fixed_warp=False):
    offsets = torch.arange(PATCH_SIDE, device=query.device) - PATCH_SIDE // 2
    y, x = torch.meshgrid(offsets, offsets, indexing='ij')
    patches = anchors[:, :, None] + torch.stack((x, y), dim=-1).reshape(1, 1, -1, 2) / 16
    warped = F.grid_sample(query, detail['forward'], align_corners=False) if fixed_warp else detail['output']
    rigid = F.grid_sample(query, detail['rigid_grid'], align_corners=False) if fixed_warp else detail['rigid_output']
    crops = F.grid_sample(torch.cat((template, rigid, warped), dim=1), patches, align_corners=False).transpose(1, 2)
    t, before, after = crops.unbind(2)
    scale = query.shape[-1] / 2
    start = trial.edge.sample(detail['rigid_grid'], anchors[:, None])[:, 0]
    proposed = trial.edge.sample(detail['forward'], anchors[:, None])[:, 0]
    move = (proposed - start).norm(dim=-1) * scale
    baseline = overlap(t, after)
    scores = torch.stack((baseline, overlap(t, before), move / 8, t.mean(-1), after.mean(-1),
                          proposed.abs().amax(-1)), dim=-1)
    return torch.cat((crops.flatten(2), scores), dim=-1), proposed, baseline


@torch.inference_mode()
def collect(data, labels, indices, model, device, *, occlude=False):
    rows = {key: [] for key in ('features', 'distance', 'state', 'internal', 'overlap', 'rigid_distance', 'movement')}
    stress = {key: [] for key in ('before', 'fixed', 'rerun', 'moved')}
    for side, part in trial.post.batching.split_batches(data, trial.items_for(data, indices)):
        query, template = anchor.images(data, part, device)
        points, truth, state, internal = labels.batch(part)
        field = frozen_field(model, query, template)
        features, proposed, overlap = describe(query, template, points, field)
        enabled = state > 0
        start = trial.edge.sample(field['rigid_grid'], points[:, None])[:, 0]
        for name, value in zip(rows, (features, anchor.errors(proposed, truth, side), state, internal, overlap,
                                      anchor.errors(start, truth, side), anchor.errors(start, proposed, side))):
            rows[name].append(value[enabled].cpu().numpy())
        if not occlude:
            continue
        possible = (state == anchor.geometry.RELIABLE) & internal
        use = possible.any(1)
        if not use.any():
            continue
        i = torch.arange(int(use.sum()), device=device)
        j = possible[use].long().argmax(1)
        x = truth[use][i, j]
        grid = trial.rec.base.unit_grid(side, side, len(i), device)
        radius = (grid - x[:, None, None]).norm(dim=-1) * (side / 2)
        cut = query[use].masked_fill((radius <= 2.5)[:, None], 0)
        subset = {key: value[use] for key, value in field.items()}
        tpos = points[use][i, j][:, None]
        same, _, _ = describe(cut, template[use], tpos, subset, fixed_warp=True)
        again, updated, _ = describe(cut, template[use], tpos, frozen_field(model, cut, template[use]))
        before = features[use][i, j]
        difference = anchor.errors(updated[:, 0], proposed[use][i, j], side)
        for name, value in zip(stress, (before, same[:, 0], again[:, 0], difference)):
            stress[name].append(value.cpu().numpy())
    result = {key: np.concatenate(values) for key, values in rows.items()}
    if occlude:
        result['occluded'] = {key: np.concatenate(values) for key, values in stress.items()}
    return result


class Verifier(nn.Module):
    def __init__(self, features):
        super().__init__()
        self.register_buffer('mean', features.mean(0))
        self.register_buffer('scale', features.std(0).clamp_min(.08))
        self.net = nn.Sequential(nn.Linear(features.shape[-1], 64), nn.LayerNorm(64), nn.SiLU(),
                                 nn.Linear(64, 32), nn.SiLU(), nn.Linear(32, 1))

    def forward(self, features):
        return self.net(((features - self.mean) / self.scale).clamp(-8, 8)).squeeze(-1)


def train(data, device):
    x = torch.from_numpy(data['features']).to(device)
    target = torch.from_numpy((data['state'] == anchor.geometry.RELIABLE) & (data['distance'] <= anchor.HIT_RADIUS)).to(device)
    model = Verifier(x).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=.001, weight_decay=.001)
    enabled = torch.ones_like(target)
    for _ in range(EPOCHS):
        order = torch.randperm(len(x), device=device)
        for indices in order.split(BATCH):
            opt.zero_grad(set_to_none=True)
            loss = anchor.accept_loss(model(x[indices]), enabled[indices], target[indices])
            loss.backward()
            opt.step()
    return model.eval()


@torch.inference_mode()
def acceptance(model, data, device):
    return torch.cat([model(x).sigmoid().cpu() for x in torch.from_numpy(data).to(device).split(1024)]).numpy()


def main():
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    trial.CAP.base.previous.seed_everything(trial.CAP.SEED)
    device = torch.device('cuda')
    data = trial.post.load_data(trial.post.FIELD_DATA, device)
    labels = anchor.Labels(data, device)
    field = trial.staged.load_model(trial.staged.read(trial.OUT / 'pixel.pt'), device).eval()
    training = [i for n in data['split']['train'] for i in data['groups'][n]]
    dev = trial.post.subset(data, data['split']['val'], 16, trial.post.SEED + 9)
    excluded = set(dev)
    heldout = [i for n in data['split']['val'] for i in data['groups'][n] if i not in excluded]
    fit = collect(data, labels, training, field, device)
    model = train(fit, device)
    print(json.dumps({'trained_anchors': len(fit['state']), 'epochs': EPOCHS}), flush=True)
    development = collect(data, labels, dev, field, device)
    test = collect(data, labels, heldout, field, device, occlude=True)
    for values in (development, test):
        values['verifier'] = acceptance(model, values['features'], device)
    result = {'trained_anchors': len(fit['state']), 'heldout_cases': len(heldout), 'thresholds': {},
              'forced': anchor.metrics(test, np.ones(len(test['state']), dtype=bool))}
    for mode in ('overlap', 'verifier'):
        entries = []
        for fraction in (.05, .1, .2, .35, .5, .75):
            threshold = float(np.quantile(development[mode], 1 - fraction))
            entries.append({'nominal_coverage': fraction, 'threshold': threshold,
                            'dev': anchor.metrics(development, development[mode] >= threshold),
                            'heldout': anchor.metrics(test, test[mode] >= threshold),
                            'heldout_internal': anchor.metrics(anchor.subset(test, test['internal']),
                                                              test[mode][test['internal']] >= threshold)})
        result['thresholds'][mode] = entries
    threshold = result['thresholds']['verifier'][2]['threshold']
    special = test['occluded']
    a, b, c = (acceptance(model, special[key], device) >= threshold for key in ('before', 'fixed', 'rerun'))
    result['occlusion'] = {'total': len(a), 'threshold': threshold, 'accepted_before': int(a.sum()),
                           'accepted_after_with_fixed_field': int(b.sum()),
                           'accepted_after_with_rerun_field': int(c.sum()),
                           'accepted_after_rerun_and_moved_2px': int((c & (special['moved'] >= 2)).sum()),
                           'previously_accepted_now_rejected_fixed': int((a & ~b).sum())}
    OUT.mkdir(parents=True, exist_ok=True)
    torch.save({'model': model.state_dict(), 'feature_count': fit['features'].shape[-1]}, OUT / 'VERIFIER.pt')
    (OUT / 'COMPARISON.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print(json.dumps({'coverage_20pct': {key: v[2]['heldout'] for key, v in result['thresholds'].items()},
                      'occlusion': result['occlusion']}), flush=True)


if __name__ == '__main__':
    main()
