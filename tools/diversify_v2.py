#!/usr/bin/env python3
"""Diversity-aware repair for the v2 branch corpus.

This does not relax any isolation rule.  It regenerates selected structures with
the same v2 generator and keeps a replacement only when its canonical template
is less similar to the remaining corpus.  CPU only.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import topo_branch_generator_v2 as gen


def load_template(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("L")) < 128


def iou(first: np.ndarray, second: np.ndarray) -> float:
    intersection = np.logical_and(first, second).sum()
    union = np.logical_or(first, second).sum()
    return float(intersection / union) if union else 0.0


def diversity(templates: dict[str, np.ndarray]) -> dict:
    names = sorted(templates)
    values = []
    for first, second in itertools.combinations(names, 2):
        values.append(iou(templates[first], templates[second]))
    array = np.asarray(values)
    return {
        "count": len(names),
        "pairs": len(values),
        "median": float(np.median(array)),
        "p90": float(np.percentile(array, 90)),
        "p95": float(np.percentile(array, 95)),
        "max": float(array.max()),
        "ge05": float((array >= 0.5).mean()),
        "ge06": float((array >= 0.6).mean()),
        "ge07": float((array >= 0.7).mean()),
        "ge05_count": int((array >= 0.5).sum()),
        "ge06_count": int((array >= 0.6).sum()),
        "ge07_count": int((array >= 0.7).sum()),
    }


def read_manifest(path: Path) -> list[dict]:
    return list(csv.DictReader(path.open(encoding="utf-8"), delimiter="\t"))


def make_cases(candidate, existing_cases: dict[bytes, str], out_dir: Path):
    case_rows = []
    for resolution in gen.RESOLUTIONS:
        for group in range(1, gen.GROUPS + 1):
            placement = None
            for attempt in range(160):
                case_seed = (candidate.seed ^ (resolution * 131)
                             ^ (group * 977) ^ (attempt * 104729))
                angle = gen.ROTATIONS[(group - 1) % len(gen.ROTATIONS)] + attempt * 0.25
                paths = gen.case_paths_v2(candidate, random.Random(case_seed))
                if not gen.case_topology_ok_v2(candidate, paths):
                    continue
                image, width, connected, border = gen.render_case(
                    paths, resolution, angle, crop=True)
                case_digest = gen.digest(image)
                owner = existing_cases.get(case_digest)
                if not connected or border != 0:
                    continue
                if owner is not None and owner != candidate.name:
                    continue
                placement = (resolution, group, angle, image, width, case_digest,
                             border, case_seed)
                break
            if placement is None:
                return None
            case_rows.append(placement)
    return case_rows


def manifest_rows(candidate, template_path, cases, out_dir: Path):
    rows = []
    initial_spans = [initial.span for initial in candidate.initials]
    initial_lengths = [initial.length for initial in candidate.initials]
    branch_lengths = [branch.length for branch in candidate.branches]
    initial_attach = ";".join(
        f"{initial.index}:{initial.parent}@{initial.attach_frac:.4f}"
        for initial in candidate.initials if initial.parent >= 0)
    branch_attach = ";".join(
        f"{branch.index}:{branch.parent}@{branch.attach_frac:.4f}"
        for branch in candidate.branches)
    for (resolution, group, angle, image, width, case_digest, border,
         case_seed) in cases:
        path = out_dir / "cases" / f"{candidate.name}_{resolution:03d}_g{group:02d}.png"
        rows.append({
            "structure": candidate.name,
            "template": str(template_path.relative_to(out_dir)),
            "template_connected": 1,
            "template_size": gen.TEMPLATE_SIZE,
            "resolution": resolution,
            "group": group,
            "rotation": angle,
            "nodes": candidate.nodes,
            "edges": candidate.edges,
            "edge_kinds": ",".join(candidate.edge_kinds),
            "primitives": ",".join(candidate.primitives),
            "loops": candidate.loops,
            "width": width,
            "position_jitter": gen.BRANCH_POSITION_JITTER,
            "curve_jitter": gen.BRANCH_CONTROL_JITTER,
            "radial_jitter": gen.INITIAL_RADIAL_JITTER,
            "connected": 1,
            "size": f"{image.shape[1]}x{image.shape[0]}",
            "path": str(path.relative_to(out_dir)),
            "source": "branch_v2",
            "initial_count": candidate.initial_count,
            "initial_kinds": ",".join(initial.kind for initial in candidate.initials),
            "initial_span_min": f"{min(initial_spans):.6f}",
            "initial_span_max": f"{max(initial_spans):.6f}",
            "initial_length_min": f"{min(initial_lengths):.6f}",
            "initial_length_max": f"{max(initial_lengths):.6f}",
            "branches": len(candidate.branches),
            "branch_kinds": ",".join(branch.kind for branch in candidate.branches),
            "branch_length_min": f"{min(branch_lengths):.6f}",
            "branch_length_max": f"{max(branch_lengths):.6f}",
            "initial_attach_info": initial_attach,
            "branch_attach_info": branch_attach,
            "uncropped_border_px": border,
            "case_seed": case_seed,
        })
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", default=str(gen.DEFAULT_OUT))
    parser.add_argument("--replacements", type=int, default=20)
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--max-iou", type=float, default=0.42)
    parser.add_argument("--seed", type=int, default=150)
    args = parser.parse_args()

    corpus = Path(args.corpus).resolve()
    manifest_path = corpus / "manifest.tsv"
    structures_path = corpus / "structures.json"
    initial_path = corpus / "initial_metadata.tsv"
    branch_path = corpus / "branch_metadata.tsv"
    rows = read_manifest(manifest_path)
    structures = json.loads(structures_path.read_text(encoding="utf-8"))
    initial_rows = read_manifest(initial_path)
    branch_rows = read_manifest(branch_path)
    out_dir = corpus

    templates = {}
    for name in structures:
        templates[name] = load_template(corpus / "templates" / f"{name}_template.png")
    print("before", diversity(templates), flush=True)

    # Existing case owners, excluding structures that will be replaced.
    existing_cases = {}
    for row in rows:
        path = corpus / row["path"]
        image = np.asarray(Image.open(path).convert("L"))
        existing_cases[gen.digest(image)] = row["structure"]

    rng = random.Random(args.seed)
    replaced = set()
    for step in range(args.replacements):
        names = sorted(templates)
        scores = []
        for name in names:
            others = [iou(templates[name], templates[other])
                      for other in names if other != name]
            scores.append((sum(others) / len(others), max(others), name))
        scores.sort(reverse=True)
        target = None
        for _mean, _maximum, name in scores:
            if name not in replaced:
                target = name
                break
        if target is None:
            break
        k = int(next(row for row in rows if row["structure"] == target)["initial_count"])
        other_templates = {name: value for name, value in templates.items()
                           if name != target}
        best = None
        for _candidate_index in range(args.candidates):
            candidate = None
            for _attempt in range(30):
                kinds = [rng.choice(gen.INITIAL_KINDS) for _ in range(k)]
                candidate = gen.make_structure(int(target[1:]), k, kinds, rng)
                if candidate is None:
                    continue
                template, _, connected = gen.render(
                    candidate.strokes, gen.TEMPLATE_SIZE, 0.0, crop=False)
                digest = hashlib.sha256(
                    template.shape.__repr__().encode("ascii") + template.tobytes()).hexdigest()
                if not connected:
                    continue
                if any(
                        hashlib.sha256(
                            other.shape.__repr__().encode("ascii")
                            + other.tobytes()).hexdigest() == digest
                        for other in other_templates.values()):
                    continue
                ok, ir, br, _details = gen.analyze_canonical(candidate, template)
                if not ok:
                    continue
                values = [iou(template, other) for other in other_templates.values()]
                if max(values) > args.max_iou:
                    continue
                score = sum(values) / len(values)
                if best is None or score < best[0]:
                    best = (score, template, digest, candidate, ir, br)
                break
        if best is None:
            continue

        score, template, digest, candidate, ir, br = best
        for digest_key, owner in list(existing_cases.items()):
            if owner == target:
                del existing_cases[digest_key]
        cases = make_cases(candidate, existing_cases, out_dir)
        if cases is None:
            continue
        template_path = out_dir / "templates" / f"{candidate.name}_template.png"
        Image.fromarray(template).save(template_path)
        for resolution, group, angle, image, width, case_digest, border, case_seed in cases:
            path = out_dir / "cases" / f"{candidate.name}_{resolution:03d}_g{group:02d}.png"
            Image.fromarray(image).save(path)
        for _r, _g, _a, _i, _w, case_digest, _b, _s in cases:
            existing_cases[case_digest] = candidate.name

        case_objects = []
        for resolution, group, angle, image, width, case_digest, border, case_seed in cases:
            path = out_dir / "cases" / f"{candidate.name}_{resolution:03d}_g{group:02d}.png"
            case_objects.append(gen.Case(candidate, resolution, group, angle,
                                         image, path, width, True))
        gen.contact_sheet(candidate, template, case_objects, gen.RESOLUTIONS,
                          tuple(range(1, gen.GROUPS + 1)), out_dir)
        structures[candidate.name] = gen.structure_json(candidate, digest)
        rows = [row for row in rows if row["structure"] != target]
        rows.extend(manifest_rows(candidate, template_path, cases, out_dir))
        initial_rows = [row for row in initial_rows if row["structure"] != target]
        initial_rows.extend(ir)
        branch_rows = [row for row in branch_rows if row["structure"] != target]
        branch_rows.extend(br)
        templates[target] = template
        replaced.add(target)
        print(f"replaced {target} score={score:.4f} k={k} "
              f"kinds={','.join(i.kind for i in candidate.initials)} "
              f"n={len(candidate.branches)}", flush=True)

    rows.sort(key=lambda row: (row["structure"], int(row["resolution"]),
                               int(row["group"])))
    initial_rows.sort(key=lambda row: (row["structure"], int(row["initial"])))
    branch_rows.sort(key=lambda row: (row["structure"], int(row["branch"])))
    with manifest_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=gen.MANIFEST_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)
    with initial_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=gen.INITIAL_METADATA_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(initial_rows)
    with branch_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=gen.BRANCH_METADATA_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(branch_rows)
    structures_path.write_text(json.dumps(structures, indent=1), encoding="utf-8")
    gen.templates_overview(templates, out_dir)
    print("after", diversity(templates), flush=True)


if __name__ == "__main__":
    main()
