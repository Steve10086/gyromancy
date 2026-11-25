"""Audit overlap and geometric strain under scaled local BQ corrections."""

import json

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image, ImageDraw

import probe_bq_velocity_field as probe
import topo_bq_local_refiner as local
import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
import topo_bq_velocity_field as velocity
import train_bq_local_refiner as trial
import train_bq_velocity_field as shared


STRENGTHS = (0, 0.25, 0.50, 0.75, 1.0)
STRAIN_LIMIT = 1.5


def local_controls(model, coarse_output, template):
    fraction = local.MAX_VELOCITY / velocity.VELOCITY_LIMIT
    return (fraction * model.controls(coarse_output, template).tanh()).atanh()


def strain_fraction(grid, template, *, relative_to=None):
    """Fraction of cells near the template strokes with stretch above 1.5x."""
    dx = ((grid[:, :-1, 1:] - grid[:, :-1, :-1]) + (grid[:, 1:, 1:] - grid[:, 1:, :-1])) * 8
    dy = ((grid[:, 1:, :-1] - grid[:, :-1, :-1]) + (grid[:, 1:, 1:] - grid[:, :-1, 1:])) * 8
    trace = dx.square().sum(-1) + dy.square().sum(-1)
    det = dx[..., 0] * dy[..., 1] - dx[..., 1] * dy[..., 0]
    largest = ((trace + (trace.square() - 4 * det.square()).clamp_min(0).sqrt()) * 0.5).sqrt()
    smallest = det.abs() / largest.clamp_min(1e-6)
    support = F.max_pool2d(F.max_pool2d(template, 3, stride=1, padding=1), 2, stride=1)[:, 0] > 0
    if relative_to is None:
        # Local deformation alone. Pure rotation and translation have unit stretch.
        large = (largest > STRAIN_LIMIT) | (smallest < 1 / STRAIN_LIMIT)
    elif relative_to == 'anisotropy':
        # Across the complete warp, ignore isotropic scaling and measure shape distortion.
        large = largest > smallest * STRAIN_LIMIT
    else:
        raise ValueError(relative_to)
    return (large & support).sum((1, 2)) / support.sum((1, 2)).clamp_min(1)


def direction_grid(grid):
    direction, _ = quad.field_orientation(grid)
    return torch.rad2deg(torch.atan2(direction[:, 1], direction[:, 0]))


def rotation_delta(grid, truth):
    return (truth - direction_grid(grid) + 180).remainder(360) - 180


def levels(query, template, coarse_params, strength_controls, strengths, view_direction=None, rigid=None):
    points = rec.base.unit_grid(32, 32, len(query), query.device)
    rows, images = {}, {}
    for strength in strengths:
        # Interpolate the stationary velocity, then integrate so each strength is a composed flow.
        scaled = (strength_controls.tanh() * strength).atanh()
        flow, lattice = velocity.integrate(scaled)
        minimum = velocity.minimum_determinant(lattice + flow.movedim(1, -1))
        valid = minimum >= velocity.MIN_DET
        shifted = points + velocity.sample(torch.where(valid[:, None, None, None], flow, 0), points)
        oriented = shifted if view_direction is None else velocity.rotate(shifted, view_direction)
        forward = rec.field.field_points(coarse_params, oriented)
        if rigid is not None:
            center, rotation = rigid
            forward = center + velocity.rotate(forward - center, rotation)
        output = F.grid_sample(query, forward, align_corners=False)
        dice, _, iou = rec.reconstruction_scores(output, template)
        rows[str(strength)] = dict(dice=dice, hard_iou=iou, angle=direction_grid(forward),
                                   over_1_5x_local_strain=strain_fraction(shifted, template),
                                   over_1_5x_total_anisotropy=strain_fraction(forward, template, relative_to='anisotropy'),
                                   fallback=~valid)
        images[str(strength)] = output
    return rows, images


def record(rows, index):
    return {key: {metric: float(values[index]) for metric, values in level.items()} for key, level in rows.items()}


class CaptureWarp(pixel.PixelOverlapWarp):
    def finish_views(self, q, ids, params, warped, targets, selected):
        index = torch.arange(len(selected), device=q.device) * 4 + selected
        directions = q.new_tensor(((1, 0), (0, -1), (-1, 0), (0, 1)))
        self.chosen = (params[index], directions[selected])
        return warped[index]


def game_examples(model, device):
    aligner = CaptureWarp().to(device)
    aligner.field = model.coarse
    results, pictures = [], []
    for info in sorted((post.ROOT / 'run/debug/gyromancy/bq-liquid').glob('*/info.txt')):
        metadata = dict(line.split('=', 1) for line in info.read_text(encoding='utf8').splitlines() if '=' in line)
        name = metadata.get('matched_template', '')
        if not name or name.split(':')[-1] != metadata.get('mainline'):
            continue
        query = probe.read_mask(info.parent / 'input.png', device)
        template = probe.read_mask(info.parent / 'template.png', device)
        aligner.cache_templates(template)
        coarse, view = aligner.align(query, aligner.query_tokens(query), torch.zeros((1, 1), device=device, dtype=torch.long))
        params, direction = aligner.chosen
        controls = local_controls(model, coarse, template)
        rows, images = levels(query, template, params, controls, STRENGTHS, direction)
        if not torch.allclose(images['0'], coarse, atol=2e-5):
            raise ValueError('zero residual must reproduce exact selected coarse warp')
        results.append({'symbol': name, 'case': info.parent.name, 'view': view.item(), 'levels': record(rows, 0)})
        pictures.append((query, *(images[str(s)] for s in STRENGTHS), template))
    return results, pictures


