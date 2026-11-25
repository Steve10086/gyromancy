#!/usr/bin/env python3
"""Train the replacement scorer on S200 only and replay the pretraining BQ baseline."""

import json
import time

import numpy as np
import torch
from torch.nn import functional as F

import topo_bq_quadrant_pixel_overlap as old
import topo_bq_s200_capacity as s200
import topo_bq_tran_rank_batch256 as protocol
import train_bq_partial_tokens as partial
import train_bq_template_main as main


OUT = s200.ROOT / 'bq_template_main_s200_pretrain_400'
STEPS = 400
MICROBATCH = 24
SEED = s200.SEED
FIELD = s200.SOURCE / 'BEST.pt'
HISTORICAL = old.OUT / 'MODEL.pt'


class SharedPose(old.PixelOverlapWarp):
    def finish_views(self, q, ids, params, warped, targets, selected):
        # Fit the same selected grid used by the old scorer. The replacement
        # uses its global similarity to project templates into the raw query.
        unit = s200.base.unit_grid(8, 8, 1, q.device)
        rotations = torch.stack([torch.rot90(unit, -k, (1, 2))[0] for k in range(4)])
        chosen = torch.arange(len(selected), device=q.device) * 4 + selected
        field = s200.rec.field.field_points(params[chosen], rotations[selected])
        self.poses = partial.similarity_projection(unit, field).reshape(*ids.shape, 4)
        return super().finish_views(q, ids, params, warped, targets, selected)


def pretrain_models(device):
    selector = SharedPose().to(device).eval()
    state = torch.load(FIELD, map_location='cpu', weights_only=True)['model']
    selector.field.load_state_dict(state, strict=True)
    # A fresh scoring backbone. This path never opens a posttraining checkpoint.
    bq = old.PixelOverlapMatcher().bq
    replacement = main.Matcher(bq, initialize_from_same_outline=False).to(device)
    prior = old.PixelOverlapMatcher().bq.to(device).eval()
    learned = torch.load(HISTORICAL, map_location='cpu', weights_only=True)['model']
    prior.load_state_dict({key[3:]: tensor for key, tensor in learned.items() if key.startswith('bq.')}, strict=True)
    return selector, replacement, prior


def batch_queries(data, items, device):
    return torch.cat([s200.base.get_query(data, i, device) for i, _ in items])


def train_step(model, selector, data, items, optimizer, device):
    model.train()
    optimizer.zero_grad(set_to_none=True)
    total = 0.
    for part in main.post.frozen.grouped_batches(data, items, MICROBATCH):
        query = batch_queries(data, part, device)
        ids = torch.tensor([targets for _, targets in part], device=device)
        selector.align(query, selector.query_tokens(query), ids)
        templates = main.transfer.project(data['target_masks'][ids], selector.poses, query.shape[-1])
        with torch.autocast(device_type='cuda', dtype=torch.bfloat16):
            logits, _ = model(query, templates)
        truth = torch.zeros(len(query), dtype=torch.long, device=device)
        labels = F.one_hot(truth, num_classes=ids.shape[1]).float()
        loss = main.prior.objective(logits, labels)
        if not torch.isfinite(loss):
            raise ValueError('Non-finite S200 pretraining loss')
        weight = len(query) / len(items)
        (loss * weight).backward()
        total += float(loss.detach()) * weight
    torch.nn.utils.clip_grad_norm_(model.parameters(), s200.base.previous.BQ_CLIP, error_if_nonfinite=True)
    optimizer.step()
    return total


@torch.inference_mode()
def evaluation(replacement, selector, prior, data, indices, device, label=None):
    replacement.eval()
    ids = torch.tensor([data['name_index'][name] for name in data['split']['val']], device=device)
    index_by_id = {value: pos for pos, value in enumerate(ids.tolist())}
    pairs = [(i, [data['name_index'][data['rows'][i]['structure']]]) for i in indices]
    methods = ['new_main', 'geometry'] + (['previous_bq'] if prior is not None else [])
    if prior is not None:
        template_maps = main.distill.template_maps(prior, data['target_masks'])
    output = []
    for part in main.post.frozen.grouped_batches(data, pairs, 8 if prior is not None else 12):
        query = batch_queries(data, part, device)
        qt = selector.query_tokens(query)
        poses, comparison = [], []
        for chunk in ids.split(14 if prior is not None else 20):
            bank = chunk[None].expand(len(query), -1)
            warped, _ = selector.align(query, qt, bank)
            poses.append(selector.poses)
            if prior is not None:
                comparison.append(main.transfer.pair.score(prior, warped, template_maps, bank))
        poses = torch.cat(poses, 1)
        masks = data['target_masks'][ids][None].expand(len(query), -1, -1, -1, -1)
        templates = main.transfer.project(masks, poses, query.shape[-1])
        logits, geometry = replacement(query, templates)
        scores = {'new_main': logits, 'geometry': geometry}
        if prior is not None:
            scores['previous_bq'] = torch.cat(comparison, 1)
        truths = torch.tensor([index_by_id[answers[0]] for _, answers in part], device=device)
        ranked = {}
        for name, values in scores.items():
            if not torch.isfinite(values).all():
                raise ValueError(f'Non-finite S200 logits: {name}')
            ranked[name] = (values.argsort(1, descending=True).eq(truths[:, None]).int().argmax(1) + 1).tolist()
        for row, (index, _) in enumerate(part):
            metadata = data['rows'][index]
            output.append({'index': index, 'structure': metadata['structure'], 'resolution': int(metadata['resolution']),
                           'angle': float(metadata['angle']), **{name: ranked[name][row] for name in methods}})
        if label and len(output) // 1200 != (len(output) - len(part)) // 1200:
            print(json.dumps({'evaluation': label, 'completed': len(output), 'total': len(indices)}), flush=True)
    if len(output) != len(indices) or {row['index'] for row in output} != set(indices):
        raise ValueError('Evaluation did not cover the requested S200 split')

    def summarize(rows):
        return {name: {'cases': len(rows), 'top1': sum(row[name] == 1 for row in rows),
                       'top3': sum(row[name] <= 3 for row in rows)} for name in methods}

    if not label:
        return summarize(output)
    main.transfer.trial.probe.write_csv(OUT / f'{label}.csv', output)
    return {'all': summarize(output),
            'by_family': {part: summarize([r for r in output if r['structure'].startswith(prefix)])
                          for part, prefix in [('common_branch', 'b'), ('s200_symbolic', 'sy')]},
            'by_resolution': {side: summarize([r for r in output if r['resolution'] == side])
                              for side in (16, 24, 32, 48)},
            'by_angle': {f'{start}-{start + 15}': summarize([r for r in output if start <= r['angle'] < start + 15])
                         for start in range(0, 90, 15)}}


