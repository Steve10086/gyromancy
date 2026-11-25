"""Compare directly supervised feature matching and restricted candidate warps on S200."""

import argparse
import hashlib
import json
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import compare_bq_local_correspondence as local


prior, original, trial, graph, oracle = local.prior, local.original, local.trial, local.graph, local.oracle
OUT = local.OUT.parent / 'bq_point_match_and_bound_warp'
MODES = ('initial', 'frozen_fit', 'point_fit', 'coarse_only', 'similarity_only')


def raw_features(levels, image):
    feature = levels[1].float()
    ink = F.adaptive_avg_pool2d(image.float(), feature.shape[-2:])
    return torch.cat((feature, ink), 1)


def project(layer, features):
    projected = F.normalize(layer(features[:, :-1]), dim=1)
    return torch.cat((projected, features[:, -1:]), 1)


def match_projection(base):
    rank = base.feature_projection[1]
    new = nn.Conv2d(rank.in_channels, rank.out_channels, 3, padding=1, device=rank.weight.device)
    with torch.no_grad():
        new.weight.zero_()
        new.weight[:, :, 1:2, 1:2].copy_(rank.weight)
        new.bias.copy_(rank.bias)
    return new


def offsets(device):
    shifts = torch.arange(-local.RADIUS, local.RADIUS + 1, device=device, dtype=torch.float32)
    y, x = torch.meshgrid(shifts, shifts, indexing='ij')
    return torch.stack((x, y), dim=-1).reshape(local.CELLS, 2)


@torch.no_grad()
def cache_training(model, annotations, data, used, device):
    ids = sorted({n[0] for _, n in used})
    slots = {n: k for k, n in enumerate(ids)}
    masks = data['target_masks'][ids].float()
    rows = []
    for tile in masks.split(48):
        levels, tokens, fine = model.encode_query(tile)
        rows.append((raw_features(levels, tile), tokens, fine))
    template, tokens, fine = (torch.cat(parts) for parts in zip(*rows))
    cache = {}
    for part in original.main.post.frozen.grouped_batches(data, used, 24):
        query = original.previous.batch_queries(data, part, device)
        levels, qt, qf = model.encode_query(query)
        order = torch.tensor([slots[n[0]] for _, n in part], device=device)
        c, r = model.predict_fields(qt, qf, tokens[order, None], fine[order, None])
        features = raw_features(levels, query).half()
        canonical, observed, valid, *_ = annotations.correspondences(data, part, c[:, 0])
        in_template = original.compose(c[:, 0], r[:, 0], observed, inverse=True)
        h, w = template.shape[-2:]
        shift = (in_template - canonical) * canonical.new_tensor((w / 2, h / 2))
        visible = valid[:, :, None]
        visible = visible & (shift.abs() <= local.RADIUS).all(-1) & (canonical.abs() < 1).all(-1)
        for j, (i, _) in enumerate(part):
            template_pos = slots[part[j][1][0]]
            cache[i] = (features[j], template_pos, c[j, 0], r[j, 0], canonical[j].flatten(0, 1),
                        shift[j].flatten(0, 1), visible[j].flatten())
    return template.half(), cache


def lookup_costs(costs, coordinates):
    return F.grid_sample(costs, coordinates[:, :, None], align_corners=False)[:, :, :, 0].transpose(1, 2)


def train(layer, templates, cache, batches, data, device):
    optimizer = torch.optim.AdamW(layer.parameters(), lr=6e-4)
    shift_grid = offsets(device)
    history = []
    start = time.monotonic()
    for step, batch in enumerate(batches, 1):
        optimizer.zero_grad(set_to_none=True)
        total = 0.
        for part in original.main.post.frozen.grouped_batches(data, batch, 16):
            q, order, c, r, mark, displacement, visible = zip(*(cache[i] for i, _ in part))
            q, c, r, mark, displacement, visible = map(torch.stack, (q, c, r, mark, displacement, visible))
            t = templates[list(order)].float()
            _, costs, _, _ = local.evidence(project(layer, q.float()), project(layer, t), c, r)
            sampled = lookup_costs(costs, mark)
            delta = shift_grid[None, None] - displacement[:, :, None]
            labels = (-delta.square().sum(-1) / (2 * .45 ** 2)).softmax(-1)
            # Include misaligned points, rather than letting nearly aligned points dominate the batch.
            weight = visible * (.5 + displacement.norm(dim=-1).clamp(max=2.))
            per_point = -(labels * sampled.log_softmax(-1)).sum(-1)
            loss = (per_point * weight).sum() / weight.sum().clamp_min(1.)
            weighted = loss * (len(part) / len(batch))
            weighted.backward()
            total += float(weighted.detach())
        nn.utils.clip_grad_norm_(layer.parameters(), 5., error_if_nonfinite=True)
        optimizer.step()
        if step == 1 or step % 20 == 0 or step == len(batches):
            row = {'step': step, 'point_ce': total, 'seconds': round(time.monotonic() - start, 2)}
            history.append(row)
            print(json.dumps(row), flush=True)
    return history


