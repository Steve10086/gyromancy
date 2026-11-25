#!/usr/bin/env python3
"""Audit Dice prefilter recall and exact filtered BQ outcomes for the post model."""
import argparse
import csv
import json
import time
from pathlib import Path

import numpy as np
import torch

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec


OUT=post.OUT/'pixel_topk_audit'
KS=(1,2,4,8,12,16,24,32,48,64,88)


def load_model(data,device):
    field=torch.load(post.OUT/'FIELD_FINAL.pt',map_location='cpu',weights_only=False)['model']
    weights=torch.load(post.OUT/'MAIN_FINAL.pt',map_location='cpu',weights_only=False)['model']
    model=post.initial_matcher(field,device);model.load_state_dict(weights,strict=True)
    model.prepare_templates(data['target_masks']);return model


def rank_scores(model,q,ids,chunk=10):
    qt=model.aligner.query_tokens(q);overlaps=[];scores=[]
    for start in range(0,ids.shape[1],chunk):
        part=ids[:,start:start+chunk];aligned,_=model.aligner.align(q,qt,part)
        targets=model.aligner.template_masks[part.flatten()].float()
        overlaps.append(rec.reconstruction_scores(aligned,targets)[0].reshape(len(q),-1))
        qm=model.bq.encode(aligned,None);tm=[m[part.flatten()] for m in model._template_maps]
        scores.append(model.bq.score_maps(qm,None,tm,None).reshape(len(q),-1).float())
    return torch.cat(overlaps,1),torch.cat(scores,1)


def summary(rows,kvalues):
    n=len(rows);base=sum(r['main_rank']==1 for r in rows)
    out={'cases':n,'baseline_top1':base,'baseline_top3':sum(r['main_rank']<=3 for r in rows),'k':{}}
    for k in kvalues:
        recall=sum(r['overlap_rank']<=k for r in rows)
        lost=sum(r['main_rank']==1 and r['overlap_rank']>k for r in rows)
        new=sum(r[f'filtered_correct_{k}'] for r in rows)
        gains=sum(r['main_rank']!=1 and r[f'filtered_correct_{k}'] for r in rows)
        out['k'][str(k)]={'correct_template_recalled':recall,'original_correct_lost':lost,
            'original_winner_discarded':sum(r['winner_overlap_rank']>k for r in rows),
            'filtered_top1':new,'filtered_top1_gained':gains}
        if new!=base-lost+gains:raise AssertionError('filtered accounting mismatch')
    return out


def audit(dataset,data,indices,model,device,ref_file):
    with ref_file.open(encoding='utf8',newline='') as f:
        ref={(r['symbol'],r['source_case'],str(r['variant']),str(r['resolution'])):r for r in csv.DictReader(f)}
    items=[(int(i),[data['name_index'][data['rows'][int(i)]['symbol']]]) for i in indices]
    names=data['names'];candidate=torch.arange(len(names),device=device);kvalues=tuple(k for k in KS if k<len(names))+(len(names),)
    if len(set(kvalues))!=len(kvalues):raise AssertionError('duplicate k')
    output=[];overlap_values=[];main_values=[];true_indices=[];started=time.monotonic()
    with torch.inference_mode():
        for _,whole in rec.batching.split_batches(data,items):
            for start in range(0,len(whole),4):
                part=whole[start:start+4];q=torch.cat([rec.base.get_query(data,i,device) for i,_ in part])
                ids=candidate.view(1,-1).expand(len(q),-1);overlap,score=rank_scores(model,q,ids)
                pixel_order=overlap.argsort(dim=1,descending=True);main_order=score.argsort(dim=1,descending=True)
                for j,(index,_) in enumerate(part):
                    raw=data['rows'][index];symbol=raw['symbol'];true=data['name_index'][symbol]
                    source=raw.get('source_case',raw['image_path']);variant=int(raw.get('variant',0))
                    key=(symbol,source,str(variant),str(raw['resolution']))
                    if key not in ref:raise KeyError(key)
                    pr=int((pixel_order[j]==true).nonzero()[0])+1;mr=int((main_order[j]==true).nonzero()[0])+1
                    winner=int(main_order[j,0]);wr=int((pixel_order[j]==winner).nonzero()[0])+1
                    expected=ref[key]
                    if mr!=int(expected['rank']) or names[winner]!=expected['predicted_symbol']:
                        raise AssertionError(f'baseline mismatch for {key}: rank {mr} vs {expected["rank"]}, winner {names[winner]} vs {expected["predicted_symbol"]}')
                    record={'symbol':symbol,'source_case':source,'variant':variant,'resolution':int(raw['resolution']),
                            'angle':float(raw['angle'])%360,'overlap_rank':pr,'main_rank':mr,
                            'baseline_predicted_symbol':names[winner],'winner_overlap_rank':wr,
                            'true_overlap':float(overlap[j,true]),'winner_overlap':float(overlap[j,winner])}
                    overlap_values.append(overlap[j].cpu().numpy());main_values.append(score[j].cpu().numpy());true_indices.append(true)
                    for k in kvalues:
                        candidates=pixel_order[j,:k];filtered=candidates[score[j,candidates].argmax()]
                        record[f'filtered_correct_{k}']=int(int(filtered)==true)
                        if wr<=k and int(filtered)!=winner:raise AssertionError('BQ winner changed although retained')
                    output.append(record)
                n=len(output)
                if n//200!=(n-len(part))//200 or n==len(indices):
                    print(json.dumps({'dataset':dataset,'cases_done':n,'total':len(indices),'seconds':round(time.monotonic()-started,1)}),flush=True)
    if len(output)!=len(ref):raise AssertionError(f'missing rows {len(output)} vs {len(ref)}')
    with (OUT/f'{dataset}_PREDICTIONS.csv').open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(output[0]));writer.writeheader();writer.writerows(output)
    np.savez_compressed(OUT/f'{dataset}_SCORES.npz',overlap=np.stack(overlap_values),main=np.stack(main_values),
                        true_index=np.asarray(true_indices),names=np.asarray(names))
    byres={str(r):summary([x for x in output if x['resolution']==r],kvalues) for r in (16,24,32,48)}
    byangle={f'{i}-{i+45}':summary([x for x in output if i<=x['angle']<i+45],kvalues)
             for i in range(0,360,45) if any(i<=x['angle']<i+45 for x in output)}
    return {'candidate_count':len(names),'all':summary(output,kvalues),'by_resolution':byres,'by_angle':byangle,
            'seconds':time.monotonic()-started,'exact_baseline_replayed':True}