def write_checkpoint(model, optimizer, step, history, key, name):
    path = OUT / name
    temp = path.with_suffix('.tmp')
    torch.save({'model': model.state_dict(), 'optimizer': optimizer.state_dict(), 'step': step,
                'history': history, 'selection_key': key}, temp)
    temp.replace(path)


def run():
    torch.set_num_threads(1)
    main.transfer.trial.rigid.shared.configure()
    main.transfer.trial.staged.SWEEP.install_cache()
    s200.base.previous.seed_everything(SEED)
    device = torch.device('cuda')
    OUT.mkdir(parents=True, exist_ok=True)
    report_path = OUT / 'RESULTS.json'
    if report_path.exists():
        raise FileExistsError(report_path)
    start = time.monotonic()
    data, audit = s200.load_s200(device)
    selector, model, history_bq = pretrain_models(device)
    selector.cache_templates(data['target_masks'])
    rng = np.random.default_rng(SEED)
    selection = [int(i) for name in sorted(data['split']['val'])
                 for i in rng.choice(data['groups'][name], 4, replace=False)]
    reserved = set(selection)
    unseen = [i for name in data['split']['val'] for i in data['groups'][name] if i not in reserved]
    old_structure_split = json.loads((s200.base.ROOT / 'build/topo_synthetic_vector_expanded_cavity32_angle360/split.json').read_text())
    if set(old_structure_split['train']) & set(data['split']['val']):
        raise ValueError('Historical BQ has trained on an S200 evaluation structure')
    if (len(data['split']['train']), len(data['split']['val']), len(selection), len(unseen)) != (320, 80, 320, 11200):
        raise ValueError('Unexpected S200 split')
    train_ids = {data['name_index'][name] for name in data['split']['train']}
    optimizer = torch.optim.AdamW(model.parameters(), lr=s200.base.previous.BQ_LR,
                                  weight_decay=s200.base.previous.BQ_WD)
    baseline = evaluation(model, selector, history_bq, data, selection, device)
    initial = {'step': 0, 'selection': baseline, 'seconds': round(time.monotonic() - start, 1)}
    history = [initial]
    print(json.dumps(initial), flush=True)
    best = (-1, -1)
    for step in range(STEPS):
        items = protocol.sample_queries(data, step)
        if step == 0 and any(data['rows'][i]['split'] != 'train' or not set(ids) <= train_ids
                             or len(set(ids)) != 8 for i, ids in items):
            raise ValueError('Pretraining candidate sampling crossed the S200 split')
        optimizer.param_groups[0]['lr'] = s200.base.previous.lr_at(
            step, protocol.SCHEDULE_STEPS, s200.base.previous.BQ_LR, protocol.WARMUP)
        loss = train_step(model, selector, data, items, optimizer, device)
        if (step + 1) % 25 != 0:
            continue
        stat = {'step': step + 1, 'loss': loss, 'seconds': round(time.monotonic() - start, 1)}
        if (step + 1) % 50 == 0:
            result = evaluation(model, selector, None, data, selection, device)
            stat['selection'] = result
            key = (result['new_main']['top1'], result['new_main']['top3'])
            history.append(stat)
            if key > best:
                best = key
                write_checkpoint(model, optimizer, step + 1, history, best, 'BEST.pt')
            write_checkpoint(model, optimizer, step + 1, history, best, 'LAST.pt')
        print(json.dumps(stat), flush=True)
    selected = torch.load(OUT / 'BEST.pt', map_location=device, weights_only=True)
    model.load_state_dict(selected['model'])
    print(json.dumps({'trained_steps': STEPS, 'selected_step': selected['step']}), flush=True)
    heldout = evaluation(model, selector, history_bq, data, unseen, device, 'S200_HELDOUT')
    history_score = json.loads((old.OUT / 'METRICS.json').read_text())['validation']['all']
    report = {'stage': 'S200 only pretraining', 's200_manifest_sha256': audit['manifest_sha256'],
              'training_templates': len(train_ids), 'evaluation_templates': len(data['split']['val']),
              'steps': STEPS, 'batch': protocol.BATCH, 'candidates_train': 8, 'selected_step': selected['step'],
              'field': str(FIELD), 'previous_scorer': str(HISTORICAL), 'historical_previous_corpus': history_score,
              'history': history, 'heldout': heldout, 'seconds': round(time.monotonic() - start, 1)}
    report_path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({'heldout': heldout['all'], 'seconds': report['seconds']}), flush=True)


if __name__ == '__main__':
    run()
