#!/usr/bin/env python3
"""Estimate top-K behavior under fixed randomly sampled 24-template pools."""
import csv
import json
import numpy as np
import topo_bq_quadrant_posttrain as post

OUT=post.OUT/'pixel_topk_audit'
K=(4,8,12,16,20,22,24)
POOL=24
REPEATS=300
SEED=20261117


def simulate(name):
    blob=np.load(OUT/f'{name}_SCORES.npz')
    p,m,truth=blob['overlap'],blob['main'],blob['true_index']
    with (OUT/f'{name}_PREDICTIONS.csv').open(encoding='utf8',newline='') as f:rows=list(csv.DictReader(f))
    if len(rows)!=len(truth) or len(p)!=len(rows):raise AssertionError('score and row alignment mismatch')
    angles=np.array([float(x['angle']) for x in rows]);rng=np.random.default_rng(SEED)
    groups={'all':np.ones(len(rows),dtype=bool),'0-90':angles<90,'90-360':angles>=90}
    counts={group:{str(k):{'total':0,'recall':0,'base_correct':0,'lost':0,'gained':0,'filtered_correct':0,
                           'pool_recall_pct':[],'pool_lost_case_pct':[]} for k in K} for group in groups}
    for _ in range(REPEATS):
        pool=np.sort(rng.choice(p.shape[1],POOL,replace=False))
        included=np.isin(truth,pool);idx=np.flatnonzero(included)
        if not len(idx):continue
        pp=p[idx][:,pool];mm=m[idx][:,pool];target=truth[idx]
        pixel_order=np.argsort(-pp,axis=1);base_pred=pool[mm.argmax(axis=1)];base_correct=base_pred==target
        for group,mask in groups.items():
            local=mask[idx];n=int(local.sum())
            if not n:continue
            for k in K:
                order=pixel_order[:,:k];candidates=pool[order]
                in_top=(candidates==target[:,None]).any(axis=1)
                ranks=np.take_along_axis(mm,order,axis=1)
                pred=candidates[np.arange(len(idx)),ranks.argmax(axis=1)]
                correct=pred==target;lost=base_correct&~in_top;gained=~base_correct&correct
                stat=counts[group][str(k)];stat['total']+=n;stat['recall']+=int((in_top&local).sum())
                stat['base_correct']+=int((base_correct&local).sum());stat['lost']+=int((lost&local).sum())
                stat['gained']+=int((gained&local).sum());stat['filtered_correct']+=int((correct&local).sum())
                stat['pool_recall_pct'].append(100*int((in_top&local).sum())/n)
                stat['pool_lost_case_pct'].append(100*int((lost&local).sum())/n)
    out={}
    for group,stats in counts.items():
        out[group]={}
        for k,s in stats.items():
            if not s['total']:continue
            total=s['total'];pcts=s.pop('pool_recall_pct');loss=s.pop('pool_lost_case_pct')
            out[group][k]={**s,'recall_pct':100*s['recall']/total,'baseline_top1_pct':100*s['base_correct']/total,
                'filtered_top1_pct':100*s['filtered_correct']/total,'lost_of_cases_pct':100*s['lost']/total,
                'pool_recall_p05_p95':np.percentile(pcts,[5,95]).tolist(),
                'pool_lost_case_p05_p95':np.percentile(loss,[5,95]).tolist()}
    return out


def main():
    result={'scope':'simulation: each repeat samples one fixed set of 24 of 70 or 88 synthetic templates; score only cases whose true template is in that set; not actual game registry',
            'repeats':REPEATS,'seed':SEED,'test':simulate('reused_test'),'seen_fit':simulate('seen_fit')}
    (OUT/'SIMULATED_24.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    for name in ('test','seen_fit'):
        print(name)
        for group in result[name]:
            print(group,{k:{q:round(v,3) for q,v in result[name][group][k].items() if q in ('recall_pct','baseline_top1_pct','filtered_top1_pct','lost_of_cases_pct')} for k in ('8','12','16','20','22','24') if k in result[name][group]})


if __name__=='__main__':main()
