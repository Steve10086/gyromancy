"""Test native detail in sparse matching and scoring at different feature strides."""

import argparse
import copy
import hashlib
import json
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import train_bq_sparse_match_supervision as previous


residual, sparse, original, reference = previous.residual, previous.sparse, previous.original, previous.reference
START = residual.OUT / 'match_supervision240'
FEATURE_LEVELS = (0, 1, 2)
SEARCH_SPACING = 2


class SharedDetailReader(previous.MetricReader):
    """Fuse two earlier shared CNN maps into the matching and scoring descriptors."""

    def __init__(self, reader, checkpoint=None, *, dense, coarse_detail=True):
        super().__init__(reader)
        if checkpoint is None:
            self.reader.requires_grad_(True)
        else:
            self.load_state_dict(checkpoint)
            self.requires_grad_(False)
        levels = 2 if coarse_detail else 1
        self.detail_strides = ((1, 2) if dense else (2, 4))[:levels]
        self.detail_projection = nn.ModuleList(nn.Linear(channels, sparse.WIDTH, bias=False) for channels in (32, 64)[:levels])
        for projection in self.detail_projection:
            nn.init.zeros_(projection.weight)

    def detail_map(self, feature, level):
        sample = self.detail_strides[level] // (1 << level)
        return F.normalize(feature[..., ::sample, ::sample], dim=1)

    def templates(self, features, coords):
        reference_tokens = super().templates(features[1:], coords)
        side = coords.shape[-2] * 4
        detail = [sparse.sample_features(self.detail_map(features[level], level), coords[:, None], side, stride)[:, 0]
                  for level, stride in enumerate(self.detail_strides)]
        return (*reference_tokens, *detail)

    def refine_tokens(self, token):
        refined = list(token[:3])
        for level, projection in enumerate(self.detail_projection):
            refined[level] = refined[level] + projection(token[3 + level])
        return tuple(refined)

    def predict(self, query, token, coords, mask, pose, side):
        return super().predict(query, self.refine_tokens(token), coords, mask, pose, side)

    def point_evidence(self, query, token, anchors, side):
        reference, learned = self.matching_samples(query[1], token, anchors, side)
        detail = self.neighborhood.samples(self.detail_map(query[0], 0), anchors, side, self.detail_strides[0],
                                           spacing=SEARCH_SPACING)
        descriptor = reference + self.detail_projection[0](detail)
        center = descriptor[..., len(self.neighborhood.offsets) // 2, :]
        return center, (descriptor * token[0][..., None, :]).sum(-1) + learned

    def position_logits(self, query, token, moved, coords, mask, side):
        regions = []
        for level, readout in enumerate(self.reader.levels):
            center = sparse.sample_features(readout.encode(query[level + 1]), moved, side, readout.stride)
            if level < len(self.detail_projection):
                detail = sparse.sample_features(self.detail_map(query[level], level), moved, side, self.detail_strides[level])
                center = center + self.detail_projection[level](detail)
            regions.append(readout.summarize(center, center, token[level], moved, coords, mask))
        return self.reader.scorer(torch.cat(regions, -1)).squeeze(-1)


def train(model, readers, targets, data, batches, output, device):
    bank = sparse.Bank(model, data, sorted({j for group in batches for _, ids in group for j in ids}), level_indices=FEATURE_LEVELS)
    cached = {name: bank.cache_tokens(reader) for name, reader in readers.items()}
    optimizers = {name: torch.optim.AdamW(reader.detail_projection.parameters(), lr=.0015) for name, reader in readers.items()}
    history = []
    for step, items in enumerate(batches, 241):
        log = {name: np.zeros(4) for name in readers}
        for optimizer in optimizers.values():
            optimizer.zero_grad(set_to_none=True)
        for part in original.main.post.frozen.grouped_batches(data, items, 16):
            with torch.no_grad():
                query = original.previous.batch_queries(data, part, device)
                state = model.encode_query(query)
                ids = bank.lookup_ids(part, device)
                turns, coords, mask, pose, _, _ = bank.pose(query, state, ids)
                target, visible = targets.create(query, part, coords, turns)
                features = tuple(state[0][i] for i in FEATURE_LEVELS)
            side = query.shape[-1]
            truth = torch.zeros(len(part), dtype=torch.long, device=device)
            fraction = len(part) / len(items)
            for name, reader in readers.items():
                token = tuple(level[ids, turns] for level in cached[name])
                scores, initial, moved, _, direction = reader.predict(features, token, coords, mask, pose, side)
                error = (moved[:, 0] - target) * (side / 2)
                initial_error = (initial[:, 0] - target).norm(dim=-1) * (side / 2)
                usable = visible & mask[:, 0, 0].bool() & (initial_error <= residual.MAX_SHIFT_PX + 1)
                geometry = F.smooth_l1_loss(error, torch.zeros_like(error), reduction='none').sum(-1)
                geometry = (geometry * usable).sum() / usable.sum().clamp_min(1)
                match = previous.offset_loss(direction[:, 0], initial[:, 0], target,
                                             usable & (initial_error <= residual.MAX_SHIFT_PX),
                                             reader.neighborhood.offsets, side, SEARCH_SPACING)
                ce = F.cross_entropy(scores, truth)
                total = geometry + residual.RANK_WEIGHT * ce + previous.MATCH_WEIGHT * match
                (total * fraction).backward()
                error_px = (error.detach().norm(dim=-1) * usable).sum() / usable.sum().clamp_min(1)
                log[name] += np.array([float(x.detach()) for x in (geometry, ce, match, error_px)]) * fraction
        for name, optimizer in optimizers.items():
            nn.utils.clip_grad_norm_(readers[name].detail_projection.parameters(), 4., error_if_nonfinite=True)
            optimizer.step()
        row = {'step': step, **{name: dict(zip(('geometry', 'ranking_ce', 'match_ce', 'anchor_error_px'), values.tolist()))
                                for name, values in log.items()}}
        history.append(row)
        if step == 241 or step % 20 == 0 or step == 240 + len(batches):
            print(json.dumps(row), flush=True)
    for name, reader in readers.items():
        torch.save({'step': history[-1]['step'], 'model': reader.state_dict(), 'strides': reader.detail_strides,
                    'coarse_detail': len(reader.detail_projection) == 2},
                   output / f'{name.upper()}.pt')
    return history


def schedule_inputs(base, audit_data, device):
    views, local = reference.views, residual.local
    combined, labels, _, _ = views.edited.catalogue(base, audit_data, device)
    data, start_kept = views.kept.extend(combined, labels, device, views.reference.verified, labels_dir=views.LABELS)
    boundary = len(data['rows']) - local.previous.oracle.read(views.LABELS / 'SUMMARY.json')['new_views']
    sampler = views.MoreViews(views.kept.KeptSampler(base, data, start_kept, stop=boundary), data, start_kept, boundary)
    return data, labels, sampler


def schedule(base, audit_data, device, start, steps):
    data, labels, sampler = schedule_inputs(base, audit_data, device)
    local = residual.local
    old_schedule = previous.read(previous.START / 'RESULTS.json')['protocol']
    sequence = local.previous.prior.batches_from(sampler, start + old_schedule['reader_step'], 240 + steps, old_schedule['batch'])
    assert hashlib.sha256(json.dumps(sequence[:120]).encode()).hexdigest() == old_schedule['schedule_sha256']
    return data, residual.Targets(labels), sequence[240:]


def summarize_rows(rows, data, arm_names):
    def winner(row, name, *, calibrated=False):
        scores = row['evaluated' if calibrated else 'raw'][name]
        if calibrated:
            scores = np.array(scores) + 8 * np.asarray(row['relations'])
        return row['candidates'][int(np.argmax(scores))]

    atlas = residual.edits.EditAtlas()
    groups = {'all': rows}
    for side in (16, 24, 32, 48):
        groups[str(side)] = [row for row in rows if int(data['rows'][row['index']]['resolution']) == side]
    def parallel(name):
        metadata = atlas.metadata.get(name.removeprefix('K:'), {})
        record = metadata.get('record') or {}
        return any(edit['operation'] == 'add_parallel_line' for edit in record.get('edits', ()))

    groups['parallel_edit_candidate'] = [r for r in rows if parallel(r['structure']) or parallel(winner(r, 'start240'))]
    return {group: {'cases': len(examples),
                    'raw_top1': {name: sum(winner(row, name) == row['structure'] for row in examples) for name in arm_names},
                    'with_priors_top1': {name: sum(winner(row, name, calibrated=True) == row['structure'] for row in examples) for name in arm_names},
                    'fix_vs_start': {name: sum(winner(row, 'start240') != row['structure'] == winner(row, name) for row in examples)
                                     for name in arm_names if name != 'start240'},
                    'lost_vs_start': {name: sum(winner(row, 'start240') == row['structure'] != winner(row, name) for row in examples)
                                      for name in arm_names if name != 'start240'}}
            for group, examples in groups.items()}


def run(args):
    start_time = time.monotonic()
    output = residual.OUT / args.run
    output.mkdir(parents=True, exist_ok=args.eval_only)
    device, base, audit_data, model, _ = residual.trial.prepare()
    frozen = torch.load(reference.SOURCE, map_location='cpu', weights_only=True)
    model.load_state_dict(frozen['model'])
    model.eval().requires_grad_(False)
    source = torch.load(START / 'SUPERVISED_METRIC.pt', map_location='cpu', weights_only=True)
    assert source['step'] == 240
    start = SharedDetailReader(sparse.Reader(False), source['model'], dense=True, coarse_detail=not args.stride_one_four)
    start = start.to(device).eval()
    if args.stride_one_four:
        arms = {'stride_1_4': copy.deepcopy(start)}
    else:
        arms = {'native_detail': copy.deepcopy(start), 'decimated_detail': copy.deepcopy(start)}
        arms['decimated_detail'].detail_strides = (2, 4)
    readers = {'start240': start, **arms}
    if args.eval_only:
        report = previous.read(output / 'TRAINING.json')
        for name in arms:
            weights = torch.load(output / f'{name.upper()}.pt', map_location='cpu', weights_only=True)
            readers[name].load_state_dict(weights['model'])
    else:
        data, targets, batches = schedule(base, audit_data, device, frozen['step'], args.steps)
        protocol = {'from_step': source['step'], 'steps': len(batches), 'batch': len(batches[0]),
                    'search_spacing_px': SEARCH_SPACING, 'shared_native_taps': list(FEATURE_LEVELS),
                    'detail_strides': {name: reader.detail_strides for name, reader in arms.items()},
                    'frozen_readout_strides': list(sparse.local.STRIDES),
                    'trainable_params': {name: sum(p.numel() for p in reader.parameters() if p.requires_grad) for name, reader in arms.items()},
                    'schedule_sha256': hashlib.sha256(json.dumps(batches).encode()).hexdigest()}
        print(json.dumps(protocol), flush=True)
        history = train(model, arms, targets, data, batches, output, device)
        report = {'protocol': protocol, 'history': history}
        (output / 'TRAINING.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        del data, targets
    validation, _, _ = reference.eval_bank(base, device)
    for reader in readers.values():
        reader.eval()
    for tag, expected in [('FULL', 254), ('JITTER', 239)]:
        old_rows = previous.read(START / f'{tag}_ROWS.json')
        rows, _ = sparse.evaluate(model, readers, validation, old_rows, device, level_indices=FEATURE_LEVELS)
        ref_by_index = {r['index']: r for r in old_rows}
        for row in rows:
            np.testing.assert_allclose(row['raw']['start240'], ref_by_index[row['index']]['raw']['supervised_metric'], atol=.001, rtol=1e-5)
        (output / f'{tag}_ROWS.json').write_text(json.dumps(rows), encoding='utf-8')
        report[tag.lower()] = summarize_rows(rows, validation, readers)
        assert report[tag.lower()]['all']['raw_top1']['start240'] == expected
        print(json.dumps({tag.lower(): report[tag.lower()]}), flush=True)
    report['seconds'] = round(time.monotonic() - start_time, 1)
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', default='shared_detail360')
    parser.add_argument('--steps', type=int, default=120)
    parser.add_argument('--eval-only', action='store_true')
    parser.add_argument('--stride-one-four', action='store_true', help='keep the original stride-4 readout and add stride-1 detail')
    run(parser.parse_args())