def run_audit(device):
    torch.set_num_threads(1);OUT.mkdir(parents=True,exist_ok=True)
    md=post.load_data(post.MAIN_DATA,device);test=post.load_reused_test(md,device)
    model=load_model(test,device)
    test_result=audit('reused_test',test,range(len(test['rows'])),model,device,post.OUT/'REUSED_TEST_PREDICTIONS.csv')
    model.prepare_templates(md['target_masks'])
    indices=[i for name in md['split']['val'] for i in md['groups'][name]]
    fit_result=audit('seen_fit',md,indices,model,device,post.OUT/'FINAL_FIT_PREDICTIONS.csv')
    result={'model_sha256':post.sha(post.OUT/'MAIN_FINAL.pt'),
            'test_scope':'690 reused synthetic cases, 18 held-out symbols, 88 candidates; test previously used',
            'seen_fit_scope':'1480 cases from 10 symbols subsequently included in final training, 70 candidates',
            'filter':'best of four actual warp soft Dice values; selected warp reused for main scoring',
            'test':test_result,'seen_fit':fit_result}
    (OUT/'RECALL.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'complete':True,'test':test_result['all'],'seen_fit':fit_result['all']}),flush=True)


def run_cpu(candidate_count=88):
    torch.set_num_threads(4);device=torch.device('cpu');md=post.load_data(post.MAIN_DATA,device);data=post.load_reused_test(md,device)
    model=load_model(data,device)
    examples={}
    for i,r in enumerate(data['rows']):
        res=int(r['resolution'])
        if res in (16,48) and res not in examples:examples[res]=(rec.base.get_query(data,i,device),r)
        if len(examples)==2:break
    results={}
    with torch.inference_mode():
        for resolution,(q,row) in examples.items():
            true=data['name_index'][row['symbol']]
            candidates=[i for i in range(len(data['names'])) if i!=true][:candidate_count-1]+[true]
            ids=torch.tensor(candidates).view(1,-1)
            def run(k):
                qt=model.aligner.query_tokens(q)
                aligned,_=model.aligner.align(q,qt,ids)
                target=model.aligner.template_masks[ids.flatten()].float()
                overlap=rec.reconstruction_scores(aligned,target)[0]
                selected=overlap.argsort(descending=True)[:k];pieces=[]
                for start in range(0,k,16):
                    sub=selected[start:start+16];qm=model.bq.encode(aligned[sub],None)
                    tm=[m[ids.flatten()[sub]] for m in model._template_maps]
                    pieces.append(model.bq.score_maps(qm,None,tm,None).float())
                return selected,torch.cat(pieces)
            baseline_ids,baseline=run(candidate_count)
            score_by_id=torch.empty(candidate_count);score_by_id[baseline_ids]=baseline
            per={}
            kvals=(8,12,16,20,22,24) if candidate_count==24 else (8,16,24,32,48,64,88)
            for k in kvals:
                for _ in range(2):run(k)
                durations=[];errors=[]
                for _ in range(5):
                    begin=time.perf_counter();chosen,scores=run(k);durations.append((time.perf_counter()-begin)*1000)
                    errors.append(float((scores-score_by_id[chosen]).abs().max()))
                if max(errors)>1e-3:raise AssertionError(f'BQ reuse parity failed {max(errors)}')
                per[str(k)]={'median_ms':float(np.median(durations)),'p90_ms':float(np.quantile(durations,.9)),
                             'max_logit_difference_vs_full':max(errors)}
                print(json.dumps({'resolution':resolution,'k':k,**per[str(k)]}),flush=True)
            results[str(resolution)]={'native_input_side':q.shape[-1],'case':row['image_path'],'timings':per}
    result={'scope':f'PyTorch CPU, 4 threads, one case and {candidate_count} cached templates; full liquid alignment plus Dice and BQ for top K; BQ chunks of 16; excludes preprocessing/cache setup',
            'warmups':2,'runs':5,'measurements':results}
    path='CPU_TIMING.json' if candidate_count==88 else f'CPU_TIMING_{candidate_count}.json'
    (OUT/path).write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--cpu',action='store_true');p.add_argument('--device',default='cuda');p.add_argument('--cpu-candidates',type=int,choices=(24,88),default=88);a=p.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    if a.cpu:run_cpu(a.cpu_candidates)
    else:run_audit(torch.device(a.device))
