#!/usr/bin/env python3
"""Diagnostic only: align using manifest angle labels, never a deployable score."""
import csv
import json
import numpy as np
from PIL import Image
import topo_idm_baseline as idm

def main():
    out=idm.OUT/'ORACLE_ROTATION_METRICS.json'
    if out.exists():raise FileExistsError('refusing to overwrite completed run')
    fn=idm.kernel();idm.verify(fn)
    names,rows,cases,templates=idm.load_data()
    aligned=np.empty_like(cases)
    for i,(image,row) in enumerate(zip(cases,rows)):
        # Manifest angles are clockwise in image coordinates. Pillow positive
        # rotation is counterclockwise. Keep fixed 32px extent; no crop/refit.
        angle=float(row['rotation'])
        aligned[i]=(np.asarray(Image.fromarray(image*255).rotate(angle,resample=Image.Resampling.BILINEAR,fillcolor=0))>127).astype(np.uint8)
    distances=idm.scores(fn,idm.descriptors(aligned),idm.descriptors(templates),8)
    pred=idm.make_predictions(distances,names,rows)
    with (idm.OUT/'ORACLE_ROTATION_PREDICTIONS.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(pred[0]));w.writeheader();w.writerows(pred)
    report={'scope':'oracle true test angles; not available in game; single pixel-space bilinear rotation of already-preprocessed 32x32 binary input, then threshold; no crop/refit',
            'oracle_rotation_idm_88':idm.summarize(pred)}
    out.write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps(report,indent=2))

if __name__=='__main__':main()
