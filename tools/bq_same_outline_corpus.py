"""Generate matched outlines with different or hidden connections inside them."""

import argparse
import csv
import json
import math

import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import binary_dilation, binary_fill_holes, generate_binary_structure, label

import bq_posttrain_junction_labels as raster
from topo_pm45_aspect_preserved import resize32_aspect


OUT = raster.OUT.parent / 'bq_same_outline_150'
CORPUS = OUT / 'corpus'
SEED = 65083
FAMILIES = {'train': 80, 'dev': 16, 'test': 24}
RESOLUTIONS = (16, 24, 32, 48)
FOUR = generate_binary_structure(2, 1)
EIGHT = generate_binary_structure(2, 2)


def geometry(rng):
    count = int(rng.integers(5, 11))
    theta = np.arange(count) * 2 * math.pi / count + rng.uniform(0, 2 * math.pi)
    theta += rng.uniform(-.15, .15, size=count)
    radius = rng.uniform(.8, 1.21, size=count)
    ring = np.stack((np.cos(theta), np.sin(theta)), axis=1) * radius[:, None]
    ring *= rng.uniform(.75, 1.12, size=2)
    ports = (int(rng.integers(count)) + (np.arange(4) * count // 4)) % count
    endpoints = ring[ports] * rng.uniform(.36, .53, size=(4, 1)) + rng.uniform(-.07, .07, (4, 2))
    common = [np.vstack((ring, ring[:1]))]
    for root, end in zip(ring[ports], endpoints):
        elbow = .62 * root + .38 * end + rng.uniform(-.09, .09, 2)
        common.append(np.stack((root, elbow, end)))
    start = int(rng.integers(4))
    options = [(start - 1) % 4, (start + 1) % 4]
    rng.shuffle(options)
    bend = rng.uniform(-.16, .16)
    connectors = []
    for end_index in options:
        a, b = endpoints[[start, end_index]]
        x, y = b - a
        mid = (a + b) * .5 + bend * np.array((-y, x))
        u = np.linspace(0, 1, 9)[:, None]
        connectors.append((1 - u) ** 2 * a + 2 * u * (1 - u) * mid + u ** 2 * b)
    return common, connectors


def transformed(paths, rng):
    matrix = np.diag(rng.uniform(.85, 1.16, size=2)) + np.array(((0, rng.uniform(-.09, .09)), (rng.uniform(-.09, .09), 0)))
    frequency = rng.uniform(.8, 1.8, 2)
    phase = rng.uniform(-math.pi, math.pi, 2)
    amplitude = rng.uniform(-.10, .10, 2)
    return [path @ matrix + amplitude * np.sin(path[:, ::-1] * frequency + phase) for path in paths]


def matched_outline(masks):
    extent = binary_fill_holes(masks[2], structure=FOUR)
    outside = ~extent
    boundary = binary_dilation(np.pad(outside, 1, constant_values=True), structure=FOUR)[1:-1, 1:-1]
    return all(np.array_equal(binary_fill_holes(mask, structure=FOUR), extent)
               and not (masks[2] & ~mask).any() and np.array_equal(mask[boundary], masks[2][boundary])
               for mask in masks[:2])


def triple(common, connections, resolution, angle, width):
    result = [raster.full_raster(paths, angle, resolution, width)[1]
              for paths in ([*common, connections[0]], [*common, connections[1]], common)]
    masks = [image < 128 for image in result]
    if not all(label(mask, EIGHT)[1] == 1 for mask in masks):
        return None
    if not matched_outline(masks):
        return None
    additions = [mask & ~masks[2] for mask in masks[:2]]
    novel = [int((a & ~b).sum()) for a, b in (additions, additions[::-1])]
    if min(novel) < max(2, resolution // 16) or abs(additions[0].sum() - additions[1].sum()) > 2 * min(novel) + 3:
        return None
    return result, novel


def save_preview(tiles):
    cell = 112
    result = Image.new('L', (4 * cell + 12, len(tiles) * (cell + 18) + 24), color=255)
    draw = ImageDraw.Draw(result)
    for i, title in enumerate(('Template A', 'Template B', 'Clear input A', 'Missing connection')):
        draw.text((6 + i * cell, 4), title, fill=0)
    for row, (name, paths) in enumerate(tiles):
        y = 22 + row * (cell + 18)
        draw.text((6, y), name, fill=0)
        for i, path in enumerate(paths):
            with Image.open(path) as image:
                result.paste(image.resize((cell - 8, cell - 8), Image.Resampling.NEAREST), (6 + i * cell, y + 16))
    result.save(OUT / 'EXAMPLES.png')


def family_geometry(partition, index):
    rng = np.random.default_rng([SEED, list(FAMILIES).index(partition), index])
    expected_views = 3 if partition == 'train' else 2
    for discarded in range(200):
        common, connections = geometry(rng)
        canonical = triple(common, connections, 32, 0, 1.)
        if canonical is None or not matched_outline([resize32_aspect(image < 128) > 0 for image in canonical[0]]):
            continue
        trials = []
        for resolution in RESOLUTIONS:
            for trial in range(expected_views):
                for _ in range(35):
                    paths = transformed([*common, *connections], rng)
                    angle = float(rng.uniform(0, 360))
                    width = float(rng.uniform(1.15, 2.45))
                    rendered = triple(paths[:-2], paths[-2:], resolution, angle, width)
                    if rendered is not None:
                        trials.append((resolution, trial, angle, width, rendered, paths[:-2]))
                        break
        if len(trials) == len(RESOLUTIONS) * expected_views:
            return common, canonical, trials, discarded
    raise RuntimeError(f'unable to construct {partition}_{index:03d}')


def build():
    (CORPUS / 'templates').mkdir(parents=True, exist_ok=True)
    (CORPUS / 'cases').mkdir(exist_ok=True)
    rows, templates, tiles, rejection = [], [], [], {}
    for partition, count in FAMILIES.items():
        dropped = 0
        for index in range(count):
            name = f'{partition}_{index:03d}'
            _, canonical, trials, discarded = family_geometry(partition, index)
            dropped += discarded
            paths = []
            for variant, image in zip(('a', 'b', 'common'), canonical[0]):
                path = f'templates/{name}_{variant}.png'
                Image.fromarray(image).save(CORPUS / path)
                templates.append({'family': name, 'split': partition, 'variant': variant, 'path': path})
                paths.append(CORPUS / path)
            for resolution, trial, angle, width, (rendered, novel), _ in trials:
                images = []
                for key, image in zip(('a', 'b', 'missing'), rendered):
                    file = f'cases/{name}_{resolution}_{trial}_{key}.png'
                    Image.fromarray(raster.SOURCE.crop_foreground(image)).save(CORPUS / file)
                    images.append(CORPUS / file)
                    rows.append({'family': name, 'split': partition, 'resolution': resolution, 'angle': angle,
                                 'stroke_width_32': width, 'source_case': f'{name}_{resolution}_{trial}',
                                 'variant': key, 'image_path': file, 'novel_a': novel[0], 'novel_b': novel[1]})
                if partition == 'test' and index < 4 and resolution == 32 and trial == 0:
                    tiles.append((name, [paths[0], paths[1], images[0], images[2]]))
        rejection[partition] = dropped
        print(json.dumps({'split': partition, 'families_verified': count, 'rejected_geometries': dropped}), flush=True)
    with (CORPUS / 'manifest.tsv').open('w', newline='', encoding='utf8') as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), delimiter='\t')
        writer.writeheader()
        writer.writerows(rows)
    (CORPUS / 'templates.json').write_text(json.dumps(templates, indent=2), encoding='utf8')
    report = {'families': FAMILIES, 'verified_triplets': len(rows) // 3, 'input_images': len(rows),
              'template_images': len(templates), 'geometries_rejected': rejection,
              'matched_outline': 'bitwise identical silhouettes and exterior-facing boundary, including BQ template resize',
              'missing_input': 'identical shared shell and spokes with either discriminating link removed'}
    (CORPUS / 'AUDIT.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    save_preview(tiles)
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.parse_args()
    build()
