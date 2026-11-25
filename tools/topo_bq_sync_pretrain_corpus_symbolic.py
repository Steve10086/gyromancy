#!/usr/bin/env python3
"""Synchronized-rule corpus for the symbolic template family + equal-size arms.

Case generation and legality filtering are NOT re-implemented: every case is
produced by the unchanged ``topo_bq_sync_pretrain_corpus.generate_structure``.
This driver only (1) points that module's STATE at the new ``sy`` structures
and a new split, writing into a new directory, and (2) assembles arm manifests
that reference the existing synchronized corpus files by relative path.  The
existing corpus is opened read-only and its manifest hash is verified against
its own AUDIT.json before use.

Stages
------
family  generate the 200 ``sy`` structures (144 cases each) with the unchanged
        generator into FAMILY (resumable through the generator's own recovery
        files);
arms    write corpora with exactly the original shape (400 structures,
        320 train / 80 val, 57,600 rows), so the unchanged training script
        runs through topo_bq_sync_pretrain_symbolic_train.py:
          S200: the 200 old graph templates (s*, sA*) replaced by the 200 sy;
          S100: the 100 sA* templates replaced by 100 sy (80 train / 20 val);
        the 200 branch templates (b*, bA*) are identical in every arm, which
        gives a fixed reference subset.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import json
import os
import time
from collections import Counter
from pathlib import Path

import topo_bq_sync_pretrain_corpus as sync

ROOT = sync.ROOT
TEMPLATES = ROOT / 'build/topo_vector_calibration_round11/pretrain_templates_symbolic_v1/structures.json'
FAMILY = ROOT / 'build/topo_vector_calibration_round11/corpus_pretrain_postrules_symbolic_v1_family'
EXISTING = ROOT / 'build/topo_vector_calibration_round11/corpus_pretrain_postrules_independent_0_90'
ARMS = {'S200': ROOT / 'build/topo_vector_calibration_round11/corpus_pretrain_postrules_symbolic_S200',
        'S100': ROOT / 'build/topo_vector_calibration_round11/corpus_pretrain_postrules_symbolic_S100'}
SPLIT_SEED = 'symbolic-split-v1'
FAMILY_VAL = 40


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_templates():
    data = json.loads(TEMPLATES.read_text(encoding='utf8'))
    if len(data) != 200 or any(not n.startswith('sy') for n in data):
        raise ValueError('expected 200 sy structures')
    if any(n in sync.STATE.get('old_data', {}) for n in data):
        raise ValueError('name collision with old structures')
    return data


def family_split(names):
    ordered = sorted(names, key=lambda n: hashlib.sha256(f'{SPLIT_SEED}|{n}'.encode()).hexdigest())
    return {'train': sorted(ordered[FAMILY_VAL:]), 'val': sorted(ordered[:FAMILY_VAL]),
            'rule': f'sort by sha256("{SPLIT_SEED}|name"); first {FAMILY_VAL} -> val'}


def family_worker_init():
    sync.init_worker()
    sync.OUT = FAMILY
    structures = json.loads(TEMPLATES.read_text(encoding='utf8'))
    sync.STATE['old_data'].update(structures)
    sync.STATE['split'] = family_split(structures)


def run_family(workers, limit):
    sync.init_worker()
    structures = load_templates()
    split = family_split(structures)
    for d in ('cases', 'templates', 'recovery'):
        (FAMILY / d).mkdir(parents=True, exist_ok=True)
    (FAMILY / 'split.json').write_text(json.dumps(split, indent=2), encoding='utf8')
    names = sorted(structures)
    if limit:
        names = names[:limit]
    start = time.monotonic()
    blocks, counts = [], Counter()
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers, initializer=family_worker_init) as pool:
        futures = {pool.submit(sync.generate_structure, n): n for n in names}
        for i, future in enumerate(concurrent.futures.as_completed(futures), 1):
            block = future.result()
            blocks.append(block)
            counts.update(block['counts'])
            if i % 10 == 0 or i == len(names):
                print(json.dumps({'structures': i, 'total': len(names), 'counts': counts,
                                  'seconds': round(time.monotonic() - start, 1)}), flush=True)
    rows = sorted((r for b in blocks for r in b['rows']),
                  key=lambda r: (r['structure'], r['resolution'], r['group'], r['variant']))
    audit = {'structures': len(blocks), 'cases': len(rows), 'preview_only': bool(limit),
             'generator': 'topo_bq_sync_pretrain_corpus.generate_structure (unchanged)',
             'templates_sha256': sha256(TEMPLATES), 'split': split,
             'counts': dict(counts), 'per_structure_canonical_fallback':
                 {b['structure']: b['counts'].get('canonical_fallback_cases', 0) for b in blocks},
             'seconds': round(time.monotonic() - start, 1)}
    if not limit:
        if len(rows) != 200 * 144:
            raise AssertionError('family case count mismatch')
        with (FAMILY / 'manifest.tsv').open('w', encoding='utf8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter='\t')
            writer.writeheader()
            writer.writerows(rows)
        audit['manifest_sha256'] = sha256(FAMILY / 'manifest.tsv')
    (FAMILY / ('AUDIT_PREVIEW.json' if limit else 'AUDIT.json')).write_text(json.dumps(audit, indent=2),
                                                                            encoding='utf8')
    print(json.dumps({k: audit[k] for k in ('structures', 'cases', 'counts', 'seconds')}), flush=True)


def read_manifest(root):
    with (root / 'manifest.tsv').open(encoding='utf8', newline='') as f:
        return list(csv.DictReader(f, delimiter='\t'))


def relocated(row, source, target):
    out = dict(row)
    for key in ('image_path', 'template_path'):
        out[key] = os.path.relpath(source / row[key], target).replace('\\', '/')
    return out


def build_arms():
    existing_audit = json.loads((EXISTING / 'AUDIT.json').read_text(encoding='utf8'))
    if sha256(EXISTING / 'manifest.tsv') != existing_audit['manifest_sha256']:
        raise RuntimeError('existing synchronized corpus manifest does not match its AUDIT')
    family_audit = json.loads((FAMILY / 'AUDIT.json').read_text(encoding='utf8'))
    if sha256(FAMILY / 'manifest.tsv') != family_audit['manifest_sha256']:
        raise RuntimeError('family manifest does not match its AUDIT')
    old_rows = read_manifest(EXISTING)
    new_rows = read_manifest(FAMILY)
    old_split = json.loads((EXISTING / 'split.json').read_text(encoding='utf8'))
    new_split = json.loads((FAMILY / 'split.json').read_text(encoding='utf8'))
    order = sorted(new_split['train'] + new_split['val'],
                   key=lambda n: hashlib.sha256(f'{SPLIT_SEED}|{n}'.encode()).hexdigest())
    subset100 = set(sorted(n for n in order if n in new_split['val'])[:20]) | set(
        sorted(n for n in order if n in new_split['train'])[:80])
    plans = {'S200': (lambda n: n.startswith('b'), set(new_split['train'] + new_split['val'])),
             'S100': (lambda n: n.startswith('b') or (n.startswith('s') and not n.startswith('sA')), subset100)}
    for arm, (keep_old, keep_new) in plans.items():
        target = ARMS[arm]
        if (target / 'AUDIT.json').exists():
            raise FileExistsError(f'{arm} already built')
        target.mkdir(parents=True, exist_ok=True)
        rows = [relocated(r, EXISTING, target) for r in old_rows if keep_old(r['structure'])]
        rows += [relocated(r, FAMILY, target) for r in new_rows if r['structure'] in keep_new]
        rows.sort(key=lambda r: (r['structure'], int(r['resolution']), int(r['group']), int(r['variant'])))
        train = sorted({r['structure'] for r in rows if r['split'] == 'train'})
        val = sorted({r['structure'] for r in rows if r['split'] == 'val'})
        split = {'train': train, 'val': val, 'arm': arm,
                 'old_split_kept': {'train': [n for n in old_split['train'] if keep_old(n)],
                                    'val': [n for n in old_split['val'] if keep_old(n)]},
                 'symbolic': sorted(keep_new)}
        sectors = Counter(r['sector'] for r in rows if r['split'] == 'train')
        if (len(rows) != 57600 or len(train) != 320 or len(val) != 80 or set(train) & set(val)
                or set(sectors.values()) != {7680}):
            raise AssertionError(f'{arm}: shape mismatch {len(rows)} {len(train)} {len(val)} {sectors}')
        fields = list(old_rows[0])
        with (target / 'manifest.tsv').open('w', encoding='utf8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=fields, delimiter='\t', extrasaction='raise')
            writer.writeheader()
            writer.writerows(rows)
        (target / 'split.json').write_text(json.dumps(split, indent=2), encoding='utf8')
        audit = {'arm': arm, 'train_structures': 320, 'validation_structures': 80, 'train_cases': 46080,
                 'validation_cases': 11520, 'per_sector_train': dict(sorted(sectors.items())),
                 'composition': Counter('sy' if r['structure'].startswith('sy') else
                                        ('sA' if r['structure'].startswith('sA') else r['structure'][0])
                                        for r in rows),
                 'existing_manifest_sha256': existing_audit['manifest_sha256'],
                 'family_manifest_sha256': family_audit['manifest_sha256'],
                 'manifest_sha256': sha256(target / 'manifest.tsv')}
        (target / 'AUDIT.json').write_text(json.dumps(audit, indent=2), encoding='utf8')
        print(json.dumps(audit), flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('stage', choices=('family', 'arms'))
    p.add_argument('--workers', type=int, default=6)
    p.add_argument('--limit', type=int, default=0, help='family preview on the first N structures (no manifest)')
    args = p.parse_args()
    if args.stage == 'family':
        run_family(args.workers, args.limit)
    else:
        build_arms()


if __name__ == '__main__':
    main()
