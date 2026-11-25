#!/usr/bin/env python3
"""Audit the full S200 edited bank and issue a view-level hard-negative allowlist."""

from collections import Counter, defaultdict
import csv
from itertools import combinations
import json
import math
from pathlib import Path
import time

import numpy as np
from PIL import Image
from scipy.ndimage import generate_binary_structure, label
import torch

import build_s200_edited_inputs as inputs
import build_s200_local_variants as source
import s200_glyph_topology as topo
from topo_vector_template import _stroke_margin, stroke_pixel_width


OUT = source.OUT.parent / 's200_edited_hard_negative_audit_v1'
ANGLE = 5
STEPS = 360 // ANGLE
NEIGHBORS = 12
SPLIT_NEIGHBORS = 6
NEAR = .96
MIN_VISIBLE_VIEWS = 4


def read_manifest():
    path = inputs.OUT / 'manifest.tsv'
    audit = json.loads((inputs.OUT / 'AUDIT.json').read_text(encoding='utf8'))
    if source.symbolic.sha256(path) != audit['manifest_sha256']:
        raise ValueError('The input archive does not match its fingerprint')
    with path.open(encoding='utf8', newline='') as f:
        return list(csv.DictReader(f, delimiter='\t')), audit


def load_bank():
    parents = source.metadata_table()
    path = source.OUT / 'structures.json'
    audit = json.loads((source.OUT / 'AUDIT.json').read_text(encoding='utf8'))
    if source.symbolic.sha256(path) != audit['outputs_sha256']['structures.json']:
        raise ValueError('Edited template metadata changed before audit')
    bank = {name: {'parent': name, 'split': row['split'], 'paths': [s.points for s in row['strokes']]}
            for name, row in parents.items()}
    for row in json.loads(path.read_text(encoding='utf8')):
        bank[row['id']] = {'parent': row['parent'], 'split': row['split'],
                           'paths': [np.array(value['points']) for value in row['paths']]}
    return dict(sorted(bank.items())), audit['outputs_sha256']['structures.json']


def edge_array(paths):
    return np.concatenate([np.stack((p[:-1], p[1:]), axis=1) for p in paths], axis=0)


def rotation_render(edges, side, angle):
    width = stroke_pixel_width(1., side)
    margin = _stroke_margin(width)
    radians = math.radians(angle)
    cos, sin = math.cos(radians), math.sin(radians)
    x, y = (edges - .5).transpose(2, 0, 1)
    rotated = np.stack((.5 + x * cos - y * sin, .5 + x * sin + y * cos), -1)
    low, high = rotated.min((0, 1)), rotated.max((0, 1))
    usable = max(1, side - 1 - 2 * margin)
    span = (high - low).clip(1e-6)
    scale = float((usable / span).min())
    translation = margin + (usable - span * scale) / 2 - low * scale
    fitted = (rotated * scale + translation).reshape(-1, 4)
    image = source.raster.fitted_mask_segments(fitted, side, width)
    if image is None or not (image < 128).any():
        raise ValueError('Rotation audit produced an empty raster')
    return image < 128


def crop(mask):
    y, x = np.where(mask)
    return mask[y.min():y.max() + 1, x.min():x.max() + 1]


def center(dest, bitmap):
    height, width = bitmap.shape
    y, x = (dest.shape[0] - height) // 2, (dest.shape[1] - width) // 2
    dest[y:y + height, x:x + width] = bitmap


def exact_pairs(index):
    found = {}
    for group in index.values():
        if len(group) > 1:
            for a, b in combinations(sorted(group), 2):
                found.setdefault((a, b), (group[a], group[b]))
    return found


def raster_bank(definitions, side):
    names = list(definitions)
    frames = np.zeros((len(names), STEPS, side, side), dtype=bool)
    rotation_index = defaultdict(dict)
    canonical_index = defaultdict(dict)
    self_aliases = 0
    lookup = list(range(0, 90, ANGLE))
    for i, name in enumerate(names):
        edges = edge_array(definitions[name]['paths'])
        mask_zero = None
        for k, degrees in enumerate(lookup):
            mask = rotation_render(edges, side, degrees)
            key = source.orbit_key(mask)
            rotation_index[key].setdefault(i, degrees)
            if degrees == 0:
                canonical_index[key][i] = 0
                mask_zero = mask
            bitmap = crop(mask)
            for q in range(4):
                center(frames[i, k + q * len(lookup)], np.rot90(bitmap, -q))
        zero = crop(mask_zero)
        self_aliases += any(np.array_equal(zero, np.rot90(zero, q)) for q in (1, 2, 3))
    return frames, exact_pairs(canonical_index), exact_pairs(rotation_index), self_aliases


