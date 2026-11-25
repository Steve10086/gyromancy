"""Matched direct-fit comparison of BQ coupling and a 2D velocity field."""

import argparse
import csv
import json
import math
from time import perf_counter

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image, ImageDraw
from scipy.ndimage import distance_transform_edt

import topo_bq_liquid_postfit_diagnostic as diagnostic
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
import topo_bq_velocity_field as velocity


OUT = post.ROOT / 'build/topo_vector_calibration_round11/bq_velocity_field_probe'
STEPS = 200
LR = 0.03


def maps(params, template_grid, query_grid, kind):
    if kind == 'coupling':
        forward = rec.field.field_points(params, template_grid)
        reverse = rec.field.field_points(params, query_grid, inverse=True)
        return forward, reverse, None
    if kind == 'similarity':
        return (velocity.similarity_map(params, template_grid),
                velocity.similarity_map(params, query_grid, inverse=True), None)
    direct, lattice = velocity.integrate(params[:, 2:velocity.PARAMETERS])
    inverse, _ = velocity.integrate(params[:, 2:velocity.PARAMETERS], inverse=True)
    forward = velocity.point_map(params, template_grid, direct)
    reverse = velocity.point_map(params, query_grid, inverse, inverse=True)
    return forward, reverse, (direct, inverse, lattice)


def foreground_average(values, mask):
    weights = mask[:, 0]
    return (values * weights).sum((1, 2)) / weights.sum((1, 2)).clamp_min(1)


def distance(distance_map, grid, mask):
    values = F.grid_sample(distance_map, grid, padding_mode='border', align_corners=False)[:, 0]
    return foreground_average(values + F.relu(grid.abs() - 1).sum(-1), mask)


def measure(params, q, qd, t, td, angle, tg, qg, kind):
    forward, reverse, integrated = maps(params, tg, qg, kind)
    output = F.grid_sample(q, forward, align_corners=False)
    dice, _, iou = rec.reconstruction_scores(output, t)
    geometry = 0.5 * (distance(qd, forward, t) + distance(td, reverse, q))
    direction, _ = quad.field_orientation(forward)
    if angle is None:
        angle_loss = torch.zeros_like(dice)
        angle_error = torch.full_like(dice, torch.nan)
    else:
        exact = torch.stack((angle.cos(), angle.sin()), -1)
        unit = direction / torch.sqrt(direction.square().sum(-1, keepdim=True) + 1e-8)
        angle_loss = 1 - (unit * exact).sum(1)
        delta = torch.atan2(direction[:, 1], direction[:, 0]) - angle
        angle_error = torch.rad2deg(torch.atan2(delta.sin(), delta.cos()).abs())
    outside = foreground_average((reverse.abs().amax(-1) > 1).float(), q)
    return dice, iou, geometry, angle_loss, angle_error, outside, output, integrated


