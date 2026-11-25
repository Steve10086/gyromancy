#!/usr/bin/env python3
"""Where does the integrated model lose family distinctions on the kept validation bank?

Same bank and probe as eval_bq_kept_bank (316 validation templates, 1112 kept cases), but every
probe case is re-rendered with the official perturbation factors switched on one at a time
(same template, resolution, stroke width, seeds as the stored case):
  geometry: canonical | jitter (official jitter on canonical lengths) | length (official length
            perturbation, no jitter) | full (length + jitter = the stored case geometry)
  angle:    true (the case's angle) | zero (0 deg)
and evaluated with the quadrant chooser and with the given (true) quadrant.
A gap between 'given' and 'chooser' is pose/quadrant; between canonical and full is deformation
robustness; what remains at canonical/zero/given is discrimination on the template itself.

    python tools/diag_bq_kept_factors.py
"""
from collections import Counter
from multiprocessing import Pool
import json
import os
import random
import time

import numpy as np
import torch
from PIL import Image

import eval_bq_kept_bank as ev
import s200_family_corpus as corpus
from topo_length_perturbation import perturb_template_lengths, topology_signature
from topo_vector_template import template_to_structure
from topo_vector_template_corpus import case_paths_with_jitter

edited, trial, original = ev.edited, ev.trial, ev.original
OUT = ev.OUT.parent / 'bq_kept_factor_diag'
GEOMETRY = ('canonical', 'jitter', 'length', 'full')
ANGLES = ('true', 'zero')
STATE = {}


def init(templates):
    STATE['templates'] = templates


def render_case(row):
    name, res, group = row['structure'][2:], int(row['resolution']), int(row['group'])
    t = STATE['templates'][name]
    width, attempt = float(row['stroke_width_32']), int(row['jitter_attempt'])
    canonical = template_to_structure(t)
    try:
        outcome = perturb_template_lengths(t, random.Random(corpus.det(name, res, group, 'length')), .35, .6, 1.6,
                                           baseline=topology_signature(t) if t['edges'] else None)
        stretched = template_to_structure(outcome.template) if outcome.applied else canonical
    except np.linalg.LinAlgError:
        stretched = canonical
    jitter = lambda content: (content.paths if attempt < 0 else case_paths_with_jitter(
        content, random.Random(corpus.det(name, res, group, 'jitter', attempt)), .018, .12, .12))
    if attempt < 0:  # the stored case fell back to canonical paths
        stretched = canonical
    geometry = {'canonical': canonical.paths, 'jitter': jitter(canonical), 'length': stretched.paths, 'full': jitter(stretched)}
    out = {}
    for g, paths in geometry.items():
        for a, angle in (('true', float(row['angle'])), ('zero', 0.)):
            image, _ = corpus.draw(paths, t, angle, res, width)
            path = OUT / 'cases' / g / a / f"{row['index']}.png"
            Image.fromarray(image).save(path)
            out[g, a] = str(path)
    return row['index'], out


def run():
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    for g in GEOMETRY:
        for a in ANGLES:
            (OUT / 'cases' / g / a).mkdir(parents=True, exist_ok=True)
    begin = time.monotonic()
    device, base, _, model, _ = trial.prepare()
    data, probe = ev.bank_data(base, device)
    templates = json.loads((ev.CORPUS.parent / 's200_family_templates_v2/templates.json').read_text(encoding='utf8'))
    jobs = [{**data['rows'][i], 'index': i} for i in probe]
    if os.name == 'nt':
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
    done = {i: {(g, a): str(OUT / 'cases' / g / a / f'{i}.png') for g in GEOMETRY for a in ANGLES} for i in probe}
    if all(os.path.exists(p) for d in done.values() for p in d.values()):
        rendered = done  # renders from an earlier run (deterministic seeds)
    else:
        with Pool(10, initializer=init, initargs=(templates,)) as pool:
            rendered = dict(pool.map(render_case, jobs, chunksize=8))
    # stored image must equal the replayed full/true render
    same = sum(np.array_equal(np.asarray(Image.open(rendered[i]['full', 'true'])),
                              np.asarray(Image.open(data['rows'][i]['image_path']))) for i in probe)
    print(json.dumps({'probe': len(probe), 'full_true_equals_stored': same, 'render_seconds': round(time.monotonic() - begin)}),
          flush=True)
    # one extra row per (case, condition), same structure/resolution/angle label
    conditions = {}
    for g in GEOMETRY:
        for a in ANGLES:
            idx = []
            for i in probe:
                row = dict(data['rows'][i])
                row['image_path'] = rendered[i][g, a]
                if a == 'zero':
                    row['angle'] = 0.
                idx.append(len(data['rows']))
                data['rows'].append(row)
            conditions[g, a] = idx
    checkpoints = {'integrated_400': (original.OUT / 'BEST.pt', lambda c: c['model']),
                   'control_rewarm': (OUTS_REWARM['control'] / 'PROGRESS.pt', lambda c: c['model']),
                   'kept_rewarm': (OUTS_REWARM['kept'] / 'PROGRESS.pt', lambda c: c['model'])}
    result = {}
    for name, (path, pick) in checkpoints.items():
        model.load_state_dict(pick(torch.load(path, map_location='cpu', weights_only=True)))
        for (g, a), idx in conditions.items():
            for mode in ('chooser', 'given'):
                rows = ev.chooser(model, data, idx, device, force_positive_quarter=mode == 'given')
                report = edited.expanded_report(rows, data)
                key = f'{name}|{g}|{a}|{mode}'
                result[key] = {'all': report['all'], 'by_resolution': report['by_resolution']}
                print(json.dumps({key: report['all']['top1'], 'family_errors': report['all']['wrong_within_parent_family']}),
                      flush=True)
    result['elapsed_seconds'] = round(time.monotonic() - begin, 1)
    (OUT / 'RESULTS.json').write_text(json.dumps(result, indent=1) + '\n', encoding='utf8')


import train_bq_kept_rewarm as _rewarm  # noqa: E402
OUTS_REWARM = _rewarm.OUTS

if __name__ == '__main__':
    run()
