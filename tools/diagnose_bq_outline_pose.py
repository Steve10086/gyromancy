"""Check whether a single outline-derived similarity pose preserves useful evidence."""

import json
import math

import numpy as np
from scipy.ndimage import binary_fill_holes, map_coordinates
from scipy.spatial import ConvexHull, QhullError
import torch
import torch.nn.functional as F

import diagnose_bq_shared_pose as reference


OUT = reference.OUT / 'outline_estimation'
SAMPLES = 180
MARGINS = (0., .025, .05, .1, .15, .2)
ALTERNATIVES = ('filled', 'hull')
prior, trial, rec = reference.prior, reference.trial, reference.rec


def hull(mask):
    yy, xx = np.where(mask)
    pixels = np.stack((xx, yy), axis=1)
    if len(pixels) < 3:
        return mask
    try:
        polygon = ConvexHull(pixels)
    except QhullError:
        return mask
    y, x = np.indices(mask.shape)
    points = np.stack((x, y), axis=-1)
    return (points @ polygon.equations[:, :2].T + polygon.equations[:, 2] <= 1e-7).all(-1)


def describe(mask, mode):
    polygon = hull(mask) if mode == 'hull' else binary_fill_holes(mask)
    y, x = np.where(polygon)
    center = np.array((x.mean(), y.mean()))
    radii = np.linspace(0., np.hypot(x - center[0], y - center[1]).max() + 2, 96)
    theta = np.arange(SAMPLES) * (2 * math.pi / SAMPLES)
    xx = center[0] + np.cos(theta[:, None]) * radii
    yy = center[1] + np.sin(theta[:, None]) * radii
    polar = map_coordinates(polygon.astype(np.float32), [yy, xx], order=1, mode='grid-constant', cval=0.)
    profile = polar[:, 1:].sum(1)
    profile = profile - profile.mean()
    signature = np.fft.rfft(profile / max(1e-8, np.linalg.norm(profile)))
    position = (center + .5) * (2 / len(mask)) - 1
    extent = math.sqrt(float(polygon.mean()))
    return position, extent, signature


