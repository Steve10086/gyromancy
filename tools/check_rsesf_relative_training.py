#!/usr/bin/env python3
"""Exercise two disposable real-data updates and cached/uncached evaluation."""
from __future__ import annotations

import json
import time

import torch

import topo_bq_tran_reconstruct as original
import topo_bq_rsesf_cached_step as cached_step
import topo_bq_rsesf_cached_eval as cached_eval
import topo_bq_rsesf_relative_readout as relative
import topo_bq_rsesf_relative_train as train


def main():
    torch.set_num_threads(1)
    original.base.previous.seed_everything(original.base.SEED)
    device = torch.device('cuda')
    original.batching.parallel_cap = train.parallel_cap
    data = original.prepare(original.base.load_metadata(device), device)
    model = relative.RelativeReadoutRSESF().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=original.base.previous.BQ_LR,
                                  weight_decay=original.base.previous.BQ_WD)
    scaler = torch.amp.GradScaler('cuda', init_scale=1024.)
    steps = []
    for step in range(2):
        for group in optimizer.param_groups:
            group['lr'] = original.base.previous.lr_at(step, original.batching.SCHEDULE_STEPS,
                                                       original.base.previous.BQ_LR, original.batching.WARMUP)
        start = time.monotonic()
        result = cached_step.delayed_step(model, data, original.sample_queries(data,step), optimizer,scaler,device)
        result['seconds'] = time.monotonic()-start
        grad = model.relative_projection.weight.grad
        result['relative_projection_gradient_norm'] = None if grad is None else float(grad.norm())
        steps.append(result)
    grad = steps[-1]['relative_projection_gradient_norm']
    if grad is None or not 0 < grad < float('inf'):
        raise AssertionError('real reconstruction loss did not backpropagate to relative projection')
    if any(step['cases'] != 256 for step in steps):
        raise AssertionError('effective batch differs from training protocol')

    items = original.sample_queries(data, 2)
    _, chunk = original.batching.split_batches(data, items)[0]
    chunk = chunk[:4]
    model.eval()
    q, _, t, _ = original.make_batch(data, chunk, device)
    ids = [pair[0] for _, pair in chunk]
    evaluator = cached_eval.CachedEvaluation(model, data, ids, device)
    evaluator.ids = torch.tensor([evaluator.lookup[i] for i in ids], device=device)
    with torch.no_grad():
        direct, params = model(q,t)
        cached, cached_params = evaluator(q,t)
    output_error = float((direct-cached).abs().max())
    param_error = float((params-cached_params).abs().max())
    if output_error > 1e-3 or param_error > 1e-3:
        raise AssertionError(f'cached evaluation differs: {output_error=} {param_error=}')
    report = {'scope':'two disposable training updates on actual pretraining cases; no model kept for the 400-step run',
              'steps':steps,'cached_vs_direct_output_max_abs_error':output_error,
              'cached_vs_direct_params_max_abs_error':param_error,'peak_gpu_bytes':torch.cuda.max_memory_allocated()}
    out = original.base.ROOT/'build/topo_vector_calibration_round10/bq_tran_rsesf_relative_training_preflight.json'
    out.write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps(report),flush=True)


if __name__ == '__main__':
    main()
