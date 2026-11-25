#!/usr/bin/env python3
"""Time exact template-batch splitting for BQ CPU scoring; no model changes."""
import json
import time

import numpy as np
import torch

import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_tran_reconstruct as rec


def main():
    torch.set_num_threads(4);device=torch.device('cpu')
    data=rec.prepare(rec.base.load_metadata(device),device)
    model,_=pixel.load_model(device);model.prepare_templates(data['target_masks'])
    torch.set_num_threads(4)
    names=sorted(data['split']['val'])[:64]
    ids=torch.tensor([data['name_index'][n] for n in names]).view(1,-1)
    case=next(i for n in names for i in data['groups'][n]
              if int(data['rows'][i]['resolution'])==32 and int(data['rows'][i]['variant'])==0)
    q=rec.base.get_query(data,case,device)
    with torch.inference_mode():
        aligned,_=model.aligner.align(q,model.aligner.query_tokens(q),ids)
        qm=model.bq.encode(aligned,None);tm=[m[ids.flatten()] for m in model._template_maps]
        def run(chunk):
            return torch.cat([model.bq.score_maps([x[i:i+chunk] for x in qm],None,
                                                    [x[i:i+chunk] for x in tm],None)
                              for i in range(0,64,chunk)])
        reference=run(64);report={}
        for size in (1,2,4,8,16,32,64):
            for _ in range(2):run(size)
            times=[]
            for _ in range(4):
                start=time.perf_counter();output=run(size);times.append((time.perf_counter()-start)*1000)
            error=float((output-reference).abs().max())
            report[str(size)]={'median_ms':float(np.median(times)),'mean_ms':float(np.mean(times)),
                'max_abs_score_error':error,'top1_same':bool(output.argmax()==reference.argmax())}
            print(json.dumps({'chunk':size,**report[str(size)]}),flush=True)
    payload={'scope':'main score_maps only, same real case and 64 held-out templates; 4 CPU threads; BQ encoder, warp, input preprocessing and template cache excluded',
             'cases':report}
    (pixel.OUT/'CPU_CHUNK_PROBE.json').write_text(json.dumps(payload,indent=2)+'\n',encoding='utf8')


if __name__=='__main__':main()
