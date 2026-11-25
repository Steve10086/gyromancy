#!/usr/bin/env python3
"""Compare single-label and symmetry-aware six-bin readouts on the frozen S200 field."""

import argparse
import copy
import json
import time
from collections import defaultdict

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

import topo_bq_s200_capacity as s200


ROOT = s200.ROOT
OUT = ROOT / 'bq_s200_angle_bins_400'
SEED = s200.SEED
STEPS = 400
BIN_WIDTH = 15
QUADRANTS = 4
BINS_PER_QUADRANT = 6
BINS = QUADRANTS * BINS_PER_QUADRANT


def orientation_targets(data, device):
    """One exact quarter-turn per existing case, balanced within each structure."""
    groups = json.loads((ROOT / 'pretrain_templates_symbolic_v1/GENERATION.json')
                        .read_text(encoding='utf-8'))['per_template']
    order_by_group = {'C4': 4, 'r180': 2, 'D2': 2, 'mx': 1, 'my': 1, 'none': 1}
    orders = np.ones(len(data['rows']), dtype=np.int64)
    quadrants = np.empty_like(orders)
    rng = np.random.default_rng(SEED + 15)
    for name in data['names']:
        indices = data['groups'][name]
        quadrants[indices] = rng.permutation(np.tile(np.arange(QUADRANTS), len(indices) // QUADRANTS))
        if name in groups:
            orders[indices] = order_by_group[groups[name]['group']]

    angles = np.array([float(row['angle']) for row in data['rows']]) + 90 * quadrants
    true = torch.tensor(angles, dtype=torch.float32, device=device)
    labels = torch.tensor((angles // BIN_WIDTH).astype(np.int64), device=device)
    rotation_orders = torch.tensor(orders, device=device)
    slots = torch.arange(BINS, device=device)
    equivalent = ((slots[None, :] - labels[:, None]) % (BINS // rotation_orders[:, None])) == 0
    if not equivalent.sum(1).equal(rotation_orders):
        raise ValueError('Incorrect symmetry target')
    return quadrants, true, labels, rotation_orders, equivalent


def encode_templates(field, masks):
    views = [torch.rot90(masks, -quadrant, (-2, -1)) for quadrant in range(QUADRANTS)]
    flat = torch.stack(views, dim=1).flatten(0, 1).float()
    tokens = torch.cat([field.tokens(field.encode(batch)) for batch in flat.split(64)])
    return tokens.unflatten(0, (len(masks), QUADRANTS))


@torch.no_grad()
def cache_features(field, data, quadrants, indices, device):
    """Run the shared query tower once; read each of the four cached template views."""
    templates = encode_templates(field, data['target_masks'])
    hidden_width = field.field_head[0].out_features
    features = torch.empty((len(data['rows']), QUADRANTS, hidden_width),
                           device=device, dtype=torch.float16)
    for start in range(0, len(indices), 512):
        buckets = defaultdict(list)
        for index in indices[start:start + 512]:
            row = data['rows'][index]
            raster = s200.base.load_frame(str(data['corpus'] / row['image_path']))
            rotated = np.rot90(raster, -int(quadrants[index]))
            buckets[raster.shape].append((index, data['name_index'][row['structure']], rotated))
        for group in buckets.values():
            for offset in range(0, len(group), 48):
                case_indices, template_ids, masks = zip(*group[offset:offset + 48])
                query = torch.from_numpy(np.stack(masks)).to(device).float()[:, None]
                query_tokens = field.tokens(field.encode(query))
                keys = templates[list(template_ids)].flatten(0, 1)
                queries = query_tokens.repeat_interleave(QUADRANTS, 0)
                attended, _ = field.field_cross(queries, keys, keys, need_weights=False)
                pairs = torch.cat((queries, attended), dim=-1).flatten(1)
                hidden = field.field_head[1](field.field_head[0](pairs))
                features[list(case_indices)] = hidden.unflatten(0, (len(query), QUADRANTS)).half()
        if start // 512 % 24 == 23:
            print(json.dumps({'cached_cases': start + 512}), flush=True)
    return features


def heldout_subsets(data):
    rng = np.random.default_rng(SEED)
    reserve = {int(i) for name in sorted(data['split']['val'])
               for i in rng.choice(data['groups'][name], 4, replace=False)}
    rng = np.random.default_rng(SEED + 1)
    train_probe = [int(i) for name in sorted(data['split']['train'])
                   for i in rng.choice(data['groups'][name], 4, replace=False)]
    val = [i for name in data['split']['val'] for i in data['groups'][name] if i not in reserve]
    return train_probe, val


def angle_head(hidden_width):
    return nn.Sequential(nn.Linear(hidden_width, 96), nn.SiLU(), nn.Linear(96, BINS_PER_QUADRANT))


def train_heads(features, data, labels, equivalent, device):
    initial = angle_head(features.shape[-1])
    heads = {name: copy.deepcopy(initial).to(device) for name in ('one_hot', 'equivalent_angles')}
    optimizers = {name: torch.optim.AdamW(head.parameters(), lr=1e-3) for name, head in heads.items()}
    buckets = s200.quad.build_buckets(data)
    for step in range(STEPS):
        indices = [index for index, _ in s200.quad.sample_queries(data, buckets, step)]
        batch = features[indices].float()
        target = equivalent[indices].float()
        target = target / target.sum(1, keepdim=True)
        stats = {}
        for name, head in heads.items():
            optimizer = optimizers[name]
            logits = head(batch).flatten(1)
            targets = labels[indices] if name == 'one_hot' else target
            loss = F.cross_entropy(logits, targets)
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()
            stats[name] = float(loss.detach())
        if (step + 1) % 100 == 0:
            print(json.dumps({'step': step + 1, 'cross_entropy': stats}), flush=True)
    return heads


def summarize(logits, true, labels, equivalent):
    angles = (torch.arange(BINS, device=true.device) + .5) * BIN_WIDTH
    reference_angles = true[:, None] + (angles[None, :] - angles[labels, None])
    predicted = logits.argmax(1)
    positive = equivalent.gather(1, predicted[:, None]).squeeze(1)
    top2 = equivalent.gather(1, logits.topk(2, dim=1).indices).any(1)
    distance = ((angles[None, :, None] - reference_angles[:, None, :] + 180) % 360 - 180).abs()
    error = distance.masked_fill(~equivalent[:, None, :], torch.inf).amin(2)
    residual = error.gather(1, predicted[:, None]).squeeze(1)
    probs = logits.softmax(1)
    target_mass = (probs * equivalent).sum(1)
    per_mode_mae = (probs - equivalent / equivalent.sum(1, keepdim=True)).abs().sum(1) * .5
    quarter_mask = equivalent.unflatten(1, (QUADRANTS, BINS_PER_QUADRANT)).any(2)
    predicted_quarter = predicted // BINS_PER_QUADRANT
    quarter_correct = quarter_mask.gather(1, predicted_quarter[:, None]).squeeze(1)
    source_quarter = labels // BINS_PER_QUADRANT
    local_logits = logits.unflatten(1, (QUADRANTS, BINS_PER_QUADRANT))[
        torch.arange(len(labels), device=true.device), source_quarter]
    oracle_quarter_prediction = source_quarter * BINS_PER_QUADRANT + local_logits.argmax(1)
    local_residual = error.gather(1, oracle_quarter_prediction[:, None]).squeeze(1)
    return {'cases': len(predicted), 'nearest_bin': int(positive.sum()),
            'literal_nearest_bin': int((predicted == labels).sum()), 'top2_equivalent': int(top2.sum()),
            'within_15_deg': int((residual <= 15).sum()), 'mean_residual_deg': float(residual.mean()),
            'equivalent_quadrant': int(quarter_correct.sum()),
            'nearest_bin_given_true_quadrant': int((oracle_quarter_prediction == labels).sum()),
            'within_15_given_true_quadrant': int((local_residual <= 15).sum()),
            'mean_residual_given_true_quadrant': float(local_residual.mean()),
            'target_probability': float(target_mass.mean()), 'total_variation_to_target': float(per_mode_mae.mean())}


@torch.inference_mode()
def evaluate(head, features, subset, true, labels, orders, equivalent):
    logits = torch.cat([head(batch.float()).flatten(1) for batch in features[subset].split(512)])
    true, labels, orders, equivalent = (x[subset] for x in (true, labels, orders, equivalent))
    local = labels % BINS_PER_QUADRANT
    slices = {'all': torch.ones_like(orders, dtype=torch.bool), 'asymmetric': orders == 1,
              'half_turn': orders == 2, 'quarter_turn': orders == 4,
              'quadrant_edges': (local == 0) | (local == 5)}
    slices.update({f'local_{int(i * BIN_WIDTH)}_{int((i + 1) * BIN_WIDTH)}': local == i
                   for i in range(BINS_PER_QUADRANT)})
    return {name: summarize(logits[mask], true[mask], labels[mask], equivalent[mask])
            for name, mask in slices.items() if bool(mask.any())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evaluate-only', action='store_true')
    args = parser.parse_args()
    torch.set_num_threads(1)
    s200.base.previous.seed_everything(SEED)
    device = torch.device('cuda')
    report_path = OUT / 'METRICS.json'
    weights_path = OUT / 'ANGLE_HEADS.pt'
    if report_path.exists() and not args.evaluate_only:
        raise FileExistsError(report_path)
    start = time.monotonic()
    data, audit = s200.load_s200(device)
    field_path = s200.SOURCE / 'BEST.pt'
    field = s200.rec.ReconstructionField().to(device).eval().requires_grad_(False)
    field.load_state_dict(torch.load(field_path, map_location='cpu', weights_only=True)['model'])
    quadrants, true, labels, orders, equivalent = orientation_targets(data, device)
    if not (0 <= true.min() and true.max() < 360 and labels.min() == 0 and labels.max() == BINS - 1):
        raise ValueError('Incomplete circular labels')
    train, val = heldout_subsets(data)
    indices = sorted(train + val) if args.evaluate_only else range(len(data['rows']))
    features = cache_features(field, data, quadrants, indices, device)
    checked = features[indices] if args.evaluate_only else features
    if not torch.isfinite(checked).all():
        raise ValueError('Non-finite frozen features')
    print(json.dumps({'cases': len(indices), 'shape': list(checked.shape),
                      'cache_seconds': round(time.monotonic() - start, 1)}), flush=True)
    if args.evaluate_only:
        report = json.loads(report_path.read_text(encoding='utf-8'))
        if report['manifest_sha256'] != audit['manifest_sha256'] or report['source_field'] != str(field_path):
            raise ValueError('Run no longer matches its input corpus or checkpoint')
        saved = torch.load(weights_path, map_location='cpu', weights_only=True)
        heads = {name: angle_head(features.shape[-1]).to(device) for name in saved}
        for name, head in heads.items():
            head.load_state_dict(saved[name])
    else:
        heads = train_heads(features, data, labels, equivalent, device)
        report = {'source_field': str(field_path), 'manifest_sha256': audit['manifest_sha256'],
                  'steps': STEPS, 'batch': 256, 'local_bin_centers': [(i + .5) * BIN_WIDTH for i in range(6)],
                  'quadrants': QUADRANTS, 'training': {}, 'heldout': {}}
    for name, head in heads.items():
        head.eval()
        report['training'][name] = evaluate(head, features, train, true, labels, orders, equivalent)
        report['heldout'][name] = evaluate(head, features, val, true, labels, orders, equivalent)
    timing_key = 'reevaluation_seconds' if args.evaluate_only else 'seconds'
    report[timing_key] = round(time.monotonic() - start, 1)
    OUT.mkdir(parents=True, exist_ok=True)
    if not args.evaluate_only:
        torch.save({name: head.cpu().state_dict() for name, head in heads.items()}, weights_path)
    temp = report_path.with_suffix('.tmp')
    temp.write_text(json.dumps(report, indent=2), encoding='utf-8')
    temp.replace(report_path)
    print(json.dumps({name: result['all'] for name, result in report['heldout'].items()}), flush=True)


if __name__ == '__main__':
    main()