def heldout(model, device):
    data = post.load_data(post.FIELD_DATA, device)
    selected = set(post.subset(data, data['split']['val'], 16, post.SEED + 9))
    chosen = [i for name in data['split']['val'] for i in data['groups'][name] if i not in selected]
    items = [(i, [data['field_target_index'][data['rows'][i]['template_id']]]) for i in chosen]
    result = []
    for _, part in post.batching.split_batches(data, items):
        query, _, template, _ = rec.make_batch(data, part, device)
        points = rec.base.unit_grid(32, 32, len(part), device)
        params = model.coarse.field_parameters(query, template)
        coarse_grid = rec.field.field_points(params, points)
        coarse = F.grid_sample(query, coarse_grid, align_corners=False)
        truth = torch.tensor([float(data['rows'][i]['angle']) for i, _ in part], device=device)
        delta = rotation_delta(coarse_grid, truth)
        center = coarse_grid.mean((1, 2), keepdim=True)
        # Rotate only the coarse map output around its center. Coordinates stay continuous.
        fixed = torch.stack((delta.deg2rad().cos(), delta.deg2rad().sin()), dim=1)
        fixed_grid = center + velocity.rotate(coarse_grid - center, fixed)
        if (rotation_delta(fixed_grid, truth).abs() > 1e-3).any():
            raise ValueError('rigid adjustment did not correct the fitted coarse angle')
        fixed_image = F.grid_sample(query, fixed_grid, align_corners=False)
        rows, _ = levels(query, template, params, local_controls(model, coarse, template), STRENGTHS)
        fixed_rows, _ = levels(query, template, params, local_controls(model, fixed_image, template), (0, 1.0), rigid=(center, fixed))
        normal = torch.stack([torch.stack(list(entry.values())) for entry in rows.values()]).permute(2, 0, 1).cpu().numpy()
        fixed_values = torch.stack([torch.stack(list(entry.values())) for entry in fixed_rows.values()]).permute(2, 0, 1).cpu().numpy()
        keys = list(rows['0'])
        for j, (i, _) in enumerate(part):
            entry = {'case': data['rows'][i]['image_path'], 'symbol': data['rows'][i]['symbol'],
                     'true_angle': float(data['rows'][i]['angle']), 'coarse_error': abs(delta[j].item())}
            for strength, measurements in zip(STRENGTHS, normal[j]):
                entry.update({f'actual_{strength}_{key}': float(value) for key, value in zip(keys, measurements)})
            for strength, measurements in zip((0, 1.0), fixed_values[j]):
                entry.update({f'true_coarse_angle_{strength}_{key}': float(value) for key, value in zip(keys, measurements)})
            result.append(entry)
    return result


def summarize(rows):
    report = {'cases': len(rows)}
    for condition, strengths in (('actual', STRENGTHS), ('true_coarse_angle', (0, 1.0))):
        report[condition] = {str(s): {k: float(np.mean([row[f'{condition}_{s}_{k}'] for row in rows])) for k in
                              ('dice', 'hard_iou', 'over_1_5x_local_strain', 'over_1_5x_total_anisotropy', 'fallback')}
                             for s in strengths}
    dice_change = np.array([r['actual_1.0_dice'] - r['actual_0_dice'] for r in rows])
    strain_change = np.array([r['actual_1.0_over_1_5x_total_anisotropy'] - r['actual_0_over_1_5x_total_anisotropy'] for r in rows])
    report['dice_gain_and_anisotropic_area_increased_by_5pp'] = int(((dice_change > 0.01) & (strain_change > 0.05)).sum())
    return report


def preview(game, images):
    cell, gap, text = 112, 12, 23
    labels = ('Input', 'Coarse', '25%', '50%', '75%', '100%', 'Template')
    canvas = Image.new('RGB', (len(labels) * (cell + gap) + gap, text + len(game) * (cell + text + gap)), 'white')
    draw = ImageDraw.Draw(canvas)
    for j, label in enumerate(labels):
        draw.text((gap + j * (cell + gap), 3), label, fill='black')
    for i, (row, variants) in enumerate(zip(game, images)):
        y = text + i * (cell + text + gap)
        draw.text((gap, y), row['symbol'], fill='black')
        for j, array in enumerate(variants):
            pixels = np.uint8(np.clip(1 - array.squeeze().cpu().numpy(), 0, 1) * 255)
            pic = Image.fromarray(pixels).resize((cell, cell), Image.Resampling.NEAREST)
            canvas.paste(pic, (gap + j * (cell + gap), y + text))
    canvas.save(trial.OUT / 'GAME_DISTORTION_STRENGTH.png')


def main():
    torch.set_num_threads(1)
    shared.configure()
    device = torch.device('cuda')
    model = trial.build(128).to(device).eval()
    weights = torch.load(trial.OUT / 'BEST.pt', map_location='cpu', weights_only=False)
    model.load_state_dict(weights['model'], strict=True)
    with torch.inference_mode():
        game, examples = game_examples(model, device)
        rows = heldout(model, device)
    report = {'strengths': STRENGTHS, 'game': game, 'heldout': summarize(rows),
              'coarse_angle_groups': {label: summarize([row for row in rows if low <= row['coarse_error'] < high])
                                      for label, low, high in (('under10', 0, 10), ('10to25', 10, 25), ('25plus', 25, 181))}}
    probe.write_csv(trial.OUT / 'DISTORTION_CASES.csv', rows)
    preview(game, examples)
    (trial.OUT / 'DISTORTION_AUDIT.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'heldout': report['heldout'], 'game': game}), flush=True)


if __name__ == '__main__':
    main()
