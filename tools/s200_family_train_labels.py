#!/usr/bin/env python3
"""Edge-correspondence labels and family negatives for a training sample of the kept corpus.

The integrated model's training needs, per input, 13 label points per template stroke
(bq_s200_edge_labels.label_points) and, per template, the same points at 32 px / 0 deg /
width 1. Paths are not stored by s200_family_corpus, so for every training-split template
and resolution ONE group with kept cases is drawn and its geometry replayed exactly
(same seeds, same solver); every replayed image must equal the stored case bit for bit.

Family negatives (topology, same view): for a kept case, family member m is
  visible    if structural_counts(canonical m at the case's angle/width/resolution) != case
  ambiguous  otherwise (never used as a candidate).
Output: s200_family_corpus_v1/train_labels_v1/{CASES.tsv, LABELS.npz, SUMMARY.json}.

    python tools/s200_family_train_labels.py [--workers 10]
"""
import argparse
import csv
import json
import os
import random
import time
from collections import Counter, defaultdict
from multiprocessing import Pool
from types import SimpleNamespace

import numpy as np
from PIL import Image

import bq_s200_edge_labels as edges
import s200_family_corpus as corpus
import s200_family_topology_filter as filt
from s200_strokes_to_template import apply_negatives
from topo_length_perturbation import perturb_template_lengths, topology_signature
from topo_vector_template import template_to_structure
from topo_vector_template_corpus import case_paths_with_jitter

OUT = corpus.OUT / 'train_labels_v1'
SEED = 7319
STATE = {}


def labelled(paths, angle, resolution, width):
    fitted, native = edges.fitted(paths, angle, resolution, width)
    raw = corpus.raster.fitted_mask(fitted, resolution, native)
    low, high = edges.bounds(raw)
    return raw[low[1]:high[1], low[0]:high[0]], edges.label_points(fitted, low, high)


def cut(paths, template, angle, resolution, width):
    floor = corpus.gap_floor(paths, angle, resolution, width) if template.get('negatives') else 0.
    return apply_negatives(paths, template, floor)


def init(templates, rows_by_group, family):
    STATE.update(templates=templates, rows=rows_by_group, family=family)


def job(key):
    name, resolution, group = key
    t = STATE['templates'][name]
    strokes = len(t['edges']) + len(t.get('primitives', []))
    canonical = template_to_structure(t).paths
    try:
        baseline = topology_signature(t) if t['edges'] else None
        outcome = perturb_template_lengths(t, random.Random(corpus.det(name, resolution, group, 'length')), .35, .6, 1.6,
                                           baseline=baseline)
    except np.linalg.LinAlgError:
        outcome = SimpleNamespace(applied=False, template=t)
    content = template_to_structure(outcome.template if outcome.applied else t)
    out, stats = [], Counter()
    for r in STATE['rows'][key]:
        attempt = int(r['jitter_attempt'])
        paths = canonical if attempt < 0 else case_paths_with_jitter(
            content, random.Random(corpus.det(name, resolution, group, 'jitter', attempt)), .018, .12, .12)
        angle, width = float(r['angle']), float(r['stroke_width_32'])
        pieces = cut(paths, t, angle, resolution, width)
        image, points = labelled(pieces, angle, resolution, width)
        with Image.open(corpus.OUT / r['image_path']) as f:
            stored = np.asarray(f.convert('L'))
        if not np.array_equal(image, stored):
            stats['replay_mismatch'] += 1
            continue
        if len(points) != strokes:
            stats['stroke_count_changed'] += 1
            continue
        case_top = filt.topology(stored, resolution)
        visible, ambiguous = [], []
        for m in STATE['family'][r['parent']]:
            if m == name:
                continue
            tm = STATE['templates'][m]
            other = corpus.draw(template_to_structure(tm).paths, tm, angle, resolution, width)[0]
            (visible if filt.topology(other, resolution) != case_top else ambiguous).append(m)
        stats['labelled'] += 1
        out.append(({**r, 'visible_family_negatives': ','.join(visible), 'ambiguous_templates': ','.join(ambiguous)},
                    points))
    return out, dict(stats)


def target_labels(t):
    paths = template_to_structure(t).paths
    return labelled(cut(paths, t, 0., 32, 1.), 0., 32, 1.)[1]


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--workers', type=int, default=10)
    args = p.parse_args()
    if os.name == 'nt':
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
    OUT.mkdir(parents=True, exist_ok=False)
    begin = time.monotonic()
    templates = json.loads((corpus.TEMPLATES / 'templates.json').read_text(encoding='utf8'))
    failed = set(json.loads((corpus.TEMPLATES / 'ROUNDTRIP.json').read_text(encoding='utf8'))['summary']['failed'])
    templates = {n: v for n, v in templates.items() if n not in failed}
    family = defaultdict(list)
    for n, v in templates.items():
        family[v['family_parent']].append(n)
    with open(corpus.OUT / 'FILTER.tsv', encoding='utf8', newline='') as f:
        kept = [r for r in csv.DictReader(f, delimiter='\t') if r['status'] == 'kept' and r['split'] == 'train']
    by_group = defaultdict(list)
    for r in kept:
        by_group[r['structure'], int(r['resolution']), int(r['group'])].append(r)
    rng = random.Random(SEED)
    options = defaultdict(list)
    for key in by_group:
        options[key[:2]].append(key)
    chosen = sorted(rng.choice(sorted(v)) for v in options.values())
    print(json.dumps({'kept_train_cases': len(kept), 'groups_chosen': len(chosen)}), flush=True)
    rows, query, stats = [], [], Counter()
    with Pool(args.workers, initializer=init, initargs=(templates, {k: by_group[k] for k in chosen}, family)) as pool:
        for i, (out, st) in enumerate(pool.imap_unordered(job, chosen, chunksize=4), 1):
            stats.update(st)
            for r, points in out:
                rows.append(r)
                query.append(points)
            if i % 500 == 0:
                print(json.dumps({'groups': i, 'of': len(chosen), 'seconds': round(time.monotonic() - begin)}), flush=True)
    names = sorted({r['structure'] for r in rows} | {m for r in rows for m in family[r['parent']]})
    targets = {n: target_labels(templates[n]) for n in names}
    count = np.array([len(targets[n]) for n in names], np.int32)
    shape = (int(max(count.max(), max(len(q) for q in query))), edges.POINTS, 2)
    t = np.zeros((len(names), *shape), np.float32)
    q = np.zeros((len(query), *shape), np.float32)
    for j, n in enumerate(names):
        t[j, :count[j]] = targets[n]
    for j, points in enumerate(query):
        q[j, :len(points)] = points
    with open(OUT / 'CASES.tsv', 'w', encoding='utf8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter='\t')
        w.writeheader()
        w.writerows(rows)
    np.savez_compressed(OUT / 'LABELS.npz', names=np.array(names), target=t, query=q, edges=count)
    summary = {'groups': len(chosen), 'stats': dict(stats), 'cases': len(rows), 'templates': len(names),
               'by_resolution': dict(Counter(r['resolution'] for r in rows)),
               'with_visible_family_negative': sum(bool(r['visible_family_negatives']) for r in rows),
               'seconds': round(time.monotonic() - begin, 1)}
    (OUT / 'SUMMARY.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf8')
    print(json.dumps(summary), flush=True)


if __name__ == '__main__':
    main()
