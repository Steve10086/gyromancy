#!/usr/bin/env python3
"""CPU timing for cached field-prediction candidates, not full game matching."""
import json
import time

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_tran_four_rotations as experiment
import topo_bq_tran_reconstruct as base


def main():
    device=torch.device('cpu')
    data,model,cache,_=experiment.setup(device)
    confidence=experiment.Confidence().eval()
    confidence.load_state_dict(torch.load(experiment.OUT/'CONFIDENCE.pt',map_location=device,weights_only=False)['model'])
    torch.set_num_threads(4)
    cache=cache[:64]
    grids=torch.stack([torch.rot90(base.base.unit_grid(32,32,1,device),-k,(1,2))[0] for k in range(4)])
    report={}
    with torch.inference_mode():
        for side in (32,61,125):
            q=torch.rand(1,1,side,side)
            for templates in (1,64):
                for group in (1,4):
                    t=cache[:templates,:group].reshape(templates*group,16,128)
                    def compute():
                        query=model.tokens(model.encode(q))
                        query=query.expand(templates*group,-1,-1)
                        attn,_=model.field_cross(query,t,t,need_weights=False)
                        h=model.field_head[1](model.field_head[0](torch.cat((query,attn),-1).flatten(1)))
                        params=model.field_head[2](h).reshape(templates,group,-1)
                        if group==4:
                            selected=confidence(h).reshape(templates,group).argmax(1)
                        else:
                            selected=torch.zeros(templates,dtype=torch.long)
                        p=params[torch.arange(templates),selected]
                        unit=grids[selected]
                        grid=base.field.field_points(p,unit)
                        return F.grid_sample(q.expand(templates,-1,-1,-1),grid,mode='bilinear',
                                             padding_mode='zeros',align_corners=False)
                    for _ in range(5):compute()
                    samples=[]
                    for _ in range(30):
                        start=time.perf_counter();compute();samples.append((time.perf_counter()-start)*1000)
                    report[f'{side}px_{templates}templates_{group}views']={
                        'median_ms':float(np.median(samples)), 'p90_ms':float(np.quantile(samples,.9))}
    result={'scope':'4 CPU threads; one query encoder pass; cached template tokens; field attention, confidence and one final input sample per template; excludes downstream matching and cache construction',
            'measurements':report}
    (experiment.OUT/'CPU_BENCHMARK.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
