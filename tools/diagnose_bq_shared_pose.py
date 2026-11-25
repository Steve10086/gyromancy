"""Separate errors in shared pose estimation from errors reading internal strokes."""

import csv
import json

import numpy as np
import torch
import torch.nn.functional as F

import train_bq_partial_tokens as partial


OUT = partial.prior.OUT.parent / 'bq_shared_pose_diagnostic'
prior, trial, rec = partial.prior, partial.TRIAL, partial.rec
corpus = prior.corpus
generator = corpus.raster
ARM_PATH = prior.OUT / 'hard_forced.pt'
CONDITIONS = ('predicted_liquid', 'predicted_similarity', 'oracle_similarity', 'oracle_affine')


def fit_pose(template_rim, input_rim):
    t = template_rim - template_rim.mean(0)
    q = input_rim - input_rim.mean(0)
    a = (t * q).sum() / (t * t).sum()
    b = (t[:, 0] @ q[:, 1] - t[:, 1] @ q[:, 0]) / (t * t).sum()
    rotation = np.array([[a, -b], [b, a]])
    center = input_rim.mean(0) - rotation @ template_rim.mean(0)
    design = np.column_stack((template_rim, np.ones(len(template_rim))))
    affine, *_ = np.linalg.lstsq(design, input_rim, rcond=None)
    return [a, b, *center], affine.T


def remap_ground_truth():
    with (corpus.CORPUS / 'manifest.tsv').open(encoding='utf8', newline='') as file:
        manifest = {row['image_path']: row for row in csv.DictReader(file, delimiter='\t')}
    records = {}
    for partition, count in corpus.FAMILIES.items():
        for index in range(count):
            family = f'{partition}_{index:03d}'
            common, canonical, views, _ = corpus.family_geometry(partition, index)
            fitted, _ = generator.full_raster(common, 0, 32, 1.)
            reference = generator.template_frame(fitted, canonical[0][-1])[0][:-1]
            for res, view, theta, width, (images, _), paths in views:
                target = f'{family}_{res}_{view}'
                fitted, _ = generator.full_raster(paths, theta, res, width)
                query = generator.query_frame(fitted, images[-1])[0][:-1]
                sim, affine = fit_pose(reference, query)
                for key, bitmap in zip(('a', 'b', 'missing'), images):
                    case = f'cases/{target}_{key}.png'
                    if float(manifest[case]['angle']) != theta or not np.array_equal(
                        generator.SOURCE.crop_foreground(bitmap), generator.mask(corpus.CORPUS / case)
                    ):
                        raise ValueError(f'geometry replay diverged at {case}')
                records[target] = {'similarity': list(map(float, sim)), 'affine': affine.tolist()}
    return records


def similarity_grid(parameters, coords):
    a, b, x, y = parameters.unbind(-1)
    u, v = coords.unbind(-1)
    return torch.stack((a[:, None, None] * u - b[:, None, None] * v + x[:, None, None],
                        b[:, None, None] * u + a[:, None, None] * v + y[:, None, None]), dim=-1)


class Views:
    def __init__(self, data, device):
        self.base = prior.checkpoint_model(device).eval().requires_grad_(False)
        self.pose = partial.PoseWarp(self.base.aligner.refiner).to(device).eval()
        self.base.aligner.cache_templates(data['target_masks'])
        self.pose.cache_templates(data['target_masks'])
        self.data = data
        self.device = device

    @torch.no_grad()
    def evaluate(self, batch, labels):
        q = prior.images(self.data, batch, self.device)
        ids = torch.tensor([[self.data['templates_by_family'][self.data['rows'][i]['family'], 'common']] for i, _ in batch],
                           device=self.device)
        liquid, _ = self.base.aligner.align(q, self.base.aligner.query_tokens(q), ids)
        self.pose.align(q, self.pose.query_tokens(q), ids)
        estimated = self.pose.poses[:, 0]
        known = [labels[self.data['rows'][i]['source_case']] for i, _ in batch]
        oracle = torch.tensor([p['similarity'] for p in known], device=self.device)
        affine = torch.tensor([p['affine'] for p in known], device=self.device)
        coords = rec.base.unit_grid(32, 32, len(q), self.device)
        affine_grid = coords @ affine[:, None, :2, :2].transpose(-2, -1) + affine[:, None, None, :2, 2]
        frames = {'predicted_liquid': liquid, 'predicted_similarity': F.grid_sample(q, similarity_grid(estimated, coords), align_corners=False),
                  'oracle_similarity': F.grid_sample(q, similarity_grid(oracle, coords), align_corners=False),
                  'oracle_affine': F.grid_sample(q, affine_grid, align_corners=False)}
        delta = torch.atan2(estimated[:, 1], estimated[:, 0]) - torch.atan2(oracle[:, 1], oracle[:, 0])
        return frames, delta.sin().atan2(delta.cos()).rad2deg().abs()


