#!/usr/bin/env python3
"""Time parts of the existing, untrained shared-field ONNX benchmark."""
import json
import time
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort
import torch

import topo_bq_shared_field_cpu as bench


def main():
    torch.set_num_threads(4)
    opt = bench.ort_options(4)
    # Several concurrent sessions are needed for the paired component test;
    # idle session thread pools must not compete with the measured session.
    opt.add_session_config_entry('session.intra_op.allow_spinning', '0')
    queries, templates = bench.sample_inputs()
    output = bench.OUT / 'breakdown'
    output.mkdir(parents=True, exist_ok=True)
    head = '/field_head/field_head.2/Gemm_output_0'
    warped = '/GridSample_8_output_0'
    parts = {
        'field': (['field_query', 'field_qh', 'cache_0', 'cache_1'], [head]),
        'warp': (['source', head], [warped]),
        'matching': ([warped] + [f'cache_{i}' for i in range(2, 10)], ['score']),
    }
    variants = {}
    for r in (4, 8):
        path = bench.OUT / f'tokens{r}_side32'
        sessions = {}
        for name, (inputs, outputs) in parts.items():
            dest = output / f'{r}_{name}.onnx'
            onnx.utils.extract_model(str(path / 'scorer.onnx'), str(dest), inputs, outputs)
            sessions[name] = ort.InferenceSession(str(dest), sess_options=opt, providers=['CPUExecutionProvider'])
        qsession = ort.InferenceSession(str(path / 'query.onnx'), sess_options=opt, providers=['CPUExecutionProvider'])
        tsession = ort.InferenceSession(str(path / 'template.onnx'), sess_options=opt, providers=['CPUExecutionProvider'])
        score = ort.InferenceSession(str(path / 'scorer.onnx'), sess_options=opt, providers=['CPUExecutionProvider'])
        q = qsession.run(None, {'image': queries[32]})
        t = tsession.run(None, {'image': templates[:4]})
        feeds = {'field': dict(zip(parts['field'][0], [q[1], q[2], t[0], t[1]]))}
        params = sessions['field'].run(None, feeds['field'])[0]
        feeds['warp'] = {'source': q[0], head: params}
        image = sessions['warp'].run(None, feeds['warp'])[0]
        feeds['matching'] = dict(zip(parts['matching'][0], [image, *t[2:]]))
        staged = sessions['matching'].run(None, feeds['matching'])[0]
        total_feed = dict(zip(['source', 'field_query', 'field_qh'] + [f'cache_{i}' for i in range(10)], [*q, *t]))
        whole = score.run(None, total_feed)[0]
        error = float(np.max(np.abs(staged-whole)))
        if error > 1e-4:
            raise AssertionError(f'split scores differ: {r} {error}')
        sessions['whole'] = score
        feeds['whole'] = total_feed
        cached = [tsession.run(None, {'image': templates[i:i+4]}) for i in range(0, 64, 4)]
        variants[r] = {'sessions': sessions, 'feeds': feeds, 'error': error,
                       'query_session': qsession, 'cached': cached,
                       'cache_bytes_per_template': sum(a.nbytes for a in t)//4,
                       'field_cache_bytes_per_template': sum(a.nbytes for a in t[:2])//4}
        del tsession, score
    report = {'iterations': 40, 'threads': 4, 'side': 32, 'group': 4,
              'idle_session_spinning': False, 'variants': {}}
    for r in (4, 8):
        report['variants'][str(r)] = {k:v for k,v in variants[r].items() if k not in ('sessions','feeds','query_session','cached')}
    # Alternate order to make the token-resolution comparison less sensitive to drift.
    for part in [*parts, 'whole']:
        timings = {4: [], 8: []}
        for iteration in range(45):
            for r in ((4, 8) if iteration % 2 == 0 else (8, 4)):
                sess, feed = variants[r]['sessions'][part], variants[r]['feeds'][part]
                start = time.perf_counter()
                sess.run(None, feed)
                elapsed = (time.perf_counter()-start)*1000
                if iteration >= 5:
                    timings[r].append(elapsed)
        for r in (4, 8):
            report['variants'][str(r)][part] = {
                'median_ms': float(np.median(timings[r])),
                'p95_ms': float(np.percentile(timings[r], 95)),
            }
    qnames = ['source', 'field_query', 'field_qh']
    cnames = [f'cache_{i}' for i in range(10)]
    for count in (4, 16, 64):
        timings = {4: [], 8: []}
        for iteration in range(15):
            for r in ((4, 8) if iteration % 2 == 0 else (8, 4)):
                item = variants[r]
                start = time.perf_counter()
                q = item['query_session'].run(None, {'image': queries[32]})
                for group in item['cached'][:count//4]:
                    item['sessions']['whole'].run(None, dict(zip(qnames+cnames, [*q, *group])))
                if iteration >= 3:
                    timings[r].append((time.perf_counter()-start)*1000)
        for r in (4, 8):
            report['variants'][str(r)][f'complete_{count}'] = {
                'median_ms': float(np.median(timings[r])),
                'p95_ms': float(np.percentile(timings[r], 95)),
            }
    (output / 'BREAKDOWN.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf8')
    print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    main()
