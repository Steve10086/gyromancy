#!/usr/bin/env python3
"""Regenerate v2 cases from the current canonical structures.

Used to fix case-only deformation without regenerating canonical templates.
CPU only.
"""

from __future__ import annotations

import csv
import json
import math
import random
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import topo_branch_generator_v2 as gen
import validate_topo_branch_corpus_v2 as val


def case_overlap_ok(structure, paths, angle, limit=4.0):
    fitted = gen.fit_paths(paths, angle, 32, 2)
    masks = [gen.draw_mask([stroke], 32) < 128 for stroke in fitted]
    for index in range(1, len(paths)):
        prior = np.zeros_like(masks[index])
        for prior_index in range(index):
            prior |= masks[prior_index]
        shared = masks[index] & prior
        if not shared.any():
            continue
        attach = fitted[index][0]
        attach_pixel = (round(attach[0]), round(attach[1]))
        max_distance = max(
            math.hypot(x - attach_pixel[0], y - attach_pixel[1])
            for y, x in zip(*np.where(shared)))
        if max_distance > limit:
            return False
    return True


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--overlap-limit", type=float, default=4.0)
    args = parser.parse_args()
    corpus = Path(args.corpus).resolve()
    rows = list(csv.DictReader((corpus / "manifest.tsv").open(encoding="utf-8"),
                               delimiter="\t"))
    raw = json.loads((corpus / "structures.json").read_text(encoding="utf-8"))
    by_structure = {}
    for row in rows:
        by_structure.setdefault(row["structure"], []).append(row)
    case_hashes = {}
    new_rows = []
    for name in sorted(raw):
        structure = val.load_structure(name, raw[name])
        template = np.asarray(Image.open(
            corpus / "templates" / f"{name}_template.png").convert("L")).copy()
        cases = []
        structure_rows = sorted(by_structure[name],
                                key=lambda r: (int(r["resolution"]), int(r["group"])))
        for source in structure_rows:
            resolution = int(source["resolution"])
            group = int(source["group"])
            placement = None
            for attempt in range(800):
                case_seed = (structure.seed ^ (resolution * 131)
                             ^ (group * 977) ^ (attempt * 104729))
                angle = gen.ROTATIONS[(group - 1) % len(gen.ROTATIONS)] + attempt * 0.25
                paths = gen.case_paths_v2(structure, random.Random(case_seed))
                if not gen.case_topology_ok_v2(structure, paths):
                    continue
                if not case_overlap_ok(structure, paths, angle, args.overlap_limit):
                    continue
                image, width, connected, border = gen.render_case(
                    paths, resolution, angle, crop=True)
                case_digest = gen.digest(image)
                owner = case_hashes.get(case_digest)
                if not connected or border != 0:
                    continue
                if owner is not None and owner != name:
                    continue
                placement = (resolution, group, angle, image, width, case_digest,
                             border, case_seed)
                break
            if placement is None:
                raise RuntimeError(f"{name} {resolution} g{group}: no case placement")
            resolution, group, angle, image, width, case_digest, border, case_seed = placement
            path = corpus / "cases" / f"{name}_{resolution:03d}_g{group:02d}.png"
            Image.fromarray(image).save(path)
            case_hashes[case_digest] = name
            row = dict(source)
            row["rotation"] = angle
            row["size"] = f"{image.shape[1]}x{image.shape[0]}"
            row["path"] = str(path.relative_to(corpus))
            row["uncropped_border_px"] = border
            row["case_seed"] = case_seed
            new_rows.append(row)
            cases.append(gen.Case(structure, resolution, group, angle, image,
                                  path, width, True))
        gen.contact_sheet(structure, template, cases, gen.RESOLUTIONS,
                          tuple(range(1, gen.GROUPS + 1)), corpus)
        print("cases", name, len(cases), flush=True)
    new_rows.sort(key=lambda r: (r["structure"], int(r["resolution"]),
                                 int(r["group"])))
    with (corpus / "manifest.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=gen.MANIFEST_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(new_rows)
    print("wrote", len(new_rows), "rows", flush=True)


if __name__ == "__main__":
    main()
