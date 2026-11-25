"""Train on the junction mistakes made by the matched pixel-only baseline."""

import csv
from functools import partial
import json

import numpy as np
import torch
import torch.nn.functional as F

import train_bq_posttrain_junction_refiner as trial


OUT = trial.OUT.parent / 'bq_posttrain_wrong_junction_150'
ARM = 'targeted'
POSITIVE_LIMIT_PX = 2.
WRONG_RADIUS_PX = 1.5
MIN_SEPARATION_PX = 2.
MARGIN_PX = .5
WEIGHT = .25


def junctions(types):
    return (types == trial.geometry.CONTACT) | (types == trial.geometry.CROSSING)


def mine(predictions, truth, types, side):
    """Save the mistaken target index, or -1 when a reference point is eligible for no correction."""
    pred_dist = torch.cdist(predictions, truth) * (side / 2)
    separation = torch.cdist(truth, truth) * (side / 2)
    valid = junctions(types)
    candidates = (separation >= MIN_SEPARATION_PX) & valid[..., None] & valid[:, None]
    distance, which = pred_dist.masked_fill(~candidates, torch.inf).min(-1)
    precise = (predictions - truth).norm(dim=-1) * (side / 2)
    mistakes = (precise > POSITIVE_LIMIT_PX) & (distance <= WRONG_RADIUS_PX)
    return torch.where(mistakes, which, -1)


def wrong_loss(mapped, truth, mistakes, side):
    negative = truth.gather(1, mistakes.clamp_min(0)[..., None].expand_as(truth))
    unit = side / 2
    positive_distance = (mapped - truth).norm(dim=-1) * unit
    negative_distance = (mapped - negative).norm(dim=-1) * unit
    positive = F.smooth_l1_loss(positive_distance, torch.zeros_like(positive_distance), beta=1., reduction='none')
    gap = F.relu(positive_distance - negative_distance + MARGIN_PX)
    active = mistakes >= 0
    return WEIGHT * (((positive + gap) * active).sum() / active.sum().clamp_min(1))


@torch.inference_mode()
def mine_training(model, data, labels, device):
    model.eval()
    indices = [i for name in data['split']['train'] for i in data['groups'][name]]
    result = torch.full_like(labels.types, -1, dtype=torch.long)
    for side, chunk in trial.post.batching.split_batches(data, trial.items_for(data, indices)):
        query, _, template, _ = trial.rec.make_batch(data, chunk, device)
        target, truth, types, *_ = labels.batch(chunk)
        _, grid, *_ = model(query, template)
        predicted = trial.edge.sample(grid, target[:, None])[:, 0]
        idx = torch.tensor([i for i, _ in chunk], device=device)
        result[idx] = mine(predicted, truth, types, side)
    active = result >= 0
    counts = {'training_cases': len(indices), 'mined_cases': int(active.any(1).sum()),
              'mined_junctions': int(active.sum()), 'mined_crossings': int((active & (labels.types == trial.geometry.CROSSING)).sum())}
    if not counts['mined_junctions']:
        raise ValueError('pixel baseline yielded no wrong junction candidates')
    return result, counts


def penalty(grid, items, side, labels, mined):
    target, truth, *_ = labels.batch(items)
    idx = torch.tensor([i for i, _ in items], device=grid.device)
    mapped = trial.edge.sample(grid, target[:, None])[:, 0]
    return wrong_loss(mapped, truth, mined[idx], side)


def step(model, data, items, opt, scaler, device, labels, arm, index, *, mined):
    objective = partial(trial.rigid.losses, field_penalty=partial(penalty, labels=labels, mined=mined))
    return trial.quad.do_step(model, data, items, opt, scaler, device, loss_fn=objective)


