"""Use rejection to attenuate only the local velocity near unsupported anchors."""

import json
import math
import sys

import numpy as np
from scipy.ndimage import binary_fill_holes, distance_transform_edt, generate_binary_structure, label
import torch
import torch.nn.functional as F

import train_bq_anchor_verifier as verify


OUT = verify.OUT / 'guarded_warp'
CONTROL = verify.trial.OUT / 'pixel.pt'
TRIAL = verify.trial
rigid, rec = TRIAL.rigid, TRIAL.rec
velocity = rigid.velocity
SIGMA_PX = 3.
LOW_CONFIDENCE = .25
MIN_MOVEMENT = .75
RAMP_MOVEMENT = 1.
MAX_ATTENUATION = .95
NAMES = ('rigid', 'original', 'uniform', 'guarded')


def anchor_positions(field, positions):
    return TRIAL.edge.sample(field, positions[:, None])[:, 0]


def gate(positions, inside, confidence, move, threshold):
    count, device = len(positions), positions.device
    controls = rec.base.unit_grid(velocity.CONTROL_SIDE, velocity.CONTROL_SIDE, count, device).flatten(1, 2)
    distance = (controls[:, :, None] - positions[:, None]).square().sum(-1) * 16 ** 2
    radial = torch.exp(-distance / (2 * SIGMA_PX ** 2))
    uncertainty = ((threshold - confidence) / (threshold - LOW_CONFIDENCE)).clamp(0, 1)
    applied = (((move - MIN_MOVEMENT) / RAMP_MOVEMENT).clamp(0, 1) * uncertainty) * inside
    rejection = (radial * applied[:, None]).amax(-1)
    preserve = (radial * (inside & (confidence >= threshold))[:, None]).amax(-1)
    return 1 - MAX_ATTENUATION * rejection * (1 - preserve)


def render(query, params, detail, strength, direction):
    controls = detail['controls'].tanh().reshape(len(query), 2, -1)
    controls = (controls * detail['valid'][:, None, None] * strength[:, None]).flatten(1).atanh()
    direct, lattice = velocity.integrate(controls)
    minimum = velocity.minimum_determinant(lattice + direct.movedim(1, -1))
    valid = minimum >= velocity.MIN_DET
    points = rec.base.unit_grid(32, 32, len(query), query.device)
    shifted = points + velocity.sample(torch.where(valid[:, None, None, None], direct, 0), points)
    if direction is not None:
        shifted = velocity.rotate(shifted, direction)
    field = rigid.rigid_map(rec.field.field_points(params, shifted), detail['center'], detail['radians'])
    return field, F.grid_sample(query, field, align_corners=False), valid


def variants(query, template, params, detail, positions, inside, verifier, threshold, direction=None):
    features, proposed, _ = verify.describe(query, template, positions, detail)
    confidence = verifier(features).sigmoid()
    rigid_points = anchor_positions(detail['rigid_grid'], positions)
    move = verify.anchor.errors(rigid_points, proposed, query.shape[-1])
    masks = gate(positions, inside, confidence, move, threshold)
    # Match control velocity energy per pair to distinguish spatial rejection
    # from the effect of simply making all local movement smaller.
    energy = detail['controls'].tanh().reshape(len(query), 2, -1).square().sum(1)
    uniform_scale = ((energy * masks.square()).sum(1) / energy.sum(1).clamp_min(1e-8)).sqrt()
    uniform = torch.where(energy.sum(1) > 1e-8, uniform_scale, 1.)[:, None]
    valid = torch.ones(len(query), device=query.device, dtype=torch.bool)
    mapped = {'rigid': (detail['rigid_grid'], detail['rigid_output'], valid),
              'original': (detail['forward'], detail['output'], detail['valid']),
              'uniform': render(query, params, detail, uniform, direction),
              'guarded': render(query, params, detail, masks, direction)}
    return mapped, confidence, masks, uniform


def canonical(model, query, template):
    params = model.coarse.field_parameters(query, template)
    coords = rec.base.unit_grid(32, 32, len(query), query.device)
    coarse = F.grid_sample(query, rec.field.field_points(params, coords), align_corners=False)
    return params, model.details(query, template, params, coarse)


