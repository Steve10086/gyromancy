"""Compare fixed and locally rotated feature neighborhoods around BQ read points."""

import argparse
import hashlib
import json
import math
import time

import numpy as np
import torch
from torch import nn

import audit_bq_sparse_convergence as audit
import train_bq_sparse_coordinate_residual as residual
import train_bq_sparse_readout as sparse
from train_bq_point_match_and_bound_warp import similarity_points


original, trial, reference, local = sparse.original, sparse.trial, sparse.reference, sparse.local
OUT = sparse.OUT / 'patch_rotation'
MAX_DEG = 20.
STRESS = (0, -5, 5, -10, 10)
ARMS = ('fixed_patch', 'local_rotation')


def stencil(coords, stride, *, include_center=False):
    offsets = ((1., 0.), (-1., 0.), (0., 1.), (0., -1.))
    if include_center:
        offsets = ((0., 0.), *offsets)
    return coords.new_tensor(offsets) * (2 * stride / (4 * coords.shape[-2]))


def sample_patch(feature, coords, side, stride):
    width, count = coords.shape[-3:-1]
    result = sparse.sample_features(feature, coords.flatten(3, 4), side, stride)
    return result.unflatten(-2, (width, count))


def query_neighborhood(anchors, coords, pose, stride, angle=None):
    offsets = stencil(coords, stride)
    u, v = offsets.unbind(-1)
    if angle is not None:
        c, s = angle[..., None].cos(), angle[..., None].sin()
        u, v = c * u - s * v, s * u + c * v
    a, b = pose[..., :2].unbind(-1)
    a, b = a[..., None, None, None], b[..., None, None, None]
    shift = torch.stack((a * u - b * v, b * u + a * v), -1)
    return anchors[..., None, :] + shift


class PatchReader(nn.Module):
    def __init__(self, reader, *, rotating):
        super().__init__()
        self.reader = reader.requires_grad_(False).eval()
        self.angle = None
        if rotating:
            self.angle = nn.Sequential(nn.Conv2d(4 * sparse.WIDTH, 32, 3, padding=1), nn.SiLU(), nn.Conv2d(32, 1, 1))
            nn.init.zeros_(self.angle[-1].weight)
            nn.init.zeros_(self.angle[-1].bias)
        width = 2 * sparse.WIDTH + 6
        self.patch_features = nn.ModuleList(nn.Sequential(nn.Linear(width, 32), nn.LayerNorm(32),
                                                          nn.SiLU(), nn.Linear(32, 16)) for _ in self.reader.levels)
        self.correction = nn.Sequential(nn.Linear(64, 48), nn.LayerNorm(48), nn.SiLU(), nn.Linear(48, 1))
        nn.init.zeros_(self.correction[-1].weight)
        nn.init.zeros_(self.correction[-1].bias)

    def templates(self, features, coords):
        values = []
        for level, feature in zip(self.reader.levels, features):
            neighborhood = coords[:, None, :, :, None] + stencil(coords, level.stride, include_center=True)
            values.append(sample_patch(level.encode(feature), neighborhood, 4 * coords.shape[-2], level.stride)[:, 0])
        return tuple(values)

    def local_angle(self, feature, template, anchors, coords, pose, side):
        if self.angle is None:
            return None
        stride = self.reader.levels[0].stride
        q = sample_patch(feature, query_neighborhood(anchors, coords, pose, stride), side, stride).unbind(-2)
        t = template.unbind(-2)
        gradients = torch.cat((q[0] - q[1], q[2] - q[3], t[0] - t[1], t[2] - t[3]), -1)
        value = self.angle(gradients.flatten(0, 1).permute(0, 3, 1, 2))[:, 0]
        return value.tanh().unflatten(0, pose.shape[:2]) * math.radians(MAX_DEG)

    def forward(self, query, token, coords, mask, pose, side):
        anchors = similarity_points(pose.flatten(0, 1), coords.flatten(0, 1)).unflatten(0, pose.shape[:2])
        maps = [layer.encode(level) for layer, level in zip(self.reader.levels, query)]
        center = tuple(x[..., 0, :] for x in token)
        templates = tuple(x[..., 1:, :] for x in token)
        angle = self.local_angle(maps[0], templates[0], anchors, coords, pose, side)
        center_values, evidence = [], []
        weight = mask.flatten(3)
        weight = weight / weight.sum(-1, keepdim=True).clamp_min(1)
        for layer, features, target_center, target, patch_head, raw in zip(
                self.reader.levels, maps, center, templates, self.patch_features, query):
            center_values.append(layer(raw, target_center, anchors, coords, mask, 0., side)[0])
            patch = sample_patch(features, query_neighborhood(anchors, coords, pose, layer.stride, angle), side, layer.stride)
            product = patch * target
            descriptors = torch.cat(((patch - target).abs().mean(-2), product.mean(-2), product.sum(-1), coords), -1)
            regional = weight @ patch_head(descriptors).flatten(2, 3)
            evidence.append(regional.flatten(2))
        base_score = self.reader.scorer(torch.cat(center_values, -1)).squeeze(-1)
        score = base_score + self.correction(torch.cat(evidence, -1)).squeeze(-1)
        if angle is None:
            regularizer = score.new_zeros((*score.shape, 1))
        else:
            ground = mask[:, :, 0]
            regularizer = ((angle.abs() * ground).sum((-2, -1)) / ground.sum((-2, -1)).clamp_min(1)
                           / math.radians(MAX_DEG))[..., None]
        return score, regularizer