def graph_risk(signatures, a, b):
    left, right = signatures[a], signatures[b]
    if {item.class_id for item in left} & {item.class_id for item in right}:
        return 'possible_same_topology', {}
    differences = topo.differences([s.measures for s in left], [s.measures for s in right])
    if not differences:
        return 'unverified_topological_difference', {}
    return 'has_structural_difference', differences


@torch.inference_mode()
def nearest(frames, splits, device):
    key = torch.from_numpy(frames[:, 0, None].copy()).to(device)
    bank = source.orientation.build_raster_bank(key)
    result = set()
    for start in range(0, len(key), 48):
        scores = source.orientation.raster_scores(key[start:start + 48], bank).amax(-1)
        for i, others in enumerate(scores.argsort(descending=True).tolist(), start):
            others = [j for j in others if j != i]
            same = [j for j in others if splits[i] == splits[j]][:SPLIT_NEIGHBORS]
            for rival in set(others[:NEIGHBORS]) | set(same):
                result.add(tuple(sorted((i, rival))))
    return result


@torch.inference_mode()
def rotation_coverage(frames, pairs, device):
    masks = torch.from_numpy(frames).to(device)
    radius = masks.clone()
    radius[:, :, 1:, :] |= masks[:, :, :-1, :]
    radius[:, :, :-1, :] |= masks[:, :, 1:, :]
    radius[:, :, :, 1:] |= masks[:, :, :, :-1]
    radius[:, :, :, :-1] |= masks[:, :, :, 1:]
    count = masks.sum((-2, -1), dtype=torch.int32)

    def against(a, b):
        # a(0 degrees) against b(rotated), both exactly rasterized. Repeat
        # the opposite anchoring to reduce one-sided discretization bias.
        from_a = (masks[a, :1] & radius[b]).sum((-2, -1), dtype=torch.int32) / count[a, :1]
        from_b = (radius[a, :1] & masks[b]).sum((-2, -1), dtype=torch.int32) / count[b]
        return torch.minimum(from_a, from_b)

    result = {}
    for start in range(0, len(pairs), 64):
        sub = pairs[start:start + 64]
        i, j = torch.tensor(sub, device=device).T
        f, g = against(i, j), against(j, i)
        combined = torch.cat((f, g), 1)
        best, where = combined.max(1)
        for pair, value, slot in zip(sub, best.tolist(), where.tolist()):
            result[pair] = (value, (slot % STEPS) * ANGLE, 'right' if slot < STEPS else 'left')
    return result


def raster_regions(mask):
    foreground, count = label(mask, structure=generate_binary_structure(2, 2))
    background, holes = label(~np.pad(mask, 1), structure=generate_binary_structure(2, 1))
    ink_sizes = np.bincount(foreground.ravel(), minlength=count + 1)[1:]
    hole_sizes = np.bincount(background.ravel(), minlength=holes + 1)[2:]
    return tuple((int((ink_sizes >= size).sum()), int((hole_sizes >= size).sum()), 0, 0) for size in (1, 2))


