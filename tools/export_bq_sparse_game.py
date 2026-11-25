"""Export template caching and native-frame inference for sparse BQ game testing."""
import argparse
import json
from pathlib import Path
from types import MethodType

import numpy as np
import onnxruntime as ort
import torch
from torch import nn

from export_bq_liquid_game import adaptive_pool4
import train_bq_parn_sparse as sparse
import train_bq_sparse_posttrain as training


BANK = ('raster', 'coords', 'mass', 'mask', 'pose_tokens', 'pose_detail',
        'coarse0', 'coarse1', 'metric', 'detail0', 'detail1')
RESULTS = ('logits', 'turns', 'read_points', 'read_mask')
RUNTIME_TIE_EPSILON = 2e-6


def quarter_views(image, *, clockwise):
    transposed = image.transpose(-1, -2)
    first_axis, second_axis = (-1, -2) if clockwise else (-2, -1)
    return image, transposed.flip(first_axis), image.flip((-1, -2)), transposed.flip(second_axis)


def stable_vote(votes):
    top = votes.amax(-1, keepdim=True)
    return (votes >= top - RUNTIME_TIE_EPSILON).to(votes.dtype).argmax(-1) // sparse.correction.PER_QUARTER


def dynamic_tokens(self, feature):
    pooled = adaptive_pool4(feature)
    xy = sparse.original.base.unit_grid(4, 4, feature.shape[0], feature.device)
    return pooled.flatten(2).transpose(1, 2) + self.field_position(xy.flatten(1, 2))


class TemplateEncoder(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, image):
        views = torch.cat(quarter_views(image, clockwise=True), dim=0)
        coords, mass, mask = sparse.sparse.template_anchors(views)
        return (sparse.correction.build_raster_bank(image)[0], coords, mass, mask,
                *self.model.templates(views, coords))


class Scorer(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, image, raster, *bank):
        tokens = sparse.correction.descriptor(sparse.correction.normalized_raster(image))
        maps = tokens.reshape(1, 2, sparse.correction.SIDE, sparse.correction.SIDE)
        views = torch.stack([view.flatten(1) for view in quarter_views(maps, clockwise=False)], 1)
        votes = (views[:, None] @ raster[None].transpose(-1, -2)).flatten(-2)
        turns = stable_vote(votes)[0]
        keys = torch.arange(bank[0].shape[0], device=image.device) * 4 + turns
        coords, mass, mask, *template = [value.flatten(0, 1).index_select(0, keys)[None] for value in bank]
        logits, _, moved, _, _ = self.model.score(image, template, coords, mass, mask)
        return logits[0], turns, moved[0], mask[0, :, 0]


