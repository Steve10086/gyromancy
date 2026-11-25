#!/usr/bin/env python3
"""BQ_TRAN: native-raster, template-conditioned invertible feature alignment.

The continuous coordinate field is a composition of a rigid rotation and
affine coupling maps. Each coupling has an explicit inverse and positive
Jacobian, unlike an unconstrained predicted displacement image. Coordinate
fields are evaluated independently at every feature-map resolution; they
are never resized/interpolated between levels.
"""
from __future__ import annotations

import argparse
import csv
import functools
import hashlib
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'build/topo_research/p4'))
import topo_angle360_supervised as previous
from topo_raster_data import read_mask, foreground_crop
from p4_models import BQModel, BQ_SUM_WIDTHS

OUT = ROOT / 'build/topo_vector_calibration_round10/bq_tran'
SEED = 4401
N_CANDIDATES = 8
CONTROL_POINTS = 8
COUPLINGS = 2
MAX_LOG_SCALE = 0.30
MAX_SHIFT = 0.25


def native_square(mask):
    """Crop foreground then center-pad, without rescaling (minimum 32)."""
    mask = foreground_crop(mask)
    h, w = mask.shape
    side = max(32, h, w)
    out = np.zeros((side, side), dtype=np.uint8)
    y, x = (side-h)//2, (side-w)//2
    out[y:y+h, x:x+w] = mask
    return out


@functools.lru_cache(maxsize=8192)
def load_frame(path):
    return native_square(read_mask(Path(path)))


def as_tensor(array, device):
    return torch.from_numpy(array.copy()).to(device=device, dtype=torch.float32)[None, None]


def unit_grid(h, w, batch, device):
    y = (torch.arange(h, device=device, dtype=torch.float32) + .5) * (2. / h) - 1.
    x = (torch.arange(w, device=device, dtype=torch.float32) + .5) * (2. / w) - 1.
    yy, xx = torch.meshgrid(y, x, indexing='ij')
    return torch.stack((xx, yy), -1).unsqueeze(0).expand(batch, -1, -1, -1)


def sample_curve(values, coordinate):
    # Constant extension preserves continuity and invertibility outside [-1,1].
    grid = torch.stack((coordinate, torch.zeros_like(coordinate)), dim=-1)
    return F.grid_sample(values[:, None, None, :].float(), grid.float(),
                         mode='bilinear', padding_mode='border', align_corners=True)[:, 0]


def transform_grid(params, h, w, inverse=False):
    """Evaluate an exactly invertible continuous coupling composition.

    Rotation is parameterized internally but the externally consumed output is
    one full 2-D field. No angle is supervised or separately used for scoring.
    Inversion is provided for tests and diagnostics.
    """
    batch = params.shape[0]
    grid = unit_grid(h, w, batch, params.device)
    return transform_points(params, grid, inverse=inverse)


def transform_points(params, points, inverse=False):
    # float32 keeps grid geometry stable under mixed-precision training.
    params, points = params.float(), points.float()
    rot = F.normalize(params[:, :2], dim=-1, eps=1e-8)
    # The predictor bias starts at (1,0); avoid a singular zero rotation vector.
    rot = torch.where((params[:, :2].square().sum(-1, keepdim=True) < 1e-12),
                      torch.tensor([1., 0.], device=params.device), rot)
    c, s = rot[:, 0, None, None], rot[:, 1, None, None]
    controls = params[:, 2:].reshape(-1, COUPLINGS, 4, CONTROL_POINTS)
    controls = torch.tanh(controls)
    x, y = points[..., 0], points[..., 1]
    if not inverse:
        x, y = c*x - s*y, s*x + c*y
        for k in range(COUPLINGS):
            ax, bx, ay, by = controls[:, k].unbind(1)
            x = x * torch.exp(MAX_LOG_SCALE * sample_curve(ax, y)) + MAX_SHIFT * sample_curve(bx, y)
            y = y * torch.exp(MAX_LOG_SCALE * sample_curve(ay, x)) + MAX_SHIFT * sample_curve(by, x)
    else:
        for k in reversed(range(COUPLINGS)):
            ax, bx, ay, by = controls[:, k].unbind(1)
            y = (y - MAX_SHIFT * sample_curve(by, x)) * torch.exp(-MAX_LOG_SCALE * sample_curve(ay, x))
            x = (x - MAX_SHIFT * sample_curve(bx, y)) * torch.exp(-MAX_LOG_SCALE * sample_curve(ax, y))
        x, y = c*x + s*y, -s*x + c*y
    return torch.stack((x, y), dim=-1)


