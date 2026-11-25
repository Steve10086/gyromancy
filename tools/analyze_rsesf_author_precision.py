#!/usr/bin/env python3
"""Compare FP16 and FP32 gradients on identical real reconstruction pairs.

One small microbatch per input size, using the saved 400-step model and final
GradScaler scale. This is a numerical diagnostic, not a training run.
"""
from __future__ import annotations

import json

import torch

import topo_bq_tran_reconstruct as base
import topo_bq_rsesf_shared_kernels as rsesf
import topo_bq_rsesf_author_full as run

OUT = base.base.ROOT/'build/topo_vector_calibration_round10/bq_tran_rsesf_author_400_v2/field_diagnostic'


def compare(amp, full):
    a, b = amp.flatten().double(), full.flatten().double()
    finite = torch.isfinite(a) & torch.isfinite(b)
    if not finite.all():
        return {'count': b.numel(), 'finite_fraction': float(finite.double().mean()),
                'amp_nonfinite': int((~torch.isfinite(a)).sum()),
                'fp32_nonfinite': int((~torch.isfinite(b)).sum()),
                'relative_l2_error': None, 'cosine_similarity': None}
    diff = (a-b).norm()
    denominator = b.norm().clamp_min(1e-20)
    significant = b.abs() > 1e-9
    cosine = torch.dot(a,b)/(a.norm()*b.norm()).clamp_min(1e-20)
    return {'count': b.numel(), 'finite_fraction': 1., 'amp_norm': float(a.norm()), 'fp32_norm': float(b.norm()),
            'relative_l2_error': float(diff/denominator), 'cosine_similarity': float(cosine),
            'amp_zero_fraction': float((a==0).double().mean()),
            'fp32_zero_fraction': float((b==0).double().mean()),
            'fp32_significant_but_amp_zero_fraction': float(((a==0)&significant).double().mean())}


def main():
    torch.set_num_threads(1)
    device = torch.device('cuda')
    data = base.prepare(base.base.load_metadata(device), device)
    base.batching.parallel_cap = run.parallel_cap
    items = base.sample_queries(data, 777)
    chunks = base.batching.split_batches(data, items)
    checkpoint = torch.load(run.OUT/'CHECKPOINT.pt', map_location='cpu', weights_only=False)
    # The actual completed job uses the matching v2 path. Do not silently use
    # a different checkpoint if the runner is configured elsewhere.
    if checkpoint['step'] != 400:
        raise ValueError('diagnostic requires the completed 400-step checkpoint')
    model = rsesf.DelayedKernelRSESF().to(device)
    state, loss_scale = checkpoint['model'], float(checkpoint['scaler']['scale'])
    results = {}
    for side in (32,61,125):
        wanted = 4 if side == 125 else 8
        chunk = next(chunk[:wanted] for chunk_side, chunk in chunks if chunk_side == side)
        chunk_weight = len(chunk)/base.batching.BATCH
        gradients, losses = {}, {}
        for mode in ('fp32','fp16'):
            model.load_state_dict(state, strict=True)
            model.train()
            model.zero_grad(set_to_none=True)
            model.begin_step()
            try:
                with torch.autocast('cuda', dtype=torch.float16, enabled=mode == 'fp16'):
                    pixel, geometry, reg = base.losses(model, data, chunk, device)
                    loss = pixel+base.GEOMETRY_WEIGHT*geometry+base.FIELD_WEIGHT*reg
                (loss*chunk_weight*loss_scale).backward()
                model.finish_filter_backward()
            finally:
                model.end_step()
            losses[mode] = {'total': float(loss.detach()), 'pixel': float(pixel.detach()),
                            'geometry': float(geometry.detach())}
            gradients[mode] = {name: param.grad.detach().float().cpu()/(loss_scale*chunk_weight)
                               for name, param in model.named_parameters() if param.grad is not None}
        if gradients['fp16'].keys() != gradients['fp32'].keys():
            raise ValueError('gradient presence mismatch')
        per_parameter = {name: compare(gradients['fp16'][name], gradients['fp32'][name])
                         for name in gradients['fp32']}
        all_a = torch.cat([x.flatten() for x in gradients['fp16'].values()])
        all_b = torch.cat([x.flatten() for x in gradients['fp32'].values()])
        results[str(side)] = {'cases': len(chunk), 'losses': losses,
                              'all_gradients': compare(all_a, all_b), 'parameters': per_parameter}
        print(json.dumps({'side': side, 'all_gradients': results[str(side)]['all_gradients']}), flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    report = {'scope': '8/8/4-case native-size microbatches, weighted by cases/256; same trained weights, data, batch norm state and loss; FP16 uses saved scaler; isolated chunks do not reproduce complete-batch gradient accumulation',
              'scaler': loss_scale, 'results': results}
    (OUT/'PRECISION_AUDIT.json').write_text(json.dumps(report, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
