#!/usr/bin/env python3
"""Pre-registered comparison of synchronized pretraining arms (A vs S100 vs S200).

Every evaluation function is the project's own, applied to identical cases:

1. posttrain_heldout  (PRIMARY) - post.field_evaluate on the round11 posttrain
   validation cases, excluding the posttrain selection subset; exactly the
   indices used by topo_bq_sync_pretrain_compare.py.
2. controlled_project (PRIMARY, mechanism) - the controlled protocol of
   topo_bq_template_structure_analysis.py (6 angles x 4 resolutions x 2 widths,
   correct 1 px template, no length/jitter perturbation) on the 73 project
   templates; mean field-angle error reported per input angle, as
   edge (7.5, 82.5) vs mid (37.5, 52.5).
3. sync_holdout_A (non-regression) - quad.evaluate on arm A's validation
   corpus minus its selection subset (same indices as the original compare),
   split into the branch subset (b*, bA*: identical structures in every arm)
   and the graph subset (s*, sA*: replaced in S200).

Arms whose BEST.pt is missing are skipped and reported as such.
"""
import json
from collections import defaultdict

import numpy as np
import torch

import topo_bq_fast_raster as raster
import topo_bq_quadrant_posttrain as post
import topo_bq_sync_pretrain as sync
import topo_bq_template_structure_analysis as structure
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec
from topo_pm45_aspect_preserved import resize32_aspect
from topo_vector_template import template_to_structure

ROUND = post.ROOT / 'build/topo_vector_calibration_round11'
OUT = ROUND / 'bq_sync_pretrain_symbolic_comparison'
CHECKPOINTS = {
    'original_pretrain': post.FIELD_INIT,
    'A_synchronized': ROUND / 'bq_sync_pretrain_4x4/BEST.pt',
    'S100': ROUND / 'bq_sync_pretrain_4x4_symbolic_S100/BEST.pt',
    'S200': ROUND / 'bq_sync_pretrain_4x4_symbolic_S200/BEST.pt',
}
EDGE = (7.5, 82.5)
MID = (37.5, 52.5)


def load_model(path, device):
    model = rec.ReconstructionField().to(device)
    model.load_state_dict(torch.load(path, map_location='cpu', weights_only=False)['model'], strict=True)
    model.eval()
    return model


def controlled_samples():
    project = json.loads((post.ROOT / 'build/topo_vector_calibration_round7/corpus_train/templates.json')
                         .read_text(encoding='utf8'))
    samples = defaultdict(list)
    for name, entry in sorted(project.items()):
        paths = template_to_structure(entry['template']).paths
        image, _ = raster.render(paths, 0, 32, 1.0)
        target = resize32_aspect(rec.base.native_square((image < 128).astype(np.uint8)))
        structure.add_case(samples, 'project', name, paths, target)
    return samples


def controlled_evaluate(model, samples, device):
    rows = []
    with torch.inference_mode():
        for _, whole in sorted(samples.items()):
            for start in range(0, len(whole), 128):
                chunk = whole[start:start + 128]
                q = torch.from_numpy(np.stack([r['q'] for r in chunk])[:, None]).to(device).float()
                t = torch.from_numpy(np.stack([r['target'] for r in chunk])[:, None]).to(device).float()
                out, p = model(q, t)
                dice = rec.reconstruction_scores(out, t)[0].cpu().numpy()
                grid = rec.field.field_points(p, rec.base.unit_grid(32, 32, len(chunk), device))
                v, _ = quad.field_orientation(grid)
                angles = torch.rad2deg(torch.atan2(v[:, 1], v[:, 0])).cpu().numpy()
                for i, r in enumerate(chunk):
                    rows.append({'id': r['id'], 'angle': r['angle'], 'dice': float(dice[i]),
                                 'error': abs((float(angles[i]) - r['angle'] + 180) % 360 - 180)})
    by_angle = {str(a): float(np.mean([r['error'] for r in rows if r['angle'] == a])) for a in structure.ANGLES}
    per_template = defaultdict(list)
    for r in rows:
        if r['angle'] in EDGE:
            per_template[r['id']].append(r['error'])
    return {'per_template_edge': {k: float(np.mean(v)) for k, v in sorted(per_template.items())},
            'cases': len(rows), 'dice': float(np.mean([r['dice'] for r in rows])),
            'angle_error_all': float(np.mean([r['error'] for r in rows])),
            'angle_error_edge': float(np.mean([r['error'] for r in rows if r['angle'] in EDGE])),
            'angle_error_mid': float(np.mean([r['error'] for r in rows if r['angle'] in MID])),
            'angle_error_by_input_angle': by_angle}


