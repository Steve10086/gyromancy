"""Direct-fit the existing deformation family on held-out wrong junctions."""

import csv
import json
import math

import torch
import torch.nn.functional as F

import train_bq_posttrain_junction_refiner as trial
import train_bq_wrong_junction_refiner as focused


STEPS = 180
ARMS = ('local', 'local_and_global')
rigid = trial.rigid
velocity = rigid.velocity
rec = trial.rec


def components(model, query, template):
    params = model.coarse.field_parameters(query, template)
    points = rec.base.unit_grid(32, 32, len(query), query.device)
    coarse = F.grid_sample(query, rec.field.field_points(params, points), align_corners=False)
    return model.details(query, template, params, coarse), params, points


def native_error(grid, target, query, side):
    mapped = trial.edge.sample(grid, target[:, None])[:, 0]
    return (mapped - query).norm(dim=-1) * (side / 2)


def normalized(loss, support):
    return (loss * support).sum(1) / support.sum(1).clamp_min(1)


def fit(detail, params, coords, label_batch, side, wrong, global_motion):
    target, truth, types, target_edges, query_edges, edge_mask = label_batch
    weight = velocity.VELOCITY_LIMIT / rigid.local.MAX_VELOCITY
    raw = (weight * detail['controls'].tanh()).clamp(-.9999, .9999).atanh().detach().requires_grad_()
    offset = raw.new_zeros((len(raw), 4), requires_grad=True)
    opt = torch.optim.Adam((raw, offset) if global_motion else (raw,), lr=.04)
    support = focused.junctions(types).float() + wrong.float()
    best = torch.full((len(raw),), torch.inf, device=raw.device)
    result = detail['forward'].clone()
    for index in range(STEPS + 1):
        controls = (raw.tanh() / weight).atanh()
        direct, lattice = velocity.integrate(controls)
        shifted = coords + velocity.sample(direct, coords)
        base = rec.field.field_points(params, shifted)
        center = detail['center']
        angle = detail['radians']
        if global_motion:
            change = offset.tanh()
            angle = angle + (math.pi / 4) * change[:, 0]
            base = center + (base - center) * (math.log(4 / 3) * change[:, 1, None, None, None]).exp()
        grid = rigid.rigid_map(base, center, angle)
        if global_motion:
            grid = grid + .5 * change[:, None, None, 2:]
        node = native_error(grid, target, truth, side)
        stroke = (trial.edge.sample(grid, target_edges) - query_edges).norm(dim=-1).mean(-1) * (side / 2)
        det = velocity.minimum_determinant(lattice + direct.movedim(1, -1))
        loss = normalized(node, support) + .6 * normalized(stroke, edge_mask)
        feasible = (det >= velocity.MIN_DET) & (loss.detach() < best)
        best = torch.where(feasible, loss.detach(), best)
        result = torch.where(feasible[:, None, None, None], grid.detach(), result)
        if index == STEPS:
            break
        reg = 16 * F.relu(.2 - det).square() + .01 * controls.square().mean(1)
        opt.zero_grad(set_to_none=True)
        (loss + reg).mean().backward()
        opt.step()
    return result


def main():
    torch.set_num_threads(1)
    rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    data = trial.post.load_data(trial.post.FIELD_DATA, device)
    labels = trial.Labels(data, device)
    model = trial.staged.load_model(trial.staged.read(trial.OUT / 'pixel.pt'), device).eval().requires_grad_(False)
    with (focused.OUT / 'HELDOUT_JUNCTIONS.csv').open(encoding='utf8', newline='') as stream:
        wrong_cases = {row['case'] for row in csv.DictReader(stream) if float(row['pixel_wrong']) > 0}
    items = trial.items_for(data, [i for i, row in enumerate(data['rows']) if row['image_path'] in wrong_cases])
    result = {arm: {'corrected_within_1px': 0, 'remaining_mistaken': 0, 'wrong_error_sum': 0., 'kept_correct': 0,
                    'warp_dice_sum': 0.} for arm in ('pixel', *ARMS)}
    total = original_correct = 0
    for side, part in trial.post.batching.split_batches(data, items):
        with torch.no_grad():
            original, _, template, _ = rec.make_batch(data, part, device)
            batch = labels.batch(part)
            t_points, expected, types, *_ = batch
            detail, params, coords = components(model, original, template)
            before, wrong = trial.row_stats(trial.edge.sample(detail['forward'], t_points[:, None])[:, 0], expected, types, side)
            correct = (before <= 1.) & focused.junctions(types)
            total += int(wrong.sum())
            original_correct += int(correct.sum())
        fields = {'pixel': detail['forward']}
        for arm in ARMS:
            fields[arm] = fit(detail, params, coords, batch, side, wrong, arm == 'local_and_global')
        with torch.no_grad():
            for arm, field in fields.items():
                error, still_wrong = trial.row_stats(trial.edge.sample(field, t_points[:, None])[:, 0], expected, types, side)
                dice = rec.reconstruction_scores(F.grid_sample(original, field, align_corners=False), template)[0]
                result[arm]['corrected_within_1px'] += int((wrong & (error <= 1.)).sum())
                result[arm]['remaining_mistaken'] += int((wrong & still_wrong).sum())
                result[arm]['wrong_error_sum'] += float(error[wrong].sum())
                result[arm]['kept_correct'] += int((correct & (error <= 1.)).sum())
                result[arm]['warp_dice_sum'] += float(dice.sum())
    if total != 111:
        raise ValueError(f'expected to reproduce 111 starting mistakes, observed {total}')
    for values in result.values():
        values['original_wrong_mean_error_px'] = values.pop('wrong_error_sum') / total
        values['case_mean_dice'] = values.pop('warp_dice_sum') / len(items)
    report = {'cases': len(items), 'original_mistaken_junctions': total, 'original_correct_junctions': original_correct,
              'direct_fit_steps': STEPS, 'results': result}
    (focused.OUT / 'FIELD_ORACLE.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    main()
