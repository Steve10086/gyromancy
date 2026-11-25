"""Align labeled edges before adding raster losses, with a matched edge-only continuation."""

import argparse
from functools import partial
import json
from unittest.mock import patch

import numpy as np
import torch

import audit_bq_warp_false_positives as audit_fp
import eval_bq_edge_refiner as evaluation
import eval_bq_fp_refiner as fp_eval
import eval_bq_velocity_field as standard
import probe_bq_velocity_field as probe
import topo_bq_tran_quadrant_equal_data as quad
import train_bq_edge_refiner as edge
import train_bq_fp_refiner as fp
import train_bq_rigid_local_refiner as rigid


OUT = edge.OUT.parent / 'bq_s200_staged_edge_refiner_150'
EDGE_WEIGHT = edge.WEIGHTS['edges']
RASTER_WEIGHTS = {'staged': .35, 'staged_full': 1.}
EARLIEST_SWITCH = 75
LATEST_SWITCH = 100
RASTER_RAMP = 25
GATE_KEYS = ('corresponding_point_px', 'wrong_edge_points_pct')
SWEEP = rigid.prior.sweep
CAP = SWEEP.cap


def read(path):
    return torch.load(path, map_location='cpu', weights_only=False)


def optimizer(model):
    return torch.optim.AdamW(model.parameters(), lr=fp.rate(0), weight_decay=CAP.base.previous.BQ_WD)


def step(model, data, items, opt, scaler, device, labels, raster_weight, field_penalty=None):
    penalty = partial(labels.penalty, weight=EDGE_WEIGHT) if field_penalty is None else field_penalty
    objective = partial(rigid.losses, field_penalty=penalty, raster_weight=raster_weight)
    return quad.do_step(model, data, items, opt, scaler, device, loss_fn=objective)


def preflight(data, labels, device):
    model = fp.build(128).to(device)
    opt = optimizer(model)
    items = quad.sample_queries(data, quad.build_buckets(data), 1150)
    start = model.readout[-1].weight.detach().clone()
    with patch.object(rigid.rec, 'reconstruction_scores', side_effect=AssertionError('Dice active in edge stage')), \
         patch.object(rigid.probe, 'distance', side_effect=AssertionError('raster distance active in edge stage')):
        stats = step(model, data, items, opt, torch.amp.GradScaler('cuda'), device, labels, 0.)
    assert stats['dice_loss'] == 0 and not torch.equal(start, model.readout[-1].weight.detach())
    assert all(parameter.grad is None for module in (model.coarse, model.angle_head) for parameter in module.parameters())
    print(json.dumps({'preflight': 'edge gradient updates local field with Dice and raster distance disabled',
                      'batch': stats['cases'], 'gradient_norm': stats['gradient_norm']}), flush=True)


@torch.inference_mode()
def measure(model, data, labels, selection, device):
    model.eval()
    strokes, _ = evaluation.evaluate_strokes({'initial': model}, data, labels, selection, device)
    return evaluation.summarize(strokes, ('initial',))['initial']


def train(model, data, audit, labels, selection, benchmark, device, name, start=None, *, directory=OUT,
          field_penalty=None, raster_peak=None, protocol=None):
    model = model.to(device)
    path = directory / f'{name}.pt'
    opt, scaler = optimizer(model), torch.amp.GradScaler('cuda')
    peak = RASTER_WEIGHTS.get(name, 0.) if raster_peak is None else raster_peak
    config = {'name': name, 'manifest_sha256': audit['manifest_sha256'], 'edge_weight': EDGE_WEIGHT,
              'raster_peak': peak, 'raster_ramp_steps': RASTER_RAMP,
              'start_step': start['step'] if start else 0, 'max_steps': fp.STEPS, 'sample_offset': 1150,
              'source_checkpoint': str(fp.START), 'gate': benchmark}
    config.update(protocol or {})
    state = read(path) if path.exists() else start
    history = []
    current = 0
    if state:
        if path.exists() and state['config'] != config:
            raise ValueError(f'checkpoint protocol changed: {path}')
        CAP.restore(state, model, opt, scaler)
        current = state['step']
        if path.exists():
            history = state['history']
    buckets = quad.build_buckets(data)
    gate = name == 'edge_stage'
    stop = LATEST_SWITCH if gate else fp.STEPS
    if gate and history and history[-1]['gate_passed']:
        return state
    while current <= stop:
        if current % 25 == 0 and (not history or history[-1]['step'] != current):
            result = measure(model, data, labels, selection, device)
            passed = gate and current >= EARLIEST_SWITCH and all(result[key] <= benchmark[key] for key in GATE_KEYS)
            log = {'step': current, 'gate_passed': passed, **result}
            history.append(log)
            CAP.save(path, model, opt, scaler, current, history, None, current, config)
            print(json.dumps({'arm': name, **log}), flush=True)
            if passed:
                break
        if current == stop:
            break
        raster = config['raster_peak'] * min(1., (current - config['start_step'] + 1) / RASTER_RAMP)
        for group in opt.param_groups:
            group['lr'] = fp.rate(current)
        step(model, data, quad.sample_queries(data, buckets, current + config['sample_offset']), opt, scaler,
             device, labels, raster, field_penalty)
        current += 1
    return read(path)


