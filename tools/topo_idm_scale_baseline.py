#!/usr/bin/env python3
"""Evaluate the frozen IDM on the isolated earlier scale development corpus."""
import csv
import json
import time
from pathlib import Path
import numpy as np
import topo_idm_baseline as idm

ROOT=Path(__file__).resolve().parents[1]
CORPUS=ROOT/'build/topo_vector_calibration_round10/relative_scale_corpus'
PROBE=ROOT/'build/topo_vector_calibration_round10/cross_scale_probe'
OUT=idm.OUT

def read(path,delimiter='\t'):
    with path.open(encoding='utf8',newline='') as f:return list(csv.DictReader(f,delimiter=delimiter))

def block(rs):return {'cases':len(rs),'top1':sum(r['rank']==1 for r in rs),'top3':sum(r['rank']<=3 for r in rs)}

def main():
    if (OUT/'SCALE_METRICS.json').exists():raise FileExistsError('refusing to overwrite completed scale run')
    fn=idm.kernel();idm.verify(fn)
    names,_,_,templates=idm.load_data();names=names[:70];td=idm.descriptors(templates[:70])
    manifest=read(CORPUS/'manifest.tsv'); frames=np.load(CORPUS/'frames.npy',mmap_mode='r')
    assert len(manifest)==len(frames)==32520
    excluded=set(json.loads((CORPUS/'LABEL_CONFLICTS.json').read_text(encoding='utf8'))['excluded_indices'])
    ids=[i for i,r in enumerate(manifest) if r['split']=='val' and i not in excluded]
    assert len(ids)==4440
    q=np.asarray(frames[ids]);qd=idm.descriptors(q)
    start=time.perf_counter();dist=idm.scores(fn,qd,td,8);elapsed=time.perf_counter()-start
    index={name:i for i,name in enumerate(names)}
    result=[]
    for values,i in zip(dist,ids):
        row=manifest[i];order=np.argsort(values,kind='stable')
        result.append({'symbol':row['symbol'],'source_case':row['source_case'],
            'angle_variant':int(row['angle_variant']),'angle':float(row['angle'])%360,
            'resolution':int(row['resolution']),'scale':float(row['scale']),
            'rank':int(np.flatnonzero(order==index[row['symbol']])[0])+1,
            'predicted_symbol':names[int(order[0])]})
    with (OUT/'SCALE_PREDICTIONS.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(result[0]));w.writeheader();w.writerows(result)
    original=read(PROBE/'BASELINE_VAL.csv',',');best=read(PROBE/'BEST_VAL.csv',',')
    def key(r):return (r['symbol'],r['source_case'],int(r['angle_variant']),float(r['scale']),int(r['resolution']))
    lookup={key(r):r for r in result}
    assert len(lookup)==len(result) and {key(r) for r in original}==set(lookup)=={key(r) for r in best}
    def sections(rs):
        def rrank(r):return {**r,'rank':int(r['rank'])}
        rs=[rrank(r) for r in rs]
        return {'all':block(rs),'by_scale':{str(s):block([r for r in rs if float(r['scale'])==s]) for s in (1.,.8,.6)},
                'original_exact_45_by_scale':{str(s):block([r for r in rs if float(r['scale'])==s and int(r['angle_variant'])==0 and abs(float(r['angle'])-45)<1e-6]) for s in (1.,.8,.6)}}
    report={'scope':'reused development selection; synthetic fixed-canvas uniform-scale proxy, not real long branches or game data; 10 validation structures vs all 70 templates',
            'idm':sections(result),'bq_prior':sections(original),'bq_cross_scale_selected':sections(best),
            'scoring_seconds_8_threads':elapsed}
    (OUT/'SCALE_METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps(report,indent=2))

if __name__=='__main__':main()
