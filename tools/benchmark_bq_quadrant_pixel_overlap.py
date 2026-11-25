#!/usr/bin/env python3
"""Compare confidence and pixel selector with identical cached BQ weights."""
import json
import time

import numpy as np
import torch

import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_frozen_fourwarp_pretrain as confidence
import topo_bq_tran_reconstruct as reconstruction


def main():
    torch.set_num_threads(4);device=torch.device('cpu')
    data=reconstruction.prepare(reconstruction.base.load_metadata(device),device)
    other,ckpt=pixel.load_model(device);other.aligner.cache_templates(data['target_masks'])
    previous=confidence.FrozenWarpMatcher()
    previous.load_state_dict(ckpt['model'],strict=True)
    previous.eval();previous.aligner.cache_templates(data['target_masks'])
    torch.set_num_threads(4)
    report={}
    with torch.inference_mode():
        for side in (32,125):
            q=(torch.rand(1,1,side,side)>.85).float()
            for count in (1,64):
                ids=torch.arange(count).view(1,-1)
                for label,model in (('confidence',previous),('pixel_overlap',other)):
                    template_maps=model.bq.encode(data['target_masks'][ids.flatten()].float(),None)
                    def field_only():
                        qt=model.aligner.query_tokens(q)
                        return model.aligner.align(q,qt,ids)[0]
                    def full():
                        warped=field_only()
                        qmaps=model.bq.encode(warped,None)
                        return model.bq.score_maps(qmaps,None,template_maps,None)
                    for stage,fn,runs in (('field',field_only,20),('full',full,8)):
                        for _ in range(3):fn()
                        times=[]
                        for _ in range(runs):
                            start=time.perf_counter();fn();times.append((time.perf_counter()-start)*1000)
                        report[f'{side}px_{count}templates_{label}_{stage}']={'median_ms':float(np.median(times)),
                                                                               'p90_ms':float(np.quantile(times,.9))}
    result={'scope':'4 CPU threads, same checkpoint and cached template tokens; full includes liquid and BQ scoring, excludes preprocessing and cache construction',
            'measurements':report}
    pixel.OUT.mkdir(parents=True,exist_ok=True)
    (pixel.OUT/'CPU_BENCHMARK.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