def baseline_pixel(query, templates):
    pair = templates.reshape(len(query), 2, 1024)
    distinct = (pair - pair.flip(1)).relu()
    signal = F.max_pool2d(query, 3, 1, 1).flatten(1)
    return (signal[:, None] * distinct).sum(-1) / distinct.sum(-1).clamp_min(1e-6)


def score_pairs(model, frames, templates):
    q = [level.repeat_interleave(2, 0) for level in model.encode(frames, None)]
    t = model.encode(templates, None)
    return model.score_maps(q, None, t, None).reshape(-1, 2)


def add_rows(rows, batch, data, estimate):
    for (i, _), (a, b) in zip(batch, estimate.cpu().tolist()):
        old = data['rows'][i]
        rows.append({**{key: old[key] for key in ('variant', 'resolution', 'source_case', 'family')}, 'logit_a': a, 'logit_b': b})


@torch.inference_mode()
def evaluate(views, data, labels, device, split):
    old = views.base.bq
    hard = prior.checkpoint_model(device).bq.eval()
    payload = trial.staged.read(ARM_PATH)['model']
    hard.load_state_dict({k.removeprefix('bq.'): v for k, v in payload.items() if k.startswith('bq.')})
    batch = [(i, [data['templates_by_family'][data['rows'][i]['family'], kind] for kind in ('a', 'b')])
             for i in data['partitions'][split]]
    results = {key: {name: [] for name in ('original', 'hard_negatives', 'exclusive_ink')} for key in CONDITIONS}
    angles = []
    for part in prior.post.frozen.grouped_batches(data, batch, prior.MICROBATCH):
        frames, error = views.evaluate(part, labels)
        templates = data['target_masks'][torch.tensor([k for _, ids in part for k in ids], device=device)]
        angles.extend(error.cpu().tolist())
        for pose, frame in frames.items():
            add_rows(results[pose]['original'], part, data, score_pairs(old, frame, templates))
            add_rows(results[pose]['hard_negatives'], part, data, score_pairs(hard, frame, templates))
            add_rows(results[pose]['exclusive_ink'], part, data, baseline_pixel(frame, templates))
    summary = {}
    for name, arms in results.items():
        summary[name] = {}
        for model, rows in arms.items():
            summary[name][model] = {**prior.summarize(rows), 'by_resolution': {
                str(side): prior.summarize([row for row in rows if int(row['resolution']) == side]) for side in corpus.RESOLUTIONS}}
            trial.probe.write_csv(OUT / f'{split}_{name}_{model}.csv', rows)
    return {'comparisons': summary, 'coarse_angle_error': {'mean': float(np.mean(angles)),
              'median': float(np.median(angles)), 'over_30deg': sum(error > 30 for error in angles), 'cases': len(angles)}}


def main():
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / 'VERIFIED_POSES.json'
    labels = remap_ground_truth()
    path.write_text(json.dumps(labels), encoding='utf8')
    _, data = prior.load_corpus(device)
    views = Views(data, device)
    report = {'pose_evidence': 'corresponding outer vertices only, all derivatives verified against stored raster',
              'verified_source_views': len(labels), 'test': evaluate(views, data, labels, device, 'test')}
    (OUT / 'COMPARISON.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'results': {name: {model: (stats['clear_correct'], stats['clear_cases']) for model, stats in arms.items()}
                                  for name, arms in report['test']['comparisons'].items()},
                      'coarse_angle_error': report['test']['coarse_angle_error']}), flush=True)


if __name__ == '__main__':
    main()