def update_geometry(report, points, truth, state, inside, mapped, native):
    errors = {name: verify.anchor.errors(anchor_positions(field, points), truth, native)
              for name, (field, _, _) in mapped.items()}
    reliable = state == verify.anchor.geometry.RELIABLE
    for scope, support in (('all', reliable), ('interior', reliable & inside)):
        base = (errors['rigid'] <= 1) & support
        start = (errors['original'] <= 1) & support
        needed = (errors['rigid'] > 2) & support
        for name, error in errors.items():
            result = report[scope][name]
            result['reliable'] += int(support.sum())
            result['within_1px'] += int((support & (error <= 1)).sum())
            result['native_error_sum'] += float(error[support].sum())
            result['rigid_within_1px'] += int(base.sum())
            result['pulled_from_correct_rigid_past_2px'] += int((base & (error > 2)).sum())
            result['restored_to_1px_from_rigid_over_2px'] += int((needed & (error <= 1)).sum())
            result['original_within_1px'] += int(start.sum())
            result['retained_from_original_within_1px'] += int((start & (error <= 1)).sum())


def update_occlusion(model, query, template, points, truth, state, inside, verifier, threshold, report):
    visible = (state == verify.anchor.geometry.RELIABLE) & inside
    use = visible.any(1)
    if not use.any():
        return
    idx = torch.arange(int(use.sum()), device=query.device)
    slot = visible[use].long().argmax(1)
    native = query.shape[-1]
    center = truth[use][idx, slot]
    units = rec.base.unit_grid(native, native, len(idx), query.device)
    radius = (units - center[:, None, None]).norm(dim=-1) * (native / 2)
    erased = query[use].masked_fill((radius <= 2.5)[:, None], 0.)
    params, detail = canonical(model, erased, template[use])
    mapped, confidence, _, _ = variants(erased, template[use], params, detail, points[use], inside[use], verifier, threshold)
    marker = points[use][idx, slot][:, None]
    original = anchor_positions(mapped['rigid'][0], marker)
    report['cases'] += len(idx)
    report['rejected_proposal'] += int((confidence[idx, slot] < threshold).sum())
    for name, (grid, _, valid) in mapped.items():
        move = verify.anchor.errors(anchor_positions(grid, marker), original, native)
        report['stages'][name]['move_px_sum'] += float(move.sum())
        report['stages'][name]['moves_over_2px'] += int((move > 2).sum())
        report['stages'][name]['fallback'] += int((~valid).sum())


def geometry_report():
    keys = ('reliable', 'within_1px', 'native_error_sum', 'rigid_within_1px', 'pulled_from_correct_rigid_past_2px',
            'restored_to_1px_from_rigid_over_2px', 'original_within_1px', 'retained_from_original_within_1px')
    return {scope: {name: dict.fromkeys(keys, 0) for name in NAMES} for scope in ('all', 'interior')}


@torch.inference_mode()
def heldout(model, verifier, data, anchors, indices, threshold, device):
    outcome = geometry_report()
    stress = {'cases': 0, 'rejected_proposal': 0,
              'stages': {name: dict.fromkeys(('move_px_sum', 'moves_over_2px', 'fallback'), 0) for name in NAMES}}
    raster = {name: dict.fromkeys(('fp', 'fn', 'dice', 'fallback'), 0) for name in NAMES}
    strength_sum = 0.
    for native, part in TRIAL.post.batching.split_batches(data, TRIAL.items_for(data, indices)):
        query, template = verify.anchor.images(data, part, device)
        points, truth, state, inside = anchors.batch(part)
        params, detail = canonical(model, query, template)
        outputs, _, _, equal = variants(query, template, params, detail, points, inside, verifier, threshold)
        strength_sum += float(equal.sum())
        update_geometry(outcome, points, truth, state, inside, outputs, native)
        update_occlusion(model, query, template, points, truth, state, inside, verifier, threshold, stress)
        pixels = TRIAL.fp_audit.stage_metrics([args[1] for args in outputs.values()], template, stages=NAMES)
        for name, (_, out, valid) in outputs.items():
            for key in ('fp', 'fn'):
                raster[name][key] += int(pixels[name][key].sum())
            raster[name]['dice'] += float(rec.reconstruction_scores(out, template)[0].sum())
            raster[name]['fallback'] += int((~valid).sum())
    for results in outcome.values():
        for counts in results.values():
            counts['mean_error_px'] = counts.pop('native_error_sum') / counts['reliable']
    for counts in stress['stages'].values():
        counts['mean_move_px'] = counts.pop('move_px_sum') / stress['cases']
    for counts in raster.values():
        for key in ('fp', 'fn', 'dice'):
            counts[f'mean_{key}'] = counts.pop(key) / len(indices)
    return {'cases': len(indices), 'geometry': outcome, 'occlusion': stress, 'raster': raster,
            'mean_energy_matched_uniform_scale': strength_sum / len(indices)}


