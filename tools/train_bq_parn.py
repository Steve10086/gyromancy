"""Run the original 64-channel PARN operators on the BQ fixed shortlists."""

import argparse
import copy
import hashlib
from itertools import islice
import json
from pathlib import Path
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F
from torchvision.ops import deform_conv2d

import train_bq_sparse_shared_detail as detail


SIDE = 84
WIDTH = 64
MICROBATCH = 8
OFFSET_WARMUP = 20
CURVE_INTERVAL = 400


class DeformConv(nn.Module):
    def __init__(self, width):
        super().__init__()
        self.weight = nn.Parameter(torch.empty(width, width, 3, 3))
        self.bias = nn.Parameter(torch.zeros(width))
        self.offset = nn.Conv2d(width, 18, 3, padding=1)
        nn.init.kaiming_uniform_(self.weight, nonlinearity='relu')

    def forward(self, features):
        offsets = self.offset(features.detach())
        return deform_conv2d(features, offsets, self.weight, self.bias, padding=1)


def block(conv, pool=False):
    layers = [conv, nn.BatchNorm2d(WIDTH), nn.ReLU()]
    if pool:
        layers.append(nn.MaxPool2d(2))
    return nn.Sequential(*layers)


def pad_native(mask):
    height, width = mask.shape[-2:]
    dy, dx = SIDE - height, SIDE - width
    if min(dx, dy) < 0:
        raise ValueError(f'PARN comparison canvas is {SIDE}, got {height}x{width}')
    return F.pad(mask.float(), (dx // 2, dx - dx // 2, dy // 2, dy - dy // 2))


class PARN(nn.Module):
    def __init__(self):
        super().__init__()
        self.dfe = nn.Sequential(block(nn.Conv2d(1, WIDTH, 3)), block(nn.Conv2d(WIDTH, WIDTH, 3)),
                                 block(DeformConv(WIDTH), pool=True), block(DeformConv(WIDTH), pool=True))
        self.theta = nn.Sequential(nn.Conv2d(WIDTH, WIDTH, 1), nn.BatchNorm2d(WIDTH))
        self.distribute = nn.Sequential(nn.Conv2d(WIDTH, WIDTH, 1), nn.BatchNorm2d(WIDTH))
        self.relation = nn.Sequential(block(nn.Conv2d(6 * WIDTH, WIDTH, 3), pool=True),
                                      block(nn.Conv2d(WIDTH, WIDTH, 3), pool=True), nn.Flatten(),
                                      nn.Linear(WIDTH * 3 * 3, 8), nn.ReLU(), nn.Linear(8, 1), nn.Sigmoid())
        for layer in self.modules():
            if isinstance(layer, (nn.Conv2d, nn.Linear)):
                nn.init.kaiming_uniform_(layer.weight, nonlinearity='relu')
                nn.init.zeros_(layer.bias)
        for stage in self.dfe[2:]:
            nn.init.zeros_(stage[0].offset.weight)

    def encode(self, images):
        return self.dfe(pad_native(images))

    def context(self, features):
        locations = F.normalize(self.theta(features).flatten(2).transpose(1, 2), dim=-1)
        values = features.flatten(2).transpose(1, 2)
        # Reassociate the original cosine-affinity product without materializing N x N.
        summary = locations.transpose(1, 2) @ values
        return features, locations, summary

    def scores(self, template, query):
        t, theta_t, ctx_t = template
        q, theta_q, ctx_q = query

        def aggregate(locations, summary):
            feature = (locations @ summary).transpose(1, 2).reshape_as(t).contiguous()
            return self.distribute(feature)

        cross_q, cross_t = aggregate(theta_q, ctx_t), aggregate(theta_t, ctx_q)
        self_t, self_q = aggregate(theta_t, ctx_t), aggregate(theta_q, ctx_q)
        template_first = self.relation(torch.cat((t, q, cross_q, cross_t, self_t, self_q), 1))
        query_first = self.relation(torch.cat((q, t, cross_t, cross_q, self_q, self_t), 1))
        return torch.cat((template_first, query_first), -1)

    def forward(self, query, templates, ids):
        used, inverse = torch.unique(ids, return_inverse=True)
        t = self.encode(templates[used])[inverse.flatten()]
        q = self.encode(query).repeat_interleave(ids.shape[1], dim=0)
        return self.scores(self.context(t), self.context(q)).unflatten(0, ids.shape)


def counts(model):
    return {'dfe': sum(p.numel() for p in model.dfe.parameters()),
            'dca': sum(p.numel() for m in (model.theta, model.distribute) for p in m.parameters()),
            'relation': sum(p.numel() for p in model.relation.parameters()),
            'all': sum(p.numel() for p in model.parameters())}


def save(model, optimizer, step, report, path):
    temp = path.with_suffix('.tmp')
    torch.save({'step': step, 'model': model.state_dict(), 'optimizer': optimizer.state_dict(), 'report': report}, temp)
    temp.replace(path)


def train(model, data, batches, device, output, protocol, *, checkpoint=None, consumed=None):
    offset_layers = [stage[0].offset for stage in model.dfe[2:]]
    final_offset = list(offset_layers[-1].parameters())
    slow = {id(p) for p in final_offset}
    main = [p for p in model.parameters() if id(p) not in slow]
    optimizer = torch.optim.Adam([{'params': main}, {'params': final_offset, 'lr': .00001}], lr=.001)
    if checkpoint is not None:
        optimizer.load_state_dict(checkpoint['optimizer'])
    history = list(checkpoint['report']['history']) if checkpoint is not None else []
    consumed = [] if consumed is None else consumed
    total_steps = protocol['steps']
    first_step = len(consumed) + 1
    checkpoint_every = 100 if total_steps > 120 else 20
    torch.cuda.reset_peak_memory_stats()
    for step, items in enumerate(batches, first_step):
        for layer in offset_layers:
            layer.requires_grad_(step > OFFSET_WARMUP)
        optimizer.zero_grad(set_to_none=True)
        started = time.monotonic()
        log = np.zeros(4)
        for part in detail.original.main.post.frozen.grouped_batches(data, items, MICROBATCH):
            query = detail.original.previous.batch_queries(data, part, device)
            ids = torch.tensor([candidates for _, candidates in part], device=device)
            label = query.new_zeros((*ids.shape, 1))
            label[:, 0] = 1.
            with torch.autocast('cuda', dtype=torch.bfloat16):
                probability = model(query, data['target_masks'], ids)
                loss = F.mse_loss(probability, label.expand_as(probability))
            (loss * (len(part) / len(items))).backward()
            scores = probability.detach().float().mean(-1)
            log += (float(loss.detach()) * len(part), int((scores.argmax(1) == 0).sum()),
                    float(scores[:, 0].sum()), float(scores[:, 1:].amax(-1).sum()))
        nn.utils.clip_grad_norm_(model.parameters(), .5, error_if_nonfinite=True)
        optimizer.step()
        row = dict(zip(('mse', 'top1', 'positive_mean', 'hardest_negative_mean'), (log / len(items)).tolist()))
        row.update(step=step, step_seconds=round(time.monotonic() - started, 3),
                   peak_gib=round(torch.cuda.max_memory_allocated() / 2 ** 30, 3))
        history.append(row)
        consumed.append(items)
        if step == first_step or step % checkpoint_every == 0 or step == total_steps:
            print(json.dumps(row), flush=True)
            protocol = dict(protocol, schedule_sha256=schedule_hash(consumed))
            report = {'protocol': protocol, 'history': history}
            save(model, optimizer, step, report, output / 'CHECKPOINT.pt')
            if step % CURVE_INTERVAL == 0 and step != total_steps:
                save(model, optimizer, step, report, output / f'STEP_{step}.pt')
    if len(history) != total_steps:
        raise RuntimeError(f'Expected {total_steps} updates, got {len(history)}')
    return report


def schedule_hash(items):
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()


def resume_stream(base, audit_data, device, source_step, checkpoint, total_steps):
    data, _, sampler = detail.schedule_inputs(base, audit_data, device)
    old = detail.previous.read(detail.previous.START / 'RESULTS.json')['protocol']
    batch = checkpoint['report']['protocol']['batch']
    stream = detail.residual.local.previous.prior.iter_batches_from(sampler, source_step + old['reader_step'],
                                                                     240 + total_steps, batch)
    discarded = list(islice(stream, 240))
    if schedule_hash(discarded[:120]) != old['schedule_sha256']:
        raise ValueError('The original sparse training schedule changed')
    consumed = list(islice(stream, checkpoint['step']))
    if schedule_hash(consumed) != checkpoint['report']['protocol']['schedule_sha256']:
        raise ValueError('The replayed PARN schedule does not match the checkpoint')
    return data, consumed, stream


@torch.inference_mode()
def evaluate(model, data, rows, device):
    ids = sorted({data['name_index'][name] for row in rows for name in row['candidates']})
    lookup = {key: i for i, key in enumerate(ids)}
    encoded = [model.context(model.encode(part)) for part in data['target_masks'][ids].split(24)]
    bank = tuple(torch.cat(x) for x in zip(*encoded))
    original = {row['index']: row for row in rows}
    items = [(idx, [data['name_index'][n] for n in row['candidates']]) for idx, row in original.items()]
    ranked = []
    for part, query in detail.residual.local.evaluation_batches(data, items, device, 1):
        n = len(part[0][1])
        ids = torch.tensor([lookup[c] for _, group in part for c in group], device=device)
        q = tuple(x.repeat_interleave(n, dim=0) for x in model.context(model.encode(query)))
        probability = model.scores(tuple(x[ids] for x in bank), q).unflatten(0, (len(part), n)).mean(-1).cpu().tolist()
        for (idx, _), values in zip(part, probability):
            row = original[idx]
            ranked.append({'index': idx, 'structure': row['structure'], 'candidates': row['candidates'],
                           'parn': values, 'resolution': int(data['rows'][idx]['resolution']),
                           'bq': row['raw']['native_detail']})
    return ranked


def summarize(rows):
    groups = {'all': rows, **{str(n): [r for r in rows if r['resolution'] == n] for n in (16, 24, 32, 48)}}
    return {name: {'cases': len(group), 'recall': sum(r['structure'] in r['candidates'] for r in group),
                   **{key: sum(r['candidates'][int(np.argmax(r[key]))] == r['structure'] for r in group)
                      for key in ('bq', 'parn')}} for name, group in groups.items()}


@torch.inference_mode()
def benchmark_cpu(model, query, templates):
    before = torch.get_num_threads()
    torch.set_num_threads(4)
    try:
        model = copy.deepcopy(model).cpu().eval()
        query = query.cpu()
        cache = model.context(model.encode(templates.cpu()))
        timings = {}
        for count in (1, 8, 32):
            def cached_score(packet):
                for begin in range(0, count, 8):
                    end = min(count, begin + 8)
                    model.scores(tuple(x[begin:end] for x in cache), tuple(x.expand(end - begin, *x.shape[1:]) for x in packet))
            times, relation_times = [], []
            for repeat in range(8):
                start = time.perf_counter()
                packet = model.context(model.encode(query))
                encoded = time.perf_counter()
                cached_score(packet)
                end = time.perf_counter()
                if repeat >= 2:
                    times.append((end - start) * 1000)
                    relation_times.append((end - encoded) * 1000)
            timings[count] = {'full_with_cached_templates_ms': float(np.median(times)),
                              'relation_only_ms': float(np.median(relation_times))}
        return timings
    finally:
        torch.set_num_threads(before)


def run(args):
    began = time.monotonic()
    output = detail.residual.OUT / args.run
    latest = output / 'CHECKPOINT.pt'
    resuming_here = args.resume is not None and args.resume.resolve() == latest.resolve()
    output.mkdir(parents=True, exist_ok=args.eval_only or resuming_here)
    device, base, audit_data, _, _ = detail.residual.trial.prepare()
    model = PARN().to(device)
    if args.eval_only:
        checkpoint = torch.load(latest, map_location=device, weights_only=True)
        model.load_state_dict(checkpoint['model'])
        report = checkpoint['report']
    else:
        source_step = torch.load(detail.reference.SOURCE, map_location='cpu', weights_only=True)['step']
        checkpoint = None
        consumed = None
        if args.resume is not None:
            checkpoint = torch.load(args.resume, map_location='cpu', weights_only=True)
            if args.steps <= checkpoint['step']:
                raise ValueError('--steps is the target step and must exceed the checkpoint step')
            model.load_state_dict(checkpoint['model'])
            print(json.dumps({'verifying_schedule_through': checkpoint['step'], 'target_step': args.steps}), flush=True)
            data, consumed, batches = resume_stream(base, audit_data, device, source_step, checkpoint, args.steps)
            protocol = dict(checkpoint['report']['protocol'], steps=args.steps, resumed_at=checkpoint['step'],
                            resumed_checkpoint=str(args.resume.resolve()))
        else:
            data, annotation, batches = detail.schedule(base, audit_data, device, source_step, args.steps)
            del annotation
            protocol = {'steps': args.steps, 'batch': len(batches[0]), 'microbatch': MICROBATCH, 'features': WIDTH,
                        'canvas': SIDE, 'input': 'centred padding without scaling', 'offset_warmup': OFFSET_WARMUP,
                        'loss': 'direction-averaged MSE', 'parameters': counts(model), 'initialization': 'from scratch'}
        print(json.dumps(protocol), flush=True)
        report = train(model, data, batches, device, output, protocol, checkpoint=checkpoint, consumed=consumed)
        del data
    validation, _, _ = detail.reference.eval_bank(base, device)
    model.eval()
    reference_path = detail.residual.OUT / 'shared_detail360'
    fixed_rows = {tag: detail.previous.read(reference_path / f'{tag}_ROWS.json') for tag in ('FULL', 'JITTER')}
    curve = []
    for path in sorted(output.glob('STEP_*.pt'), key=lambda p: int(p.stem.split('_')[1])):
        snapshot = torch.load(path, map_location=device, weights_only=True)
        model.load_state_dict(snapshot['model'])
        point = {'step': snapshot['step']}
        for tag, rows in fixed_rows.items():
            point[tag.lower()] = summarize(evaluate(model, validation, rows, device))
        curve.append(point)
        print(json.dumps({'validation_curve': point}), flush=True)
    if curve:
        model.load_state_dict(torch.load(latest, map_location=device, weights_only=True)['model'])
        report['validation_curve'] = curve
    for tag in ('FULL', 'JITTER'):
        rows = evaluate(model, validation, fixed_rows[tag], device)
        (output / f'{tag}_ROWS.json').write_text(json.dumps(rows), encoding='utf-8')
        report[tag.lower()] = summarize(rows)
        print(json.dumps({tag.lower(): report[tag.lower()]}), flush=True)
    ids = [validation['name_index'][n] for n in validation['split']['val'][:32]]
    query = detail.original.base.get_query(validation, rows[0]['index'], device)
    report['cpu_4_threads'] = benchmark_cpu(model, query, validation['target_masks'][ids])
    report['seconds'] = round(time.monotonic() - began, 1)
    print(json.dumps({'cpu_4_threads': report['cpu_4_threads']}), flush=True)
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', default='parn64_120')
    parser.add_argument('--steps', type=int, default=120, help='total optimizer updates, including the resumed prefix')
    parser.add_argument('--resume', type=Path, help='restore the model, optimizer and data sequence from a PARN checkpoint')
    parser.add_argument('--eval-only', action='store_true')
    run(parser.parse_args())
