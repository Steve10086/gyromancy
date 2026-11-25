"""Trace and reduce false positives on the fixed wind game debug case."""

import json

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image, ImageDraw
from scipy import ndimage

import audit_bq_refiner_distortion as distortion
import audit_bq_warp_false_positives as audit
import eval_bq_rigid_local_refiner as evaluation
import probe_bq_velocity_field as probe
import topo_bq_local_refiner as local
import topo_bq_tran_reconstruct as rec
import topo_bq_velocity_field as velocity
import train_bq_rigid_local_refiner as trial


CASE = '20261117-124351-849_gyromancy_wind_4320496897290102466'
OUT = trial.OUT / 'wind_fp_debug'
STEPS = 160
# The native tips are the source pixels under the two distant FP clusters.
TIP_PAIRS = (((15, 3), (22, 22)), ((17, 28), (8, 9)))


class WindCase:
    def __init__(self, model, device):
        path = probe.post.ROOT / 'run/debug/gyromancy/bq-liquid' / CASE
        self.query = probe.read_mask(path / 'input.png', device)
        self.template = probe.read_mask(path / 'template.png', device)
        self.target = self.template >= .5
        distance = ndimage.distance_transform_edt(~self.target[0, 0].cpu().numpy())
        self.distance = torch.as_tensor(distance, dtype=torch.float32, device=device)[None, None]
        self.near = self.distance <= 1
        self.points = rec.base.unit_grid(32, 32, 1, device)
        self.query_points = rec.base.unit_grid(*self.query.shape[-2:], 1, device)
        self.coarse_aligner = distortion.CaptureWarp().to(device)
        self.coarse_aligner.field = model.coarse
        self.coarse_aligner.cache_templates(self.template)
        coarse, view = self.coarse_aligner.align(self.query, self.coarse_aligner.query_tokens(self.query),
                                                 torch.zeros((1, 1), dtype=torch.long, device=device))
        self.params, self.direction = self.coarse_aligner.chosen
        self.view = int(view.item())
        detail = model.details(self.query, self.template, self.params, coarse, self.direction)
        self.controls = detail['controls']
        self.center, self.angle = detail['center'], detail['radians']
        self.model_output = detail['output']
        inverse_rigid = trial.rigid_map(self.query_points, self.center, -self.angle)
        coarse_reverse = rec.field.field_points(self.params, inverse_rigid, inverse=True)
        self.reverse_base = velocity.rotate(coarse_reverse, self.direction * self.direction.new_tensor((1, -1)))
        self.tip_targets = self.template.new_tensor([a for a, _ in TIP_PAIRS])[None, None]
        self.tip_sources = self.query.new_tensor([b for _, b in TIP_PAIRS])[None, None]

    def tip_errors(self, forward):
        sampled = F.grid_sample(forward.movedim(-1, 1), (self.tip_targets + .5) / 16 - 1,
                                align_corners=False).movedim(1, -1)
        return (sampled + 1) * (self.query.shape[-1] / 2) - .5 - self.tip_sources

    def render(self, controls):
        local_map, lattice = velocity.integrate(controls)
        reverse_map, _ = velocity.integrate(controls, inverse=True)
        shifted = self.points + velocity.sample(local_map, self.points)
        oriented = velocity.rotate(shifted, self.direction)
        forward = trial.rigid_map(rec.field.field_points(self.params, oriented), self.center, self.angle)
        inverse = self.reverse_base + velocity.sample(reverse_map, self.reverse_base)
        determinants = [velocity.minimum_determinant(lattice + field.movedim(1, -1))
                        for field in (local_map, reverse_map)]
        output = F.grid_sample(self.query, forward, align_corners=False)
        return output, forward, inverse, shifted, torch.stack(determinants)

    def scores(self, rendered):
        output, forward, inverse, shifted, determinants = rendered
        values = {key: float(value[0]) for key, value in audit.metrics(output, self.target, self.near).items()}
        values['distant_soft_fp'] = float((output * ~self.near).sum())
        values['outside_native_ink'] = int(((inverse.abs().amax(-1) > 1) & (self.query[:, 0] >= .5)).sum())
        values['dice'] = float(rec.reconstruction_scores(output, self.template)[0][0])
        values['total_anisotropy'] = float(distortion.strain_fraction(forward, self.template, relative_to='anisotropy')[0])
        values['min_determinant'] = float(determinants.min())
        values['strain_penalty'] = float(trial.excessive_strain(shifted, self.template))
        values['tip_error_px'] = self.tip_errors(forward).norm(dim=-1).flatten().tolist()
        return values