def raster_anchors(templates):
    if str(rec.base.ROOT) not in sys.path:
        sys.path.insert(0, str(rec.base.ROOT))
    from train.topo_pairwise_train import thin

    points = np.zeros((len(templates), verify.anchor.geometry.MAX_ANCHORS, 2), dtype=np.float32)
    inside = np.zeros(points.shape[:2], dtype=bool)
    adjacency = generate_binary_structure(2, 1)
    for index, mask in enumerate(templates[:, 0].detach().cpu().numpy() >= .5):
        exterior = ~binary_fill_holes(np.pad(mask, 1), structure=adjacency)
        interior_distance = distance_transform_edt(~exterior)[1:-1, 1:-1]
        skeleton = thin(np.pad(mask, 1)).astype(bool)
        eight = ((-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1))
        neighbors = np.stack([skeleton[1 + y:33 + y, 1 + x:33 + x] for y, x in eight])
        degree = (~neighbors & np.roll(neighbors, -1, axis=0)).sum(0)
        junction = skeleton[1:-1, 1:-1] & (degree >= 3) & (interior_distance >= 2)
        grouped, number = label(junction, generate_binary_structure(2, 2))
        nodes = []
        for group in range(1, number + 1):
            yy, xx = np.where(grouped == group)
            center = np.stack((xx, yy), axis=1).mean(0)
            nodes.append((float(interior_distance[yy, xx].max()), center))
        chosen = []
        for _, xy in sorted(nodes, key=lambda node: -node[0]):
            if all(np.linalg.norm(xy - other) >= 1.5 for other in chosen):
                chosen.append(xy)
        for slot, xy in enumerate(chosen[:points.shape[1]]):
            points[index, slot] = 2 * (xy + .5) / 32 - 1
            inside[index, slot] = True
    return torch.as_tensor(points, device=templates.device), torch.as_tensor(inside, device=templates.device)


class GuardedWarp(rigid.local.RefinedWarp):
    def __init__(self, refiner, verifier, threshold, arm):
        super().__init__(refiner)
        self.verifier, self.threshold, self.arm = verifier, threshold, arm

    @torch.no_grad()
    def cache_templates(self, templates):
        super().cache_templates(templates)
        self.positions, self.internal = raster_anchors(templates)

    def finish_views(self, q, ids, params, warped, targets, selected):
        slot = torch.arange(len(selected), device=q.device) * 4 + selected
        dirs = q.new_tensor(((1, 0), (0, -1), (-1, 0), (0, 1)))[selected]
        queries = q.repeat_interleave(ids.shape[1], dim=0)
        template, selected_params = targets[slot], params[slot]
        features = self.canonical_descriptors[ids].flatten(0, 1)
        detail = self.refiner.details(queries, template, selected_params, warped[slot], dirs, features)
        pos = self.positions[ids].flatten(0, 1)
        inside = self.internal[ids].flatten(0, 1)
        fields, score, _, _ = variants(queries, template, selected_params, detail, pos, inside, self.verifier, self.threshold, dirs)
        self.last = (fields, pos, inside, score)
        return fields[self.arm][1]


