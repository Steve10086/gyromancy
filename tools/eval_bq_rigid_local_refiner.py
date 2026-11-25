"""Compare learned rigid + local refinements with the existing local refiner."""

import json

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image, ImageDraw

import audit_bq_refiner_distortion as audit
import eval_bq_velocity_field as standard
import probe_bq_velocity_field as probe
import topo_bq_local_refiner as local
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec
import topo_bq_velocity_field as velocity
import train_bq_rigid_local_refiner as trial


def load_models(device):
    previous = trial.prior.build(128).to(device).eval()
    current = trial.build(128).to(device).eval()
    for model, directory in ((previous, trial.prior.OUT), (current, trial.OUT)):
        checkpoint = torch.load(directory / 'LAST.pt', map_location='cpu', weights_only=False)
        if checkpoint['step'] != trial.prior.STEPS:
            raise ValueError('expected the final step of the controlled training budget')
        model.load_state_dict(checkpoint['model'], strict=True)
    if any(not torch.equal(a, b) for a, b in zip(previous.coarse.state_dict().values(), current.coarse.state_dict().values())):
        raise ValueError('coarse weights must match')
    return previous, current


def evaluate_pair(previous, current, query, template, params, coarse_output, view=None):
    points = rec.base.unit_grid(32, 32, len(query), query.device)
    lparams = audit.local_controls(previous, coarse_output, template)
    prev, _ = audit.levels(query, template, params, lparams, (1.0,), view)
    old_output = previous.refine(query, template, params, coarse_output, view)[0]
    details = current.details(query, template, params, coarse_output, view)
    warped = details['output']
    rigid = details['rigid_output']
    info = {key: {} for key in ('coarse', 'old_local', 'rigid', 'rigid_local')}
    df = details
    for tag, out, grid in (('coarse', coarse_output, df['coarse_grid']), ('rigid', rigid, df['rigid_grid']),
                           ('rigid_local', warped, df['forward'])):
        dice, _, iou = rec.reconstruction_scores(out, template)
        info[tag] = {'dice': dice, 'hard_iou': iou, 'angle': audit.direction_grid(grid),
                     'over_1_5x_total_anisotropy': audit.strain_fraction(grid, template, relative_to='anisotropy')}
    info['old_local'] = prev['1.0']
    info['rigid_local']['over_1_5x_local_strain'] = audit.strain_fraction(df['shifted'], template)
    info['rigid_local']['fallback'] = ~df['valid']
    info['rigid']['correction_deg'] = df['radians'].rad2deg()
    return info, (query, coarse_output, old_output, rigid, warped, template)


def flatten(info, index, label=None):
    values = {}
    for stage, metrics in info.items():
        for name, tensor in metrics.items():
            value = float(tensor[index])
            values[f'{stage}_{name}'] = value
            if name == 'angle' and label is not None:
                values[f'{stage}_angle_error'] = abs((value - label + 180) % 360 - 180)
    return values


def heldout(previous, current, device):
    data = post.load_data(post.FIELD_DATA, device)
    exclude = set(post.subset(data, data['split']['val'], 16, post.SEED + 9))
    items = [(i, [data['field_target_index'][data['rows'][i]['template_id']]])
             for n in data['split']['val'] for i in data['groups'][n] if i not in exclude]
    rows = []
    for _, part in post.batching.split_batches(data, items):
        query, _, template, _ = rec.make_batch(data, part, device)
        params = current.coarse.field_parameters(query, template)
        points = rec.base.unit_grid(32, 32, len(query), device)
        grid = rec.field.field_points(params, points)
        coarse = F.grid_sample(query, grid, align_corners=False)
        values, _ = evaluate_pair(previous, current, query, template, params, coarse)
        # Move the batch once before constructing the report on the CPU.
        values = {stage: {k: v.cpu() for k, v in metrics.items()} for stage, metrics in values.items()}
        for j, (i, _) in enumerate(part):
            meta = data['rows'][i]
            label = float(meta['angle'])
            rows.append({'case': meta['image_path'], 'symbol': meta['symbol'], 'angle': label,
                         'resolution': int(meta['resolution']), **flatten(values, j, label)})
    return rows


