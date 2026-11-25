#!/usr/bin/env python3
"""Pre-training distribution audit for the symbolic template source.

Descriptor code is executed verbatim from topo_bq_template_structure_analysis.py
(extracted with ``ast``; that module itself imports torch, so it is not
imported).  Groups compared, all rendered by the same 128 px vector raster:

* manual_train  - round7 manual train templates (non-validation symbols); the
                  only population the generator's priors were fitted to;
* manual_val    - round7 validation-symbol templates (reported, not fitted);
* manual_test   - round7 held-out test templates (reported, not fitted);
* old_s         - the 200 old graph templates that the new family replaces;
* old_all       - all 400 synchronized-route pretraining templates;
* symbolic      - the new templates.

Pre-registered acceptance (data stage): for the four key descriptors
(symmetry_90, symmetry_180, aspect_short_long, ink_top2_cell_share) the
two-sample KS distance symbolic-vs-manual_train must be below the alpha=0.05
critical value AND below old_s-vs-manual_train.  All twelve descriptors and the
held-out manual_test comparison are reported regardless of outcome.
"""
from __future__ import annotations

import argparse
import ast
import csv
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage
from scipy.stats import ks_2samp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'build/topo_research/p4/pretrain_length'))
import topo_bq_fast_raster as raster  # noqa: E402
import topo_bq_sync_pretrain_corpus as sync  # noqa: E402  (read-only use)
import topo_pretrain_symbolic_templates as gen  # noqa: E402

ANALYSIS = ROOT / 'tools/topo_bq_template_structure_analysis.py'
FIELDS = ['aspect_short_long', 'ink_density_bbox', 'skeleton_length_norm', 'endpoints', 'junction_clusters',
          'raster_holes', 'symmetry_45', 'symmetry_90', 'symmetry_180', 'orthogonal_direction_strength',
          'asymmetry_top2_cell_share', 'ink_top2_cell_share']
KEY = ['symmetry_90', 'symmetry_180', 'aspect_short_long', 'ink_top2_cell_share']


def load_descriptor_functions():
    tree = ast.parse(ANALYSIS.read_text(encoding='utf8'))
    wanted = {'canvas', 'zhang_suen', 'shift', 'symmetry', 'symmetry45',
              'orthogonal_direction_strength', 'descriptors'}
    body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted]
    if {node.name for node in body} != wanted:
        raise RuntimeError('descriptor functions not found verbatim')
    namespace = {'np': np, 'math': math, 'Image': Image, 'ndimage': ndimage, 'raster': raster}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(ANALYSIS), 'exec'), namespace)
    return namespace['descriptors']


def ks_critical(n, m, alpha=0.05):
    c = {0.05: 1.358, 0.01: 1.628}[alpha]
    return c * math.sqrt((n + m) / (n * m))


