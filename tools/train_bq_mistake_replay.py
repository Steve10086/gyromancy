#!/usr/bin/env python3
"""Continue S200 pretraining with the same queries and repeat their mistaken rivals."""

from collections import Counter, defaultdict
import copy
import json
import time

import numpy as np
import torch

import audit_bq_controlled_shape as controlled


trial, original = controlled.trial, controlled.original
correction = controlled.correction
audit = controlled.warp.audit
OUT = correction.OUT / 'mistake_replay'
STEPS = 100
ARMS = ('random', 'replay')


class MistakeMemory:
    """Remember the rivals that beat the positive at the last visit to a case."""

    def __init__(self, enforce):
        self.enforce = enforce
        self.pending = {}
        self.counts = Counter()
        self.tested = set()
        self.rows = []

    def prepare(self, items):
        self.observed = {}
        selected = []
        for case, ids in items:
            old = self.pending.get(case, ())
            if self.enforce and old:
                if ids[0] in old or len(old) >= len(ids):
                    raise ValueError('Mistake replay contains a positive or too many candidates')
                negatives = [*old, *(j for j in ids[1:] if j not in old)][:len(ids) - 1]
                ids = [ids[0], *negatives]
            if len(set(ids)) != len(ids):
                raise ValueError('A replay batch contains a duplicate template')
            selected.append((case, ids))
        if len({case for case, _ in selected}) != len(items):
            raise ValueError('A case repeats within an optimizer step')
        self.expected = len(selected)
        return selected

    def observe(self, items, logits):
        for (case, candidates), scores in zip(items, logits.float().tolist()):
            rivals = sorted(((value - scores[0], label) for label, value in zip(candidates[1:], scores[1:])), reverse=True)
            self.observed[case] = (candidates[0], dict((label, margin) for margin, label in rivals),
                                   tuple(label for margin, label in rivals if margin > 0))

    def commit(self):
        if len(self.observed) != self.expected:
            raise ValueError('Feedback did not observe every query in the completed update')
        for case, (positive, margins, wrong) in self.observed.items():
            previous = self.pending.pop(case, ())
            self.counts['views'] += 1
            self.counts['wrong_views'] += bool(wrong)
            self.counts['wrong_pairs'] += len(wrong)
            self.counts['returning_wrong_cases'] += bool(previous)
            self.counts['expected_repeats'] += len(previous)
            for rival in previous:
                if rival not in margins:
                    if self.enforce:
                        raise ValueError('A previously mistaken template was omitted on the next visit')
                    continue
                self.counts['retested_pairs'] += 1
                self.counts['now_below_positive'] += margins[rival] <= 0
                self.tested.add((case, rival))
                self.rows.append({'index': case, 'positive': positive, 'rival': rival,
                                  'positive_minus_rival': -margins[rival]})
            if wrong:
                self.pending[case] = wrong

    def snapshot(self):
        return {'pending': self.pending, 'counts': dict(self.counts), 'tested': sorted(self.tested), 'rows': self.rows}

    def restore(self, saved):
        self.pending = saved['pending']
        self.counts = Counter(saved['counts'])
        self.tested = set(saved['tested'])
        self.rows = saved['rows']


def new_optimizer(model):
    backbone = list(model.encoder.parameters())
    used = {id(p) for p in backbone}
    heads = [p for p in model.parameters() if id(p) not in used]
    return torch.optim.AdamW([{'params': backbone}, {'params': heads}],
                             lr=trial.base.previous.BQ_LR, weight_decay=trial.base.previous.BQ_WD)


def save_progress(path, models, optimizers, memories, step, history):
    state = {name: {'model': models[name].state_dict(), 'optimizer': optimizers[name].state_dict(),
                    'feedback': memories[name].snapshot()} for name in ARMS}
    temp = path.with_suffix('.tmp')
    torch.save({'step': step, 'history': history, 'arms': state}, temp)
    temp.replace(path)