class BQTran(nn.Module):
    def __init__(self):
        super().__init__()
        self.bq = BQModel(use_q=False, strides=(1, 2, 2, 2))
        self.bq.relation = nn.Identity()
        self.bq.acceptance = nn.Identity()
        # Input Q, template K/V; both retain a 4x4 spatial layout.
        self.field_position = nn.Linear(2, 128, bias=False)
        self.match_positions = nn.ModuleList(nn.Linear(2, c, bias=False) for c in (32,64,96,128))
        self.field_cross = nn.MultiheadAttention(128, 4, batch_first=True)
        # Preserve all 4x4 positions: averaging here would discard the
        # input/template spatial relationship needed to predict rotation.
        self.field_head = nn.Sequential(nn.Linear(16*256, 192), nn.SiLU(),
                                        nn.Linear(192, 2 + COUPLINGS*4*CONTROL_POINTS))
        nn.init.zeros_(self.field_head[-1].weight)
        nn.init.zeros_(self.field_head[-1].bias)
        with torch.no_grad():
            self.field_head[-1].bias[0] = 1.
        self.readout = nn.Sequential(nn.Linear(BQ_SUM_WIDTHS, 256), nn.SiLU(),
                                     nn.Dropout(.1), nn.Linear(256, 1))

    def encode(self, image):
        return self.bq.encode(image, None)

    def field_tokens(self, feature):
        pooled = F.adaptive_avg_pool2d(feature, (4, 4))
        coords = unit_grid(4, 4, pooled.shape[0], pooled.device).flatten(1, 2)
        return pooled.flatten(2).transpose(1, 2) + self.field_position(coords)

    def field_parameters(self, query, template):
        q = self.field_tokens(query[-1])
        t = self.field_tokens(template[-1])
        if q.shape[0] == 1 and t.shape[0] > 1:
            q = q.expand(t.shape[0], -1, -1)
        output, _ = self.field_cross(q, t, t, need_weights=False)
        return self.field_head(torch.cat((q, output), -1).flatten(1))

    def score_encoded(self, query, template, return_field=False):
        params = self.field_parameters(query, template)
        summaries = []
        for qm, tm, attention, pool, position in zip(query, template, self.bq.cross, self.bq.pools, self.match_positions):
            grid = transform_grid(params, qm.shape[-2], qm.shape[-1])
            source = qm.expand(params.shape[0], -1, -1, -1) if qm.shape[0] == 1 else qm
            aligned = F.grid_sample(source.float(), grid, mode='bilinear',
                                    padding_mode='zeros', align_corners=False)
            q = aligned.flatten(2).transpose(1, 2)
            # Cacheable template features; limit K/V to 16x16 at the finest
            # level. Input Q keeps every native-resolution feature position.
            if max(tm.shape[-2:]) > 16:
                tm = F.adaptive_avg_pool2d(tm, (16, 16))
            t = tm.flatten(2).transpose(1, 2)
            # Both coordinate grids are in the aligned template reference frame.
            qcoords = unit_grid(aligned.shape[-2], aligned.shape[-1], 1, aligned.device).flatten(1,2)
            tcoords = unit_grid(tm.shape[-2], tm.shape[-1], 1, tm.device).flatten(1,2)
            q = q + position(qcoords)
            t = t + position(tcoords)
            summaries.append(pool(attention(q, t)))
        logits = self.readout(torch.cat(summaries, -1)).squeeze(-1)
        return (logits, params) if return_field else logits

    def forward(self, query, templates):
        return self.score_encoded(self.encode(query), self.encode(templates), return_field=True)