def without_residual(residual):
    return torch.cat((residual[:, :2], torch.zeros_like(residual[:, 2:])), 1)


def fitted_similarity(coarse, residual):
    lattice = original.base.unit_grid(8, 8, len(coarse), coarse.device)
    points = original.compose(coarse, residual, lattice)
    similarity = original.previous.partial.similarity_projection(lattice, points)
    return similarity


def similarity_points(pose, coords, inverse=False):
    a, b, tx, ty = (v[:, None, None] for v in pose.unbind(-1))
    x, y = coords.unbind(-1)
    if inverse:
        x, y = x - tx, y - ty
        scale = (a.square() + b.square()).clamp_min(1e-8)
        return torch.stack(((a * x + b * y) / scale, (a * y - b * x) / scale), dim=-1)
    return torch.stack((a * x - b * y + tx, b * x + a * y + ty), dim=-1)


class WarpComparison:
    modes = MODES

    def __init__(self, base, tuned):
        self.base = base.feature_projection[1]
        self.tuned = tuned

    def cache_maps(self, model, masks):
        rotations = []
        for quarter in range(4):
            views = masks.rot90(-quarter, (-2, -1))
            maps = [raw_features(model.features(p), p) for p in views.split(48)]
            rotations.append(torch.cat(maps))
        return torch.stack(rotations, dim=1)

    def variants(self, source, target, c, r):
        same = {
            'frozen_fit': local.evidence(project(self.base, source), project(self.base, target), c, r),
            'point_fit': local.evidence(project(self.tuned, source), project(self.tuned, target), c, r)
        }
        return {kind: local.direct_fit(packet, r) for kind, packet in same.items()}, same

    def grids(self, levels, query, template, c, r, locations):
        source = raw_features(levels, query).repeat_interleave(local.TOP, 0)
        residuals, _ = self.variants(source, template.flatten(0, 1), c, r)
        no_local = without_residual(r)
        residuals['coarse_only'] = no_local
        updated = {kind: (original.compose(c, fine, locations, inverse=True), fine)
                   for kind, fine in residuals.items()}
        updated['similarity_only'] = (similarity_points(fitted_similarity(c, r), locations, inverse=True), no_local)
        return updated


def measure_points(costs, t, q, c, r, side, shift_grid):
    k = lookup_costs(costs, t[None])[0]
    units = k.new_tensor((2 / costs.shape[-1], 2 / costs.shape[-2]))
    point_a = t + shift_grid[k.argmax(1)] * units
    point_b = t + (k.softmax(-1) @ shift_grid) * units
    points = {
        'unadjusted': t,
        'argmax': point_a,
        'softargmax': point_b,
    }
    result = {}
    for name, x in points.items():
        selected = original.compose(c, r, x[None, :, None])[0, :, 0]
        delta = (selected - q).norm(dim=-1) * side / 2
        result[f'{name}_mean_px'] = float(delta.mean())
        result[f'{name}_within_1px'] = float((delta <= 1.).float().mean())
    return result


@torch.inference_mode()
def geometry(model, comparison, data, landmarks, device):
    starting = prior.field_diagnostic.predict(model, data, landmarks, device)
    shift_grid = offsets(device)
    result = []
    for case, (quarter, c, r) in zip(landmarks, starting):
        c, r = c[None], r[None]
        q = torch.tensor(case['image'], device=device, dtype=torch.float32)[None, None]
        side = q.shape[-1]
        idx = data['name_index'][case['truth']]
        t = data['target_masks'][idx:idx + 1].float().rot90(-quarter, (-2, -1))
        source, target = [raw_features(model.features(x), x) for x in (q, t)]
        residuals, packets = comparison.variants(source, target, c, r)
        mark = torch.tensor(case['edit'], device=device)[None, :, None]
        mark = oracle.rotate(mark, quarter)
        location = torch.from_numpy(case['query_edit']).to(device)
        residuals.update(initial=r, coarse_only=without_residual(r))
        maps = {kind: original.compose(c, field, mark) for kind, field in residuals.items()}
        maps['similarity_only'] = similarity_points(fitted_similarity(c, r), mark)
        by_mode = {kind: float(((points[0, :, 0] - location).norm(dim=-1) * side / 2).median())
                   for kind, points in maps.items()}
        canonical = torch.tensor(case['canonical'], device=device).reshape(-1, 2)
        canonical = oracle.rotate(canonical, quarter)
        observed = torch.tensor(case['observed'], device=device).reshape(-1, 2)
        probe = {kind: measure_points(packet[1], canonical, observed, c, r, side, shift_grid)
                 for kind, packet in packets.items()}
        result.append({'index': case['index'], 'edit_median_px': by_mode, 'point_probe': probe})
    return result