@torch.inference_mode()
def score_from_bank(model, data, items, device):
    model.eval()
    masks = data['target_masks']
    canonical = [model.template_state(chunk.float()) for chunk in masks.split(40)]
    precomputed = [torch.cat(level) for level in zip(*canonical)]
    for part in trial.main.post.frozen.grouped_batches(data, items, 24):
        query = original.previous.batch_queries(data, part, device)
        ids = torch.tensor([candidates for _, candidates in part], device=device)
        state = model.encode_query(query)
        projected, _, residual = model.compare(state, [level[ids] for level in precomputed], 1.)
        logits = model.score(query, state, projected, residual).tolist()
        yield from zip(part, logits)


def build_fixed_errors(model, data, device, start):
    items_by_case = {}
    for step in range(start, start + STEPS, 4):
        for case, candidates in original.protocol.sample_queries(data, step):
            items_by_case.setdefault(case, candidates)
    seen = {case for step in range(start, start + STEPS)
            for case, _ in original.protocol.sample_queries(data, step)}
    source_groups = defaultdict(list)
    for i, row in enumerate(data['rows']):
        if row['split'] == 'train' and i not in seen:
            source_groups[row['structure'], row['source_case']].append(i)
    bank = []
    for (case, candidates), logits in score_from_bank(model, data, list(items_by_case.items()), device):
        rival = max(range(1, len(logits)), key=logits.__getitem__)
        if logits[rival] <= logits[0]:
            continue
        row = data['rows'][case]
        siblings = source_groups[row['structure'], row['source_case']]
        neighbor = max(siblings, key=lambda i: abs(float(data['rows'][i]['angle']) - float(row['angle'])), default=None)
        bank.append({'index': case, 'rival_position': rival, 'candidates': candidates,
                     'original_gap': logits[0] - logits[rival], 'sibling': neighbor})
    return bank, len(items_by_case)


def evaluate_case_bank(model, data, bank, tested, device):
    cases = [(row['index'], row['candidates']) for row in bank]
    siblings = [(row['sibling'], row['candidates']) for row in bank if row['sibling'] is not None]
    outputs = {}
    for key, items in (('original', cases), ('different_angle', siblings)):
        score = {(case, tuple(ids)): logits for (case, ids), logits in score_from_bank(model, data, items, device)}
        results = []
        for row in bank:
            index = row['index' if key == 'original' else 'sibling']
            if index is None:
                continue
            ids, rival = row['candidates'], row['rival_position']
            logits = score[index, tuple(ids)]
            results.append({'source_index': row['index'], 'index': index, 'rival': ids[rival],
                            'actually_replayed': (row['index'], ids[rival]) in tested,
                            'gap': logits[0] - logits[rival], 'top1': logits[0] >= max(logits[1:])})
        outputs[key] = results
    return outputs