def fit(q, qd, t, td, starts, angle, kind):
    n = len(q)
    count = {'velocity': velocity.PARAMETERS, 'similarity_velocity': velocity.SIMILARITY_PARAMETERS,
             'similarity': velocity.SIMILARITY_PARAMETERS,
             'coupling': 2 + rec.base.COUPLINGS * 4 * rec.base.CONTROL_POINTS}[kind]
    init = torch.zeros((n, count), device=q.device)
    init[:, 0], init[:, 1] = starts.cos(), starts.sin()
    tg = rec.base.unit_grid(32, 32, n, q.device)
    qg = rec.base.unit_grid(*q.shape[-2:], n, q.device)
    params = torch.nn.Parameter(init.clone())
    optimizer = torch.optim.Adam([params], lr=LR)
    best_score = torch.full((n,), -torch.inf, device=q.device)
    best_params = init.clone()
    rejected = torch.zeros(n, device=q.device, dtype=torch.int32)
    for step in range(STEPS + 1):
        optimizer.zero_grad()
        dice, _, geometry, angular, _, _, _, integrated = measure(params, q, qd, t, td, angle, tg, qg, kind)
        minima = None
        if integrated is not None:
            direct, inverse, lattice = integrated
            minima = torch.stack((velocity.minimum_determinant(lattice + direct.movedim(1, -1)),
                                  velocity.minimum_determinant(lattice + inverse.movedim(1, -1))))
        with torch.no_grad():
            valid = torch.ones_like(dice, dtype=torch.bool)
            if minima is not None:
                valid = (minima >= velocity.MIN_DET).all(0)
                rejected += ~valid
            valid &= params[:, :2].norm(dim=1) > 1e-6
            improved = valid & (dice > best_score)
            best_score = torch.where(improved, dice, best_score)
            best_params = torch.where(improved[:, None], params.detach(), best_params)
        if step == STEPS:
            break
        loss = (1 - dice + geometry + quad.ANGLE_WEIGHT * angular).mean()
        loss += rec.FIELD_WEIGHT * params[:, 2:].square().mean()
        if kind == 'similarity_velocity':
            loss += 2 * F.relu(0.2 - minima).square().mean()
        loss.backward()
        optimizer.step()
    if not torch.isfinite(best_score).all():
        raise ValueError('identity residual must give a valid candidate')
    with torch.no_grad():
        dice, iou, geometry, _, error, outside, output, integrated = measure(
            best_params, q, qd, t, td, angle, tg, qg, kind)
        metrics = dict(dice=dice, hard_iou=iou, geometry=geometry, angle_error=error, outside=outside,
                       rejected_steps=rejected)
        if integrated is not None:
            direct, inverse, lattice = integrated
            metrics['min_jacobian'] = torch.minimum(
                velocity.minimum_determinant(lattice + direct.movedim(1, -1)),
                velocity.minimum_determinant(lattice + inverse.movedim(1, -1)))
            mapped = velocity.point_map(best_params, tg, direct)
            roundtrip = velocity.point_map(best_params, mapped, inverse, inverse=True)
            metrics['inverse_error_px'] = (16 * (roundtrip - tg).norm(dim=-1)).mean((1, 2))
        return {k: v.cpu().numpy() for k, v in metrics.items()}, output.cpu().numpy()


def add_result(row, key, values, index):
    row.update({f'{key}_{name}': float(metric[index]) for name, metric in values.items()
                if np.isfinite(metric[index])})


def heldout(device, kind):
    data = post.load_data(post.FIELD_DATA, device)
    selection = set(post.subset(data, data['split']['val'], 16, post.SEED + 9))
    chosen = [i for i in diagnostic.indices(data) if data['rows'][i]['split'] == 'val' and i not in selection]
    if len(chosen) != 196:
        raise ValueError('expected prior oracle sample count')
    items = [(i, [data['field_target_index'][data['rows'][i]['template_id']]]) for i in chosen]
    rows, images = [], []
    for _, part in post.batching.split_batches(data, items):
        q, qd, t, td = rec.make_batch(data, part, device)
        angle = torch.tensor([float(data['rows'][i]['angle']) for i, _ in part], device=device) * math.pi / 180
        coupling, old_images = fit(q, qd, t, td, angle, angle, 'coupling')
        flow, new_images = fit(q, qd, t, td, angle, angle, kind)
        global_only, _ = fit(q, qd, t, td, angle, angle, 'similarity')
        for j, (i, _) in enumerate(part):
            source = data['rows'][i]
            row = {k: source[k] for k in ('symbol', 'template_id', 'angle', 'resolution', 'length_applied')}
            row['case'] = source['image_path']
            add_result(row, 'coupling', coupling, j)
            add_result(row, 'velocity', flow, j)
            add_result(row, 'similarity', global_only, j)
            rows.append(row)
            images.append((q[j].cpu().numpy(), old_images[j], new_images[j], t[j].cpu().numpy()))
        print(f'Held-out pairs finished: {len(rows)}/{len(items)}', flush=True)
    return rows, images


def read_mask(path, device):
    with Image.open(path) as image:
        return torch.as_tensor((255 - np.asarray(image.convert('L'))) / 255, device=device, dtype=torch.float32)[None, None]