def export(checkpoint, out):
    state = torch.load(checkpoint, map_location='cpu', weights_only=True)
    model = sparse.BQScratch(stride_detail=True).eval()
    model.load_state_dict(state['model'])
    template, scorer = TemplateEncoder(model), Scorer(model)
    model.geometry.encoder.tokens = MethodType(dynamic_tokens, model.geometry.encoder)
    # The refiner and the local readout both work on fixed 8x8 template grids.
    field_pool = model.geometry.refiner[2]
    local_pool = model.reader.shift[4]
    model.geometry.refiner[2] = nn.AvgPool2d(2)
    model.reader.shift[4] = nn.AvgPool2d(2)
    real = training.real_data(torch.device('cpu'))
    templates = real['target_masks'][:8].float()
    cases = []
    for side in (32, 41, 48, 64):
        q = torch.zeros(1, 1, side, side)
        q[:, :, side // 5:side * 4 // 5, side // 3] = 1
        q[:, :, side // 2, side // 3:side * 3 // 4] = 1
        q[:, :, side // 3:side // 2, side // 2] = 1
        cases.append(q)
    real_query = next(i for i, row in enumerate(real['rows']) if row['symbol'] != 'none'
                      and sparse.original.base.get_query(real, i, 'cpu').shape[-1] > 32)
    cases.append(sparse.original.base.get_query(real, real_query, 'cpu'))
    template_path = out / 'bq_sparse_template.onnx'
    scorer_path = out / 'bq_sparse_scorer.onnx'
    with torch.no_grad():
        bank = tuple(torch.stack(p) for p in zip(*(template(t[None]) for t in templates)))
        torch.onnx.export(template, (templates[:1],), str(template_path), opset_version=20,
                          input_names=['image'], output_names=list(BANK), dynamo=False)
        torch.onnx.export(scorer, (cases[0], *bank), str(scorer_path), opset_version=20,
                          input_names=['image', *BANK], output_names=list(RESULTS), dynamo=False,
                          dynamic_axes={'image': {2: 'height', 3: 'width'},
                                        **{n: {0: 'templates'} for n in (*BANK, *RESULTS)}})

    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    enc, rank = (ort.InferenceSession(str(p), options, providers=['CPUExecutionProvider'])
                 for p in (template_path, scorer_path))
    with torch.inference_mode():
        packed = tuple(torch.stack(p) for p in zip(*(template(t[None]) for t in real['target_masks'].float())))
        encoded = tuple(np.stack(p) for p in zip(*(enc.run(None, {'image': t[None].float().numpy()})
                                                 for t in real['target_masks'])))
    bank_errors = [float(np.max(np.abs(a.numpy() - b))) for a, b in zip(packed, encoded)]
    if max(bank_errors) > 2e-4:
        raise AssertionError(dict(zip(BANK, bank_errors)))
    # Compare against the original model implementation, including its choice of quadrant.
    del model.geometry.encoder.tokens
    model.geometry.refiner[2] = field_pool
    model.reader.shift[4] = local_pool
    truth_bank = training.CachedBank(model, real)
    checks = []
    for q in cases:
        for count in (1, 8, len(real['names'])):
            ids = torch.arange(count)[None]
            with torch.inference_mode():
                votes = sparse.correction.raster_scores(q, truth_bank.bank.raster[ids])
                turns = stable_vote(votes)
                keys = 4 * ids + turns
                original, _, read_points, _, _ = model.score(
                    q, tuple(x[keys] for x in truth_bank.tokens), truth_bank.bank.coords[keys],
                    truth_bank.bank.mass[keys], truth_bank.bank.mask[keys])
                reference = original[0].numpy()
            inputs = {'image': q.numpy(), **{n: a[:count] for n, a in zip(BANK, encoded)}}
            logits, angles, moved, mask = rank.run(None, inputs)
            chosen = torch.arange(count) * 4 + torch.from_numpy(angles)
            changed = angles != turns.numpy().flatten()
            equivalent = (truth_bank.bank.views[keys[0]] == truth_bank.bank.views[chosen]).flatten(1).all(1)
            non_equivalent = int(np.count_nonzero(changed & ~equivalent.numpy()))
            error = float(np.max(np.abs(logits - reference)))
            point_error = float(np.max(np.abs(moved - read_points[0].numpy())))
            if error > 1e-3 or point_error > 1e-3 or non_equivalent or mask.shape != (count, 8, 8):
                raise AssertionError((q.shape, count, error, turns, angles))
            checks.append({'side': q.shape[-1], 'templates': count, 'max_score_error': error,
                           'read_point_error': point_error, 'equivalent_turn_changes': int(changed.sum())})
    report = {'checkpoint': str(checkpoint), 'step': state['step'], 'checkpoint_sha256': training.post.sha(checkpoint),
              'raster_vote_tie_epsilon': RUNTIME_TIE_EPSILON,
              'template_max_errors': dict(zip(BANK, bank_errors)), 'parity': checks}
    (out / 'EXPORT.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkpoint', type=Path, default=training.OUTPUT / 'MODEL.pt')
    parser.add_argument('--out', type=Path, default=training.OUTPUT / 'game_export')
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    torch.set_num_threads(4)
    export(args.checkpoint, args.out)