def topology_pass(frames):
    # Component and cavity counts are cheap enough to require evidence across
    # every raster orientation for cross-family nominations.
    return [tuple(signature for image in f[:90 // ANGLE] for signature in raster_regions(image)) for f in frames]


def pair_scopes(pairs, parents, splits):
    return {'pairs': len(pairs), 'templates': len({i for a, b in pairs for i in (a, b)}),
            'same_parent': sum(parents[a] == parents[b] for a, b in pairs),
            'different_parent': sum(parents[a] != parents[b] for a, b in pairs),
            'cross_split': sum(splits[a] != splits[b] for a, b in pairs)}


def checked_band(template_metrics, query_metrics, negative_metrics, witness):
    approved = []
    for feature, side in witness.items():
        k = topo.FEATURES.index(feature)
        expected = [v[k] for v in template_metrics]
        observed = [v[k] for v in query_metrics]
        rival = [v[k] for v in negative_metrics]
        if not all(min(expected) <= value <= max(expected) for value in observed):
            continue
        if (side == 1 and min(observed) > max(rival)) or (side == -1 and max(observed) < min(rival)):
            approved.append(feature)
    return approved


def visible_evidence(rows, names, parents, wanted, nominal):
    ids = {name: i for i, name in enumerate(names)}
    groups = defaultdict(list)
    for row in rows:
        groups[row['source_case']].append(row)
    if set(map(len, groups.values())) != {4}:
        raise ValueError('An observed family view is incomplete')
    candidates, confirmed, stats = {}, Counter(), Counter()
    for i, (key, items) in enumerate(groups.items(), 1):
        side = int(items[0]['resolution'])
        local = {ids[row['structure']]: row for row in items}
        pos_pixels, pos_regions = {}, {}
        for number, row in local.items():
            with Image.open(inputs.OUT / row['image_path']) as image:
                mask = np.asarray(image.convert('L')) < 128
            pos_pixels[number] = topo.raster_measures(mask, side)
            pos_regions[number] = raster_regions(mask)
        for number, row in local.items():
            if row['ambiguous_templates']:
                stats[row['split'], side, 'ambiguous_images'] += 1
                candidates[row['image_path']] = ([], [])
                continue
            family, outside = [], []
            visible = set(filter(None, row['visible_family_negatives'].split(',')))
            for other in local.keys() - {number}:
                if names[other] not in visible:
                    continue
                pair = tuple(sorted((number, other)))
                witness = wanted[side].get(number, {}).get(other, {})
                differences = topo.differences(pos_pixels[number], pos_pixels[other])
                seen = [feature for feature, sign in witness.items() if differences.get(feature) == sign]
                if not seen or local[other]['ambiguous_templates']:
                    continue
                family.append((other, seen))
                if number < other:
                    confirmed[(side, *pair)] += 1
            for other, witness in wanted[side].get(number, {}).items():
                if parents[other] == parents[number]:
                    continue
                seen = checked_band(nominal[side][number], pos_regions[number], nominal[side][other], witness)
                if seen:
                    outside.append((other, seen))
            candidates[row['image_path']] = (family, outside)
        if i % 2400 == 0:
            print(json.dumps({'observed_family_views_audited': i}), flush=True)
    allowed = []
    for row in rows:
        side, label = int(row['resolution']), row['structure']
        number = ids[label]
        family, outside = candidates[row['image_path']]
        family = [(other, clues) for other, clues in family
                  if confirmed[(side, *sorted((number, other)))] >= MIN_VISIBLE_VIEWS]
        all_allowed = family + outside
        if all_allowed:
            stats[row['split'], side, 'rows_with_hard_negatives'] += 1
        if family:
            stats[row['split'], side, 'rows_with_family_negatives'] += 1
        if outside:
            stats[row['split'], side, 'rows_with_cross_parent_negatives'] += 1
        stats[row['split'], side, 'family_negatives'] += len(family)
        stats[row['split'], side, 'cross_parent_negatives'] += len(outside)
        stats[row['split'], side, 'observed_rows'] += 1
        allowed.append({'image_path': row['image_path'], 'structure': label, 'split': row['split'], 'resolution': side,
                        'source_case': row['source_case'], 'family_negatives': ','.join(names[j] for j, _ in family),
                        'cross_parent_negatives': ','.join(names[j] for j, _ in outside),
                        'witnesses': json.dumps({names[j]: clue for j, clue in all_allowed}, separators=(',', ':'))})
    return allowed, stats, confirmed


def run():
    if (OUT / 'RESULTS.json').exists():
        raise FileExistsError(OUT / 'RESULTS.json')
    OUT.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    torch.set_num_threads(1)
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    definitions, source_sha = load_bank()
    if len(definitions) != 1600:
        raise ValueError('Expected the complete 1,600-template bank')
    names = list(definitions)
    parents = [definitions[name]['parent'] for name in names]
    splits = [definitions[name]['split'] for name in names]
    family = defaultdict(list)
    for i, parent in enumerate(parents):
        family[parent].append(i)
    family_pairs = {pair for members in family.values() for pair in combinations(members, 2)}
    classes = topo.StructuralClasses()
    signatures = []
    for i, template in enumerate(definitions.values(), 1):
        signatures.append(topo.high_resolution(template['paths'], classes))
        if i % 400 == 0:
            print(json.dumps({'high_resolution_glyphs': i, 'seconds': round(time.monotonic() - start, 1)}), flush=True)
    risks = {}

    rotation_rows, template_rows = [], []
    overlaps, wanted, nominal = {}, {}, {}
    for side in source.RESOLUTIONS:
        frames, exact0, exact, self_alias = raster_bank(definitions, side)
        compared = sorted(family_pairs | nearest(frames, splits, device))
        approximate = rotation_coverage(frames, compared, device)
        near = {pair for pair, (value, _, _) in approximate.items() if value >= NEAR}
        blocked = set(exact) | near
        nominal[side] = topology_pass(frames)
        close_hard = defaultdict(dict)
        counts = Counter()
        for a, b in compared:
            pair = (a, b)
            if pair not in risks:
                risks[pair] = graph_risk(signatures, a, b)
            category, witness = risks[pair]
            if category == 'has_structural_difference' and pair not in blocked and splits[a] == splits[b]:
                if parents[a] == parents[b]:
                    observed = witness
                else:
                    rendered = topo.differences(nominal[side][a], nominal[side][b])
                    observed = {feature: sign for feature, sign in witness.items()
                                if feature in ('components', 'cycles') and rendered.get(feature) == sign}
                if observed:
                    close_hard[a][b] = observed
                    close_hard[b][a] = {feature: -sign for feature, sign in observed.items()}
            approved = b in close_hard[a]
            if parents[a] == parents[b]:
                counts['same_family_structural_candidates'] += approved
            else:
                counts['cross_family_structural_candidates'] += approved
            template_rows.append({'resolution': side, 'template_a': names[a], 'template_b': names[b],
                                  'same_family': parents[a] == parents[b], 'same_split': splits[a] == splits[b],
                                  'topology': category, 'rotation_overlap': pair in blocked,
                                  'structural_template_candidate': approved,
                                  'feature_witness': ','.join(close_hard[a].get(b, {}))})
        wanted[side] = close_hard
        for a, b in sorted(blocked):
            degree = exact.get((a, b), ('', ''))
            score, angle, rotated_side = approximate.get((a, b), ('', '', ''))
            rotation_rows.append({'resolution': side, 'template_a': names[a], 'template_b': names[b],
                                  'same_parent': parents[a] == parents[b], 'same_split': splits[a] == splits[b],
                                  'exact_at_canonical_quarter_turns': (a, b) in exact0,
                                  'exact_in_sampled_rotation_bank': (a, b) in exact, 'exact_angle_a': degree[0],
                                  'exact_angle_b': degree[1], 'max_bidirectional_1px_overlap': score,
                                  'highest_score_rotation': angle, 'rotated_template': rotated_side})
        overlaps[side] = {'canonical_exact': pair_scopes(exact0, parents, splits),
                          'all_rotations_exact': pair_scopes(exact, parents, splits),
                          'near_on_full_bank_neighbors': pair_scopes(near, parents, splits),
                          'screened_pairs': len(compared), 'self_alias_at_nonzero_quarter': self_alias, **counts}
        print(json.dumps({'resolution': side, **overlaps[side], 'seconds': round(time.monotonic() - start, 1)}), flush=True)
    rows, input_audit = read_manifest()
    if input_audit['source_sha256'] != source_sha:
        raise ValueError('The input and template audits refer to different banks')
    approved, stats, seen = visible_evidence(rows, names, parents, wanted, nominal)
    source_rows = {row['image_path']: row for row in rows}
    member = {name: definition['split'] for name, definition in definitions.items()}
    for row in approved:
        initial = source_rows[row['image_path']]
        present = [name for field in ('family_negatives', 'cross_parent_negatives')
                   for name in row[field].split(',') if name]
        if row['structure'] in present or any(member[name] != row['split'] for name in present):
            raise ValueError('An allowed negative crosses label or split boundaries')
        if initial['ambiguous_templates'] and present:
            raise ValueError('A label-ambiguous view entered the allowlist')
    inputs.csv_table(OUT / 'ROTATION_OVERLAPS.tsv', rotation_rows)
    inputs.csv_table(OUT / 'TEMPLATE_PAIR_AUDIT.tsv', template_rows)
    inputs.csv_table(OUT / 'APPROVED_HARD_NEGATIVES.tsv', approved)
    family_categorized = Counter(risks[pair][0] for pair in family_pairs)
    report = {'templates': len(names), 'observed_inputs': len(rows), 'high_resolution_topology_classes': classes.size,
              'family_pair_topology': dict(family_categorized), 'angle_increment': ANGLE, 'resolutions': overlaps,
              'observation': {part: {str(side): {metric: value for (tag, r, metric), value in stats.items()
                                                    if tag == part and r == side} for side in source.RESOLUTIONS}
                              for part in ('train', 'val')},
              'stable_visible_family_pairs': {str(side): sum(amount >= MIN_VISIBLE_VIEWS and key[0] == side
                                                             for key, amount in seen.items()) for side in source.RESOLUTIONS},
              'minimum_matching_views_per_family': MIN_VISIBLE_VIEWS, 'template_metadata_sha256': source_sha,
              'input_manifest_sha256': input_audit['manifest_sha256'],
              'allowlist_sha256': source.symbolic.sha256(OUT / 'APPROVED_HARD_NEGATIVES.tsv'),
              'seconds': round(time.monotonic() - start, 1)}
    source.write_json(OUT / 'RESULTS.json', report)
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    run()