def search(case, distance_weight, *, tips=False):
    """Fit only this case's local controls and keep hard coverage/cropping constraints."""
    with torch.no_grad():
        baseline = case.render(case.controls)
        reference = case.scores(baseline)
        target_mass = (baseline[0] * case.target).sum()
        count = case.target.sum()
        initial = (case.controls.tanh() * (velocity.VELOCITY_LIMIT / local.MAX_VELOCITY)).clamp(-.999, .999).atanh()
        weight = torch.ones_like(initial)
        if tips:
            lattice = rec.base.unit_grid(8, 8, 1, initial.device) * 16 + 15.5
            distance = (lattice[:, :, :, None] - case.tip_targets).square().sum(-1).amin(-1)
            selection = (1 - distance / 100).clamp_min(0).square()
            weight = selection.flatten(1).repeat(1, 2)
    residual = torch.nn.Parameter(torch.zeros_like(initial))
    optimizer = torch.optim.Adam([residual], lr=.04)
    best = (reference, baseline, 0)
    candidates = 0
    for iteration in range(1, STEPS + 1):
        optimizer.zero_grad()
        # Preserve the same 8x8 field and the learned maximum displacement scale.
        controls = ((initial + residual * weight).tanh() * (local.MAX_VELOCITY / velocity.VELOCITY_LIMIT)).atanh()
        rendered = case.render(controls)
        output, forward, inverse, shifted, determinants = rendered
        fp = (output * ~case.target * (1 + distance_weight * (case.distance - 1).clamp(0, 4))).sum() / count
        missing_coverage = F.relu(target_mass - (output * case.target).sum()) / count
        outside = (case.query[:, 0] * F.relu(inverse.abs().amax(-1) - 1)).sum() / case.query.sum()
        fold = F.relu(.2 - determinants).square().mean()
        shape = trial.excessive_strain(shifted, case.template)
        loss = fp + 6 * missing_coverage + 10 * outside + 2 * fold + .75 * shape + .08 * residual.square().mean()
        if tips:
            error = case.tip_errors(forward)
            loss += .3 * F.smooth_l1_loss(error, torch.zeros_like(error))
        with torch.no_grad():
            scores = case.scores(rendered)
            eligible = (scores['min_determinant'] >= velocity.MIN_DET
                        and scores['outside_native_ink'] <= reference['outside_native_ink']
                        and scores['fn'] <= reference['fn']
                        and scores['total_anisotropy'] <= reference['total_anisotropy']
                        and scores['strain_penalty'] <= reference['strain_penalty'] + .002)
            candidates += int(eligible)
            if eligible and (scores['fp_farther_than_1px'], scores['fp'], scores['fn']) < (
                    best[0]['fp_farther_than_1px'], best[0]['fp'], best[0]['fn']):
                best = (scores, tuple(value.detach().clone() for value in rendered), iteration)
        loss.backward()
        optimizer.step()
    return best, candidates


def trace_positions(case, rendered):
    output, forward, *_ = rendered
    ink = output[0, 0] >= .5
    bad = ink & ~case.near[0, 0]
    labels, count = ndimage.label(bad.cpu().numpy())
    traces = []
    height, width = case.query.shape[-2:]
    mapped = forward[0].cpu().numpy()
    for label in range(1, count + 1):
        y, x = np.where(labels == label)
        source = (mapped[y, x] + 1) * np.array([width / 2, height / 2]) - .5
        traces.append({'output_xy': np.stack((x, y), axis=1).tolist(), 'source_xy': source.round(2).tolist()})
    return traces


def search_tip_translations(case, baseline):
    """Move the observed tips with compact maps in template coordinates."""
    reference = case.scores(baseline)
    best = (reference, baseline, None)
    template_xy = (case.tip_targets + .5) / 16 - 1
    source_xy = (case.tip_sources + .5) / (case.query.shape[-1] / 2) - 1
    projected = F.grid_sample(baseline[2].movedim(-1, 1), source_xy, align_corners=False).movedim(1, -1)
    translation = (projected - template_xy).reshape(1, 1, 1, 2, 2)
    centers = template_xy.reshape(1, 1, 1, 2, 2)
    direct, _ = velocity.integrate(case.controls)
    eligible_count = 0
    best_tip = None
    for radius_px in (5, 7, 9):
        radius = radius_px / 16
        for first in (0, .25, .5, .75, 1):
            for second in (0, .25, .5, .75, 1):
                motion = translation * translation.new_tensor((first, second)).reshape(1, 1, 1, 2, 1)
                # The support discs are disjoint. Bound the displacement gradient
                # of each bump below one so the residual remains injective.
                lipschitz = float(motion.norm(dim=-1).max()) * 8 / (3 * np.sqrt(3) * radius)
                if lipschitz >= .9:
                    continue

                def adjustment(points):
                    squared_distance = (points[..., None, :] - centers).square().sum(-1)
                    weight = (1 - squared_distance / radius**2).clamp_min(0).square()
                    return (weight[..., None] * motion).sum(-2)

                points = case.points + adjustment(case.points)
                shifted = points + velocity.sample(direct, points)
                oriented = velocity.rotate(shifted, case.direction)
                forward = trial.rigid_map(rec.field.field_points(case.params, oriented), case.center, case.angle)
                output = F.grid_sample(case.query, forward, align_corners=False)
                inverse = baseline[2]
                for _ in range(40):
                    inverse = baseline[2] - adjustment(inverse)
                # This lower bound includes the analytic 2-D tip correction.
                determinants = baseline[4] * (1 - lipschitz)**2
                result = output, forward, inverse, shifted, determinants
                scores = case.scores(result)
                key = scores['fp_farther_than_1px'], scores['fp'], scores['fn']
                parameters = dict(radius_px=radius_px, strengths=(first, second), lipschitz_bound=lipschitz)
                if (scores['outside_native_ink'] <= reference['outside_native_ink']
                        and scores['fn'] <= reference['fn'] and scores['min_determinant'] > 0):
                    tip_record = scores, parameters
                    if best_tip is None or sum(scores['tip_error_px']) < sum(best_tip[0]['tip_error_px']):
                        best_tip = tip_record
                    if (scores['total_anisotropy'] <= reference['total_anisotropy']
                            and scores['strain_penalty'] <= reference['strain_penalty'] + .002):
                        eligible_count += 1
                        if key < (best[0]['fp_farther_than_1px'], best[0]['fp'], best[0]['fn']):
                            best = scores, result, parameters
    return best, eligible_count, best_tip