def correlation_shift(template, query):
    similarity = np.fft.irfft(query * template.conj(), n=SAMPLES)
    peak = int(similarity.argmax())
    distance = (np.arange(SAMPLES) - peak + SAMPLES // 2) % SAMPLES - SAMPLES // 2
    rival = similarity[np.abs(distance) >= 12].max()
    l, c, r = similarity[(peak - 1) % SAMPLES], similarity[peak], similarity[(peak + 1) % SAMPLES]
    denominator = l - 2 * c + r
    fraction = np.clip(.5 * (l - r) / denominator, -.5, .5) if denominator < -1e-12 else 0.
    return (peak + fraction) * 2 * math.pi / SAMPLES, float(c - rival), float(c)


def match(template, query):
    t_center, t_scale, t_profile = template
    q_center, q_scale, q_profile = query
    angle, margin, peak = correlation_shift(t_profile, q_profile)
    shape_scale = q_scale / max(1e-8, t_scale)
    a, b = shape_scale * math.cos(angle), shape_scale * math.sin(angle)
    translation = q_center - np.array(((a, -b), (b, a))) @ t_center
    return [a, b, *translation.tolist()], margin, peak


def degrees(a, b):
    return ((torch.atan2(a[:, 1], a[:, 0]) - torch.atan2(b[:, 1], b[:, 0])).rad2deg() + 180).remainder(360).sub(180).abs()


@torch.inference_mode()
def evaluate(views, data, oracle, device, indices, control):
    cache = {}
    rows = data['rows']
    cases = [(i, [data['templates_by_family'][rows[i]['family'], name] for name in ('a', 'b')]) for i in indices]
    records = {mode: {str(c): [] for c in MARGINS} for mode in ALTERNATIVES}
    baseline = []
    for part in prior.post.frozen.grouped_batches(data, cases, prior.MICROBATCH):
        q = prior.images(data, part, device)
        ids = [data['templates_by_family'][rows[i]['family'], 'common'] for i, _ in part]
        true = q.new_tensor([oracle[rows[i]['source_case']]['similarity'] for i, _ in part])
        template = data['target_masks'][torch.tensor([k for _, ids in part for k in ids], device=device)]
        views.pose.align(q, views.pose.query_tokens(q), torch.tensor(ids, device=device)[:, None])
        predicted = views.pose.poses[:, 0]
        coordinates = rec.base.unit_grid(32, 32, len(q), device)
        for token, mode in enumerate(ALTERNATIVES):
            proposals = []
            for i, bitmap in zip(ids, q[:, 0].cpu().numpy() > .5):
                key = (mode, i)
                if key not in cache:
                    cache[key] = describe(data['target_masks'][i, 0].cpu().numpy() > .5, mode)
                proposals.append(match(cache[key], describe(bitmap, mode)))
            poses, margin, peak = (q.new_tensor(value) for value in zip(*proposals))
            for threshold in MARGINS:
                accept = (margin >= threshold) & (peak >= .45)
                params = torch.where(accept[:, None], poses, predicted)
                frame = F.grid_sample(q, reference.similarity_grid(params, coordinates), align_corners=False)
                logits = reference.score_pairs(control, frame, template)
                record = []
                reference.add_rows(record, part, data, logits)
                for row, active, error in zip(record, accept.cpu().tolist(), degrees(params, true).cpu().tolist()):
                    row.update(angle_error=error, used_outline=active)
                records[mode][str(threshold)].extend(record)
            if token == 0:
                logits = reference.score_pairs(control, F.grid_sample(q, reference.similarity_grid(predicted, coordinates),
                                                                   align_corners=False), template)
                record = []
                reference.add_rows(record, part, data, logits)
                for row, error in zip(record, degrees(predicted, true).cpu().tolist()):
                    row.update(angle_error=error, used_outline=False)
                baseline.extend(record)
    return baseline, records


def summarize(rows):
    angle = np.array([row['angle_error'] for row in rows if row['variant'] != 'missing'])
    stats = prior.summarize(rows)
    return {**stats, 'clear_median_angle_error': float(np.median(angle)), 'clear_mean_angle_error': float(angle.mean()),
            'clear_angle_error_over_30': int((angle > 30).sum()), 'outline_used': sum(row['used_outline'] for row in rows)}


def preflight():
    rng = np.random.default_rng(718)
    signature = rng.normal(size=SAMPLES)
    angle, _, _ = correlation_shift(np.fft.rfft(signature), np.fft.rfft(np.roll(signature, 31)))
    assert abs(angle * (SAMPLES / (2 * math.pi)) - 31) < 1e-8


def main():
    preflight()
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    labels = json.loads((reference.OUT / 'VERIFIED_POSES.json').read_text(encoding='utf8'))
    _, data = prior.load_corpus(device)
    views = reference.Views(data, device)
    control = views.base.bq.eval()
    OUT.mkdir(parents=True, exist_ok=True)
    base_dev, dev = evaluate(views, data, labels, device, data['partitions']['dev'], control)
    chosen_stats = {mode: summarize(rows) for mode, rows in (('predicted_similarity', base_dev),)}
    grid = []
    for mode, values in dev.items():
        for threshold, rows in values.items():
            measured = summarize(rows)
            grid.append({'mode': mode, 'threshold': threshold, **measured})
    picked = max(grid, key=lambda row: (row['clear_correct'], -row['clear_angle_error_over_30'], -row['missing_abs_margin']))
    baseline, comparisons = evaluate(views, data, labels, device, data['partitions']['test'], control)
    report = {'dev_baseline': chosen_stats['predicted_similarity'], 'dev_sweep': grid, 'chosen': picked,
              'heldout_baseline': summarize(baseline), 'heldout_chosen': summarize(comparisons[picked['mode']][picked['threshold']]),
              'heldout_all': {name: {limit: summarize(rows) for limit, rows in thresholds.items()}
                               for name, thresholds in comparisons.items()}}
    (OUT / 'COMPARISON.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    trial.probe.write_csv(OUT / 'HELDOUT.csv', comparisons[picked['mode']][picked['threshold']])
    print(json.dumps({key: report[key] for key in ('chosen', 'heldout_baseline', 'heldout_chosen')}), flush=True)


if __name__ == '__main__':
    main()
