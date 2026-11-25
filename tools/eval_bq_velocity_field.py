"""Evaluate the learned field on paired reconstruction and frozen BQ matching."""

import json

import numpy as np
import torch
import torch.nn.functional as F

import probe_bq_velocity_field as probe
import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_quadrant_posttrain as post
import topo_bq_s200_width_pareto as sweep
import topo_bq_tran_reconstruct as rec
import topo_bq_velocity_field as velocity
import train_bq_velocity_field as trial


class VelocityWarp(pixel.PixelOverlapWarp):
    def field_grid(self, params, points):
        return velocity.checked_grid(params, points)[0]


def reconstruction(arms, device):
    data = post.load_data(post.FIELD_DATA, device)
    selection = set(post.subset(data, data['split']['val'], 16, post.SEED + 9))
    indices = [i for name in data['split']['val'] for i in data['groups'][name] if i not in selection]
    items = [(i, [data['field_target_index'][data['rows'][i]['template_id']]]) for i in indices]
    rows = []
    with torch.inference_mode():
        for _, part in sweep.cap.batching.split_batches(data, items):
            query, _, template, _ = rec.make_batch(data, part, device)
            angle = torch.tensor([float(data['rows'][i]['angle']) for i, _ in part], device=device)
            points = rec.base.unit_grid(32, 32, len(part), device)
            params = arms['coupling'].field_parameters(query, template)
            old_grid = rec.field.field_points(params, points)
            old_output = F.grid_sample(query, old_grid, align_corners=False)
            new_output, new_grid, valid = trial.predict(arms['velocity'], query, template)
            global_output, _, _ = trial.predict(arms['velocity'], query, template, local=False)
            old = trial.case_metrics(old_output, template, old_grid, angle)
            new = trial.case_metrics(new_output, template, new_grid, angle)
            global_dice = rec.reconstruction_scores(global_output, template)[0]
            values = torch.stack((*old, *new, (~valid).float(), global_dice)).T.cpu().tolist()
            for (i, _), (od, oi, oe, nd, ni, ne, fallback, global_score) in zip(part, values):
                meta = data['rows'][i]
                rows.append(dict(case=meta['image_path'], symbol=meta['symbol'], template_id=meta['template_id'],
                                 resolution=int(meta['resolution']), angle=float(meta['angle']),
                                 coupling_dice=od, coupling_hard_iou=oi, coupling_angle_mae=oe,
                                 velocity_dice=nd, velocity_hard_iou=ni, velocity_angle_mae=ne,
                                 velocity_fallback=fallback, velocity_similarity_only_dice=global_score))
    probe.write_csv(trial.OUT / 'HELDOUT_PREDICTIONS.csv', rows)

    def metrics(block):
        keys = ('coupling_dice', 'coupling_hard_iou', 'coupling_angle_mae', 'velocity_dice', 'velocity_hard_iou',
                'velocity_angle_mae', 'velocity_fallback', 'velocity_similarity_only_dice')
        return {'cases': len(block), **{k: float(np.mean([r[k] for r in block])) for k in keys}}

    return {'all': metrics(rows),
            'by_angle': {str(i): metrics([r for r in rows if i <= r['angle'] < i + 15]) for i in range(0, 90, 15)},
            'by_resolution': {str(i): metrics([r for r in rows if r['resolution'] == i]) for i in (16, 24, 32, 48)},
            'by_symbol': {name: metrics([r for r in rows if r['symbol'] == name]) for name in data['split']['val']}}


def make_warp(name, field, device):
    aligner = (VelocityWarp() if name == 'velocity' else pixel.PixelOverlapWarp()).to(device)
    aligner.field = field
    aligner.eval()
    return aligner


def game_examples(arms, device, *, make_aligner=make_warp, out=trial.OUT,
                  second_key='velocity', second_label='Velocity field'):
    examples, images = [], []
    for info in sorted((post.ROOT / 'run/debug/gyromancy/bq-liquid').glob('*/info.txt')):
        metadata = dict(line.split('=', 1) for line in info.read_text(encoding='utf8').splitlines() if '=' in line)
        name = metadata.get('matched_template', '')
        if not name or name.split(':')[-1] != metadata.get('mainline'):
            continue
        query = probe.read_mask(info.parent / 'input.png', device)
        template = probe.read_mask(info.parent / 'template.png', device)
        row = {'symbol': name, 'case': info.parent.name}
        predictions = []
        for tag, field in arms.items():
            aligner = make_aligner(tag, field, device)
            with torch.inference_mode():
                aligner.cache_templates(template)
                output, view = aligner.align(query, aligner.query_tokens(query), torch.zeros((1, 1), device=device, dtype=torch.long))
                row[tag + '_dice'] = rec.reconstruction_scores(output, template)[0].item()
                row[tag + '_view'] = view.item()
            predictions.append(output[0].cpu().numpy())
        examples.append(row)
        images.append((query[0].cpu().numpy(), *predictions, template[0].cpu().numpy()))
    probe.preview(examples, images, out / 'GAME_PREDICTIONS.png',
                  second_key=second_key, second_label=second_label)
    return examples


