"""Locate output ink outside the template and measure its remaining error."""

import json

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image, ImageDraw
from scipy.ndimage import binary_fill_holes, generate_binary_structure

import eval_bq_rigid_local_refiner as evaluation
import probe_bq_velocity_field as probe
import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec


OUT = evaluation.trial.OUT
STAGES = ('coarse', 'old_local', 'rigid', 'rigid_local')


def stage_metrics(outputs, template, *, stages=STAGES):
    target = template >= .5
    kernel = template.new_tensor(((0, 1, 0), (1, 1, 1), (0, 1, 0)))[None, None]
    near = F.conv2d(target.float(), kernel, padding=1) > 0
    return {stage: metrics(output, target, near) for stage, output in zip(stages, outputs)}


def metrics(output, target, near):
    ink = output >= .5
    exact = ink & ~target
    distant = ink & ~near
    sum_pixels = lambda array: array.flatten(1).sum(1)
    return {'predicted_ink': sum_pixels(ink), 'target_ink': sum_pixels(target),
            'fp': sum_pixels(exact), 'fp_farther_than_1px': sum_pixels(distant),
            'fn': sum_pixels(target & ~ink), 'soft_fp_mass': sum_pixels(output * ~target)}


def records(previous, current, device):
    data = post.load_data(post.FIELD_DATA, device)
    excluded = set(post.subset(data, data['split']['val'], 16, post.SEED + 9))
    selected = [i for name in data['split']['val'] for i in data['groups'][name] if i not in excluded]
    items = [(i, [data['field_target_index'][data['rows'][i]['template_id']]]) for i in selected]
    rows = []
    for _, part in post.batching.split_batches(data, items):
        query, _, template, _ = rec.make_batch(data, part, device)
        params = current.coarse.field_parameters(query, template)
        points = rec.base.unit_grid(32, 32, len(query), device)
        coarse_grid = rec.field.field_points(params, points)
        coarse = F.grid_sample(query, coarse_grid, align_corners=False)
        old = previous.refine(query, template, params, coarse)[0]
        detail = current.details(query, template, params, coarse)
        block = stage_metrics((coarse, old, detail['rigid_output'], detail['output']), template)
        block = {name: {k: v.cpu() for k, v in entry.items()} for name, entry in block.items()}
        for j, (i, _) in enumerate(part):
            meta = data['rows'][i]
            rows.append({'case': meta['image_path'], 'symbol': meta['symbol'], 'angle': float(meta['angle']),
                         'resolution': int(meta['resolution']), **evaluation.flatten(block, j)})
    return rows


def summarize(rows, *, stages=STAGES):
    result = {'cases': len(rows)}
    for stage in stages:
        entries = {key: np.array([r[f'{stage}_{key}'] for r in rows]) for key in
                   ('predicted_ink', 'target_ink', 'fp', 'fp_farther_than_1px', 'fn', 'soft_fp_mass')}
        result[stage] = {key + '_mean': float(values.mean()) for key, values in entries.items()}
        result[stage].update({
            'fp_share_of_output_ink': float(entries['fp'].sum() / max(1, entries['predicted_ink'].sum())),
            'distant_fp_share_of_output_ink': float(entries['fp_farther_than_1px'].sum() / max(1, entries['predicted_ink'].sum())),
            'fn_share_of_template_ink': float(entries['fn'].sum() / max(1, entries['target_ink'].sum())),
        })
    return result


def region_counts(outputs, template, *, stages=STAGES):
    target = template[0, 0].cpu().numpy() >= .5
    adjacency = generate_binary_structure(2, 1)
    enclosed = binary_fill_holes(np.pad(target, 1), structure=adjacency)[1:-1, 1:-1] & ~target
    exterior = ~target & ~enclosed
    return {stage: {label: int(((output[0, 0].cpu().numpy() >= .5) & region).sum())
                    for label, region in (('enclosed_background_fp', enclosed), ('exterior_background_fp', exterior))}
            for stage, output in zip(stages, outputs)}


def preview(game, images, *, labels=('Input', 'Coarse', 'Old local', 'Rigid only', 'Rigid + local', 'Template'),
            output=OUT / 'GAME_FP_OVERLAY.png'):
    cell, gap, header = 112, 12, 42
    canvas = Image.new('RGB', (len(labels) * (cell + gap) + gap, header + len(game) * (cell + 24 + gap)), 'white')
    draw = ImageDraw.Draw(canvas)
    for col, label in enumerate(labels):
        draw.text((gap + col * (cell + gap), 4), label, fill='black')
    draw.text((gap, 20), 'Red: FP farther than 1 px   Orange: FP within 1 px   Gray: uncovered template', fill='black')
    for i, (row, variants) in enumerate(zip(game, images)):
        y = header + i * (cell + 24 + gap)
        draw.text((gap, y), row['symbol'], fill='black')
        target = variants[-1][0, 0] >= .5
        kernel = variants[-1].new_tensor(((0, 1, 0), (1, 1, 1), (0, 1, 0)))[None, None]
        near = (F.conv2d(target[None, None].float(), kernel, padding=1)[0, 0] > 0).cpu().numpy()
        target = target.cpu().numpy()
        for col, variant in enumerate(variants):
            ink = variant[0, 0].cpu().numpy() >= .5
            rgb = np.full((*ink.shape, 3), 255, dtype=np.uint8)
            if col in (0, len(labels) - 1):
                rgb[ink] = (0, 0, 0)
            else:
                rgb[target] = (183, 188, 194)
                rgb[ink & target] = (30, 32, 35)
                rgb[ink & near & ~target] = (232, 130, 44)
                rgb[ink & ~near] = (199, 31, 44)
            image = Image.fromarray(rgb).resize((cell, cell), Image.Resampling.NEAREST)
            canvas.paste(image, (gap + col * (cell + gap), y + 24))
    canvas.save(output)


def main():
    torch.set_num_threads(1)
    evaluation.trial.shared.configure()
    device = torch.device('cuda')
    previous, current = evaluation.load_models(device)
    with torch.inference_mode():
        rows = records(previous, current, device)
        game, images = evaluation.game(previous, current, device)
        preview(game, images)
        examples = []
        for row, variants in zip(game, images):
            outputs, template = variants[1:-1], variants[-1]
            stage = stage_metrics(outputs, template)
            examples.append({'symbol': row['symbol'], 'case': row['case'],
                             'counts': summarize([evaluation.flatten(stage, 0)]),
                             'background_regions': region_counts(outputs, template)})
    report = {'protocol': 'Raster ink threshold 0.5. Exact FP = warped foreground outside the template foreground. '
                           'Distant FP = warped foreground more than 1 Euclidean pixel from template foreground.',
              'heldout': summarize(rows), 'game': examples,
              'by_resolution': {str(side): summarize([r for r in rows if r['resolution'] == side])
                                for side in (16, 24, 32, 48)}}
    probe.write_csv(OUT / 'FALSE_POSITIVE_CASES.csv', rows)
    (OUT / 'FALSE_POSITIVE_AUDIT.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    main()
