#!/usr/bin/env python3
"""Check real-case CPU latency, denormals, and numerical parity without edits."""
from __future__ import annotations

import json
import time

import numpy as np
import torch

import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_tran_reconstruct as reconstruction


def main():
    torch.set_num_threads(4);device=torch.device('cpu')
    data=reconstruction.prepare(reconstruction.base.load_metadata(device),device)
    model,_=pixel.load_model(device);model.prepare_templates(data['target_masks'])
    torch.set_num_threads(4)
    names=sorted(data['split']['val'])[:64]
    ids=torch.tensor([data['name_index'][n] for n in names]).view(1,-1)
    tmaps=[x[ids.flatten()] for x in model._template_maps]
    chosen=None
    for name in names:
        for idx in data['groups'][name]:
            row=data['rows'][idx]
            if int(row['variant'])==0 and int(row['resolution'])==32:
                chosen=reconstruction.base.get_query(data,idx,device);break
        if chosen is not None:break
    torch.manual_seed(4401)
    random_image=(torch.rand_like(chosen)>.85).float()
    result={}
    with torch.inference_mode():
        for case,image in (('real',chosen),('random_binary',random_image)):
            qt=model.aligner.query_tokens(image);aligned,_=model.aligner.align(image,qt,ids)
            qm=model.bq.encode(aligned,None)
            outs={}
            for flush in (False,True):
                torch.set_flush_denormal(flush)
                for _ in range(3):model.bq.score_maps(qm,None,tmaps,None)
                vals=[]
                for _ in range(8):
                    start=time.perf_counter();out=model.bq.score_maps(qm,None,tmaps,None)
                    vals.append((time.perf_counter()-start)*1000)
                outs[flush]=out.clone()
                result[f'{case}_flush_{flush}']={'score_maps_median_ms':float(np.median(vals)),
                    'score_maps_mean_ms':float(np.mean(vals)),'score_maps_p90_ms':float(np.quantile(vals,.9))}
            result[f'{case}_parity']={'max_abs_score_diff':float((outs[False]-outs[True]).abs().max()),
                                    'top1_same':bool(outs[False].argmax()==outs[True].argmax())}
    torch.set_flush_denormal(False)
    payload={'scope':'same 64 cached templates and actual 32x32 native validation input, 4 CPU threads; random binary input included for comparison; encoder/warp excluded',
             'measurements':result}
    (pixel.OUT/'CPU_DENORMAL_CHECK.json').write_text(json.dumps(payload,indent=2)+'\n',encoding='utf8')
    print(json.dumps(payload),flush=True)


if __name__=='__main__':main()
