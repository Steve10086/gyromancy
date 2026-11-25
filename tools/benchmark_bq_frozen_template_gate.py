#!/usr/bin/env python3
"""CPU latency for a frozen-field template gate versus pixel selection."""
import json
import time

import numpy as np
import torch

import topo_bq_frozen_template_gate as experiment
import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_tran_reconstruct as rec


def main():
    torch.set_num_threads(4);device=torch.device('cpu')
    data=rec.prepare(rec.base.load_metadata(device),device)
    gate=experiment.FrozenTemplateGate().eval()
    gate.load_state_dict(torch.load(experiment.OUT/'BEST.pt',map_location=device,weights_only=False)['model'],strict=True)
    gate.cache_templates(data['target_masks'])
    selector,_=pixel.load_model(device);selector.aligner.cache_templates(data['target_masks'])
    torch.set_num_threads(4)
    names=sorted(data['split']['val'])[:64]
    ids=torch.tensor([data['name_index'][n] for n in names]).view(1,-1)
    samples={}
    for name in names:
        for i in data['groups'][name]:
            row=data['rows'][i]
            if int(row['variant'])!=0 or int(row['resolution']) not in (32,128):continue
            q=rec.base.get_query(data,i,device);side=q.shape[-1]
            if side in (32,125) and side not in samples:samples[side]=q
            if len(samples)==2:break
        if len(samples)==2:break
    report={}
    with torch.inference_mode():
        for side,q in samples.items():
            def run_gate():return gate.score(q,ids)
            def run_pixel():return selector.aligner.align(q,selector.aligner.query_tokens(q),ids)
            for label,fn in (('template_gate',run_gate),('pixel_selector',run_pixel)):
                for _ in range(3):fn()
                durations=[]
                for _ in range(20):
                    start=time.perf_counter();fn();durations.append((time.perf_counter()-start)*1000)
                report[f'{side}_{label}']={'median_ms':float(np.median(durations)),'p90_ms':float(np.quantile(durations,.9))}
    result={'scope':'4 CPU threads; one real held-out query and 64 cached templates; frozen field+gate or field+pixel selector; excludes BQ matching, preprocessing and cache construction',
            'measurements':report}
    (experiment.OUT/'CPU_BENCHMARK.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