def rotate_pose(pose, center, degrees):
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    a, b, u, v = pose.unbind(-1)
    x, y = center.unbind(-1)
    initial_x, initial_y = a * x - b * y + u, b * x + a * y + v
    a2, b2 = a * c - b * s, a * s + b * c
    return torch.stack((a2, b2, initial_x - (a2 * x - b2 * y), initial_y - (b2 * x + a2 * y)), -1)


@torch.inference_mode()
def angle_test(model, arms, data, records, device):
    bank = sparse.Bank(model, data, [data['name_index'][n] for n in sorted(data['split']['val'])])
    cache = {name: bank.cache_tokens(head) for name, head in arms.items()}
    results = {}
    for label, rows in records.items():
        if label == 'jitter_matched_candidates':
            continue
        by_index = {r['index']: r for r in rows}
        items = [(r['index'], [data['name_index'][n] for n in r['candidates']]) for r in rows]
        totals = {name: dict.fromkeys(STRESS, 0) for name in arms}
        rotations = {name: [] for name in arms}
        for batch, image in local.evaluation_batches(data, items, device, 1):
            state = model.encode_query(image)
            ids = bank.lookup_ids(batch, device)
            turns, coords, mask, pose, _, _ = bank.pose(image, state, ids)
            mass = bank.mass[ids, turns]
            centers = (mass[..., None] * coords).sum((-2, -3)) / mass.sum((-1, -2)).clamp_min(1e-6)[..., None]
            expected = [by_index[i]['structure'] for i,_ in batch]
            choices = [by_index[i]['candidates'] for i,_ in batch]
            for name, head in arms.items():
                token = tuple(t[ids, turns] for t in cache[name])
                for a in STRESS:
                    place = rotate_pose(pose, centers, a) if a else pose
                    scores, shift = head(state[0][1:3], token, coords, mask, place, image.shape[-1])
                    totals[name][a] += sum(t[k] == p for t,k,p in zip(choices, scores.argmax(1).tolist(), expected))
                    if not a and name == 'local_rotation':
                        rotations[name].extend((shift[..., 0] * MAX_DEG).flatten().tolist())
        results[label] = {'cases': len(rows), 'top1': totals,
                          'mean_absolute_predicted_angle_deg': {n: float(np.mean(v)) for n,v in rotations.items() if v}}
    return results


def run(args):
    started = time.monotonic()
    out = OUT / args.run
    out.mkdir(parents=True, exist_ok=False)
    device, base, archive, model, _ = trial.prepare()
    frozen = torch.load(reference.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(frozen['model'])
    model.eval().requires_grad_(False)
    source = torch.load(residual.START, map_location='cpu', weights_only=True)
    base_reader = sparse.Reader(False).to(device)
    base_reader.load_state_dict(source['heads']['paired_ce'])
    heads = {name: PatchReader(base_reader, rotating=name == 'local_rotation').to(device) for name in ARMS}
    missing, unexpected = heads['local_rotation'].load_state_dict(heads['fixed_patch'].state_dict(), strict=False)
    assert not unexpected and all(key.startswith('angle.') for key in missing)
    views = reference.views
    combined, labels, _, _ = views.edited.catalogue(base, archive, device)
    data, start = views.kept.extend(combined, labels, device, views.reference.verified, labels_dir=views.LABELS)
    boundary = len(data['rows']) - local.previous.oracle.read(views.LABELS / 'SUMMARY.json')['new_views']
    sampler = views.MoreViews(views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    batches = local.previous.prior.batches_from(sampler, frozen['step'] + source['step'], args.steps, args.batch)
    protocol = {'reader_source': str(residual.START), 'reader_step': source['step'], 'steps': args.steps,
                'batch': args.batch, 'max_local_angle_deg': MAX_DEG,
                'extra_params': {name: sum(p.numel() for p in head.parameters() if p.requires_grad) for name, head in heads.items()},
                'schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest()}
    print(json.dumps(protocol), flush=True)
    report = {'protocol': protocol, 'history': sparse.fit(model, heads, data, batches, out, device,
                                                          motion_key='mean_local_angle_deg', motion_scale=MAX_DEG)}
    del data, combined, labels, sampler
    validation, matched, landmarks = reference.eval_bank(base, device)
    rivals = {r['index']: r['rival'] for r in landmarks}
    sample = {tag: local.previous.oracle.read(local.RECORDED / f'{tag.upper()}_ROWS.json')['fixed_shortlist']['initial']
              for tag in ('full', 'jitter')}
    mapping = dict(zip(matched['full'], matched['jitter']))
    sample['jitter_matched_candidates'] = [dict(row, index=mapping[row['index']]) for row in sample['full'] if row['index'] in mapping]
    first = sparse.Reader(False).to(device).eval()
    first.load_state_dict(torch.load(sparse.OUT / 'kept120' / 'CHECKPOINT.pt', map_location='cpu', weights_only=True)['heads']['pose_read'])
    scores = audit.heldout(model, dict(heads, initial_reader=first, step360=base_reader), validation, sample,
                           mapping, rivals, device, out)
    report.update(scores)
    assert report['evaluation']['full']['step360']['raw_top1'] == 238
    report['angle_stress'] = angle_test(model, dict(heads, step360=base_reader), validation, sample, device)
    print(json.dumps({'raw_top1': {tag: {n: g[n]['raw_top1'] for n in ('step360', *ARMS)}
                                 for tag,g in report['evaluation'].items()}, 'angle_stress': report['angle_stress']}), flush=True)
    report['seconds'] = round(time.monotonic() - started, 1)
    (out / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--batch', type=int, default=64)
    run(parser.parse_args())