def summarize_pair_rows(rows):
    if not rows:
        return {'cases': 0, 'positive_beats_rival': 0, 'top1': 0, 'mean_gap': None}
    return {'cases': len(rows), 'positive_beats_rival': sum(r['gap'] >= 0 for r in rows),
            'top1': sum(r['top1'] for r in rows), 'mean_gap': float(np.mean([r['gap'] for r in rows]))}


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    report_path = OUT / 'RESULTS.json'
    if report_path.exists():
        raise FileExistsError(report_path)
    start = time.monotonic()
    device, data, provenance, first, original_step = trial.prepare()
    if original_step + STEPS != original.protocol.SCHEDULE_STEPS:
        raise ValueError('The comparison must finish the original learning-rate schedule')
    models = {'random': first, 'replay': original.Integrated().to(device)}
    optimizers = {name: new_optimizer(models[name]) for name in ARMS}
    memories = {name: MistakeMemory(name == 'replay') for name in ARMS}
    base = torch.load(original.OUT / 'BEST.pt', map_location=device, weights_only=True)
    for name in ARMS:
        # Load distinct optimizer tensors for the two arms.
        models[name].load_state_dict(base['model'])
        optimizers[name].load_state_dict(copy.deepcopy(base['optimizer']))
    initial_bank = OUT / 'FIXED_ERRORS.json'
    if initial_bank.exists():
        fixed = json.loads(initial_bank.read_text(encoding='utf-8'))
    else:
        bank, cases = build_fixed_errors(first, data, device, original_step)
        fixed = {'source_step': original_step, 'manifest_sha256': provenance['manifest_sha256'],
                 'screened_queries': cases, 'errors': bank}
        initial_bank.write_text(json.dumps(fixed, indent=2), encoding='utf-8')
    if fixed['source_step'] != original_step or fixed['manifest_sha256'] != provenance['manifest_sha256']:
        raise ValueError('The fixed mistake probe belongs to another run')
    progress = OUT / 'PROGRESS.pt'
    current, history = original_step, []
    if progress.exists():
        state = torch.load(progress, map_location=device, weights_only=True)
        current, history = state['step'], state['history']
        for name in ARMS:
            arm = state['arms'][name]
            models[name].load_state_dict(arm['model'])
            optimizers[name].load_state_dict(arm['optimizer'])
            memories[name].restore(arm['feedback'])
    print(json.dumps({'start_step': current, 'updates_per_arm': STEPS, 'screened_queries': fixed['screened_queries'],
                      'fixed_errors': len(fixed['errors'])}), flush=True)
    labels = original.Labels(data, provenance, device)
    for index in range(current, original_step + STEPS):
        results = {}
        rate = trial.base.previous.lr_at(index, original.protocol.SCHEDULE_STEPS, trial.base.previous.BQ_LR,
                                         original.protocol.WARMUP)
        for name in ARMS:
            torch.manual_seed(original.SEED + index)
            optimizers[name].param_groups[0]['lr'] = .15 * rate
            optimizers[name].param_groups[1]['lr'] = rate
            results[name] = original.train_step(models[name], labels, data, optimizers[name], index, device,
                                                feedback=memories[name])
        if (index + 1 - original_step) % 10 == 0:
            record = {'step': index + 1, 'seconds': round(time.monotonic() - start, 1),
                      'arms': {name: {'loss': results[name], **dict(memories[name].counts),
                                      'pending_cases': len(memories[name].pending)} for name in ARMS}}
            history.append(record)
            save_progress(progress, models, optimizers, memories, index + 1, history)
            print(json.dumps(record), flush=True)

    _, probe = trial.split_probe(data)
    cache = correction.validation_bank(data, correction.build_raster_bank(data['target_masks']))
    choose = audit.choose_angles(cache)
    structure_orders = dict(zip(data['names'], labels.orders.tolist()))
    templates, controls = controlled.connections()
    result = {'manifest_sha256': provenance['manifest_sha256'], 'from_step': original_step,
              'updates_per_arm': STEPS, 'batch': original.protocol.BATCH, 'history': history, 'arms': {}}
    for name in ARMS:
        model = models[name].eval()
        pairs = evaluate_case_bank(model, data, fixed['errors'], memories['replay'].tested, device)
        for key, cases in pairs.items():
            audit.save_csv(OUT / f'{name.upper()}_{key.upper()}.csv', cases)
        if memories[name].rows:
            audit.save_csv(OUT / f'{name.upper()}_REPLAY_EVENTS.csv', memories[name].rows)
        links = [row for row in controlled.run_cases(model, controls, templates, device) if row['variant'] < 2]
        rows = trial.evaluate(model, None, data, probe, device, choose=choose, calibrate=audit.old_rank,
                              include_predictions=True)
        rows = audit.standardize(rows, structure_orders)
        audit.save_csv(OUT / f'{name.upper()}_HELDOUT.csv', rows)
        stats = {'feedback': dict(memories[name].counts), 'left_pending': len(memories[name].pending),
                 'heldout': correction.report(rows), 'same_outline': controlled.report(links),
                 'fixed_errors': {key: {'all': summarize_pair_rows(cases),
                                        'actually_replayed': summarize_pair_rows([r for r in cases if r['actually_replayed']])}
                                  for key, cases in pairs.items()}}
        result['arms'][name] = stats
        print(json.dumps({'arm': name, 'heldout': stats['heldout']['all'], 'fixed_errors': stats['fixed_errors']}), flush=True)
    result['seconds'] = round(time.monotonic() - start, 1)
    report_path.write_text(json.dumps(result, indent=2), encoding='utf-8')


if __name__ == '__main__':
    run()
