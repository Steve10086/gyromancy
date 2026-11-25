#!/usr/bin/env python3
"""Compare the integrated encoder against the pristine RSESF author source.

CUDA is required by the author's unmodified implementation. No model is
trained and no optimizer step is performed. Outputs are written under build/.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import tarfile
import types
from unittest.mock import patch

import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
AUTHOR = ROOT/'build/topo_vector_calibration_round10/external_RSESF'
OUT = ROOT/'build/topo_vector_calibration_round10/rsesf_author_verification'
PRISTINE = OUT/'pristine'
COMMIT = 'ba8b699f02555ee4b00e8c067f4a9cfcdd916970'


def pristine_snapshot():
    head = subprocess.check_output(['git', '-C', str(AUTHOR), 'rev-parse', 'HEAD'], text=True).strip()
    if head != COMMIT:
        raise RuntimeError(f'RSESF checkout commit changed: {head}')
    data = subprocess.check_output(['git', '-C', str(AUTHOR), 'archive', COMMIT, 'srf', 'models/unet_parts.py'])
    PRISTINE.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        for entry in archive:
            if not entry.isfile():
                continue
            dest = (PRISTINE / entry.name).resolve()
            if not dest.is_relative_to(PRISTINE.resolve()):
                raise RuntimeError('unsafe archive path')
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.extractfile(entry).read())


def original_parts():
    sys.path.insert(0, str(PRISTINE))
    substitutes = {'cv2': types.ModuleType('cv2')}
    e = types.ModuleType('e2cnn')
    e.nn, e.gspaces = types.ModuleType('e2cnn.nn'), types.ModuleType('e2cnn.gspaces')
    substitutes['e2cnn'] = e
    spec = importlib.util.spec_from_file_location('pristine_unet_parts', PRISTINE/'models/unet_parts.py')
    parts = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, substitutes):
        spec.loader.exec_module(parts)
    return parts


def pristine_encoder():
    parts = original_parts()
    angles = [torch.tensor(i*math.pi/4) for i in range(8)]
    def args(offset):
        return dict(init_order=2, init_scale=.65, srf='r', share_alpha=True,
                    Min=.4+torch.tensor([(i+offset)/2.5 for i in range(4)]),
                    Max=.4+torch.tensor([(i+offset+1)/2.5 for i in range(4)]),
                    learn_sigma=True, angles=angles, n_scales=4, rotation_size=1, k=2.5)
    return nn.ModuleList([parts.DoubleConv(1, 24, first=True, **args(0)),
                          parts.Down(24, 48, **args(0)),
                          parts.Down(48, 96, **args(1)),
                          parts.Down(96, 192, **args(1))]).cuda().eval()


def group_bounds(encoder):
    return {n: {'min': m.Min.detach().cpu(), 'max': m.Max.detach().cpu()}
            for n, m in encoder.named_modules() if hasattr(m, 'Min') and hasattr(m, 'Max')}


def save_worker(kind):
    torch.set_num_threads(4)
    torch.backends.cudnn.benchmark = False
    torch.backends.cudnn.deterministic = True
    bundle = torch.load(OUT/'inputs_and_weights.pt', map_location='cpu', weights_only=False)
    if kind == 'original':
        encoder = pristine_encoder()
        state = {k: v for k, v in bundle['weights'].items() if not (k.endswith('.Min') or k.endswith('.Max'))}
        encoder.load_state_dict(state, strict=True)
    else:
        from topo_bq_rsesf_author_adapter import RSESFAuthorEncoderGroupField
        model = RSESFAuthorEncoderGroupField().cuda().eval()
        encoder = nn.ModuleList([model.stem, *model.stages]).eval()
        encoder.load_state_dict(bundle['weights'], strict=True)
    outputs = {}
    with torch.inference_mode():
        for name, image in bundle['inputs'].items():
            value = image.cuda()
            layers = []
            for layer in encoder:
                value = layer(value)
                layers.append(value.detach().cpu())
            outputs[name] = layers
    # Single-image gradient check in eval mode; no optimizer or training.
    image = bundle['inputs']['real_32'].cuda().requires_grad_(True)
    value = image
    encoder.zero_grad(set_to_none=True)
    for layer in encoder:
        value = layer(value)
    loss = value.square().mean()
    loss.backward()
    gradients = {name: None if param.grad is None else param.grad.detach().cpu()
                 for name, param in encoder.named_parameters()}
    torch.save({'outputs': outputs, 'gradients': gradients, 'input_gradient': image.grad.cpu(),
                'loss': float(loss.detach()), 'bounds': group_bounds(encoder)}, OUT/f'{kind}.pt')
    print(json.dumps({'worker': kind, 'inputs': list(outputs), 'loss': float(loss.detach())}), flush=True)


def stats(a, b):
    if a.shape != b.shape:
        raise AssertionError(f'shape mismatch: {a.shape}, {b.shape}')
    if not torch.isfinite(a).all() or not torch.isfinite(b).all():
        raise AssertionError('non-finite comparison values')
    diff = (a-b).float()
    return {'shape': list(a.shape), 'max_abs_error': float(diff.abs().max()),
            'relative_l2_error': float(diff.norm()/b.float().norm().clamp_min(1e-20))}


def attention_check():
    from topo_bq_rsesf_author_adapter import RSESFAuthorEncoderGroupField
    torch.manual_seed(781)
    model = RSESFAuthorEncoderGroupField().cuda().eval()
    q = torch.randn(1, 16, 32, 128, device='cuda')
    t = torch.randn_like(q)
    layer = model.field_cross
    b, nq, groups, dim = q.shape
    nt, heads, d = t.shape[1], layer.num_heads, dim//layer.num_heads
    Wq, Wk, Wv = layer.in_proj_weight.chunk(3)
    bq, bk, bv = layer.in_proj_bias.chunk(3)
    def split(z, w, bias):
        return F.linear(z.reshape(b, -1, dim), w, bias).reshape(b, -1, heads, d).transpose(1, 2)
    with torch.inference_mode():
        actual = model.cross_group_tokens(q, t)
        qh, kh, vh = split(q, Wq, bq), split(t, Wk, bk), split(t, Wv, bv)
        # Build the relative bias independently using explicit token labels.
        rot = torch.arange(8, device='cuda').repeat_interleave(4).repeat(nq)
        sc = torch.arange(4, device='cuda').repeat(8).repeat(nq)
        diff_r = (rot[None, :] - rot[:, None]) % 8
        diff_s = sc[None, :] - sc[:, None] + 3
        bias = model.group_bias[:, diff_r, diff_s][None]
        weights = torch.softmax((qh@kh.transpose(-2, -1))/math.sqrt(d)+bias, dim=-1)
        output = (weights@vh).transpose(1, 2).reshape(b, nq*groups, dim)
        manual = F.linear(output, layer.out_proj.weight, layer.out_proj.bias).reshape_as(actual)
    return stats(actual.cpu(), manual.cpu())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--worker', choices=('integrated', 'original'))
    args = parser.parse_args()
    if not torch.cuda.is_available():
        raise RuntimeError('the pristine author implementation requires CUDA')
    OUT.mkdir(parents=True, exist_ok=True)
    if args.worker:
        save_worker(args.worker)
        return
    pristine_snapshot()
    from topo_bq_rsesf_author_adapter import RSESFAuthorEncoderGroupField
    import topo_bq_shared_field_cpu as bench
    torch.manual_seed(2048)
    model = RSESFAuthorEncoderGroupField().eval()
    encoder = nn.ModuleList([model.stem, *model.stages])
    images, _ = bench.sample_inputs()
    inputs = {f'real_{n}': torch.from_numpy(images[n].copy()).float() for n in (32, 61, 125)}
    x = F.pad(inputs['real_61'], (17, 18, 17, 18))
    def transform(a, angle=0., scale=1.):
        c, s = math.cos(angle)/scale, math.sin(angle)/scale
        theta = torch.tensor([[[c, -s, 0.], [s, c, 0.]]])
        return F.grid_sample(a, F.affine_grid(theta, a.shape, align_corners=True), align_corners=True)
    inputs['real_45deg'] = transform(x, math.pi/4)
    inputs['real_scale14'] = transform(x, scale=1.4)
    torch.save({'weights': encoder.state_dict(), 'inputs': inputs}, OUT/'inputs_and_weights.pt')
    for kind in ('integrated', 'original'):
        subprocess.run([sys.executable, str(Path(__file__).resolve()), '--worker', kind], check=True, cwd=ROOT)
    integrated = torch.load(OUT/'integrated.pt', map_location='cpu', weights_only=False)
    original = torch.load(OUT/'original.pt', map_location='cpu', weights_only=False)
    if integrated['gradients'].keys() != original['gradients'].keys() or integrated['bounds'].keys() != original['bounds'].keys():
        raise AssertionError('parameter/bounds lists differ')
    result = {'commit': COMMIT, 'device': torch.cuda.get_device_name(),
              'scope': 'first four UNet encoder blocks, width 24, 8 orientations, 4 scales; fixed identical weights; inference and one backward',
              'forward': {}, 'gradients': {}, 'scale_bounds': {},
              'loss': {'integrated': integrated['loss'], 'original': original['loss']}}
    for name in inputs:
        result['forward'][name] = [stats(a, b) for a, b in zip(integrated['outputs'][name], original['outputs'][name])]
    for name, a in integrated['gradients'].items():
        b = original['gradients'][name]
        if a is None or b is None:
            if a is not b:
                raise AssertionError(f'gradient presence differs: {name}')
            result['gradients'][name] = None
        else:
            result['gradients'][name] = stats(a, b)
    result['input_gradient'] = stats(integrated['input_gradient'], original['input_gradient'])
    for name, v in integrated['bounds'].items():
        result['scale_bounds'][name] = {k: stats(v[k], original['bounds'][name][k]) for k in ('min', 'max')}
    result['manual_attention'] = attention_check()
    (OUT/'COMPARISON.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    forward_max = max(x['max_abs_error'] for layers in result['forward'].values() for x in layers)
    grad_max = max(x['max_abs_error'] for x in result['gradients'].values() if x is not None)
    bound_max = max(x['max_abs_error'] for bounds in result['scale_bounds'].values() for x in bounds.values())
    print(json.dumps({'forward_max_abs': forward_max, 'gradient_max_abs': grad_max,
                      'input_gradient': result['input_gradient'], 'scale_bounds_max_abs': bound_max,
                      'manual_attention': result['manual_attention']}), flush=True)
    if forward_max > 1e-5 or grad_max > 1e-5 or bound_max != 0. or result['manual_attention']['relative_l2_error'] > 1e-5:
        raise AssertionError('author reference comparison did not meet tolerance')


if __name__ == '__main__':
    main()
