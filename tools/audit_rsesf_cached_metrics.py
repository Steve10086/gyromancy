#!/usr/bin/env python3
"""Re-evaluate trained author RSESF without the cached-evaluation adapter."""
from __future__ import annotations

import json

import numpy as np
import torch

import topo_bq_tran_reconstruct as base
import topo_bq_rsesf_author_adapter as author
import topo_bq_rsesf_author_full as run

OUT = run.OUT/'field_diagnostic'


def main():
    torch.set_num_threads(1)
    device = torch.device('cuda')
    data = base.prepare(base.base.load_metadata(device), device)
    base.batching.parallel_cap = run.parallel_cap
    model = author.RSESFAuthorEncoderGroupField().to(device).eval()
    model.load_state_dict(torch.load(run.OUT/'BEST.pt', map_location=device, weights_only=False)['model'])
    metrics = json.loads((run.OUT/'METRICS.json').read_text(encoding='utf8'))
    rng = np.random.default_rng(base.base.SEED)
    subset = [int(i) for name in sorted(data['split']['val'])
              for i in rng.choice(data['groups'][name], size=4, replace=False)]
    full = base.base.previous.select_indices(data, 'val')
    result = {}
    pairs = [('selection_320', subset, metrics['selection_history'][-1]['all']),
             ('original_0', [i for i in full if int(data['rows'][i]['variant']) == 0
                             and abs(float(data['rows'][i]['angle'])) < 1e-6], metrics['validation']['original_exact_0']),
             ('original_45', [i for i in full if int(data['rows'][i]['variant']) == 0
                              and abs(float(data['rows'][i]['angle'])-45) < 1e-6], metrics['validation']['original_exact_45'])]
    for name, indices, reference in pairs:
        observed = base.evaluate(model, data, indices, device)['all']
        result[name] = {'count':len(indices),'uncached_soft_dice':observed['soft_dice_mean'],
                        'cached_soft_dice':reference['soft_dice_mean'],
                        'absolute_difference':abs(observed['soft_dice_mean']-reference['soft_dice_mean'])}
        print(json.dumps({name:result[name]}),flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT/'UNCACHED_METRIC_CHECK.json').write_text(json.dumps(result,indent=2),encoding='utf8')


if __name__ == '__main__':
    main()