def load_metadata(device):
    corpus = previous.CORPUS
    with (corpus/'manifest.tsv').open(encoding='utf8', newline='') as stream:
        rows = list(csv.DictReader(stream, delimiter='\t'))
    split = json.loads((corpus/'split.json').read_text(encoding='utf8'))
    names = sorted(split['train'] + split['val'])
    groups = {name: [] for name in names}
    template_paths = {}
    for i, row in enumerate(rows):
        groups[row['structure']].append(i)
        template_paths[row['structure']] = corpus / row['template_path']
    if len(rows) != 57600 or len(split['train']) != 320 or len(split['val']) != 80:
        raise ValueError('unexpected previous pretraining corpus or split')
    # Template native crops currently fit 32x32, but keep this dynamic and
    # explicitly fail rather than silently resize a larger future template.
    templates = [load_frame(str(template_paths[name])) for name in names]
    sizes = {a.shape for a in templates}
    if len(sizes) != 1:
        raise ValueError(f'template sizes differ; add size-bucketed batching: {sizes}')
    return {'rows': rows, 'split': split, 'names': names, 'groups': groups,
            'name_index': {n: i for i, n in enumerate(names)},
            'templates': torch.from_numpy(np.stack(templates)[:, None]).to(device),
            'corpus': corpus}


def sample_queries(data, step):
    rng = np.random.default_rng([SEED, step])
    names = data['split']['train']
    choices = rng.choice(np.asarray(names, dtype=object), 4, replace=False)
    result = []
    for structure in choices:
        negatives = [n for n in names if n != structure]
        for case in rng.choice(data['groups'][str(structure)], 4, replace=False):
            selected = [str(structure)] + list(rng.choice(negatives, N_CANDIDATES-1, replace=False))
            result.append((int(case), [data['name_index'][str(n)] for n in selected]))
    return result


def get_query(data, case, device):
    return as_tensor(load_frame(str(data['corpus'] / data['rows'][case]['image_path'])), device)


def take(maps, index):
    return [m[index] for m in maps]


