"""Optimize fixed input/template warps without a learned field predictor."""

import argparse
import json
import math

import torch
import torch.nn.functional as F
from scipy.ndimage import binary_fill_holes, generate_binary_structure, label

import train_bq_posttrain_junction_refiner as trial


OUT = trial.OUT.parent / 'bq_fixed_pair_loss_landscape'
MODEL = trial.OUT / 'pixel.pt'
rigid, rec = trial.rigid, trial.rec
velocity = rigid.velocity
STEPS = 650
FAMILIES = (
    ('local_original', 8, False, 'original'),
    ('full_original', 8, True, 'original'),
    ('full_dice', 8, True, 'dice'),
    ('dense_original', 24, True, 'original'),
    ('dense_dice', 24, True, 'dice'),
)


class CaptureAll(trial.fp_eval.distortion.CaptureWarp):
    def finish_views(self, q, ids, params, warped, targets, selected):
        self.views = params, warped
        return super().finish_views(q, ids, params, warped, targets, selected)


def initial_fields(model, query, template):
    selector = CaptureAll().to(query.device)
    selector.field = model.coarse
    selector.cache_templates(template)
    _, view = selector.align(query, selector.query_tokens(query), torch.zeros((1, 1), device=query.device, dtype=torch.long))
    params, coarse = selector.views
    directions = query.new_tensor(((1, 0), (0, -1), (-1, 0), (0, 1)))
    details = model.details(query.expand(4, -1, -1, -1), template.expand(4, -1, -1, -1), params, coarse, directions)
    theta = torch.atan2(params[:, 1], params[:, 0])
    params = torch.cat((theta[:, None], params[:, 2:]), dim=1)
    angles = (details['radians'] / rigid.ANGLE_LIMIT).clamp(-.999, .999).atanh()
    scale = rigid.local.MAX_VELOCITY / velocity.VELOCITY_LIMIT
    raw = (details['controls'].tanh() / scale).clamp(-.9999, .9999).atanh()
    return int(view), params, angles, raw, directions, details['output'][int(view):int(view) + 1]


def starts(initial, control_side, move_coarse, *, seed):
    view, params, angles, raw, dirs, _ = initial
    other = [i for i in range(4) if i != view]
    indices = [view] * 5 + other
    names = ['warm', 'zero_local', 'perturb_1', 'perturb_2', 'perturb_3'] + [f'view_{i}' for i in other]
    p, a, v, directions = params[indices].clone(), angles[indices].clone(), raw[indices].clone(), dirs[indices].clone()
    rng = torch.Generator(device=p.device).manual_seed(seed)
    v[1] = 0
    v[2:5] += .45 * torch.randn(v[2:5].shape, device=p.device, generator=rng)
    if move_coarse:
        p[2:5, 0] += p.new_tensor((-.20, .20, .40))
        p[2:5, 1:] += .15 * torch.randn(p[2:5, 1:].shape, device=p.device, generator=rng)
        a[2:5] += a.new_tensor((.12, -.12, -.20))
    if control_side != velocity.CONTROL_SIDE:
        v = F.interpolate(v.reshape(len(v), 2, 8, 8), size=(control_side, control_side), mode='bilinear',
                          align_corners=False).flatten(1)
    return names, indices, p, a, v, directions


def field(p, a, v, direction, tgrid, qgrid, control_side, *, inverse=True):
    params = torch.cat((p[:, :1].cos(), p[:, :1].sin(), p[:, 1:]), dim=1)
    angle = rigid.ANGLE_LIMIT * a.tanh()
    scale = rigid.local.MAX_VELOCITY / velocity.VELOCITY_LIMIT
    controls = (scale * v.tanh()).atanh()
    disp, lattice = velocity.integrate(controls, control_side=control_side)
    local = tgrid + velocity.sample(disp, tgrid)
    center = rec.field.field_points(params, velocity.rotate(tgrid, direction)).mean((1, 2), keepdim=True)
    forward = rigid.rigid_map(rec.field.field_points(params, velocity.rotate(local, direction)), center, angle)
    det = velocity.minimum_determinant(lattice + disp.movedim(1, -1))
    inverse_grid = None
    inv_det = det
    if inverse:
        inv_disp, _ = velocity.integrate(controls, inverse=True, control_side=control_side)
        inv_det = velocity.minimum_determinant(lattice + inv_disp.movedim(1, -1))
        before_coarse = rec.field.field_points(params, rigid.rigid_map(qgrid, center, -angle), inverse=True)
        before_view = velocity.rotate(before_coarse, direction * direction.new_tensor((1, -1)))
        inverse_grid = before_view + velocity.sample(inv_disp, before_view)
    return forward, inverse_grid, local, controls, torch.stack((det, inv_det))


def evaluate(output, template):
    pred, gt = output >= .5, template >= .5
    dims = (1, 2, 3)
    fp, fn = (pred & ~gt).sum(dims), (~pred & gt).sum(dims)
    dice, _, iou = rec.reconstruction_scores(output, template)
    return {'dice': dice, 'hard_iou': iou, 'fp': fp, 'fn': fn, 'mismatch': fp + fn}


