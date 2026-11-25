#!/usr/bin/env python3
"""Isolated untrained IDM baseline on the existing reused 88-template test.

Uses the BQ test's image adapter only; no neural network or angle labels enter
matching. Gradient padding is zero, and candidate pixel centers are clipped to
the template image. The paper does not specify its exact image border policy.
"""
from __future__ import annotations
import argparse
import csv
import ctypes
import hashlib
import json
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from topo_raster_data import foreground_crop, read_mask

ROOT = Path(__file__).resolve().parents[1]
TRAIN = ROOT / 'build/topo_vector_calibration_round9/corpus_train_angle360'
TEST = ROOT / 'build/topo_vector_calibration_round7/corpus_test'
BQ = ROOT / 'build/topo_vector_calibration_round9/bq_angle360_dual_posttrain_batched'
OUT = ROOT / 'build/topo_vector_calibration_round10/idm_baseline'


def rows(path):
    with path.open(encoding='utf8', newline='') as f:
        return list(csv.DictReader(f, delimiter='\t'))


def frame(path):
    # Identical to resize32_aspect + canonical_frame in the BQ evaluation.
    crop = foreground_crop((read_mask(path) > 0).astype(np.uint8))
    h, w = crop.shape
    scale = 32.0 / max(h, w)
    tw, th = max(1, min(32, int(w*scale + .5))), max(1, min(32, int(h*scale + .5)))
    if (w, h) != (tw, th):
        method = Image.Resampling.BOX if scale < 1 else Image.Resampling.BICUBIC
        crop = (np.asarray(Image.fromarray(crop*255).resize((tw, th), method)) > 127).astype(np.uint8)
    crop = foreground_crop(crop)
    h, w = crop.shape
    output = np.zeros((32, 32), np.uint8)
    output[(32-h)//2:(32-h)//2+h, (32-w)//2:(32-w)//2+w] = crop
    return output


def descriptors(images):
    result = np.empty((len(images), 32, 32, 18), dtype=np.int16)
    for i, image in enumerate(images):
        # Binary 0/1 values; retain signed derivatives. Scaling doesn't affect rank.
        gx = cv2.Sobel(image, cv2.CV_16S, 1, 0, ksize=3, borderType=cv2.BORDER_CONSTANT)
        gy = cv2.Sobel(image, cv2.CV_16S, 0, 1, ksize=3, borderType=cv2.BORDER_CONSTANT)
        for axis, grad in enumerate((gx, gy)):
            pad = np.pad(grad, 1)
            for dy in range(3):
                for dx in range(3):
                    result[i, :, :, axis*9+dy*3+dx] = pad[dy:dy+32, dx:dx+32]
    return result


def kernel():
    dll = OUT / 'idm_kernel.dll'
    subprocess.run(['g++', '-std=c++17', '-O3', '-shared', '-static-libgcc',
                    '-static-libstdc++', str(ROOT/'tools/topo_idm_kernel.cpp'), '-o', str(dll)], check=True)
    lib = ctypes.CDLL(str(dll))
    func = lib.idm_scores
    ptr16 = np.ctypeslib.ndpointer(dtype=np.int16, flags='C_CONTIGUOUS')
    ptr32 = np.ctypeslib.ndpointer(dtype=np.float32, flags='C_CONTIGUOUS')
    func.argtypes = [ptr16, ctypes.c_int, ptr16, ctypes.c_int, ctypes.c_int, ctypes.c_int, ptr32]
    func.restype = None
    return func


def scores(fn, q, t, threads):
    result = np.empty((len(q), len(t)), np.float32)
    fn(q, len(q), t, len(t), 2, threads, result)
    return result


def verify(fn):
    a = np.zeros((2, 32, 32), np.uint8)
    a[0, 8:23, 14] = 1
    a[0, 19, 14:21] = 1
    a[1] = np.roll(a[0], 4, axis=1)
    d = descriptors(a)
    actual = scores(fn, d[:1].copy(), d, 1)[0]
    if actual[0] != 0 or not actual[1] > 0:
        raise AssertionError(f'bad identity/mismatch distances: {actual}')
    # Independent scalar reference for several pixels, including border handling.
    rng = np.random.default_rng(62)
    for y, x in [(0, 0), (31, 31), (8, 14), (19, 17), *rng.integers(0,32,(8,2)).tolist()]:
        best = min(int(np.square(d[0,y,x].astype(np.int32)-d[1,yy,xx].astype(np.int32)).sum())
                   for yy in range(max(0,y-2),min(31,y+2)+1)
                   for xx in range(max(0,x-2),min(31,x+2)+1))
        brute = []
        for yy in range(max(0,y-2), min(31,y+2)+1):
            for xx in range(max(0,x-2), min(31,x+2)+1):
                brute.append(sum((int(d[0,y,x,k])-int(d[1,yy,xx,k]))**2 for k in range(18)))
        assert best == min(brute)
    reference = 0
    for y in range(32):
        for x in range(32):
            patch = d[1,max(0,y-2):min(32,y+3),max(0,x-2):min(32,x+3)].astype(np.int32)
            diff = patch-d[0,y,x].astype(np.int32)
            reference += int(np.square(diff).sum(axis=-1).min())
    if actual[1] != reference:
        raise AssertionError(f'kernel/reference mismatch: {actual[1]} vs {reference}')


def load_data():
    train, test = rows(TRAIN/'manifest.tsv'), rows(TEST/'manifest.tsv')
    tr_names, te_names = sorted({r['symbol'] for r in train}), sorted({r['symbol'] for r in test})
    assert len(test) == 690 and len(tr_names) == 70 and len(te_names) == 18 and not set(tr_names)&set(te_names)
    tr, te = {}, {}
    for row in train:
        if row['symbol'] not in tr or row['template_id'] < tr[row['symbol']]['template_id']:
            tr[row['symbol']] = row
    for row in test:
        if row['symbol'] not in te or row['template_id'] < te[row['symbol']]['template_id']:
            te[row['symbol']] = row
    names = tr_names+te_names
    templates = np.stack([frame(TRAIN/tr[n]['template_path']) for n in tr_names] +
                         [frame(TEST/te[n]['template'].replace('\\','/')) for n in te_names])
    cases = np.stack([frame(TEST/r['path'].replace('\\','/')) for r in test])
    expected = json.loads((OUT/'BQ_PREPROCESS_HASHES.json').read_text(encoding='utf8'))
    hashes = lambda a: [hashlib.sha256(v.tobytes()).hexdigest() for v in a]
    if hashes(cases) != expected['cases'] or hashes(templates) != expected['templates']:
        raise ValueError('input or template frames differ from the BQ preprocessing implementation')
    return names, test, cases, templates


def summarize(items):
    def block(part):
        return {'cases':len(part), 'top1':sum(r['rank']==1 for r in part),
                'top3':sum(r['rank']<=3 for r in part)}
    def angle(r): return float(r['angle']) % 360
    result = block(items)
    result['exact_45'] = block([r for r in items if abs(angle(r)-45) < 1e-6])
    result['near_45_plus_minus_5'] = block([r for r in items if abs((angle(r)-45+180)%360-180)<=5])
    result['by_angle'] = {str(a):block([r for r in items if abs((angle(r)-a+180)%360-180)<1e-6]) for a in (0,10,30,45,90,180)}
    result['by_resolution'] = {str(x):block([r for r in items if int(r['resolution'])==x]) for x in (16,24,32,48)}
    return result


def make_predictions(matrix, names, test):
    lookup = {n:i for i,n in enumerate(names)}
    result = []
    for values, row in zip(matrix, test):
        order = np.argsort(values, kind='stable')
        result.append({'symbol':row['symbol'], 'source_case':row['path'].replace('\\','/'),
                       'resolution':int(row['resolution']), 'angle':float(row['rotation']),
                       'rank':int(np.flatnonzero(order==lookup[row['symbol']])[0])+1,
                       'predicted_symbol':names[int(order[0])],
                       'distance_correct':float(values[lookup[row['symbol']]]),
                       'distance_best':float(values[order[0]])})
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--threads', type=int, default=8)
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT/'METRICS.json').exists(): raise FileExistsError('refusing to overwrite completed run')
    fn = kernel(); verify(fn)
    names, test, q, t = load_data()
    tic = time.perf_counter(); td = descriptors(t); template_seconds = time.perf_counter()-tic
    tic = time.perf_counter(); qd = descriptors(q); query_feature_seconds = time.perf_counter()-tic
    # One thread, cached template features, one query at a time, native C++ kernel.
    times=[]
    for i in range(6):
        tic=time.perf_counter(); scores(fn, qd[i:i+1].copy(), td, 1); times.append(time.perf_counter()-tic)
    tic=time.perf_counter(); matrix=scores(fn, qd, td, args.threads); elapsed=time.perf_counter()-tic
    np.save(OUT/'DISTANCES.npy', matrix)
    predictions=make_predictions(matrix,names,test)
    with (OUT/'PREDICTIONS_88.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(predictions[0]));w.writeheader();w.writerows(predictions)
    subset=make_predictions(matrix[:,70:],names[70:],test)
    with (OUT/'PREDICTIONS_18.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(subset[0]));w.writeheader();w.writerows(subset)
    with (BQ/'REUSED_SYNTHETIC_TEST_PREDICTIONS.csv').open(encoding='utf8',newline='') as f:
        bq=list(csv.DictReader(f))
    assert len(bq)==len(predictions) and all(a['source_case']==b['source_case'] and a['symbol']==b['symbol'] for a,b in zip(predictions,bq))
    bq_r=[{'rank':int(x['rank']),'angle':float(x['angle']),'resolution':int(x['resolution'])} for x in bq]
    report={'protocol':'paper IDM, directed input to template, Sobel 3x3 context, radius 2, 1-NN, no rotations',
            'padding':'zero-padded Sobel and context; candidate centers clipped to image',
            'test':'reused synthetic test, 690 cases, 88 candidates (70 train + 18 test); not a clean test',
            'no_training':True,'preprocessing_matches_bq_implementation':True,
            'idm_88':summarize(predictions),'bq_88':summarize(bq_r),'idm_18_diagnostic':summarize(subset),
            'timing':{'all_690_cases_seconds_multithread':elapsed,'threads':args.threads,
                      'single_query_88_templates_ms': [x*1000 for x in times],
                      'template_descriptor_88_ms':template_seconds*1000,
                      'query_descriptor_average_ms':query_feature_seconds*1000/len(q),
                      'scope':'native C++ scoring only, cached templates, Python benchmark, not game end-to-end'},
            'files':{'test_manifest_sha256':hashlib.sha256((TEST/'manifest.tsv').read_bytes()).hexdigest(),
                     'train_manifest_sha256':hashlib.sha256((TRAIN/'manifest.tsv').read_bytes()).hexdigest()}}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps(report,indent=2),flush=True)


if __name__=='__main__': main()