def preflight(device):
    target = torch.tensor([[[0., 0.], [4., 0.], [1.5, 0.], [2., 0.]]], device=device)
    types = torch.tensor([[trial.geometry.CROSSING, trial.geometry.CROSSING, trial.geometry.SPAN, 0]], device=device)
    swapped = target[:, [1, 0, 2, 3]]
    selected = mine(swapped, target, types, 2)
    torch.testing.assert_close(selected, torch.tensor([[1, 0, -1, -1]], device=device))
    assert (mine(target, target, types, 2) == -1).all()
    missed = swapped + swapped.new_tensor((0., 2.))
    assert wrong_loss(missed, target, selected, 2) > 0
    assert wrong_loss(swapped, target, selected, 2) > wrong_loss(target, target, selected, 2)


def outcomes(csv_path):
    with csv_path.open(encoding='utf8', newline='') as stream:
        rows = list(csv.DictReader(stream))
    result = {}
    for key, minimum in (('junctions', trial.geometry.CONTACT), ('crossings', trial.geometry.CROSSING)):
        group = [row for row in rows if minimum <= int(row['kind']) <= trial.geometry.CROSSING]
        error_before = np.array([float(row['pixel_px']) for row in group])
        error_after = np.array([float(row[f'{ARM}_px']) for row in group])
        wrong_before = np.array([float(row['pixel_wrong']) > 0 for row in group])
        wrong_after = np.array([float(row[f'{ARM}_wrong']) > 0 for row in group])
        result[key] = {'points': len(group), 'wrong_before': int(wrong_before.sum()), 'wrong_after': int(wrong_after.sum()),
                       'became_correct_within_1px_from_wrong': int((wrong_before & (error_after <= 1)).sum()),
                       'still_wrong': int((wrong_before & wrong_after).sum()), 'new_wrong': int((~wrong_before & wrong_after).sum()),
                       'within_1px_before': int((error_before <= 1).sum()), 'within_1px_after': int((error_after <= 1).sum())}
    return result


def main():
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    device = torch.device('cuda')
    preflight(device)
    data = trial.post.load_data(trial.post.FIELD_DATA, device)
    labels = trial.Labels(data, device)
    pixel_path = trial.OUT / 'pixel.pt'
    pixel = trial.staged.load_model(trial.staged.read(pixel_path), device)
    mined, counts = mine_training(pixel, data, labels, device)
    print(json.dumps({'mining': counts}), flush=True)
    selection = trial.post.subset(data, data['split']['val'], 16, trial.post.SEED + 9)
    excluded = set(selection)
    heldout = [i for name in data['split']['val'] for i in data['groups'][name] if i not in excluded]
    OUT.mkdir(parents=True, exist_ok=True)
    protocol = {'mining_checkpoint': str(pixel_path), 'positive_limit_px': POSITIVE_LIMIT_PX,
                'wrong_radius_px': WRONG_RADIUS_PX, 'min_separation_px': MIN_SEPARATION_PX,
                'margin_px': MARGIN_PX, 'targeted_weight': WEIGHT, 'raster_weight': 1.}
    model, history = trial.train(data, labels, selection, device, ARM, directory=OUT, protocol=protocol,
                                 step_fn=partial(step, mined=mined))
    models = {'initial': trial.new_model(device), 'pixel': pixel,
              'junction': trial.staged.load_model(trial.staged.read(trial.OUT / 'junction.pt'), device), ARM: model}
    csv_path = OUT / 'HELDOUT_JUNCTIONS.csv'
    report = {'mining': counts, 'protocol': protocol, 'history': history,
              'heldout': trial.evaluate(models, data, labels, heldout, device, csv_path=csv_path),
              'wrong_junction_outcomes': outcomes(csv_path)}
    with torch.inference_mode():
        game, images = trial.fp_eval.from_game(models, device)
        trial.fp_audit.preview(game, images, labels=('Input', 'Starting model', 'Pixels', 'All junctions', 'Wrong junctions', 'Template'),
                               output=OUT / 'GAME_WRONG_JUNCTION_OVERLAY.png')
    report['game'] = game
    path = OUT / 'COMPARISON.json'
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'wrong_junction_outcomes': report['wrong_junction_outcomes']}), flush=True)
    report['frozen_main_ranking'] = trial.standard.ranking({ARM: model}, device,
                                                          make_aligner=trial.fp_eval.make_aligner, out=OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