def terms(images, tgrid, qgrid, p, a, v, direction, control_side, objective):
    query, qd, template, td = images
    forward, reverse, local, controls, minima = field(p, a, v, direction, tgrid, qgrid, control_side)
    out = F.grid_sample(query, forward, align_corners=False)
    scores = evaluate(out, template)
    geometry = .5 * (rigid.probe.distance(qd, forward, template) + rigid.probe.distance(td, reverse, query))
    strain = rigid.excessive_strain(local, template, per_case=True)
    barrier = rigid.shared.BARRIER_WEIGHT * F.relu(rigid.shared.BARRIER_TARGET - minima).square().mean(0)
    original = 1 - scores['dice'] + geometry + rigid.STRAIN_WEIGHT * strain
    original = original + barrier + rec.FIELD_WEIGHT * controls.square().mean(1)
    pure = 1 - scores['dice']
    objective_value = original if objective == 'original' else pure
    penalty = 16 * F.relu(.06 - minima).square().mean(0) if objective == 'dice' else 0.
    scores.update(original_loss=original, fit_loss=objective_value, distance=geometry, strain=strain,
                  minimum_jacobian=minima.amin(0))
    return out, scores, objective_value + penalty


def save_best(tracked, criterion, scores, out, index):
    finite = torch.isfinite(criterion) & (scores['minimum_jacobian'] >= velocity.MIN_DET)
    take = finite & (criterion < tracked['criterion'])
    tracked['criterion'] = torch.where(take, criterion, tracked['criterion'])
    tracked['out'] = torch.where(take[:, None, None, None], out, tracked['out'])
    tracked['step'] = torch.where(take, index, tracked['step'])
    for key, value in scores.items():
        if key not in tracked['scores']:
            tracked['scores'][key] = torch.zeros_like(value)
        tracked['scores'][key] = torch.where(take, value, tracked['scores'][key])