def evaluate(model, data, indices, device, chunk=8, csv_path=None):
    model.eval()
    candidates = sorted(data['split']['val'])
    ids = torch.tensor([data['name_index'][n] for n in candidates], device=device)
    output = []
    with torch.inference_mode():
        template_maps = model.encode(data['templates'][ids].float())
        for i, case in enumerate(indices):
            query = model.encode(get_query(data, int(case), device))
            scores = []
            for start in range(0, len(candidates), chunk):
                scores.append(model.score_encoded(query, take(template_maps, slice(start, start+chunk))).float().cpu())
            scores = torch.cat(scores).numpy()
            row = data['rows'][int(case)]
            order = np.argsort(-scores)
            rank = int(np.flatnonzero(order == candidates.index(row['structure']))[0])+1
            output.append({'structure': row['structure'], 'source_case': row['source_case'],
                           'variant': int(row['variant']), 'resolution': int(row['resolution']),
                           'angle': float(row['angle']), 'rank': rank,
                           'predicted_structure': candidates[int(order[0])]})
            if (i+1) % 80 == 0:
                print(json.dumps({'eval_cases': i+1, 'total': len(indices)}), flush=True)
    def stats(items):
        return {'count': len(items), 'top1': sum(x['rank'] == 1 for x in items),
                'top3': sum(x['rank'] <= 3 for x in items)}
    result = {'all': stats(output),
              'original_exact_45': stats([r for r in output if r['variant'] == 0 and abs(r['angle']-45.) < 1e-6]),
              'by_resolution': {str(n): stats([r for r in output if r['resolution'] == n])
                                for n in (16,24,32,48,64,128)}}
    if csv_path and output:
        with csv_path.open('w', encoding='utf8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(output[0]))
            writer.writeheader(); writer.writerows(output)
    return result


def self_test(device):
    torch.manual_seed(SEED)
    p = torch.randn(8, 2+COUPLINGS*4*CONTROL_POINTS, device=device) * .7
    p[:, 0] += 1
    points = unit_grid(17, 19, 8, device)
    warped = transform_points(p, points)
    recovered = transform_points(p, warped, inverse=True)
    inverse_error = (points-recovered).abs().max().item()
    if inverse_error > 2e-5:
        raise AssertionError(f'inverse field error: {inverse_error}')
    # Finite-difference geometric audit, away from the image interpolation
    # boundary. This supplements, rather than replaces, the analytic inverse.
    eps = 1e-4
    dx = torch.zeros_like(points); dx[..., 0] = eps
    dy = torch.zeros_like(points); dy[..., 1] = eps
    vx = (transform_points(p, points+dx)-transform_points(p, points-dx))/(2*eps)
    vy = (transform_points(p, points+dy)-transform_points(p, points-dy))/(2*eps)
    determinant = vx[...,0]*vy[...,1]-vx[...,1]*vy[...,0]
    min_det = determinant.min().item()
    if min_det <= 0:
        raise AssertionError(f'non-positive finite-difference Jacobian: {min_det}')
    rotation = torch.zeros(1, p.shape[1], device=device); rotation[:,1] = 1
    grid = unit_grid(7, 7, 1, device)
    rotated = transform_points(rotation, grid)
    rotation_error = max((rotated[...,0]+grid[...,1]).abs().max().item(),
                         (rotated[...,1]-grid[...,0]).abs().max().item())
    if rotation_error > 1e-6: raise AssertionError(f'90-degree rotation error: {rotation_error}')
    model = BQTran().to(device).train()
    q = (torch.rand(1, 1, 48, 48, device=device) > .85).float()
    t = (torch.rand(8, 1, 32, 32, device=device) > .85).float()
    logits, params = model(q, t)
    target = torch.zeros_like(logits); target[0] = 1
    loss = F.binary_cross_entropy_with_logits(logits.float(), target)
    loss.backward()
    grad = model.field_head[-1].weight.grad
    if grad is None or not torch.isfinite(grad).all() or grad.norm() <= 0:
        raise AssertionError('match loss does not reach transform field')
    model.eval()
    with torch.no_grad():
        a = model.score_encoded(model.encode(q), model.encode(t))
        qm, tm = model.encode(q), model.encode(t)
        b = torch.cat([model.score_encoded(qm, take(tm, slice(i, i+2))) for i in range(0, 8, 2)])
        parity = (a-b).abs().max().item()
    if parity > 1e-4: raise AssertionError(f'cache/chunk mismatch {parity}')
    print(json.dumps({'inverse_error': inverse_error, 'min_jacobian':min_det,
                      'rotation_90_error':rotation_error, 'field_gradient_norm': grad.norm().item(),
                      'cache_chunk_error': parity, 'logits': list(logits.shape),
                      'parameters': sum(x.numel() for x in model.parameters())}), flush=True)


def train(args):
    device = torch.device(args.device)
    torch.set_num_threads(1)
    previous.seed_everything(SEED)
    OUT.mkdir(parents=True, exist_ok=True)
    if any((OUT / n).exists() for n in ('BEST.pt', 'METRICS.json', 'RUNNING.json')):
        raise FileExistsError('refusing to overwrite BQ_TRAN experiment')
    data = load_metadata(device)
    model = BQTran().to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=previous.BQ_LR, weight_decay=previous.BQ_WD)
    scaler = torch.amp.GradScaler('cuda', enabled=device.type == 'cuda')
    selection_rng = np.random.default_rng(SEED)
    subset = [int(i) for name in sorted(data['split']['val'])
              for i in selection_rng.choice(data['groups'][name], size=4, replace=False)]
    history, bestkey, beststep, stale, start = [], None, 0, 0, time.time()
    (OUT/'RUNNING.json').write_text(json.dumps({'seed':SEED,'candidates':N_CANDIDATES,
        'loss':'BCEWithLogits: positive=1, each negative=0', 'from_scratch':True,
        'pretraining_only':True,'max_steps':args.max_steps,'selection_cases':len(subset),
        'input':'native foreground crop, square pad, minimum 32; no resize',
        'template_kv_cap':'16x16 per level','angle_supervision':False,
        'field':'single composed invertible continuous coordinate field'},indent=2),encoding='utf8')
    for step in range(args.max_steps+1):
        if step % previous.EVAL_EVERY == 0:
            stats = evaluate(model, data, subset, device, chunk=args.eval_chunk)
            record = {'step':step, **stats}; history.append(record)
            print(json.dumps({'selection':record}),flush=True)
            key=(stats['all']['top1'],stats['all']['top3'],-step)
            if bestkey is None or key > bestkey:
                bestkey, beststep, stale = key, step, 0
                best = {k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
                torch.save({'model':best,'step':step,'architecture':'BQ_TRAN','selection':record}, OUT/'BEST.pt')
            else:
                stale += 1
                if stale >= previous.PATIENCE and step >= 100: break
        if step == args.max_steps: break
        for group in opt.param_groups:
            group['lr'] = previous.lr_at(step,args.max_steps,previous.BQ_LR,previous.BQ_WARMUP)
        items = sample_queries(data,step)
        model.train(); opt.zero_grad(set_to_none=True)
        losses=[]
        for case,tids in items:
            query = get_query(data,case,device)
            template = data['templates'][torch.tensor(tids,device=device)].float()
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                logits, params = model(query,template)
                target = torch.zeros_like(logits, dtype=torch.float32); target[0] = 1.
                loss = F.binary_cross_entropy_with_logits(logits.float(), target)
                # Keep nonrigid local deformation modest; rotation is unconstrained.
                regularizer = 1e-3 * params[:,2:].float().square().mean()
                total = loss + regularizer
            if not torch.isfinite(total): raise ValueError(f'nonfinite loss at {step}')
            scaler.scale(total/len(items)).backward()
            losses.append(float(loss.detach()))
        scaler.unscale_(opt)
        norm = torch.nn.utils.clip_grad_norm_(model.parameters(), previous.BQ_CLIP, error_if_nonfinite=False)
        if not torch.isfinite(norm): raise ValueError(f'nonfinite gradients at {step}')
        scaler.step(opt); scaler.update()
        if (step+1)%10 == 0:
            print(json.dumps({'train_step':step+1,'bce':float(np.mean(losses)),
                              'seconds':round(time.time()-start,1)}),flush=True)
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location=device,weights_only=False)['model'])
    indices = previous.select_indices(data,'val')
    metrics = evaluate(model,data,indices,device,chunk=args.eval_chunk,csv_path=OUT/'VAL_PREDICTIONS.csv')
    report={'architecture':'BQ_TRAN','steps_completed':step,'best_step':beststep,'selection_history':history,
            'val':metrics,'seed':SEED,'pretraining_only':True,'trained_from_scratch':True,
            'candidate_count':N_CANDIDATES,'loss':'BCEWithLogits, positive 1 and negatives 0',
            'angle_supervision':False,'elapsed_seconds':time.time()-start,
            'manifest_sha256':hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest()}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink()
    print('BQ_TRAN_COMPLETE',flush=True)


