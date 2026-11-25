#!/usr/bin/env python3
"""Summarize realized (not just nominal) post-rule synthetic distributions."""
import csv
import json
from collections import Counter

import numpy as np

import topo_bq_sync_pretrain_corpus as sync
import topo_bq_quadrant_posttrain as post


def read(path):
    with path.open(encoding='utf8',newline='') as f:return list(csv.DictReader(f,delimiter='\t'))


def stats(v):
    a=np.asarray(v,dtype=float)
    return {'n':len(a),'min':float(a.min()),'p10':float(np.quantile(a,.1)),
        'median':float(np.median(a)),'mean':float(a.mean()),'p90':float(np.quantile(a,.9)),'max':float(a.max())}


def main():
    rows=read(sync.OUT/'manifest.tsv')
    # One record per physical source, avoiding fourfold weighting by angle.
    cases=[r for r in rows if int(r['variant'])==0]
    original=read(post.ROOT/'build/topo_vector_calibration_round7/corpus_train/manifest.tsv')
    result={}
    for name,part in [('all',cases),('graph',[r for r in cases if r['structure'].startswith('s')]),
                      ('branch',[r for r in cases if r['structure'].startswith('b')])]:
        ratios=[float(x) for r in part if r['length_applied']=='1' for x in r['length_ratios'].split(',') if x]
        result[name]={'sources':len(part),'stroke_width32':stats([r['stroke_width_32'] for r in part]),
            'length_applied':Counter(r['length_applied'] for r in part),'length_ratios_when_applied':stats(ratios),
            'resolution':Counter(r['resolution'] for r in part),'split':Counter(r['split'] for r in part)}
    result['posttrain_source']={'sources':len(original),'stroke_width32':stats([r['stroke_width_32'] for r in original]),
        'length_applied':Counter(r['length_applied'] for r in original),
        'stroke_range_overrides':Counter(f"{r['stroke_min']}-{r['stroke_max']}" for r in original)}
    (sync.OUT/'DISTRIBUTION_AUDIT.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
