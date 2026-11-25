#!/usr/bin/env python3
"""Wall-clock CPU breakdown of the trained pixel-selector BQ matcher.

The same work as score_maps is executed and checked against its exact logits.
Template masks, field tokens, and main-encoder template features are cached.
The case uses the original native square, not a resized proxy. All timings are
CPU wall times, not profiler thread-time sums.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict

import numpy as np
import torch

import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_tran_reconstruct as reconstruction


def add(record,name,fn):
    start=time.perf_counter()
    result=fn()
    record[name]=(time.perf_counter()-start)*1000
    return result


def detailed_pass(model,q,ids,template_maps):
    """Compute exactly score_maps while separating its constituent work."""
    record={};total=time.perf_counter()
    qt=add(record,'field_query_encoder',lambda:model.aligner.query_tokens(q))
    warped,_=add(record,'field_candidates_and_pixel_selection',lambda:model.aligner.align(q,qt,ids))
    qmaps=add(record,'bq_query_encoder_64_warps',lambda:model.bq.encode(warped,None))
    features=[]
    for i,(qm,tm) in enumerate(zip(qmaps,template_maps)):
        qtokens=qm.flatten(2).transpose(1,2);ttokens=tm.flatten(2).transpose(1,2)
        cross=model.bq.cross[i];pool=model.bq.pools[i]
        qa=add(record,f'level{i}_attention_query_to_template',lambda:cross(qtokens,ttokens))
        ta=add(record,f'level{i}_attention_template_to_query',lambda:cross(ttokens,qtokens))
        def pools():
            return (pool(qa),pool(ta),pool((qa-ta).abs()),pool(qa*ta))
        pq,pt,pdiff,pprod=add(record,f'level{i}_pooling_and_products',pools)
        entropy=add(record,f'level{i}_attention_entropy',lambda:cross.entropy(qtokens,ttokens))
        features.extend((pq,pt,pdiff,pprod,pq*entropy[:,None]))
    result=add(record,'relation_head',lambda:model.bq.relation(torch.cat(features,dim=1)).squeeze(1))
    record['total']=(time.perf_counter()-total)*1000
    return result,record,qmaps


def main():
    torch.set_num_threads(4);device=torch.device('cpu')
    data=reconstruction.prepare(reconstruction.base.load_metadata(device),device)
    model,_=pixel.load_model(device);model.prepare_templates(data['target_masks'])
    torch.set_num_threads(4)
    ids=torch.tensor([data['name_index'][n] for n in sorted(data['split']['val'])[:64]]).view(1,-1)
    tmaps=[x[ids.flatten()] for x in model._template_maps]
    selected={}
    for name in sorted(data['split']['val']):
        for index in data['groups'][name]:
            row=data['rows'][index]
            if int(row['variant'])!=0:continue
            if int(row['resolution']) not in (32,128):continue
            q=reconstruction.base.get_query(data,index,device)
            side=q.shape[-1]
            if side in (32,125) and side not in selected:
                selected[side]=(q,row)
            if len(selected)==2:break
        if len(selected)==2:break
    if set(selected)!={32,125}:raise RuntimeError('cannot find native 32/125 cases')
    reports={}
    with torch.inference_mode():
        for side,(q,row) in selected.items():
            for _ in range(3):detailed_pass(model,q,ids,tmaps)
            timings=defaultdict(list);errors=[];shapes=None
            for _ in range(10):
                values,record,qmaps=detailed_pass(model,q,ids,tmaps)
                reference=model.bq.score_maps(qmaps,None,tmaps,None)
                errors.append(float((values-reference).abs().max()))
                shapes=[list(x.shape) for x in qmaps]
                for k,v in record.items():timings[k].append(v)
            if max(errors)>1e-6:raise AssertionError(f'instrumented BQ output changed: {max(errors)}')
            perrun={k:np.asarray(v) for k,v in timings.items()}
            categories={
                'field_total':perrun['field_query_encoder']+perrun['field_candidates_and_pixel_selection'],
                'bq_encoder':perrun['bq_query_encoder_64_warps'],
                'all_cross_attentions':sum(perrun[f'level{i}_attention_{direction}'] for i in range(4) for direction in ('query_to_template','template_to_query')),
                'all_entropy':sum(perrun[f'level{i}_attention_entropy'] for i in range(4)),
                'all_pooling':sum(perrun[f'level{i}_pooling_and_products'] for i in range(4)),
                'relation_head':perrun['relation_head'],
            }
            levels={f'level{i}':sum(perrun[f'level{i}_{s}'] for s in ('attention_query_to_template','attention_template_to_query','pooling_and_products','attention_entropy')) for i in range(4)}
            def describe(a):
                return {'mean_ms':float(a.mean()),'median_ms':float(np.median(a)),
                        'p90_ms':float(np.quantile(a,.9))}
            reports[str(side)]={'case':{'structure':row['structure'],'source_case':row['source_case'],
                                      'source_resolution':int(row['resolution']),'native_square_side':side},
                               'template_count':len(ids[0]),'feature_shapes':shapes,
                               'reference_logit_max_error':max(errors),
                               'total':describe(perrun['total']),
                               'categories':{k:describe(v) for k,v in categories.items()},
                               'levels':{k:describe(v) for k,v in levels.items()},
                               'level_components':{k:describe(v) for k,v in perrun.items() if k.startswith('level')}}
            print(json.dumps({'native_side':side,'total':reports[str(side)]['total'],
                              'categories':reports[str(side)]['categories'],
                              'levels':reports[str(side)]['levels']}),flush=True)
    result={'scope':'4 CPU threads; 1 real validation case and 64 distinct cached held-out templates; 3 warmups and 10 timed runs; pre-processing and cache construction excluded',
            'timing':'wall clock; level timings include original unchanged network operations; per-section instrumentation adds small overhead',
            'outputs':reports}
    (pixel.OUT/'CPU_PROFILE.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'complete':True,'path':str(pixel.OUT/'CPU_PROFILE.json')}),flush=True)


if __name__=='__main__':main()