def fit(images, initial, family, steps, seed):
    name, control_side, train_coarse, objective = family
    names, view_ids, p, a, v, direction = starts(initial, control_side, train_coarse, seed=seed)
    n, device = len(names), p.device
    p.requires_grad_(train_coarse)
    a.requires_grad_(train_coarse)
    v.requires_grad_()
    opt = torch.optim.Adam((p, a, v) if train_coarse else (v,), lr=.025)
    images = tuple(img.expand(n, -1, -1, -1) for img in images)
    tgrid = rec.base.unit_grid(32, 32, n, device)
    qgrid = rec.base.unit_grid(*images[0].shape[-2:], n, device)
    def new_tracker():
        return {'out': torch.zeros_like(images[2]), 'criterion': torch.full((n,), torch.inf, device=device),
                'scores': {}, 'step': torch.zeros((n,), dtype=torch.long, device=device)}

    best, hard = new_tracker(), new_tracker()
    curve = {}
    for index in range(steps + 1):
        out, scores, total = terms(images, tgrid, qgrid, p, a, v, direction, control_side, objective)
        with torch.no_grad():
            save_best(best, scores['fit_loss'], scores, out, index)
            # Tie-break an equal number of mismatched binary pixels using soft Dice.
            save_best(hard, scores['mismatch'].float() + .25 * (1 - scores['dice']), scores, out, index)
            if index in (0, steps // 2, (steps * 3) // 4, steps):
                curve[str(index)] = [float(x) if math.isfinite(float(x)) else None for x in best['criterion']]
        if index == steps:
            break
        opt.zero_grad(set_to_none=True)
        total.mean().backward()
        opt.param_groups[0]['lr'] = .00015 + .025 * .5 * (1 + math.cos(math.pi * index / steps))
        opt.step()
    eligible = torch.isfinite(best['criterion']).tolist()
    if not any(eligible):
        raise ValueError(f'no start reached an invertible field: {name}')

    def record(track, index):
        if not eligible[index]:
            return {'start': names[index], 'view': view_ids[index], 'no_valid_field': True}
        return {'start': names[index], 'view': view_ids[index], 'step': int(track['step'][index]),
                **{k: float(values[index]) for k, values in track['scores'].items()}}
    fit_index, hard_index = int(best['criterion'].argmin()), int(hard['criterion'].argmin())
    result = {'family': name, 'best_loss': record(best, fit_index), 'best_hard': record(hard, hard_index),
              'valid_starts': sum(eligible),
              'starts': [record(best, j) for j in range(n)], 'loss_curve_by_start': curve}
    return result, (best['out'][fit_index:fit_index + 1], hard['out'][hard_index:hard_index + 1])


def independent_pixel_match(query, template):
    # Per-pixel nearest matching value. This is a raster ceiling only and can fold.
    source = rec.base.unit_grid(*query.shape[-2:], 1, query.device).reshape(-1, 2)
    target = rec.base.unit_grid(32, 32, 1, query.device).reshape(-1, 2)
    costs = torch.cdist(target, source).masked_fill((query.flatten()[None] >= .5) != (template.flatten()[:, None] >= .5), torch.inf)
    grid = source[costs.argmin(1)].reshape(1, 32, 32, 2)
    out = F.grid_sample(query, grid, align_corners=False)
    spacing_ratio = velocity.DOMAIN * 32 / velocity.FLOW_SIDE
    minimum = float(velocity.minimum_determinant(grid)[0]) * spacing_ratio ** 2
    return out, minimum


def digital_topology(mask):
    x = (mask[0, 0] >= .5).cpu().numpy()
    adjacency = generate_binary_structure(2, 1)
    return {'components_8conn': int(label(x, generate_binary_structure(2, 2))[1]),
            'holes_4conn': int(label(binary_fill_holes(x, structure=adjacency) & ~x, adjacency)[1])}


def example_pairs(device):
    pairs = []
    for info in sorted((trial.post.ROOT / 'run/debug/gyromancy/bq-liquid').glob('*/info.txt')):
        meta = dict(line.split('=', 1) for line in info.read_text(encoding='utf8').splitlines() if '=' in line)
        name = meta.get('matched_template', '').split(':')[-1]
        if name not in ('wind', 'star') or name != meta.get('mainline'):
            continue
        q = rigid.probe.read_mask(info.parent / 'input.png', device)
        t = rigid.probe.read_mask(info.parent / 'template.png', device)
        pairs.append((name, q, t))
    if {name for name, _, _ in pairs} != {'wind', 'star'}:
        raise ValueError('expected both original game examples')
    star = next(template for name, _, template in pairs if name == 'star')
    target = F.pad(F.interpolate(star, (20, 20), mode='nearest'), (6, 6, 6, 6))
    translated = torch.roll(target, (-3, 4), (-2, -1))
    proof = rec.base.unit_grid(32, 32, 1, device) + target.new_tensor((4 / 16, -3 / 16))
    assert evaluate(F.grid_sample(translated, proof, align_corners=False), target)['mismatch'].item() == 0
    return [*pairs, ('exact translated control', translated, target)]


def as_numbers(values):
    return {name: float(value[0]) for name, value in values.items()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--steps', type=int, default=STEPS)
    parser.add_argument('--device', choices=('cuda', 'cpu'), default='cuda')
    parser.add_argument('--pair', action='append', choices=('wind', 'star', 'exact translated control'))
    args = parser.parse_args()
    torch.set_num_threads(1)
    rigid.shared.configure()
    device = torch.device(args.device)
    model = trial.staged.load_model(trial.staged.read(MODEL), device).eval().requires_grad_(False)
    OUT.mkdir(parents=True, exist_ok=True)
    for j, (name, query, template) in enumerate(example_pairs(device)):
        if args.pair and name not in args.pair:
            continue
        pair_dir = OUT / name.replace(' ', '_')
        pair_dir.mkdir(exist_ok=True)
        with torch.no_grad():
            initial = initial_fields(model, query, template)
            old = initial[-1]
            ceiling, det = independent_pixel_match(query, template)
        images = (query, rigid.probe.mask_distance(query), template, rigid.probe.mask_distance(template))
        summary = {'network': as_numbers(evaluate(old, template)), 'view': initial[0],
                   'query_topology': digital_topology(query), 'template_topology': digital_topology(template),
                   'independent_pixel_ceiling': {**as_numbers(evaluate(ceiling, template)), 'minimum_jacobian': det}, 'direct_fit': {}}
        variants = [query, old]
        for family in FAMILIES:
            cache = pair_dir / f'{family[0]}_{args.steps}_{args.device}.pt'
            if cache.exists():
                saved = torch.load(cache, map_location=device, weights_only=True)
                values, outputs = saved['result'], saved['images']
            else:
                values, outputs = fit(images, initial, family, args.steps, 8871 + j)
                temporary = cache.with_suffix('.tmp')
                torch.save({'result': values, 'images': tuple(image.cpu() for image in outputs)}, temporary)
                temporary.replace(cache)
            summary['direct_fit'][family[0]] = values
            variants.append(outputs[0] if family[-1] == 'original' else outputs[1])
            if family[0] == 'dense_original':
                variants.append(outputs[1])
            print(json.dumps({'pair': name, 'family': family[0], 'best_loss': values['best_loss'],
                              'best_hard': values['best_hard']}), flush=True)
        (pair_dir / 'RESULT.json').write_text(json.dumps({'steps': args.steps, 'device': args.device, **summary}, indent=2), encoding='utf8')
        trial.fp_audit.preview([{'symbol': name}], [(*variants, ceiling, template)],
                               labels=('Input', 'Network', 'Local 8 / original', 'Full 8 / original', 'Full 8 / Dice',
                                       'Full 24 / original', 'Full 24 / best hard', 'Full 24 / Dice', 'Free pixels', 'Template'),
                               output=pair_dir / 'OVERLAY.png')


if __name__ == '__main__':
    main()
