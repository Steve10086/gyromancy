#!/usr/bin/env python3
"""Build the WI-25 vector-master expanded corpus and split.

Merges the two new source corpora (s/sA old system, b/bA graph-branch v3),
filters resolution < 16, deduplicates exact prepared canvases, writes a fresh
stratified 80/20 split (seed 3701), and copies display sheets. No augmentation,
no generator edits, no training.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import random
import shutil
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from topo_raster_data import prepare  # noqa: E402

OLD_SOURCE = ROOT / "build/topo_synthetic_vector_raster"
BRANCH_SOURCE = ROOT / "build/topo_synthetic_branch_vector_raster"
OUT = ROOT / "build/topo_synthetic_vector_expanded_raster"
CLEAN = ROOT / "build/topo_clean_restart"
SPLIT_PATH = CLEAN / "vector_expanded_split.json"
AUDIT_PATH = CLEAN / "vector_expanded_split_audit.json"
BUILD_PATH = CLEAN / "vector_expanded_build.json"
MIN_RES = 16
SPLIT_SEED = 3701
EXPECTED_STRUCTURES = 400
EXPECTED_CASES = 9600
EXPECTED_TRAIN_STRUCTURES = 320
EXPECTED_VAL_STRUCTURES = 80
EXPECTED_TRAIN_CASES = 7680
EXPECTED_VAL_CASES = 1920
NOMINAL = {1: 0.0, 2: 10.0, 3: 20.0, 4: 30.0, 5: 45.0, 6: 60.0}
GROUPS = ("s", "sA", "b", "bA")
SOURCE_MAP = {
    "s": "old",
    "sA": "old_expansion",
    "b": "new",
    "bA": "branch_expansion",
}
MANIFEST_FIELDS = [
    "structure", "template", "template_size", "resolution", "group",
    "rotation", "nominal_rotation", "source", "source_structure", "path",
    "prepared_sha256", "template_sha256",
]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def prepared_hash(path: Path) -> str:
    canvas, _, _, _ = prepare(path)
    return hashlib.sha256(
        (canvas > 0.5).astype("uint8").tobytes()).hexdigest()


def read_rows(path: Path):
    return list(csv.DictReader(path.open(encoding="utf-8"), delimiter="\t"))


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def group_of(name: str) -> str:
    return "sA" if name.startswith("sA") else (
        "bA" if name.startswith("bA") else name[0])


def source_structure(name: str) -> str:
    group = group_of(name)
    return name[0] + name[2:] if group in ("sA", "bA") else name


def main() -> int:
    started = time.time()
    if OUT.exists():
        raise SystemExit(f"refusing to overwrite existing {OUT}")
    (OUT / "templates").mkdir(parents=True)
    (OUT / "cases").mkdir(parents=True)

    entries = []
    template_source = {}
    source_counts = {}
    for label, root in (("old", OLD_SOURCE), ("branch", BRANCH_SOURCE)):
        rows = read_rows(root / "manifest.tsv")
        filtered = [row for row in rows if int(row["resolution"]) >= MIN_RES]
        source_counts[label] = {
            "manifest_rows": len(rows),
            "filtered_rows": len(filtered),
            "structures": len({row["structure"] for row in filtered}),
        }
        for row in filtered:
            name = row["structure"]
            group = group_of(name)
            if group not in SOURCE_MAP:
                raise SystemExit(f"unknown group for {name}")
            template_rel = f"templates/{name}_template.png"
            case_rel = (
                f"cases/{name}_{int(row['resolution']):03d}_"
                f"g{int(row['group']):02d}.png")
            source_case = root / row["path"]
            source_template = root / row["template"]
            if not source_case.exists() or not source_template.exists():
                raise SystemExit(f"missing source file for {row}")
            entries.append({
                "structure": name,
                "group_name": group,
                "source": SOURCE_MAP[group],
                "source_structure": source_structure(name),
                "source_root": root,
                "source_case": source_case,
                "source_template": source_template,
                "template": template_rel,
                "path": case_rel,
                "template_size": int(row["template_size"]),
                "resolution": int(row["resolution"]),
                "group_id": int(row["group"]),
                "rotation": float(row["rotation"]),
                "prepared_sha256": prepared_hash(source_case),
                "template_sha256": prepared_hash(source_template),
            })
            template_source.setdefault(name, source_template)

    by_case_hash = defaultdict(list)
    for entry in entries:
        by_case_hash[entry["prepared_sha256"]].append(entry)
    keep = []
    dedupe_records = []
    cross_ambiguous = set()
    same_structure_removed = 0
    for digest, group in by_case_hash.items():
        names = sorted({entry["structure"] for entry in group})
        if len(names) > 1:
            cross_ambiguous.add(digest)
            for entry in group:
                dedupe_records.append({
                    "prepared_sha256": digest,
                    "structure": entry["structure"],
                    "source": entry["source"],
                    "path": entry["path"],
                    "status": "cross_structure_ambiguous_removed",
                    "other_structures": ",".join(
                        name for name in names if name != entry["structure"]),
                })
            continue
        group.sort(key=lambda entry: (entry["group_id"], entry["path"]))
        keep.append(group[0])
        dedupe_records.append({
            "prepared_sha256": digest,
            "structure": group[0]["structure"],
            "source": group[0]["source"],
            "path": group[0]["path"],
            "status": "kept",
            "other_structures": "",
        })
        for entry in group[1:]:
            same_structure_removed += 1
            dedupe_records.append({
                "prepared_sha256": digest,
                "structure": entry["structure"],
                "source": entry["source"],
                "path": entry["path"],
                "status": "same_structure_duplicate_removed",
                "other_structures": "",
            })

    kept_by_structure = defaultdict(list)
    for entry in keep:
        kept_by_structure[entry["structure"]].append(entry)
    template_hashes = defaultdict(list)
    for name, source_template in template_source.items():
        template_hashes[prepared_hash(source_template)].append(name)
    template_duplicates = [
        {"template_sha256": digest, "structures": sorted(names)}
        for digest, names in template_hashes.items() if len(names) > 1]
    if template_duplicates:
        raise SystemExit(f"unexpected template duplicates: {template_duplicates}")
    if cross_ambiguous:
        raise SystemExit(
            f"unexpected cross-structure duplicates at >=16: {len(cross_ambiguous)}")
    kept_structures = sorted(kept_by_structure)
    if len(kept_structures) != EXPECTED_STRUCTURES:
        raise SystemExit(
            f"expected {EXPECTED_STRUCTURES} structures, got "
            f"{len(kept_structures)}")

    manifest_rows = []
    for name in kept_structures:
        for entry in sorted(kept_by_structure[name],
                            key=lambda item: (item["resolution"],
                                              item["group_id"])):
            target_template = OUT / entry["template"]
            target_case = OUT / entry["path"]
            if not target_template.exists():
                shutil.copy2(entry["source_template"], target_template)
            if not target_case.exists():
                shutil.copy2(entry["source_case"], target_case)
            manifest_rows.append({
                "structure": name,
                "template": entry["template"],
                "template_size": entry["template_size"],
                "resolution": entry["resolution"],
                "group": entry["group_id"],
                "rotation": entry["rotation"],
                "nominal_rotation": NOMINAL[entry["group_id"]],
                "source": entry["source"],
                "source_structure": entry["source_structure"],
                "path": entry["path"],
                "prepared_sha256": entry["prepared_sha256"],
                "template_sha256": entry["template_sha256"],
            })
    manifest_rows.sort(key=lambda row: (
        row["source"], row["structure"], row["resolution"], row["group"],
        row["path"]))
    if len(manifest_rows) != EXPECTED_CASES:
        raise SystemExit(
            f"expected {EXPECTED_CASES} cases, got {len(manifest_rows)}")

    with (OUT / "manifest.tsv").open("w", encoding="utf-8",
                                     newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=MANIFEST_FIELDS,
                                delimiter="\t")
        writer.writeheader()
        writer.writerows(manifest_rows)
    with (OUT / "dedupe.tsv").open("w", encoding="utf-8",
                                   newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["prepared_sha256", "structure", "source",
                                "path", "status", "other_structures"],
            delimiter="\t")
        writer.writeheader()
        writer.writerows(dedupe_records)
    with (OUT / "template_duplicates.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["template_sha256", "structures"])
    with (OUT / "dropped_structures.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["structure", "source", "reason", "cases_kept"])

    structures_by_group = defaultdict(list)
    for name in kept_structures:
        structures_by_group[group_of(name)].append(name)
    for group in GROUPS:
        if len(structures_by_group[group]) != 100:
            raise SystemExit(
                f"group {group} has {len(structures_by_group[group])} structures")
    rng = random.Random(SPLIT_SEED)
    train, val = [], []
    train_by_group, val_by_group = {}, {}
    for group in GROUPS:
        names = sorted(structures_by_group[group])
        rng.shuffle(names)
        cut = int(round(0.8 * len(names)))
        train.extend(names[:cut])
        val.extend(names[cut:])
        train_by_group[group] = len(names[:cut])
        val_by_group[group] = len(names[cut:])
    train_set, val_set = set(train), set(val)
    cases_by_structure = defaultdict(int)
    for row in manifest_rows:
        cases_by_structure[row["structure"]] += 1
    train_cases = sum(cases_by_structure[name] for name in train_set)
    val_cases = sum(cases_by_structure[name] for name in val_set)
    if (len(train) != EXPECTED_TRAIN_STRUCTURES
            or len(val) != EXPECTED_VAL_STRUCTURES
            or train_cases != EXPECTED_TRAIN_CASES
            or val_cases != EXPECTED_VAL_CASES):
        raise SystemExit("split count mismatch")
    split = {
        "seed": SPLIT_SEED,
        "method": "per-group structure shuffle, 80/20 (s, sA, b, bA)",
        "source": str(OUT / "manifest.tsv"),
        "source_manifests": {
            "old_vector": str(OLD_SOURCE / "manifest.tsv"),
            "branch_vector": str(BRANCH_SOURCE / "manifest.tsv"),
        },
        "min_resolution": MIN_RES,
        "nominal_rotations": {str(key): value for key, value in NOMINAL.items()},
        "groups": {
            group: {
                "source": SOURCE_MAP[group],
                "train_structures": train_by_group[group],
                "val_structures": val_by_group[group],
            }
            for group in GROUPS
        },
        "train": sorted(train),
        "val": sorted(val),
        "train_by_group": train_by_group,
        "val_by_group": val_by_group,
        "counts": {
            "structures": len(kept_structures),
            "cases": len(manifest_rows),
            "train_structures": len(train),
            "val_structures": len(val),
            "train_cases": train_cases,
            "val_cases": val_cases,
            "dropped_structures": 0,
            "cross_structure_ambiguous_case_groups": len(cross_ambiguous),
            "same_structure_duplicate_cases_removed": same_structure_removed,
            "template_duplicate_groups": len(template_duplicates),
        },
    }
    atomic_json(SPLIT_PATH, split)
    atomic_json(OUT / "split.json", split)

    train_hashes = {row["prepared_sha256"] for row in manifest_rows
                    if row["structure"] in train_set}
    val_hashes = {row["prepared_sha256"] for row in manifest_rows
                  if row["structure"] in val_set}
    train_templates = {row["template_sha256"] for row in manifest_rows
                       if row["structure"] in train_set}
    val_templates = {row["template_sha256"] for row in manifest_rows
                     if row["structure"] in val_set}
    audit = {
        **split["counts"],
        "structure_overlap": len(train_set & val_set),
        "case_hash_overlap": len(train_hashes & val_hashes),
        "template_hash_overlap": len(train_templates & val_templates),
        "train_groups": train_by_group,
        "val_groups": val_by_group,
        "train_cases_by_group": {
            group: sum(cases_by_structure[name] for name in train_set
                       if name in set(structures_by_group[group]))
            for group in GROUPS
        },
        "val_cases_by_group": {
            group: sum(cases_by_structure[name] for name in val_set
                       if name in set(structures_by_group[group]))
            for group in GROUPS
        },
        "unique_case_hash_groups": len(by_case_hash),
        "duplicate_case_groups": sum(
            1 for group in by_case_hash.values() if len(group) > 1),
        "duplicate_case_count": sum(
            len(group) - 1 for group in by_case_hash.values()),
        "cross_structure_ambiguous_case_groups": len(cross_ambiguous),
        "same_structure_duplicate_cases_removed": same_structure_removed,
        "template_duplicate_groups": len(template_duplicates),
        "source_counts": source_counts,
        "augmentation": "none",
    }
    atomic_json(AUDIT_PATH, audit)
    atomic_json(OUT / "split_audit.json", audit)

    for source in (OLD_SOURCE, BRANCH_SOURCE):
        for contact in source.glob("*_contact.png"):
            shutil.copy2(contact, OUT / contact.name)

    from topo_vector_generator import write_templates_overview
    templates = {}
    for row in manifest_rows:
        name = row["structure"]
        if name in templates:
            continue
        templates[name] = np.asarray(
            Image.open(OUT / row["template"]).convert("L"))
    write_templates_overview(templates, OUT)

    payload = {
        "status": "complete",
        "work_item": "WI-25",
        "corpus": str(OUT),
        "manifest": str(OUT / "manifest.tsv"),
        "split": str(SPLIT_PATH),
        "split_audit": str(AUDIT_PATH),
        "counts": {
            "structures": len(kept_structures),
            "cases": len(manifest_rows),
            "templates": len(templates),
            "train_structures": len(train),
            "val_structures": len(val),
            "train_cases": train_cases,
            "val_cases": val_cases,
            "structures_by_group": {
                group: len(structures_by_group[group]) for group in GROUPS},
            "cases_by_group": {
                group: sum(cases_by_structure[name]
                           for name in structures_by_group[group])
                for group in GROUPS},
        },
        "dedupe": {
            "unique_case_hash_groups": len(by_case_hash),
            "duplicate_case_groups": sum(
                1 for group in by_case_hash.values() if len(group) > 1),
            "duplicate_case_count": sum(
                len(group) - 1 for group in by_case_hash.values()),
            "cross_structure_ambiguous_case_groups": len(cross_ambiguous),
            "same_structure_duplicate_cases_removed": same_structure_removed,
            "template_duplicate_groups": len(template_duplicates),
            "dropped_structures": 0,
        },
        "leakage": {
            "structure_overlap": len(train_set & val_set),
            "case_hash_overlap": len(train_hashes & val_hashes),
            "template_hash_overlap": len(train_templates & val_templates),
        },
        "seeds": {
            "old_base": 13,
            "old_expansion": 1301,
            "branch_base": 16,
            "branch_expansion": 1314,
            "split": SPLIT_SEED,
        },
        "sha256s": {
            "manifest": sha256_file(OUT / "manifest.tsv"),
            "split": sha256_file(SPLIT_PATH),
            "split_audit": sha256_file(AUDIT_PATH),
        },
        "source_counts": source_counts,
        "runtime_sec": round(time.time() - started, 3),
        "augmentation": "none",
    }
    atomic_json(BUILD_PATH, payload)
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
