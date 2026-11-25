#!/usr/bin/env python3
"""Shared 8x8 self-attention before cross-attention and one invertible field.

Uses the previous standalone-field reconstruction/angle training protocol.
The same contextualization weights are shared by input and template.
"""
from __future__ import annotations

import argparse
import json
import math
import time

import numpy as np
import onnxruntime as ort
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_shared_field_angle_reconstruct as previous

base = previous.base
shared = previous.shared
OUT = base.ROOT/'build/topo_vector_calibration_round10/bq_shared_field8_global_reconstruct'


class GlobalFieldReconstruction(previous.SharedFieldReconstruction):
    architecture_name = 'shared_direction_stem_field_8x8_global_self_attention'
    experiment_config = {
        'global_context':'one 4-head 64-channel 8x8 self-attention with residual and LayerNorm',
        'global_context_sharing':'same weights for input and template; template context and K/V cacheable',
        'separate_global_encoder':False,
        'comparison':'same data, losses, schedule and selection as bq_shared_field8_angle_reconstruct',
    }

    def __init__(self):
        super().__init__()
        self.context_attention = nn.MultiheadAttention(64, 4, batch_first=True)
        self.context_norm = nn.LayerNorm(64)

    def contextualize(self, tokens):
        output, _ = self.context_attention(tokens, tokens, tokens, need_weights=False)
        return self.context_norm(tokens + output)

    def tokens(self, image):
        return self.contextualize(super().tokens(image))


class ContextOnly(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.attention = model.context_attention
        self.norm = model.context_norm

    def forward(self, tokens):
        output, _ = self.attention(tokens, tokens, tokens, need_weights=False)
        return self.norm(tokens + output)


def benchmark():
    torch.set_num_threads(4)
    base.previous.seed_everything(base.SEED)
    OUT.mkdir(parents=True, exist_ok=True)
    model = GlobalFieldReconstruction().eval()
    module = ContextOnly(model).eval()
    tokens = torch.randn(1,64,64)
    path = OUT/'context_cpu.onnx'
    # Export the explicit attention operations; template computation is cached.
    torch.backends.mha.set_fastpath_enabled(False)
    torch.onnx.export(module, (tokens,), str(path), input_names=['tokens'], output_names=['context'],
                      opset_version=17, do_constant_folding=True, dynamo=False)
    options = shared.ort_options(4)
    options.add_session_config_entry('session.intra_op.allow_spinning', '0')
    session = ort.InferenceSession(str(path), sess_options=options, providers=['CPUExecutionProvider'])
    with torch.inference_mode():
        expected = module(tokens).numpy()
    array = tokens.numpy()
    actual = session.run(None, {'tokens':array})[0]
    error = float(np.abs(actual-expected).max())
    if error > 1e-4:
        raise AssertionError(f'context ONNX mismatch: {error}')
    timings = shared.timing(lambda:session.run(None, {'tokens':array}), 100, warmup=10)
    report = {'scope':'one uncached input 8x8 token self-attention and layer norm only; excludes encoder, field, scorer, Java and caching',
              'template_context_and_kv':'precomputed, not timed', 'threads':4,
              'ort':'CPU BASIC, idle session spinning disabled', 'parity_max_abs':error,
              'added_parameters':sum(p.numel() for p in module.parameters()), 'timing':timings}
    (OUT/'CPU_CONTEXT_BENCHMARK.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps(report),flush=True)


def preflight(device):
    torch.set_num_threads(1)
    base.previous.seed_everything(base.SEED)
    data = previous.reconstruction.prepare(base.load_metadata(device),device)
    model = GlobalFieldReconstruction().to(device)
    items = previous.reconstruction.sample_queries(data, 0)
    chunks = previous.batching.split_batches(data, items)
    if len(items)!=256 or max(len(c) for _,c in chunks)<=16:
        raise AssertionError('effective batch or parallelism mismatch')
    # Verify one output token can depend on a distinct input token.
    tokens=torch.randn(1,64,64,device=device,requires_grad=True)
    other_gradient=torch.autograd.grad(model.contextualize(tokens)[0,0,0], tokens)[0][0,1:]
    if not torch.isfinite(other_gradient).all() or float(other_gradient.norm()) <= 1e-8:
        raise AssertionError('self-attention did not mix different spatial positions')
    small=next(c[:2] for _,c in chunks if len(c)>=2)
    model.eval()
    dice, geometry, regularizer, angle=previous.losses(model,data,small,device)
    weights=(model.context_attention.in_proj_weight, model.stem.coefficients, model.field_head[-1].weight)
    grads=torch.autograd.grad(angle,weights,retain_graph=True)
    if any(not torch.isfinite(g).all() or float(g.norm())<=0 for g in grads):
        raise AssertionError('angle loss did not reach the shared contextualizer, stem and field output')
    geom_grad=torch.autograd.grad(dice+geometry,model.context_attention.in_proj_weight)[0]
    if not torch.isfinite(geom_grad).all() or float(geom_grad.norm())<=0:
        raise AssertionError('reconstruction loss did not reach shared self-attention')
    opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    if device.type=='cuda':
        torch.cuda.reset_peak_memory_stats()
    start=time.time()
    metrics=previous.do_step(model,data,items,opt,scaler,device)
    if device.type=='cuda':
        torch.cuda.synchronize()
    print(json.dumps({'cross_position_gradient_norm':float(other_gradient.norm()),
        'angle_grad_context':float(grads[0].norm()), 'angle_grad_stem':float(grads[1].norm()),
        'angle_grad_field':float(grads[2].norm()), 'reconstruction_grad_context':float(geom_grad.norm()),
        'full_step':metrics, 'peak_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None,
        'seconds':round(time.time()-start,2)}),flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--device',default='cuda')
    parser.add_argument('--max-steps',type=int,default=400)
    parser.add_argument('--preflight',action='store_true')
    parser.add_argument('--benchmark',action='store_true')
    args=parser.parse_args()
    if args.benchmark:
        benchmark()
    elif args.preflight:
        preflight(torch.device(args.device))
    else:
        previous.OUT=OUT
        previous.SharedFieldReconstruction=GlobalFieldReconstruction
        previous.train(args)


if __name__=='__main__':
    main()