def mask_distance(mask):
    foreground = mask[0, 0].cpu().numpy() >= 0.5
    distance = distance_transform_edt(~foreground) * (2.0 / mask.shape[-1])
    return torch.as_tensor(distance, device=mask.device, dtype=torch.float32)[None, None]


def game_examples(device, flow_kind):
    rows, images = [], []
    for info in sorted((post.ROOT / 'run/debug/gyromancy/bq-liquid').glob('*/info.txt')):
        metadata = dict(line.split('=', 1) for line in info.read_text(encoding='utf8').splitlines() if '=' in line)
        template = metadata.get('matched_template', '')
        if not template or template.split(':')[-1] != metadata.get('mainline'):
            continue
        path = info.parent
        q = read_mask(path / 'input.png', device)
        t = read_mask(path / 'template.png', device)
        tensors = (q, mask_distance(q), t, mask_distance(t))
        starts = torch.arange(4, device=device) * (math.pi / 2)
        row = {'symbol': template, 'case': path.name, 'logged_overlap': float(metadata['overlap_dice'])}
        compared = []
        for label, kind in (('coupling', 'coupling'), ('velocity', flow_kind)):
            result, warped = fit(*(x.expand(4, -1, -1, -1) for x in tensors), starts, None, kind)
            chosen = int(np.argmax(result['dice']))
            add_result(row, label, result, chosen)
            compared.append(warped[chosen])
        global_only, _ = fit(*(x.expand(4, -1, -1, -1) for x in tensors), starts, None, 'similarity')
        add_result(row, 'similarity', global_only, int(np.argmax(global_only['dice'])))
        rows.append(row)
        images.append((q[0].cpu().numpy(), *compared, t[0].cpu().numpy()))
    return rows, images


def summarize(rows):
    result = {'pairs': len(rows)}
    for kind in ('coupling', 'velocity', 'similarity'):
        keys = ('dice', 'hard_iou', 'geometry', 'angle_error', 'outside', 'rejected_steps', 'inverse_error_px')
        result[kind] = {key: float(np.mean([row[f'{kind}_{key}'] for row in rows]))
                        for key in keys if rows and f'{kind}_{key}' in rows[0]}
    differences = np.array([row['velocity_dice'] - row['coupling_dice'] for row in rows])
    if len(differences):
        result['mean_dice_change'] = float(differences.mean())
        result['wins_over_0_01'] = int((differences > 0.01).sum())
        result['losses_over_0_01'] = int((differences < -0.01).sum())
        result['min_retained_velocity_jacobian'] = min(row['velocity_min_jacobian'] for row in rows)
    return result