def game(previous, current, device):
    aligner = audit.CaptureWarp().to(device)
    aligner.field = current.coarse
    rows, images = [], []
    for info in sorted((post.ROOT / 'run/debug/gyromancy/bq-liquid').glob('*/info.txt')):
        meta = dict(line.split('=', 1) for line in info.read_text(encoding='utf8').splitlines() if '=' in line)
        symbol = meta.get('matched_template', '')
        if not symbol or symbol.split(':')[-1] != meta.get('mainline'):
            continue
        query = probe.read_mask(info.parent / 'input.png', device)
        template = probe.read_mask(info.parent / 'template.png', device)
        aligner.cache_templates(template)
        coarse, view = aligner.align(query, aligner.query_tokens(query), torch.zeros((1, 1), device=device, dtype=torch.long))
        params, direction = aligner.chosen
        values, pictures = evaluate_pair(previous, current, query, template, params, coarse, direction)
        rows.append({'symbol': symbol, 'case': info.parent.name, 'view': view.item(), **flatten(values, 0)})
        images.append(pictures)
    return rows, images


def preview(rows, images):
    labels = ('Input', 'Coarse', 'Old local', 'Rigid only', 'Rigid + local', 'Template')
    cell, gap, line = 112, 12, 23
    canvas = Image.new('RGB', (len(labels) * (cell + gap) + gap, line + len(rows) * (cell + line + gap)), 'white')
    draw = ImageDraw.Draw(canvas)
    for j, label in enumerate(labels):
        draw.text((gap + j * (cell + gap), 3), label, fill='black')
    for i, (row, variants) in enumerate(zip(rows, images)):
        y = line + i * (cell + line + gap)
        draw.text((gap, y), row['symbol'], fill='black')
        for j, array in enumerate(variants):
            pixels = np.uint8(np.clip(1 - array.squeeze().cpu().numpy(), 0, 1) * 255)
            pic = Image.fromarray(pixels).resize((cell, cell), Image.Resampling.NEAREST)
            canvas.paste(pic, (gap + j * (cell + gap), y + line))
    canvas.save(trial.OUT / 'GAME_RIGID_LOCAL.png')


def summarize(rows):
    if not rows:
        return {'cases': 0}
    score_keys = ('dice', 'hard_iou', 'angle_error', 'over_1_5x_total_anisotropy', 'over_1_5x_local_strain', 'fallback')
    report = {'cases': len(rows)}
    for stage in ('coarse', 'old_local', 'rigid', 'rigid_local'):
        report[stage] = {key: float(np.mean([r[f'{stage}_{key}'] for r in rows]))
                         for key in score_keys if f'{stage}_{key}' in rows[0]}
    return report


def make_aligner(name, field, device):
    return local.RefinedWarp(field).to(device).eval()


def main():
    torch.set_num_threads(1)
    trial.shared.configure()
    device = torch.device('cuda')
    old, new = load_models(device)
    with torch.inference_mode():
        rows = heldout(old, new, device)
        examples, images = game(old, new, device)
    preview(examples, images)
    probe.write_csv(trial.OUT / 'HELDOUT_PREDICTIONS.csv', rows)
    prior_audit = json.loads((trial.prior.OUT / 'DISTORTION_AUDIT.json').read_text(encoding='utf8'))
    result = {'heldout': summarize(rows), 'game': examples,
              'angles': {str(lo): summarize([r for r in rows if lo <= r['angle'] < lo + 15]) for lo in range(0, 90, 15)},
              'coarse_error_25plus': summarize([r for r in rows if r['coarse_angle_error'] >= 25]),
              'prior_strength_comparison': prior_audit['heldout']['actual']}
    path = trial.OUT / 'COMPARISON.json'
    path.write_text(json.dumps(result, indent=2), encoding='utf8')
    print(json.dumps({'heldout': result['heldout'], 'game': examples}), flush=True)
    result['frozen_main_ranking'] = standard.ranking({'old_local': old, 'rigid_local': new}, device,
                                                    make_aligner=make_aligner, out=trial.OUT)
    path.write_text(json.dumps(result, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
