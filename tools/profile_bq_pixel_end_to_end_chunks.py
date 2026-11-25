#!/usr/bin/env python3
"""Check end-to-end CPU wall time and output parity for template chunks."""
import json
import time

import numpy as np
import torch

import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_tran_reconstruct as rec


def main():
    torch.set_num_threads(4);device=torch.device('cpu')
    data=rec.prepare(rec.base.load_metadata(device),device);model,_=pixel.load_model(device)
    model.prepare_templates(data['target_masks']);torch.set_num_threads(4)
    names=sorted(data['split']['val'])[:64]
    ids=torch.tensor([data['name_index'][n] for n in names])
    inputs={}
    for name in names:
        for i in data['groups'][name]:
            row=data['rows'][i]
            if int(row['variant'])!=0 or int(row['resolution']) not in (32,128):continue
            q=rec.base.get_query(data,i,device);side=q.shape[-1]
            if side in (32,125) and side not in inputs:inputs[side]=q
            if len(inputs)==2:break
        if len(inputs)==2:break
    output={}
    with torch.inference_mode():
        for side,q in sorted(inputs.items()):
            initial,choices=model.score_templates(q,ids,chunk=64)
            results={}
            for chunk in (64,16):
                for _ in range(2):model.score_templates(q,ids,chunk=chunk)
                durations=[]
                for _ in range(6):
                    start=time.perf_counter();score,view=model.score_templates(q,ids,chunk=chunk)
                    durations.append((time.perf_counter()-start)*1000)
                results[str(chunk)]={'median_ms':float(np.median(durations)),'mean_ms':float(np.mean(durations)),
                    'p90_ms':float(np.quantile(durations,.9)),
                    'score_max_abs_error_vs_chunk64':float((score-initial).abs().max()),
                    'selected_view_mismatches':int((view!=choices).sum()),
                    'top1_same':bool(score.argmax()==initial.argmax())}
            output[str(side)]=results
            print(json.dumps({'native_side':side,'results':results}),flush=True)
    report={'scope':'same 64 cached validation templates and real inputs, four CPU threads; includes field, main encoder and scoring; excludes image preprocessing and template caching',
            'inputs':output}
    (pixel.OUT/'CPU_END_TO_END_CHUNK_PROBE.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')


if __name__=='__main__':main()