def preflight(device):
    torch.set_num_threads(1); previous.seed_everything(SEED)
    data = load_metadata(device); model = BQTran().to(device).train()
    opt = torch.optim.AdamW(model.parameters(), lr=previous.BQ_LR, weight_decay=previous.BQ_WD)
    scaler = torch.amp.GradScaler('cuda',enabled=device.type == 'cuda')
    items = sample_queries(data,0); opt.zero_grad(set_to_none=True)
    started = time.time(); losses=[]; sizes=[]
    if device.type == 'cuda': torch.cuda.reset_peak_memory_stats()
    for case,tids in items:
        q=get_query(data,case,device); sizes.append(q.shape[-1])
        t=data['templates'][torch.tensor(tids,device=device)].float()
        with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
            logits,params=model(q,t); target=torch.zeros_like(logits,dtype=torch.float32);target[0]=1
            loss=F.binary_cross_entropy_with_logits(logits.float(),target)+1e-3*params[:,2:].float().square().mean()
        scaler.scale(loss/len(items)).backward();losses.append(float(loss.detach()))
    scaler.unscale_(opt)
    norm=torch.nn.utils.clip_grad_norm_(model.parameters(),previous.BQ_CLIP,error_if_nonfinite=True)
    scaler.step(opt);scaler.update()
    if device.type == 'cuda': torch.cuda.synchronize()
    print(json.dumps({'train_cases':len(items),'candidates':N_CANDIDATES,'input_sides':sizes,
                      'mean_loss':float(np.mean(losses)),'gradient_norm':float(norm),
                      'seconds':round(time.time()-started,2),
                      'peak_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None}),flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--device',default='cuda')
    parser.add_argument('--max-steps',type=int,default=2000)
    parser.add_argument('--eval-chunk',type=int,default=8)
    parser.add_argument('--self-test',action='store_true')
    parser.add_argument('--preflight',action='store_true')
    args=parser.parse_args()
    if args.self_test:
        torch.set_num_threads(1); self_test(torch.device(args.device))
    elif args.preflight: preflight(torch.device(args.device))
    else: train(args)


if __name__ == '__main__': main()