def preview(case, baseline, best, traces):
    side, gap, border = 160, 14, 44
    labels = ('Input and sources of red FP', 'Network FP map', 'Local FP adjustment', 'Template')
    canvas = Image.new('RGB', (4 * (side + gap) + gap, side + border + gap), 'white')
    draw = ImageDraw.Draw(canvas)
    draw.text((gap, 21), 'Red: FP farther than 1 px   Orange: FP within 1 px   Gray: uncovered template', fill='black')
    target = case.target[0, 0].cpu().numpy()
    near = case.near[0, 0].cpu().numpy()
    for i, (label, pixels) in enumerate(zip(labels, (case.query, baseline[0], best[0], case.template))):
        x = gap + i * (side + gap)
        draw.text((x, 4), label, fill='black')
        ink = pixels[0, 0].cpu().numpy() >= .5
        rgb = np.full((*ink.shape, 3), 255, np.uint8)
        if i in (1, 2):
            rgb[target] = (180, 187, 193)
            rgb[ink & target] = (25, 27, 31)
            rgb[ink & near & ~target] = (232, 130, 44)
            rgb[ink & ~near] = (194, 34, 45)
        else:
            rgb[ink] = (0, 0, 0)
        canvas.paste(Image.fromarray(rgb).resize((side, side), Image.Resampling.NEAREST), (x, border))
        if i == 0:
            colors = ('#c70039', '#2956b2', '#5a2081', '#118c62')
            for j, region in enumerate(traces):
                color = colors[j % len(colors)]
                for sx, sy in region['source_xy']:
                    cx = x + (sx + .5) / ink.shape[1] * side
                    cy = border + (sy + .5) / ink.shape[0] * side
                    draw.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), outline=color, width=2)
    canvas.save(OUT / 'WIND_FP_DEBUG.png')


def main():
    torch.set_num_threads(1)
    trial.shared.configure()
    device = torch.device('cuda')
    _, model = evaluation.load_models(device)
    with torch.no_grad():
        case = WindCase(model, device)
        baseline = case.render(case.controls)
        if not torch.allclose(baseline[0], case.model_output, atol=2e-5):
            raise ValueError('debug field did not reproduce the archived model prediction')
        reference = case.scores(baseline)
        traces = trace_positions(case, baseline)
    trials, chosen = {}, None
    for label, weight, tips in (('global_exact', 0, False), ('global_distance', .75, False),
                                ('global_far', 2, False), ('localized_tips', .75, True)):
        (scores, rendered, iteration), candidates = search(case, weight, tips=tips)
        key = scores['fp_farther_than_1px'], scores['fp'], scores['fn']
        if chosen is None or key < chosen[0]:
            chosen = key, rendered, label
        trials[label] = {'metrics': scores, 'selected_iteration': iteration, 'valid_candidates': candidates,
                         'distance_weight': weight, 'localized_to_tip_pairs': tips}
    with torch.no_grad():
        (scores, rendered, parameters), eligible, best_tip = search_tip_translations(case, baseline)
    trials['compact_tip_translation'] = {'metrics': scores, 'parameters': parameters, 'valid_candidates': eligible,
                                         'lowest_tip_error_with_coverage_guard': best_tip}
    key = scores['fp_farther_than_1px'], scores['fp'], scores['fn']
    if key < chosen[0]:
        chosen = key, rendered, 'compact_tip_translation'
    OUT.mkdir(parents=True, exist_ok=True)
    preview(case, baseline, chosen[1], traces)
    report = {'case': CASE, 'coarse_view': case.view, 'rigid_angle_correction_deg': float(case.angle.rad2deg()[0]),
              'network': reference, 'initial_distant_fp_regions': traces, 'debug_iterations_per_trial': STEPS,
              'debug_trials': trials, 'chosen_trial': chosen[2], 'tip_pairs_template_to_input_xy': TIP_PAIRS}
    (OUT / 'WIND_FP_DEBUG.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    main()
