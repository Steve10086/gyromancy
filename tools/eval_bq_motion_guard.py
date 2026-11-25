"""Judge whether local motion is useful before deciding to damp it."""

import json

import numpy as np
import torch

import eval_bq_anchor_guarded_warp as guard


OUT = guard.OUT / 'relative_motion'
verify, trial = guard.verify, guard.TRIAL


def fit(values, device):
    moving = values['movement'] > guard.MIN_MOVEMENT
    x = torch.from_numpy(values['features'][moving]).to(device)
    reliable = values['state'][moving] == verify.anchor.geometry.RELIABLE
    before, after = values['rigid_distance'][moving], values['distance'][moving]
    beneficial = (after <= 1) | ((after <= before - .4) & (after <= np.maximum(2.5, before / 2)))
    y = torch.from_numpy(reliable & beneficial).to(device)
    model = verify.Verifier(x).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=.001, weight_decay=.001)
    for _ in range(verify.EPOCHS):
        for indices in torch.randperm(len(x), device=device).split(verify.BATCH):
            optimizer.zero_grad(set_to_none=True)
            labels = y[indices]
            loss = verify.anchor.accept_loss(model(x[indices]), torch.ones_like(labels), labels)
            loss.backward()
            optimizer.step()
    return model.eval(), {'moving_training_anchors': len(x), 'useful_training_anchors': int(y.sum())}


def load_absolute(device):
    saved = torch.load(verify.OUT / 'VERIFIER.pt', weights_only=True, map_location=device)
    model = verify.Verifier(torch.zeros((2, saved['feature_count']), device=device)).to(device).eval()
    model.load_state_dict(saved['model'])
    with (guard.OUT / 'COMPARISON.json').open(encoding='utf8') as handle:
        threshold = json.load(handle)['threshold']
    return model, threshold


def dev_measures(report):
    regular = report['geometry']['interior']['guarded']
    stress = report['occlusion']['stages']['guarded']
    return {'correct_internal': regular['within_1px'], 'retained_internal': regular['retained_from_original_within_1px'],
            'occluded_move_px': stress['mean_move_px'], 'occluded_moves_over_2px': stress['moves_over_2px']}


def main():
    torch.set_num_threads(1)
    trial.rigid.shared.configure()
    trial.staged.SWEEP.install_cache()
    trial.CAP.base.previous.seed_everything(trial.CAP.SEED)
    device = torch.device('cuda')
    field = trial.staged.load_model(trial.staged.read(guard.CONTROL), device).eval()
    data = trial.post.load_data(trial.post.FIELD_DATA, device)
    labels = verify.anchor.Labels(data, device)
    train = [i for name in data['split']['train'] for i in data['groups'][name]]
    dev = trial.post.subset(data, data['split']['val'], 16, trial.post.SEED + 9)
    excluded = set(dev)
    test = [i for name in data['split']['val'] for i in data['groups'][name] if i not in excluded]
    measured = verify.collect(data, labels, train, field, device)
    verifier, counts = fit(measured, device)
    absolute, baseline_threshold = load_absolute(device)
    old_dev = dev_measures(guard.heldout(field, absolute, data, labels, dev, baseline_threshold, device))
    candidates = []
    for threshold in (.35, .45, .55, .65, .75, .85, .95):
        stats = dev_measures(guard.heldout(field, verifier, data, labels, dev, threshold, device))
        candidates.append({'threshold': threshold, **stats})
    eligible = [row for row in candidates if row['occluded_move_px'] <= old_dev['occluded_move_px']
                and row['occluded_moves_over_2px'] <= old_dev['occluded_moves_over_2px']]
    if eligible:
        selected = max(eligible, key=lambda row: (row['correct_internal'], row['retained_internal'], -row['occluded_move_px']))
    else:
        selected = min(candidates, key=lambda row: (row['occluded_moves_over_2px'], row['occluded_move_px']))
    threshold = selected['threshold']
    print(json.dumps({'training': counts, 'absolute_dev': old_dev, 'selected_relative_dev': selected}), flush=True)
    report = {'training': counts, 'absolute_dev': old_dev, 'relative_dev_candidates': candidates, 'selected': selected,
              'matched_absolute_dev_occlusion': bool(eligible),
              'heldout': guard.heldout(field, verifier, data, labels, test, threshold, device)}
    report['game'], images = guard.replay(field, verifier, threshold, device)
    OUT.mkdir(parents=True, exist_ok=True)
    trial.fp_audit.preview(report['game'], images, labels=('Input', 'Rigid', 'Original', 'Uniform', 'Motion guard', 'Template'),
                           output=OUT / 'GAME_MOTION_GUARD_OVERLAY.png')
    torch.save({'model': verifier.state_dict(), 'threshold': threshold}, OUT / 'MOTION_VERIFIER.pt')
    path = OUT / 'COMPARISON.json'
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    report['frozen_main_ranking'] = trial.standard.ranking(
        {'relative_motion': field}, device,
        make_aligner=lambda name, model, where: guard.GuardedWarp(model, verifier, threshold, 'guarded').to(where).eval(), out=OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
