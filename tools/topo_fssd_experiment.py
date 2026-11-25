#!/usr/bin/env python3
"""Independent, paper-informed FSSD experiment on the existing 360-degree corpus.

The paper does not publish code or specify all architectural hyperparameters.
This is a documented reproduction attempt, not an author checkpoint.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import topo_angle360_supervised as corpus

OUT = ROOT / 'build/topo_vector_calibration_round11/fssd_pretrain'
SEED = 4411


class Lift(nn.Module):
    """Lift a scalar image to four C4 orientation channels."""
    def __init__(self, cin, cout, kernel=3, stride=1):
        super().__init__()
        self.weight = nn.Parameter(torch.empty(cout, cin, kernel, kernel))
        nn.init.kaiming_normal_(self.weight, mode='fan_out', nonlinearity='relu')
        self.stride, self.padding = stride, kernel // 2

    def forward(self, x):
        filters = torch.cat([torch.rot90(self.weight, k, (-2, -1)) for k in range(4)], 0)
        return F.conv2d(x, filters, stride=self.stride, padding=self.padding)


class GroupConv(nn.Module):
    """Exact C4 group convolution, with shared rotated kernels."""
    def __init__(self, cin, cout, kernel=3, stride=1):
        super().__init__()
        self.cin, self.cout = cin, cout
        self.weight = nn.Parameter(torch.empty(cout, 4, cin, kernel, kernel))
        nn.init.kaiming_normal_(self.weight.flatten(1, 2), mode='fan_out', nonlinearity='relu')
        self.stride, self.padding = stride, kernel // 2

    def forward(self, x):
        rows = []
        for out_angle in range(4):
            row = [torch.rot90(self.weight[:, (angle - out_angle) % 4], out_angle, (-2, -1))
                   for angle in range(4)]
            rows.append(torch.cat(row, dim=1))
        return F.conv2d(x, torch.cat(rows, dim=0), stride=self.stride, padding=self.padding)


class GroupBN(nn.Module):
    def __init__(self, channels):
        super().__init__()
        self.bn = nn.BatchNorm2d(channels)
        self.channels = channels

    def forward(self, x):
        b, _, h, w = x.shape
        return self.bn(x.reshape(b * 4, self.channels, h, w)).reshape(b, 4 * self.channels, h, w)


class Block(nn.Module):
    def __init__(self, cin, cout, stride):
        super().__init__()
        # Pool symmetric 2x2 blocks before the convolution. Stride-2 conv on
        # an even grid otherwise selects a different phase after a quarter turn.
        self.downsample = nn.AvgPool2d(2) if stride == 2 else nn.Identity()
        self.conv1, self.bn1 = GroupConv(cin, cout), GroupBN(cout)
        self.conv2, self.bn2 = GroupConv(cout, cout), GroupBN(cout)
        self.shortcut = (nn.Sequential(GroupConv(cin, cout, 1), GroupBN(cout))
                         if cin != cout or stride != 1 else nn.Identity())

    def forward(self, x):
        x = self.downsample(x)
        return F.relu(self.bn2(self.conv2(F.relu(self.bn1(self.conv1(x))))) + self.shortcut(x))


class PrimitiveAttention(nn.Module):
    """H-MCA retains whole primitives; S-MCA supplements reconstructed feature."""
    def __init__(self, dim=512, count=60, heads=4):
        super().__init__()
        self.dim, self.count, self.heads = dim, count, heads
        self.primitives = nn.Parameter(torch.randn(count, dim) / math.sqrt(dim))
        self.hq, self.hk = nn.Linear(dim, heads * dim), nn.Linear(dim, heads * dim)
        self.sq = nn.Linear(dim, dim)
        self.sk = nn.Linear(dim, dim)
        self.sv = nn.Linear(dim, dim)
        self.so = nn.Linear(dim, dim)

    def forward(self, q):
        p, h, d = self.primitives, self.heads, self.dim
        hq = self.hq(q).reshape(-1, h, d)
        hk = self.hk(p).reshape(self.count, h, d).permute(1, 0, 2)
        # Bounded cosine attention prevents large embedding/parameter norms
        # from forcing all images onto the same primitive with zero gradient.
        hq, hk = F.normalize(hq, dim=-1), F.normalize(hk, dim=-1)
        weights = torch.softmax(8.0 * torch.einsum('bhd,hnd->bhn', hq, hk), dim=-1)
        holistic = torch.einsum('bhn,nd->bhd', weights, p).mean(1)
        sq = self.sq(q).reshape(-1, h, d // h)
        sk = self.sk(p).reshape(self.count, h, d // h).permute(1, 0, 2)
        sv = self.sv(p).reshape(self.count, h, d // h).permute(1, 0, 2)
        sq, sk = F.normalize(sq, dim=-1), F.normalize(sk, dim=-1)
        sw = torch.softmax(8.0 * torch.einsum('bhd,hnd->bhn', sq, sk), dim=-1)
        standard = self.so(torch.einsum('bhn,hnd->bhd', sw, sv).flatten(1))
        return holistic, holistic + standard


class Decoder(nn.Module):
    def __init__(self, dim=512):
        super().__init__()
        self.fc = nn.Linear(dim, 128 * 4 * 4)
        self.net = nn.Sequential(nn.ConvTranspose2d(128, 64, 4, 2, 1), nn.ReLU(),
                                 nn.ConvTranspose2d(64, 32, 4, 2, 1), nn.ReLU(),
                                 nn.ConvTranspose2d(32, 1, 4, 2, 1), nn.Sigmoid())

    def forward(self, q):
        return self.net(self.fc(q).reshape(-1, 128, 4, 4))


class FSSD(nn.Module):
    def __init__(self, width=64, dim=512):
        super().__init__()
        self.width = width
        self.stem = nn.Sequential(Lift(1, width), GroupBN(width), nn.ReLU())
        stages = []
        c = width
        for i, new in enumerate((width, 2 * width, 4 * width, 8 * width)):
            stages.extend((Block(c, new, 1 if i == 0 else 2), Block(new, new, 1)))
            c = new
        self.blocks = nn.Sequential(*stages)
        # Keep the orientation channels for reconstruction of the input pose.
        self.embedding = nn.Linear(4 * c, dim)
        self.primitive = PrimitiveAttention(dim)
        self.mask_decoder, self.edge_decoder = Decoder(dim), Decoder(dim)

    def encode(self, x):
        maps = self.blocks(self.stem(x))
        # Keep the sensitive embedding and primitive attention out of BF16.
        # Near-identical shape descriptors otherwise quantize to the same
        # cosine logits and the matching gradient may vanish.
        with torch.autocast(device_type=x.device.type, enabled=False):
            q = self.embedding(maps.float().mean(dim=(-2, -1)))
            q = F.layer_norm(q, (q.shape[-1],))
            holistic, reconstructed = self.primitive(q)
        return q, holistic, reconstructed

    def forward(self, x):
        q, holistic, reconstructed = self.encode(x)
        targets = torch.cat((q, holistic, reconstructed), dim=0)
        return reconstructed, self.mask_decoder(targets), self.edge_decoder(targets)


def edges(mask):
    dilation = F.max_pool2d(mask, 3, stride=1, padding=1)
    erosion = 1 - F.max_pool2d(1 - mask, 3, stride=1, padding=1)
    return (dilation - erosion).clamp(0, 1)


def episode(data, step):
    rng = np.random.default_rng([SEED, step])
    names = rng.choice(np.asarray(data['split']['train'], dtype=object), 5, replace=False)
    # Support and queries are different rendered cases. Class order is explicit.
    ids = []
    for name in names:
        groups = data['source_groups'][str(name)]
        selected = rng.choice(len(groups), 16, replace=False)
        ids.append([int(rng.choice(groups[i])) for i in selected])
    support = np.array([item[0] for item in ids], dtype=np.int64)
    query = np.concatenate([item[1:] for item in ids]).astype(np.int64)
    return support, query


def build_source_groups(data):
    result = {}
    for name, indices in data['groups'].items():
        by_source = {}
        for index in indices:
            row = data['rows'][index]
            by_source.setdefault(row['source_case'], []).append(index)
        if len(by_source) < 16:
            raise ValueError(f'{name} has fewer than 16 source cases')
        result[name] = list(by_source.values())
    data['source_groups'] = result


@torch.no_grad()
def episodic_eval(model, data, device, episodes=5000, batch=128):
    """Paper-style 5-way 1-shot, 15 queries/class, unseen project structures."""
    model.eval()
    names = list(data['split']['val'])
    ids = corpus.select_indices(data, 'val')
    embeddings = []
    for start in range(0, len(ids), batch):
        ii = torch.as_tensor(ids[start:start + batch], device=device)
        embeddings.append(F.normalize(model.encode(data['frames'][ii].float())[2].float(), dim=-1))
    embeddings = torch.cat(embeddings)
    index_in_encoded = {int(i): n for n, i in enumerate(ids)}
    grouped = {n: [[index_in_encoded[i] for i in group] for group in data['source_groups'][n]] for n in names}
    rng = np.random.default_rng(SEED + 29)
    scores = []
    for start in range(0, episodes, batch):
        sup, query = [], []
        for _ in range(min(batch, episodes - start)):
            chosen = rng.choice(np.asarray(names, dtype=object), 5, replace=False)
            s, q = [], []
            for name in chosen:
                groups = grouped[str(name)]
                picked = rng.choice(len(groups), 16, replace=False)
                draw = [int(rng.choice(groups[i])) for i in picked]
                s.append(draw[0]); q.extend(draw[1:])
            sup.append(s); query.append(q)
        sv = embeddings[torch.as_tensor(sup, device=device)]
        qv = embeddings[torch.as_tensor(query, device=device)]
        logits = torch.bmm(qv, sv.transpose(1, 2))
        labels = torch.arange(5, device=device).repeat_interleave(15)
        scores.extend((logits.argmax(-1) == labels).float().mean(-1).cpu().tolist())
    a = np.asarray(scores, dtype=np.float64)
    return {'episodes': episodes, 'ways': 5, 'shots': 1, 'queries_per_class': 15,
            'accuracy_mean': float(a.mean()), 'confidence_95': float(1.96 * a.std(ddof=1) / math.sqrt(len(a))),
            'support': 'sampled case, different source_case from queries',
            'note': 'project held-out structures and source renders, not the paper dataset'}


def loss_for_episode(model, images):
    feature, masks, edge = model(images)
    with torch.autocast(device_type=images.device.type, enabled=False):
        support = F.normalize(feature[:5].float(), dim=-1)
        query = F.normalize(feature[5:].float(), dim=-1)
        logits = 10.0 * query @ support.T
        labels = torch.arange(5, device=images.device).repeat_interleave(15)
        classification = F.cross_entropy(logits, labels)
    target = images.repeat(3, 1, 1, 1)
    mask_loss = F.mse_loss(masks.float(), target.float())
    edge_loss = F.mse_loss(edge.float(), edges(target).float())
    score_spread = logits.detach().std(dim=1, unbiased=False).mean()
    return classification + mask_loss + edge_loss, classification, mask_loss, edge_loss, score_spread


@torch.no_grad()
def evaluate(model, data, indices, device, batch=64, write_csv=None):
    model.eval()
    names = list(data['split']['val'])
    idx = {name: i for i, name in enumerate(data['names'])}
    support = []
    for chunk in np.array_split(np.asarray([idx[n] for n in names]), max(1, math.ceil(len(names) / batch))):
        x = data['templates'][torch.as_tensor(chunk, device=device)].float()
        support.append(F.normalize(model.encode(x)[2].float(), dim=-1))
    support = torch.cat(support)
    local = {name: i for i, name in enumerate(names)}
    out = []
    rng = np.random.default_rng(SEED + 19)
    for start in range(0, len(indices), batch):
        ids = np.asarray(indices[start:start + batch], dtype=np.int64)
        x = data['frames'][torch.as_tensor(ids, device=device)].float()
        scores = F.normalize(model.encode(x)[2].float(), dim=-1) @ support.T
        scores = scores.cpu().numpy()
        for i, values in zip(ids, scores):
            row = data['rows'][int(i)]
            # Random tie keys avoid crediting a particular class for equal scores.
            tie_keys = rng.random(len(values))
            order = np.lexsort((tie_keys, -values))
            target = local[row['structure']]
            negative = np.delete(np.arange(len(names)), target)
            candidates = np.concatenate(([target], rng.choice(negative, 4, replace=False)))
            rng.shuffle(candidates)
            out.append({'structure': row['structure'], 'variant': int(row['variant']),
                        'resolution': int(row['resolution']), 'angle': float(row['angle']) % 360,
                        'rank': int(np.flatnonzero(order == target)[0]) + 1,
                        'top1_5way': int(candidates[np.lexsort((tie_keys[candidates], -values[candidates]))[0]] == target),
                        'predicted_structure': names[int(order[0])]})
    def stats(rows):
        return {'count': len(rows), 'top1': sum(r['rank'] == 1 for r in rows),
                'top3': sum(r['rank'] <= 3 for r in rows)}
    result = stats(out)
    result['five_way_1shot'] = {'count': len(out), 'top1': sum(r['top1_5way'] for r in out),
                               'note': 'one deterministic 5-way draw per query, canonical template; not paper test episodes'}
    result['original'] = stats([r for r in out if r['variant'] == 0])
    result['near45'] = stats([r for r in out if abs((r['angle'] - 45 + 180) % 360 - 180) <= 5])
    result['resolution'] = {str(v): stats([r for r in out if r['resolution'] == v]) for v in (16, 24, 32, 48, 64, 128)}
    if write_csv:
        with write_csv.open('w', newline='', encoding='utf8') as f:
            writer = csv.DictWriter(f, fieldnames=list(out[0])); writer.writeheader(); writer.writerows(out)
    return result


def check():
    torch.manual_seed(SEED)
    x = torch.randn(2, 1, 17, 17)
    lift = Lift(1, 3).eval()
    conv = GroupConv(3, 5).eval()
    a = conv(lift(x)).reshape(2, 4, 5, 17, 17)
    b = conv(lift(torch.rot90(x, 1, (-2, -1)))).reshape(2, 4, 5, 17, 17)
    expected = torch.rot90(a.roll(1, dims=1), 1, (-2, -1))
    error = (b - expected).abs().max().item()
    if error > 1e-4:
        raise AssertionError(f'C4 equivariance error {error}')
    x = torch.randn(2, 1, 32, 32)
    lift = Lift(1, 3).eval()
    block = Block(3, 5, 2).eval()
    a = block(lift(x)).reshape(2, 4, 5, 16, 16)
    b = block(lift(torch.rot90(x, 1, (-2, -1)))).reshape(2, 4, 5, 16, 16)
    down_error = (b - torch.rot90(a.roll(1, dims=1), 1, (-2, -1))).abs().max().item()
    if down_error > 1e-4:
        raise AssertionError(f'C4 downsampling equivariance error {down_error}')
    print(json.dumps({'c4_max_error': error, 'c4_downsample_max_error': down_error}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--device', default='cuda')
    parser.add_argument('--width', type=int, default=64)
    parser.add_argument('--max-steps', type=int, default=50000)
    parser.add_argument('--eval-every', type=int, default=500)
    parser.add_argument('--patience', type=int, default=10)
    parser.add_argument('--save-every', type=int, default=100)
    parser.add_argument('--resume', type=Path)
    parser.add_argument('--precision', choices=('bf16', 'fp16', 'fp32'), default='bf16')
    parser.add_argument('--out', type=Path, default=OUT)
    parser.add_argument('--benchmark', action='store_true')
    parser.add_argument('--self-test', action='store_true')
    parser.add_argument('--smoke', action='store_true', help='evaluate only selection subset at completion')
    args = parser.parse_args()
    out = args.out
    torch.set_num_threads(1)
    check()
    if args.self_test:
        return
    random.seed(SEED); np.random.seed(SEED); torch.manual_seed(SEED); torch.cuda.manual_seed_all(SEED)
    device = torch.device(args.device)
    if args.precision == 'bf16' and device.type == 'cuda' and not torch.cuda.is_bf16_supported():
        raise RuntimeError('CUDA device does not support bfloat16; choose --precision fp32')
    amp_enabled = device.type == 'cuda' and args.precision != 'fp32'
    amp_dtype = torch.bfloat16 if args.precision == 'bf16' else torch.float16
    model = FSSD(width=args.width).to(device)
    print(json.dumps({'model_parameters': sum(p.numel() for p in model.parameters()), 'width': args.width}), flush=True)
    if args.benchmark:
        images = (torch.rand(80, 1, 32, 32, device=device) > .85).float()
        opt = torch.optim.Adam(model.parameters(), lr=.001)
        start = time.time()
        with torch.autocast(device_type=device.type, dtype=amp_dtype, enabled=amp_enabled):
            loss, *parts = loss_for_episode(model, images)
        loss.backward(); opt.step()
        if device.type == 'cuda': torch.cuda.synchronize()
        print(json.dumps({'seconds': time.time() - start, 'loss': float(loss.detach()),
                          'parts': [float(v.detach()) for v in parts],
                          'peak_memory': torch.cuda.max_memory_allocated() if device.type == 'cuda' else None}), flush=True)
        return
    out.mkdir(parents=True, exist_ok=True)
    if not args.resume and any((out / n).exists() for n in ('BEST.pt', 'METRICS.json', 'RUN.json', 'LATEST.pt')):
        raise FileExistsError(f'refusing to overwrite {out}')
    if args.resume and not (out / 'RUN.json').is_file():
        raise FileNotFoundError('resume requires the original run directory and RUN.json')
    data = corpus.load_data(device)
    build_source_groups(data)
    val_indices = corpus.selection_subset(data)
    opt = torch.optim.Adam(model.parameters(), lr=.001)
    scaler = torch.amp.GradScaler('cuda', enabled=amp_enabled and args.precision == 'fp16')
    run = {'architecture': 'C4 group-ResNet18 + holistic and standard primitive attention + mask/edge decoders',
           'provenance': 'independent paper-informed reimplementation; no official code or weights found',
           'deviations_or_unspecified': {'input': '32x32 grayscale, existing project adapter',
               'width_per_orientation': args.width, 'embedding_dim': 512, 'group': 'C4 (not reflections)',
               'primitives': 60, 'heads': 4, 'decoder': 'two 3-layer transpose-convolution heads',
               'edge_target': '3x3 morphological boundary', 'classification_logit_scale': 10,
               'precision_detail': 'BF16 convolution; FP32 embedding, primitive attention and cosine logits',
               'stability_deviation': 'layer-normalized embedding and cosine primitive attention with fixed scale 8, replacing unbounded dot-product attention',
               'optimizer': 'Adam, lr 0.001, decay factor 0.5 per 8000 episodes',
               'support': 'one sampled case per class, disjoint source_case from query; project ranking uses canonical templates',
               'dataset': str(corpus.CORPUS), 'validation': '320 held-out-structure cases, all 80 held-out canonical templates'},
           'num_params': sum(p.numel() for p in model.parameters()), 'max_steps': args.max_steps,
           'eval_every': args.eval_every, 'patience': args.patience, 'precision': args.precision,
           'save_every': args.save_every,
           'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'seed': SEED}
    best, best_step, stale, history = -1, 0, 0, []
    first_step = 1
    if args.resume:
        original_run = json.loads((out / 'RUN.json').read_text(encoding='utf8'))
        for key in ('script_sha256', 'seed', 'num_params', 'precision', 'eval_every', 'patience'):
            if original_run[key] != run[key]:
                raise ValueError(f'resume configuration differs: {key}')
        checkpoint = torch.load(args.resume, map_location='cpu', weights_only=False)
        if checkpoint['run'] != original_run:
            raise ValueError('checkpoint does not match run configuration')
        model.load_state_dict(checkpoint['model'])
        opt.load_state_dict(checkpoint['optimizer'])
        scaler.load_state_dict(checkpoint['scaler'])
        torch.set_rng_state(checkpoint['torch_rng'])
        if device.type == 'cuda': torch.cuda.set_rng_state_all(checkpoint['cuda_rng'])
        np.random.set_state(checkpoint['numpy_rng']); random.setstate(checkpoint['python_rng'])
        first_step = checkpoint['step'] + 1
        best, best_step, stale, history = checkpoint['best'], checkpoint['best_step'], checkpoint['stale'], checkpoint['history']
        run = original_run
        print(json.dumps({'resuming_from': str(args.resume), 'next_step': first_step}), flush=True)
    else:
        (out / 'RUN.json').write_text(json.dumps(run, indent=2), encoding='utf8')
        print(json.dumps(run), flush=True)
    started = time.time()
    for step in range(first_step, args.max_steps + 1):
        model.train()
        support, query = episode(data, step)
        ids = torch.as_tensor(np.concatenate((support, query)), device=device)
        images = data['frames'][ids].float()
        for group in opt.param_groups:
            group['lr'] = .001 * (0.5 ** ((step - 1) // 8000))
        opt.zero_grad(set_to_none=True)
        with torch.autocast(device_type=device.type, dtype=amp_dtype, enabled=amp_enabled):
            loss, cls, mask, edge, score_spread = loss_for_episode(model, images)
        if not torch.isfinite(loss): raise ValueError(f'nonfinite loss at step {step}')
        scaler.scale(loss).backward()
        scaler.unscale_(opt)
        grad = torch.nn.utils.clip_grad_norm_(model.parameters(), 10., error_if_nonfinite=False)
        if not torch.isfinite(grad) and not scaler.is_enabled():
            raise ValueError(f'nonfinite gradient at step {step}; previous LATEST.pt is unchanged')
        scaler.step(opt); scaler.update()
        if step % 20 == 0 or step == 1:
            print(json.dumps({'step': step, 'loss': float(loss.detach()), 'cls': float(cls.detach()),
                              'mask': float(mask.detach()), 'edge': float(edge.detach()),
                              'candidate_logit_spread': float(score_spread),
                              'grad': float(grad), 'elapsed': round(time.time() - started, 1)}), flush=True)
        if step % args.eval_every == 0 or step == args.max_steps:
            metrics = evaluate(model, data, val_indices, device)
            record = {'step': step, 'metrics': metrics}; history.append(record)
            print(json.dumps(record), flush=True)
            if metrics['top1'] > best:
                best, best_step, stale = metrics['top1'], step, 0
                torch.save({'model': model.state_dict(), 'run': run, 'step': step}, out / 'BEST.pt')
            else:
                stale += 1
            (out / 'METRICS.json').write_text(json.dumps({'best_step': best_step, 'history': history}, indent=2), encoding='utf8')
        if step % args.save_every == 0 or step == args.max_steps or stale >= args.patience:
            state = {'model': model.state_dict(), 'optimizer': opt.state_dict(), 'scaler': scaler.state_dict(),
                     'run': run, 'step': step, 'best': best, 'best_step': best_step, 'stale': stale,
                     'history': history, 'torch_rng': torch.get_rng_state(),
                     'cuda_rng': torch.cuda.get_rng_state_all() if device.type == 'cuda' else [],
                     'numpy_rng': np.random.get_state(), 'python_rng': random.getstate()}
            temporary = out / 'LATEST.pt.tmp'
            torch.save(state, temporary)
            temporary.replace(out / 'LATEST.pt')
            print(json.dumps({'checkpoint_step': step}), flush=True)
        if stale >= args.patience: break
    checkpoint = torch.load(out / 'BEST.pt', map_location=device, weights_only=False)
    model.load_state_dict(checkpoint['model'])
    all_val = val_indices if args.smoke else corpus.select_indices(data, 'val')
    final = evaluate(model, data, all_val, device, write_csv=out / 'VAL_PREDICTIONS.csv')
    episodic = None if args.smoke else episodic_eval(model, data, device)
    (out / 'FINAL.json').write_text(json.dumps({'best_step': best_step, 'validation': final,
                                                'paper_style_episodes': episodic}, indent=2), encoding='utf8')
    print(json.dumps({'done': True, 'best_step': best_step, 'validation': final}), flush=True)


if __name__ == '__main__':
    main()