def summarize_geometry(rows):
    baseline = np.array([r['edit_median_px']['initial'] for r in rows])
    edits = {}
    for kind in MODES:
        current = np.array([r['edit_median_px'][kind] for r in rows])
        edits[kind] = {'median_px': float(np.median(current)), 'paired_delta_px': float(np.median(current - baseline)),
                       'improved_cases': int((current < baseline - 1e-4).sum())}
    points = {kind: {key: float(np.median([r['point_probe'][kind][key] for r in rows]))
                     for key in rows[0]['point_probe'][kind]}
              for kind in ('frozen_fit', 'point_fit')}
    return {'edits': edits, 'point_probe': points}


def main(args):
    started = time.monotonic()
    directory = OUT / args.run
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / 'RESULTS.json').exists():
        raise FileExistsError(directory / 'RESULTS.json')
    device, base, audit, model, _ = trial.prepare()
    source = torch.load(prior.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(source['model'])
    model.eval().requires_grad_(False)
    combined, annotation, _, _ = prior.views.edited.catalogue(base, audit, device)
    data, start = prior.views.kept.extend(combined, annotation, device, prior.views.reference.verified,
                                          labels_dir=prior.views.LABELS)
    extension = oracle.read(prior.views.LABELS / 'SUMMARY.json')['new_views']
    boundary = len(data['rows']) - extension
    sampler = prior.views.MoreViews(prior.views.kept.KeptSampler(base, data, start, stop=boundary), data, start, boundary)
    batches = prior.schedule(sampler, source['step'], args.steps, args.batch)
    used = sorted({i: ids for part in batches for i, ids in part}.items())
    templates, cache = cache_training(model, annotation, data, used, device)
    valid = torch.stack([item[-1].sum() for item in cache.values()]).sum().item()
    print(json.dumps({'training_inputs': len(cache), 'valid_point_labels': valid}), flush=True)
    layer = match_projection(model)
    with torch.inference_mode(), torch.backends.cudnn.flags(allow_tf32=False):
        raw = templates[:8].float()
        torch.testing.assert_close(project(layer, raw), project(model.feature_projection[1], raw), atol=1e-5, rtol=1e-5)
    history = train(layer, templates, cache, batches, data, device)
    torch.save({'projection': layer.state_dict()}, directory / 'POINT_PROJECTION.pt')
    del cache, templates
    protocol = {'steps': args.steps, 'batch': args.batch, 'training_inputs': len(used), 'point_labels': valid,
                'schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest(),
                'projector_params': sum(p.numel() for p in layer.parameters()), 'window': local.WINDOW,
                'shortlist': local.TOP, 'frozen_base_bq': True}
    result = {'protocol': protocol, 'training': history}
    if not args.smoke:
        bank, views, landmarks = prior.eval_bank(base, device)
        comparison = WarpComparison(model, layer.eval())
        rows = geometry(model, comparison, bank, landmarks, device)
        result['geometry'] = summarize_geometry(rows)
        result['geometry_rows'] = rows
        print(json.dumps(result['geometry']), flush=True)
        graph_bank = graph.GraphBank()
        for condition, indices in views.items():
            metrics, cases, _ = local.rank(model, {}, bank, indices, graph_bank, device, alternative=comparison)
            summary = {k: v['reranked_top1'] for k, v in metrics.items()}
            first = 215 if condition == 'full' else 271
            assert summary['initial'] == first, summary
            expected_fit = 220 if condition == 'full' else 265
            assert summary['frozen_fit'] == expected_fit, summary
            result[condition] = metrics
            print(json.dumps({'condition': condition, 'top1': summary}), flush=True)
            (directory / f'{condition.upper()}_ROWS.json').write_text(json.dumps(cases), encoding='utf-8')
            (directory / 'PROGRESS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    result['seconds'] = round(time.monotonic() - started, 1)
    (directory / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--steps', type=int, default=80)
    parser.add_argument('--batch', type=int, default=64)
    parser.add_argument('--smoke', action='store_true')
    main(parser.parse_args())
