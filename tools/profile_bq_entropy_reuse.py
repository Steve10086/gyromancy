#!/usr/bin/env python3
"""Time entropy with reused projected Q/K and template chunking; no model edit."""
import json
import math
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
    ids=torch.tensor([data['name_index'][n] for n in names]).view(1,-1)
    case=next(i for n in names for i in data['groups'][n]
              if int(data['rows'][i]['resolution'])==32 and int(data['rows'][i]['variant'])==0)
    q=rec.base.get_query(data,case,device)
    results={}
    with torch.inference_mode():
        aligned,_=model.aligner.align(q,model.aligner.query_tokens(q),ids)
        qm=model.bq.encode(aligned,None);tm=[m[ids.flatten()] for m in model._template_maps]
        for level in (0,1):
            cross=model.bq.cross[level];qt=qm[level].flatten(2).transpose(1,2);tt=tm[level].flatten(2).transpose(1,2)
            qh,kh,_=cross._qkv(qt,tt)
            indexes=torch.linspace(0,qh.shape[2]-1,steps=min(qh.shape[2],256)).long()
            def reused(chunk):
                parts=[]
                for start in range(0,len(qh),chunk):
                    logits=qh[start:start+chunk,:,indexes] @ kh[start:start+chunk].transpose(-2,-1)/math.sqrt(cross.head_dim)
                    probs=torch.softmax(logits,dim=-1)
                    entropy=-(probs*(probs+1e-9).log()).sum(-1).mean((1,2))
                    parts.append(entropy)
                return torch.cat(parts)
            baseline=cross.entropy(qt,tt);stats={}
            for name,fn in (('original',lambda:cross.entropy(qt,tt)),('reused_full64',lambda:reused(64)),
                            ('reused_chunk16',lambda:reused(16)),('reused_chunk8',lambda:reused(8))):
                for _ in range(2):fn()
                elapsed=[]
                for _ in range(5):
                    start=time.perf_counter();output=fn();elapsed.append((time.perf_counter()-start)*1000)
                stats[name]={'median_ms':float(np.median(elapsed)),'mean_ms':float(np.mean(elapsed)),
                             'max_abs_entropy_difference':float((baseline-output).abs().max())}
            results[str(level)]=stats
            print(json.dumps({'level':level,'stats':stats}),flush=True)
    out={'scope':'entropy only; real 32px case; 64 templates; four CPU threads; query/template projections reused from attention; five timed runs; no model changes',
         'levels':results}
    (pixel.OUT/'CPU_ENTROPY_REUSE_PROBE.json').write_text(json.dumps(out,indent=2)+'\n',encoding='utf8')


if __name__=='__main__':main()