def ranking(arms, device, *, make_aligner=make_warp, out=trial.OUT):
    data = post.load_data(post.MAIN_DATA, device)
    exclude = set(post.subset(data, data['split']['val'], 32, post.SEED + 9))
    rng = np.random.default_rng(11931)
    indices = [int(i) for name in sorted(data['split']['val'])
               for i in rng.choice([i for i in data['groups'][name] if i not in exclude], 32, replace=False)]
    weights_path = sweep.cap.ROOT / 'bq_quadrant_posttrain_symbolic_S200/MAIN_SELECTION_BEST.pt'
    weights = torch.load(weights_path, map_location='cpu', weights_only=False)['model']
    main = {key.removeprefix('bq.'): value for key, value in weights.items() if key.startswith('bq.')}
    if not main:
        raise ValueError('frozen BQ checkpoint did not contain bq.* weights')
    model = post.Matcher().to(device)
    model.bq.load_state_dict(main, strict=True)
    results = {'candidates': len(data['names']), 'scorer': str(weights_path)}
    for name, field in arms.items():
        model.aligner = make_aligner(name, field, device)
        model.aligner.cache_templates(data['target_masks'])
        results[name] = post.main_evaluate(model, data, indices, device, query_batch=8, chunk=14,
                                           csv_path=out / f'RANKING_{name}.csv')
        print(json.dumps({'ranking': name, **results[name]}), flush=True)
    return results


def s200_comparison(model, device):
    data, _ = sweep.cap.load_s200(device)
    rng = np.random.default_rng(sweep.cap.SEED)
    selection = {int(i) for name in sorted(data['split']['val'])
                 for i in rng.choice(data['groups'][name], 4, replace=False)}
    validation = [i for name in data['split']['val'] for i in data['groups'][name] if i not in selection]
    rng = np.random.default_rng(sweep.cap.SEED + 1)
    train_sample = [int(i) for name in sorted(data['split']['train'])
                    for i in rng.choice(data['groups'][name], 4, replace=False)]
    baseline = json.loads((sweep.OUT / 'c128/METRICS_STEP800.json').read_text(encoding='utf8'))
    result = {}
    for label, indices in (('val', validation), ('train', train_sample)):
        current = trial.evaluate(model, data, indices, device, trial.OUT / f'S200_{label}_STEP800.csv')
        result[label] = {'coupling': {'dice': baseline[label]['all']['soft_dice_mean'],
                                       'angle_mae': baseline[label]['final_field_angle']['all']['mae_deg']},
                         'velocity': current['all']}
    return result


def main():
    torch.set_num_threads(1)
    trial.configure()
    device = torch.device('cuda')
    arms = {'coupling': sweep.WidthField(trial.WIDTH).to(device), 'velocity': trial.VelocityField(trial.WIDTH).to(device)}
    paths = {'coupling': sweep.OUT / 'c128/LAST.pt', 'velocity': trial.OUT / 'LAST.pt'}
    for name, model in arms.items():
        checkpoint = torch.load(paths[name], map_location='cpu', weights_only=False)
        if checkpoint['step'] != sweep.STEPS:
            raise ValueError(f'expected step {sweep.STEPS} for {name}')
        model.load_state_dict(checkpoint['model'], strict=True)
        model.eval()
    report = {'optimizer_updates_per_arm': sweep.STEPS, 'paired_reconstruction': reconstruction(arms, device),
              'game_agreed_template': game_examples(arms, device)}
    path = trial.OUT / 'LEARNED_COMPARISON.json'
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'paired_reconstruction': report['paired_reconstruction']['all'],
                      'game_agreed_template': report['game_agreed_template']}), flush=True)
    report['s200'] = s200_comparison(arms['velocity'], device)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'s200': report['s200']}), flush=True)
    report['frozen_main_ranking'] = ranking(arms, device)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
