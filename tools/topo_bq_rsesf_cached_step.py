#!/usr/bin/env python3
"""Experimental exact batch-level reuse of RSESF's differentiable filters."""
from __future__ import annotations

import json
import numpy as np
import torch

import topo_bq_tran_reconstruct as original


def do_step(model, data, items, opt, scaler, device):
    chunks = original.batching.split_batches(data, items)
    for retry in range(16):
        model.train()
        opt.zero_grad(set_to_none=True)
        values = np.zeros(3)
        model.begin_step()
        try:
            for index, (side, chunk) in enumerate(chunks):
                with torch.autocast(device_type='cuda', dtype=torch.float16, enabled=device.type == 'cuda'):
                    pixel, geom, reg = original.losses(model, data, chunk, device)
                    total = pixel + original.GEOMETRY_WEIGHT*geom + original.FIELD_WEIGHT*reg
                if not torch.isfinite(total):
                    raise ValueError('non-finite reconstruction loss')
                scaler.scale(total*(len(chunk)/len(items))).backward(retain_graph=index+1 < len(chunks))
                values += np.array([float(x.detach()) for x in (pixel, geom, reg)])*len(chunk)/len(items)
        finally:
            model.end_step()
        scaler.unscale_(opt)
        norm = torch.nn.utils.clip_grad_norm_(model.parameters(), original.base.previous.BQ_CLIP,
                                               error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():
                raise ValueError('non-finite gradient')
            old = scaler.get_scale()
            scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry': retry+1, 'old_scale': old}), flush=True)
            continue
        scaler.step(opt)
        scaler.update()
        return {'dice_loss': float(values[0]), 'symmetric_distance': float(values[1]),
                'field_unweighted': float(values[2]), 'gradient_norm': float(norm),
                'cases': len(items), 'parallel_cases_max': max(len(z) for _, z in chunks),
                'chunks': [{'side': s, 'cases': len(z)} for s, z in chunks],
                'overflow_retries': retry}
    raise RuntimeError('AMP failed to stabilize')


def delayed_step(model, data, items, opt, scaler, device):
    """Same objective, summing filter gradients before basis backpropagation."""
    chunks = original.batching.split_batches(data, items)
    for retry in range(16):
        model.train()
        opt.zero_grad(set_to_none=True)
        values = np.zeros(3)
        model.begin_step()
        try:
            for side, chunk in chunks:
                with torch.autocast(device_type='cuda', dtype=torch.float16, enabled=device.type == 'cuda'):
                    pixel, geom, reg = original.losses(model, data, chunk, device)
                    total = pixel + original.GEOMETRY_WEIGHT*geom + original.FIELD_WEIGHT*reg
                if not torch.isfinite(total):
                    raise ValueError('non-finite reconstruction loss')
                scaler.scale(total*(len(chunk)/len(items))).backward()
                values += np.array([float(x.detach()) for x in (pixel, geom, reg)])*len(chunk)/len(items)
            model.finish_filter_backward()
        finally:
            model.end_step()
        scaler.unscale_(opt)
        norm = torch.nn.utils.clip_grad_norm_(model.parameters(), original.base.previous.BQ_CLIP,
                                               error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():
                raise ValueError('non-finite gradient')
            old = scaler.get_scale()
            scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry': retry+1, 'old_scale': old}), flush=True)
            continue
        scaler.step(opt)
        scaler.update()
        return {'dice_loss': float(values[0]), 'symmetric_distance': float(values[1]),
                'field_unweighted': float(values[2]), 'gradient_norm': float(norm),
                'cases': len(items), 'parallel_cases_max': max(len(z) for _, z in chunks),
                'chunks': [{'side': s, 'cases': len(z)} for s, z in chunks],
                'overflow_retries': retry}
    raise RuntimeError('AMP failed to stabilize')