def contact_sheet(items, path, columns=20, cell=48):
    rows = math.ceil(len(items) / columns)
    sheet = Image.new('L', (columns * cell, rows * (cell + 10)), 255)
    draw = ImageDraw.Draw(sheet)
    for i, (label, paths) in enumerate(items):
        mask = gen.normalized_mask(paths)
        image = Image.fromarray(((1 - mask) * 255).astype(np.uint8)).resize((cell - 4, cell - 4), Image.Resampling.NEAREST)
        x, y = (i % columns) * cell, (i // columns) * (cell + 10)
        sheet.paste(image, (x + 2, y + 10))
        draw.text((x + 2, y), label, fill=0)
    sheet.save(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--templates', default=str(gen.OUT))
    args = parser.parse_args()
    root = Path(args.templates)
    descriptors = load_descriptor_functions()
    structures = json.loads((root / 'structures.json').read_text(encoding='utf8'))
    train, val, test = gen.load_manual()
    sync.init_worker()
    groups = {'manual_train': {k: gen.manual_paths(t) for k, t in train.items()},
              'manual_val': {k: gen.manual_paths(t) for k, t in val.items()},
              'manual_test': {k: gen.manual_paths(t) for k, t in test.items()},
              'old_s': {}, 'old_all': {}, 'symbolic': {}}
    for name in sorted({**sync.STATE['old_data'], **sync.STATE['branch_data']}):
        _, _, paths, _ = sync.load_structure(name)
        groups['old_all'][name] = paths
        if name.startswith('s'):
            groups['old_s'][name] = paths
    for name, data in structures.items():
        groups['symbolic'][name] = [[tuple(p) for p in stroke] for stroke in data['paths']]
    values = {g: [descriptors(p) for p in members.values()] for g, members in groups.items()}
    report = {'counts': {g: len(v) for g, v in values.items()}, 'descriptors': {}, 'key_descriptors': KEY}
    for field in FIELDS:
        entry = {}
        for g, rows in values.items():
            a = np.array([r[field] for r in rows], dtype=float)
            entry[g] = {'median': float(np.median(a)), 'p25': float(np.quantile(a, .25)),
                        'p75': float(np.quantile(a, .75)), 'mean': float(a.mean())}
        ref = [r[field] for r in values['manual_train']]
        for g in ('old_s', 'old_all', 'symbolic', 'manual_val', 'manual_test'):
            entry[f'ks_{g}_vs_manual_train'] = float(ks_2samp([r[field] for r in values[g]], ref).statistic)
        entry['ks_symbolic_vs_manual_test'] = float(ks_2samp([r[field] for r in values['symbolic']],
                                                             [r[field] for r in values['manual_test']]).statistic)
        entry['ks_old_s_vs_manual_test'] = float(ks_2samp([r[field] for r in values['old_s']],
                                                          [r[field] for r in values['manual_test']]).statistic)
        report['descriptors'][field] = entry
    critical = ks_critical(len(values['symbolic']), len(values['manual_train']))
    critical_test = ks_critical(len(values['symbolic']), len(values['manual_test']))
    report['ks_critical_alpha05_vs_train'] = critical
    report['ks_critical_alpha05_vs_test'] = critical_test
    checks = {}
    for field in KEY:
        e = report['descriptors'][field]
        checks[field] = {'below_critical': e['ks_symbolic_vs_manual_train'] < critical,
                         'better_than_old_s': e['ks_symbolic_vs_manual_train'] < e['ks_old_s_vs_manual_train']}
    report['preregistered_checks'] = checks
    report['data_stage_pass'] = all(all(c.values()) for c in checks.values())
    regime = {}
    for g, rows in values.items():
        regime[g] = {'symmetry_90>0.4': float(np.mean([r['symmetry_90'] > 0.4 for r in rows])),
                     'symmetry_180>0.45': float(np.mean([r['symmetry_180'] > 0.45 for r in rows])),
                     'aspect>=0.95': float(np.mean([r['aspect_short_long'] >= 0.95 for r in rows]))}
    report['project_regime_coverage'] = regime
    import build_32px_cavity_corpus as old
    report['parallel_repetition_rate'] = {
        'manual_train': float(np.mean([gen.parallel_repetition(t)[0] >= 2 for t in train.values()])),
        'manual_test': float(np.mean([gen.parallel_repetition(t)[0] >= 2 for t in test.values()])),
        'old_s': float(np.mean([gen.parallel_repetition(old.old_template(d))[0] >= 2
                                for n, d in sync.STATE['old_data'].items()])),
        'symbolic': float(np.mean([gen.parallel_repetition(old.old_template(d))[0] >= 2 for d in structures.values()]))}
    (root / 'AUDIT_DISTRIBUTION.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    with (root / 'AUDIT_DESCRIPTORS.csv').open('w', encoding='utf8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=['group', 'id'] + FIELDS)
        writer.writeheader()
        for g, members in groups.items():
            for name, row in zip(members, values[g]):
                writer.writerow({'group': g, 'id': name, **{k: row[k] for k in FIELDS}})
    contact_sheet([(k, p) for k, p in groups['symbolic'].items()], root / 'SYMBOLIC_TEMPLATES.png')
    contact_sheet([(k, p) for k, p in groups['manual_train'].items()], root / 'MANUAL_TRAIN_REFERENCE.png')
    contact_sheet([(k, p) for k, p in list(groups['old_s'].items())[:100]], root / 'OLD_S_REFERENCE.png')
    print(json.dumps({'data_stage_pass': report['data_stage_pass'], 'checks': checks,
                      'critical': round(critical, 4), 'coverage': regime,
                      'parallel_repetition_rate': report['parallel_repetition_rate']}, indent=1))
    for field in FIELDS:
        e = report['descriptors'][field]
        print(f"{field:30s} KS vs manual_train: old_s {e['ks_old_s_vs_manual_train']:.3f}  "
              f"symbolic {e['ks_symbolic_vs_manual_train']:.3f}  | vs manual_test: old_s "
              f"{e['ks_old_s_vs_manual_test']:.3f} symbolic {e['ks_symbolic_vs_manual_test']:.3f}  | medians "
              f"train {e['manual_train']['median']:.3f} old_s {e['old_s']['median']:.3f} symbolic {e['symbolic']['median']:.3f}")


if __name__ == '__main__':
    main()