@torch.inference_mode()
def replay(model, verifier, threshold, device):
    rows, images = [], []
    probe = rigid.probe
    for info in sorted((TRIAL.post.ROOT / 'run/debug/gyromancy/bq-liquid').glob('*/info.txt')):
        meta = dict(line.split('=', 1) for line in info.read_text(encoding='utf8').splitlines() if '=' in line)
        name = meta.get('matched_template', '').split(':')[-1]
        if name not in ('wind', 'star') or name != meta.get('mainline'):
            continue
        query, template = (probe.read_mask(info.parent / path, device) for path in ('input.png', 'template.png'))
        runner = GuardedWarp(model, verifier, threshold, 'guarded').to(device).eval()
        runner.cache_templates(template)
        _, view = runner.align(query, runner.query_tokens(query), torch.zeros((1, 1), device=device, dtype=torch.long))
        fields, positions, inside, confidence = runner.last
        outputs = [args[1] for args in fields.values()]
        regions = TRIAL.fp_audit.region_counts(outputs, template, stages=NAMES)
        metrics = TRIAL.fp_audit.stage_metrics(outputs, template, stages=NAMES)
        rows.append({'symbol': name, 'case': info.parent.name, 'view': int(view), 'anchors': int(inside.sum()),
                     'anchor_positions': positions[inside].cpu().tolist(), 'confidence': confidence[inside].cpu().tolist(),
                     'stages': {key: {**{k: int(v) for k, v in vals.items() if k in ('fp', 'fn', 'fp_farther_than_1px')},
                                       **regions[key]} for key, vals in metrics.items()}})
        images.append((query, *outputs, template))
    return rows, images


def validate(device):
    pos = torch.zeros((2, 1, 2), device=device)
    inside = torch.tensor([[False], [True]], device=device)
    score = torch.full((2, 1), LOW_CONFIDENCE, device=device)
    move = torch.full((2, 1), 3., device=device)
    mask = gate(pos, inside, score, move, .65)
    assert (mask[0] == 1).all() and mask[1].min() < .5 and mask[1].max() > .99


def main():
    torch.set_num_threads(1)
    rigid.shared.configure()
    TRIAL.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    validate(device)
    saved = torch.load(verify.OUT / 'VERIFIER.pt', weights_only=True, map_location=device)
    n = saved['feature_count']
    verifier = verify.Verifier(torch.zeros((2, n), device=device)).to(device).eval()
    verifier.load_state_dict(saved['model'])
    values = json.loads((verify.OUT / 'COMPARISON.json').read_text(encoding='utf8'))
    threshold = next(entry['threshold'] for entry in values['thresholds']['verifier'] if math.isclose(entry['nominal_coverage'], .2))
    model = TRIAL.staged.load_model(TRIAL.staged.read(CONTROL), device).eval()
    data = TRIAL.post.load_data(TRIAL.post.FIELD_DATA, device)
    anchors = verify.anchor.Labels(data, device)
    excluded = set(TRIAL.post.subset(data, data['split']['val'], 16, TRIAL.post.SEED + 9))
    indices = [i for name in data['split']['val'] for i in data['groups'][name] if i not in excluded]
    OUT.mkdir(parents=True, exist_ok=True)
    report = {'threshold': threshold, 'template_sigma_px': SIGMA_PX, 'minimum_movement_native_px': MIN_MOVEMENT,
              'heldout': heldout(model, verifier, data, anchors, indices, threshold, device)}
    game, pictures = replay(model, verifier, threshold, device)
    report['game'] = game
    TRIAL.fp_audit.preview(game, pictures, labels=('Input', 'Rigid', 'Original', 'Uniform', 'Anchor guard', 'Template'),
                           output=OUT / 'GAME_GUARD_OVERLAY.png')
    path = OUT / 'COMPARISON.json'
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'interior': report['heldout']['geometry']['interior'], 'occlusion': report['heldout']['occlusion'],
                      'game': game}), flush=True)
    report['frozen_main_ranking'] = TRIAL.standard.ranking(
        {name: model for name in ('original', 'uniform', 'guarded')}, device,
        make_aligner=lambda name, field, where: (TRIAL.fp_eval.make_aligner(name, field, where) if name == 'original'
                                                  else GuardedWarp(field, verifier, threshold, name).to(where).eval()), out=OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