def evaluate(models, data, labels, device, *, directory=OUT, titles=None, overlay='GAME_STAGED_EDGE_OVERLAY.png'):
    for model in models.values():
        model.eval()
    selected = evaluation.indices(data, CAP.SEED)
    with torch.inference_mode():
        strokes, _ = evaluation.evaluate_strokes(models, data, labels, selected, device)
        raster = fp_eval.heldout(models, device)
        game, pictures = fp_eval.from_game(models, device)
        title = {'initial': 'Original', 'control': 'Raster control', 'early_pixels': 'Early pixels',
                 'edge_stage': 'Before pixels', 'edge_only': 'Edge only', 'staged': 'Late pixels (0.35)',
                 'staged_full': 'Late pixels (1.0)'}
        title.update(titles or {})
        audit_fp.preview(game, pictures, labels=('Input', *(title[name] for name in models), 'Template'),
                         output=directory / overlay)
    short = [row for row in strokes if row['relative_length'] <= .70 and row['native_length_px'] < 3]
    probe.write_csv(directory / 'S200_HELDOUT_STROKES.csv', strokes)
    return {'s200_heldout_cases': len(selected), 'all_edges': evaluation.summarize(strokes, models),
            'short_edges': evaluation.summarize(short, models), 'postrule_raster': fp_eval.result_summary(raster, stages=tuple(models)),
            'game': game}


def load_model(state, device):
    model = fp.build(128).to(device)
    model.load_state_dict(state['model'], strict=True)
    return model


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    torch.set_num_threads(1)
    rigid.shared.configure()
    SWEEP.install_cache()
    device = torch.device('cuda')
    data, audit = CAP.load_s200(device)
    labels = edge.EdgeLabels(data, audit, device)
    if args.preflight:
        preflight(data, labels, device)
        return
    OUT.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(CAP.SEED)
    selection = [int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name], 4, replace=False)]
    models = {'initial': fp.build(128).to(device), 'control': load_model(read(fp.OUT / 'control' / 'LAST.pt'), device),
              'early_pixels': load_model(read(edge.OUT / 'edges' / 'LAST.pt'), device)}
    measured = measure(models['early_pixels'], data, labels, selection, device)
    benchmark = {key: measured[key] for key in GATE_KEYS}
    print(json.dumps({'gate_on_320_s200_examples': benchmark}), flush=True)
    CAP.base.previous.seed_everything(CAP.SEED)
    model = fp.build(128)
    first = train(model, data, audit, labels, selection, benchmark, device, 'edge_stage')
    models['edge_stage'] = load_model(first, device)
    arms = ['edge_only']
    if first['history'][-1]['gate_passed']:
        arms.extend(RASTER_WEIGHTS)
    phases = {'edge_stage': first['history']}
    for name in arms:
        state = train(model, data, audit, labels, selection, benchmark, device, name, start=first)
        models[name] = load_model(state, device)
        phases[name] = state['history']
    report = {'gate': benchmark, 'transition_step': first['step'] if 'staged' in arms else None,
              'history': phases, **evaluate(models, data, labels, device)}
    path = OUT / 'COMPARISON.json'
    path.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps({'heldout_edges': report['all_edges']}), flush=True)
    report['frozen_main_ranking'] = standard.ranking({name: models[name] for name in ('edge_stage', *arms)}, device,
                                                    make_aligner=fp_eval.make_aligner, out=OUT)
    path.write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