def write_csv(path, rows):
    if rows:
        with path.open('w', encoding='utf8', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def preview(rows, images, filename, *, second_key='velocity', second_label='Velocity field'):
    if not rows:
        return
    size, gap, header = 112, 12, 24
    sheet = Image.new('RGB', (4 * (size + gap) + gap, header + len(rows) * (size + header + gap)), 'white')
    draw = ImageDraw.Draw(sheet)
    for col, label in enumerate(('Input', 'Coupling', second_label, 'Template')):
        draw.text((gap + col * (size + gap), 4), label, fill='black')
    for index, (row, group) in enumerate(zip(rows, images)):
        y = header + index * (size + header + gap)
        label = f"{row['symbol']}  Dice {row['coupling_dice']:.3f} / {row[second_key + '_dice']:.3f}"
        draw.text((gap, y), label, fill='black')
        for col, array in enumerate(group):
            pixels = np.uint8(np.clip(1 - array.squeeze(), 0, 1) * 255)
            image = Image.fromarray(pixels).resize((size, size), Image.Resampling.NEAREST)
            sheet.paste(image, (gap + col * (size + gap), y + header))
    sheet.save(filename)


def benchmark():
    """Interleave all implementations so changing machine load affects each."""
    generator = torch.Generator().manual_seed(91412)
    report = {}
    with torch.inference_mode():
        for n in (1, 64):
            old_count = 2 + rec.base.COUPLINGS * 4 * rec.base.CONTROL_POINTS
            old = torch.randn(n, old_count, generator=generator) * 0.15
            new = torch.randn(n, velocity.SIMILARITY_PARAMETERS, generator=generator) * 0.15
            old[:, :2] = new[:, :2] = torch.tensor((0.8, 0.6))
            grid = rec.base.unit_grid(32, 32, n, torch.device('cpu'))

            def velocity_grid(side, steps):
                original = (velocity.FLOW_SIDE, velocity.SQUARINGS)
                try:
                    velocity.FLOW_SIDE, velocity.SQUARINGS = side, steps
                    return velocity.checked_grid(new, grid)
                finally:
                    velocity.FLOW_SIDE, velocity.SQUARINGS = original

            functions = {'coupling': lambda: rec.field.field_points(old, grid),
                         'velocity_48_with_check': lambda: velocity_grid(48, 5),
                         'velocity_32_with_check': lambda: velocity_grid(32, 4)}
            trials = {label: [] for label in functions}
            order = np.random.default_rng(91412)
            for i in range(100):
                for label in order.permutation(list(functions)):
                    start = perf_counter()
                    functions[label]()
                    if i >= 20:
                        trials[label].append((perf_counter() - start) * 1000)
            report[str(n)] = {label: {'median_ms': float(np.median(times)), 'p90_ms': float(np.quantile(times, 0.9))}
                              for label, times in trials.items()}
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--with-similarity', action='store_true')
    parser.add_argument('--compact-lattice', action='store_true')
    args = parser.parse_args()
    torch.set_num_threads(1)
    device = torch.device('cuda')
    kind = 'similarity_velocity' if args.with_similarity else 'velocity'
    directory = OUT / 'with_similarity' if args.with_similarity else OUT
    if args.compact_lattice:
        if not args.with_similarity:
            parser.error('--compact-lattice requires --with-similarity')
        velocity.FLOW_SIDE = 32
        velocity.SQUARINGS = 4
        directory = directory / 'compact_lattice'
    directory.mkdir(parents=True, exist_ok=True)
    rows, pictures = heldout(device, kind)
    game, game_pictures = game_examples(device, kind)
    report = {'protocol': {'steps': STEPS, 'lr': LR, 'objective': 'S200 Dice + symmetric distance + raw parameter penalty + angle where labeled',
                           'init': 'same true angle + identity residual on held-out pairs. Four identical quadrant starts per field for unlabeled game pairs.',
                           'candidate': 'highest Dice; velocity candidates require forward and reverse cell Jacobians >= 0.05',
                           'cpu': 'single-threaded PyTorch; forward coordinate grid only, with validity check for velocity',
                           'velocity_variant': kind,
                           'flow_side': velocity.FLOW_SIDE, 'squarings': velocity.SQUARINGS,
                           'smooth_barrier': '2 * mean(relu(0.2 - per-direction minimum determinant)^2)' if args.with_similarity else None},
              'heldout': summarize(rows), 'game_agreed_template': summarize(game), 'game_cases': game,
              'by_resolution': {str(z): summarize([r for r in rows if int(r['resolution']) == z]) for z in (16, 24, 32, 48)},
              'with_length_perturbation': summarize([r for r in rows if r['length_applied'] == '1']),
              'cpu': benchmark()}
    write_csv(directory / 'HELDOUT_CASES.csv', rows)
    ordered = sorted(range(len(rows)), key=lambda i: rows[i]['velocity_dice'] - rows[i]['coupling_dice'])
    show = [ordered[i] for i in (0, len(rows) // 4, len(rows) // 2, 3 * len(rows) // 4, -1)]
    preview([rows[i] for i in show], [pictures[i] for i in show], directory / 'HELDOUT_PREVIEW.png')
    preview(game, game_pictures, directory / 'GAME_PREVIEW.png')
    (directory / 'COMPARISON.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    main()
