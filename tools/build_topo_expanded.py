"""Build the WI-21 expanded legal synthetic raster corpus.

Merges the existing approved merged corpus (200 structures) with the new
same-parameter old-style corpus (100 structures) and the new same-parameter
graph-branch v3 corpus (100 structures). Filters resolution < 16, remaps the
new source names to sA000-sA099 / bA000-bA099, deduplicates exact
prepared-canvas content, copies templates/cases byte-for-byte, writes a fresh
stratified 80/20 split (seed 2701), an audit, and an atomic completion marker.

No augmentation, no generator edits, no training.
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
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from topo_raster_data import prepare

EXISTING = ROOT / "build/topo_synthetic_merged_raster"
OLD_EXPANSION = ROOT / "build/topo_synthetic_expansion_raster"
BRANCH_EXPANSION = ROOT / "build/topo_synthetic_branch_expansion_raster"
OUT = ROOT / "build/topo_synthetic_expanded_raster"
CLEAN = ROOT / "build/topo_clean_restart"
SPLIT_PATH = CLEAN / "expanded_split.json"
AUDIT_PATH = CLEAN / "expanded_split_audit.json"
MARKER_PATH = CLEAN / "EXPANSION_COMPLETE.json"
PRE_HASH_PATH = CLEAN / "expansion_generator_hashes_pre.json"
MIN_RES = 16
SPLIT_SEED = 2701
EXPECTED_STRUCTURES = 400
EXPECTED_CASES = 9600
EXPECTED_TRAIN_STRUCTURES = 320
EXPECTED_VAL_STRUCTURES = 80
EXPECTED_TRAIN_CASES = 7680
EXPECTED_VAL_CASES = 1920
NOMINAL = {1: 0.0, 2: 10.0, 3: 20.0, 4: 30.0, 5: 45.0, 6: 60.0}
GROUPS = ("s", "sA", "b", "bA")
GROUP_BY_SOURCE = {
    "old": "s",
    "new": "b",
    "old_expansion": "sA",
    "branch_expansion": "bA",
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


def case_hash(mask) -> str:
    return hashlib.sha256((mask > 0.5).astype("uint8").tobytes()).hexdigest()


def directory_aggregate(root: Path) -> dict:
    records = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            records.append({
                "path": path.relative_to(root).as_posix(),
                "size": path.stat().st_size,
                "sha256": sha256_file(path),
            })
    digest = hashlib.sha256(
        json.dumps(records, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest().upper()
    return {
        "path": str(root),
        "file_count": len(records),
        "total_size": sum(record["size"] for record in records),
        "aggregate_sha256": digest,
        "method": (
            "SHA256 of compact sorted JSON records "
            "[{path,size,sha256}] over all files"
        ),
    }


def read_rows(path: Path) -> list[dict]:
    return list(csv.DictReader(path.open(encoding="utf-8"), delimiter="\t"))


def mapped_name(source: str, original: str) -> str:
    if source == "old_expansion":
        if not original.startswith("s"):
            raise ValueError(original)
        return "sA" + original[1:]
    if source == "branch_expansion":
        if not original.startswith("b"):
            raise ValueError(original)
        return "bA" + original[1:]
    return original


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def main() -> int:
    started = time.time()
    if OUT.exists():
        raise SystemExit(f"refusing to overwrite existing {OUT}")
    pre = json.loads(PRE_HASH_PATH.read_text(encoding="utf-8"))
    generator_paths = {
        "old_approved": ROOT / "tools/topo_synthetic_generator.py",
        "branch_v3": ROOT / "tools/topo_branch_generator_v3.py",
    }
    generator_after = {
        name: sha256_file(path) for name, path in generator_paths.items()
    }
    for name, path in generator_paths.items():
        if generator_after[name] != pre["sha256"][name]:
            raise SystemExit(
                f"generator changed: {name} {pre['sha256'][name]} -> "
                f"{generator_after[name]}"
            )

    (OUT / "templates").mkdir(parents=True)
    (OUT / "cases").mkdir(parents=True)

    source_roots = {
        "existing": EXISTING,
        "old_expansion": OLD_EXPANSION,
        "branch_expansion": BRANCH_EXPANSION,
    }
    entries = []
    template_source = {}
    source_counts = {}
    for label, root in source_roots.items():
        rows = read_rows(root / "manifest.tsv")
        filtered = [row for row in rows if int(row["resolution"]) >= MIN_RES]
        source_counts[label] = {
            "manifest_rows": len(rows),
            "filtered_rows": len(filtered),
            "structures": len({row["structure"] for row in filtered}),
        }
        for row in filtered:
            original_source = row["source"] if label == "existing" else label
            if original_source not in GROUP_BY_SOURCE:
                raise SystemExit(f"unknown source {original_source}")
            original_name = row["structure"]
            name = mapped_name(original_source, original_name)
            template_rel = f"templates/{name}_template.png"
            case_name = (
                f"{name}_{int(row['resolution']):03d}_g{int(row['group']):02d}.png"
            )
            case_rel = f"cases/{case_name}"
            source_case = root / row["path"]
            source_template = root / row["template"]
            if not source_case.exists() or not source_template.exists():
                raise SystemExit(f"missing source file for {row}")
            mask, _, _, _ = prepare(source_case)
            digest = case_hash(mask)
            if label == "existing":
                if digest != row["prepared_sha256"]:
                    raise SystemExit(
                        f"existing prepared hash mismatch {row['path']}"
                    )
            template_digest = case_hash(prepare(source_template)[0])
            if label == "existing":
                if template_digest != row["template_sha256"]:
                    raise SystemExit(
                        f"existing template hash mismatch {row['template']}"
                    )
            entries.append({
                "structure": name,
                "source_structure": original_name,
                "source": original_source,
                "group": GROUP_BY_SOURCE[original_source],
                "source_root": root,
                "source_case": source_case,
                "source_template": source_template,
                "template": template_rel,
                "path": case_rel,
                "template_size": int(row["template_size"]),
                "resolution": int(row["resolution"]),
                "group_id": int(row["group"]),
                "rotation": float(row["rotation"]),
                "prepared_sha256": digest,
                "template_sha256": template_digest,
            })
            template_source.setdefault(name, source_template)

    by_template_hash = defaultdict(list)
    for name, source_template in template_source.items():
        digest = case_hash(prepare(source_template)[0])
        by_template_hash[digest].append(name)
    template_duplicates = []
    ambiguous_structures = set()
    for digest, names in by_template_hash.items():
        if len(names) > 1:
            template_duplicates.append({
                "template_sha256": digest,
                "structures": sorted(names),
            })
            ambiguous_structures.update(names)

    by_case_hash = defaultdict(list)
    for entry in entries:
        by_case_hash[entry["prepared_sha256"]].append(entry)
    keep = []
    dedupe_records = []
    cross_ambiguous_hashes = set()
    same_structure_removed = 0
    for digest, group in by_case_hash.items():
        names = sorted({entry["structure"] for entry in group})
        if len(names) > 1:
            cross_ambiguous_hashes.add(digest)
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
    dropped = []
    kept_structures = []
    for name in sorted(template_source):
        if name in ambiguous_structures:
            dropped.append({
                "structure": name,
                "source": next(
                    entry["source"] for entry in entries
                    if entry["structure"] == name),
                "reason": "cross_structure_template_duplicate",
                "cases_kept": len(kept_by_structure.get(name, [])),
            })
            continue
        if not kept_by_structure.get(name):
            dropped.append({
                "structure": name,
                "source": next(
                    entry["source"] for entry in entries
                    if entry["structure"] == name),
                "reason": "no_cases_after_dedupe",
                "cases_kept": 0,
            })
            continue
        kept_structures.append(name)
    if len(kept_structures) != EXPECTED_STRUCTURES:
        raise SystemExit(
            f"expected {EXPECTED_STRUCTURES} structures, got "
            f"{len(kept_structures)}; dropped={len(dropped)}")
    if dropped:
        raise SystemExit(f"unexpected dropped structures: {dropped}")
    if template_duplicates:
        raise SystemExit(f"unexpected template duplicates: {template_duplicates}")

    manifest_rows = []
    for name in kept_structures:
        for entry in sorted(
                kept_by_structure[name],
                key=lambda item: (item["resolution"], item["group_id"])):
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

    with (OUT / "manifest.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=MANIFEST_FIELDS, delimiter="\t")
        writer.writeheader()
        writer.writerows(manifest_rows)
    with (OUT / "dedupe.tsv").open("w", encoding="utf-8", newline="") as stream:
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
        for record in template_duplicates:
            writer.writerow([
                record["template_sha256"], ",".join(record["structures"])])
    with (OUT / "dropped_structures.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["structure", "source", "reason", "cases_kept"],
            delimiter="\t")
        writer.writeheader()
        writer.writerows(dropped)

    structures_by_group = defaultdict(list)
    for name in kept_structures:
        source = next(
            entry["source"] for entry in entries if entry["structure"] == name)
        structures_by_group[GROUP_BY_SOURCE[source]].append(name)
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
            "existing_merged": str(EXISTING / "manifest.tsv"),
            "old_expansion": str(OLD_EXPANSION / "manifest.tsv"),
            "branch_expansion": str(BRANCH_EXPANSION / "manifest.tsv"),
        },
        "min_resolution": MIN_RES,
        "nominal_rotations": {str(key): value for key, value in NOMINAL.items()},
        "groups": {
            group: {
                "source": {
                    "s": "old", "sA": "old_expansion",
                    "b": "new", "bA": "branch_expansion",
                }[group],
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
            "dropped_structures": len(dropped),
            "cross_structure_ambiguous_case_groups": len(cross_ambiguous_hashes),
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
            group: sum(cases_by_structure[name]
                       for name in train_set
                       if name in set(structures_by_group[group]))
            for group in GROUPS
        },
        "val_cases_by_group": {
            group: sum(cases_by_structure[name]
                       for name in val_set
                       if name in set(structures_by_group[group]))
            for group in GROUPS
        },
        "unique_case_hash_groups": len(by_case_hash),
        "duplicate_case_groups": sum(
            1 for group in by_case_hash.values() if len(group) > 1),
        "duplicate_case_count": sum(
            len(group) - 1 for group in by_case_hash.values()),
        "unique_template_hash_groups": len(by_template_hash),
        "cross_structure_ambiguous_case_groups": len(cross_ambiguous_hashes),
        "same_structure_duplicate_cases_removed": same_structure_removed,
        "template_duplicate_groups": len(template_duplicates),
        "source_counts": source_counts,
        "generator_sha256_before": pre["sha256"],
        "generator_sha256_after": generator_after,
        "generators_unchanged": all(
            pre["sha256"][name] == generator_after[name]
            for name in generator_paths),
        "augmentation": "none",
        "prepare_transform": "foreground crop, binary mask, center pad (hash only)",
    }
    atomic_json(AUDIT_PATH, audit)
    atomic_json(OUT / "split_audit.json", audit)

    corpus_aggregate = directory_aggregate(OUT)
    marker = {
        "status": "complete",
        "work_item": "WI-21",
        "completed_utc": datetime.now(timezone.utc).isoformat(),
        "runtime_sec": round(time.time() - started, 3),
        "expanded_corpus": str(OUT),
        "manifest": str(OUT / "manifest.tsv"),
        "expanded_split": str(SPLIT_PATH),
        "expanded_split_audit": str(AUDIT_PATH),
        "counts": {
            "structures": len(kept_structures),
            "cases": len(manifest_rows),
            "templates": len(kept_structures),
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
            "cross_structure_ambiguous_case_groups": len(cross_ambiguous_hashes),
            "same_structure_duplicate_cases_removed": same_structure_removed,
            "template_duplicate_groups": len(template_duplicates),
            "dropped_structures": len(dropped),
        },
        "leakage": {
            "structure_overlap": len(train_set & val_set),
            "case_hash_overlap": len(train_hashes & val_hashes),
            "template_hash_overlap": len(train_templates & val_templates),
        },
        "seeds": {
            "old_approved_generator": 1301,
            "branch_v3_generator": 1314,
            "split": SPLIT_SEED,
        },
        "generator_hashes": {
            name: {
                "path": str(path),
                "sha256_before": pre["sha256"][name],
                "sha256_after": generator_after[name],
                "unchanged": pre["sha256"][name] == generator_after[name],
            }
            for name, path in generator_paths.items()
        },
        "sha256s": {
            "expanded_manifest": sha256_file(OUT / "manifest.tsv"),
            "expanded_split": sha256_file(SPLIT_PATH),
            "expanded_split_audit": sha256_file(AUDIT_PATH),
            "existing_merged_manifest": sha256_file(
                EXISTING / "manifest.tsv"),
            "old_expansion_manifest": sha256_file(
                OLD_EXPANSION / "manifest.tsv"),
            "branch_expansion_manifest": sha256_file(
                BRANCH_EXPANSION / "manifest.tsv"),
            "old_generator": generator_after["old_approved"],
            "branch_generator": generator_after["branch_v3"],
        },
        "expanded_corpus_aggregate": corpus_aggregate,
        "parameters_unchanged": True,
        "only_variations": [
            "new random seeds (old 1301, branch 1314, split 2701)",
            "new output directories",
            "new merged namespace sA000-sA099 / bA000-bA099",
        ],
        "augmentation": "none",
    }
    atomic_json(MARKER_PATH, marker)
    print(json.dumps({
        "marker": str(MARKER_PATH),
        "structures": len(kept_structures),
        "cases": len(manifest_rows),
        "train": [len(train), train_cases],
        "val": [len(val), val_cases],
        "dedupe": marker["dedupe"],
        "leakage": marker["leakage"],
        "runtime_sec": marker["runtime_sec"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