def main():
    torch.set_num_threads(1)
    device = torch.device('cuda')
    OUT.mkdir(parents=True, exist_ok=True)
    postdata = post.load_data(post.FIELD_DATA, device)
    postselection = set(post.subset(postdata, postdata['split']['val'], 16, post.SEED + 9))
    postidx = [i for n in postdata['split']['val'] for i in postdata['groups'][n] if i not in postselection]
    synced = sync.load_data(device)  # arm A corpus (module default, unchanged)
    rng = np.random.default_rng(sync.SEED)
    selection = {int(i) for n in sorted(synced['split']['val'])
                 for i in rng.choice(synced['groups'][n], 4, replace=False)}
    holdout = [i for n in synced['split']['val'] for i in synced['groups'][n] if i not in selection]
    subsets = {'all': holdout,
               'branch_common': [i for i in holdout if synced['rows'][i]['structure'].startswith('b')],
               'graph_replaced': [i for i in holdout if synced['rows'][i]['structure'].startswith('s')]}
    samples = controlled_samples()
    report = {'skipped': []}
    for name, path in CHECKPOINTS.items():
        if not path.exists():
            report['skipped'].append(name)
            continue
        model = load_model(path, device)
        entry = {'checkpoint': str(path),
                 'posttrain_heldout': post.field_evaluate(model, postdata, postidx, device),
                 'controlled_project': controlled_evaluate(model, samples, device), 'sync_holdout_A': {}}
        for label, indices in subsets.items():
            out = quad.evaluate(model, synced, indices, device, OUT / f'{name}_sync_holdout_{label}.csv')
            entry['sync_holdout_A'][label] = {'cases': out['all']['count'],
                                              'soft_dice_mean': out['all']['soft_dice_mean'],
                                              'angle_mae_deg': out['final_field_angle']['all']['mae_deg']}
        report[name] = entry
        print(json.dumps({'model': name, 'posttrain_heldout': entry['posttrain_heldout'],
                          'controlled_edge': entry['controlled_project']['angle_error_edge'],
                          'controlled_mid': entry['controlled_project']['angle_error_mid'],
                          'branch_common_dice': entry['sync_holdout_A']['branch_common']['soft_dice_mean']}),
              flush=True)
    # Template-level paired bootstrap of the edge-angle error difference vs arm A
    # (positive = arm better than A).  10,000 resamples, fixed seed.
    if 'A_synchronized' in report:
        base = report['A_synchronized']['controlled_project']['per_template_edge']
        names = sorted(base)
        boot = np.random.default_rng(20261117).integers(0, len(names), size=(10000, len(names)))
        report['paired_edge_bootstrap_vs_A'] = {}
        for arm in ('S100', 'S200'):
            if arm not in report:
                continue
            other = report[arm]['controlled_project']['per_template_edge']
            diff = np.array([base[n] - other[n] for n in names])
            means = diff[boot].mean(1)
            report['paired_edge_bootstrap_vs_A'][arm] = {
                'mean_improvement_deg': float(diff.mean()),
                'ci95': [float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))],
                'templates_improved': int((diff > 0).sum()), 'templates': len(names)}
        print(json.dumps({'paired_edge_bootstrap_vs_A': report['paired_edge_bootstrap_vs_A']}), flush=True)
    (OUT / 'COMPARISON.json').write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
