#!/usr/bin/env python3
"""Verify the WI-21 legal synthetic expansion (CPU only, read-only checks)."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from topo_raster_data import prepare

EXISTING_OLD = ROOT / "build/topo_synthetic_raster"
EXISTING_BRANCH = ROOT / "build/topo_synthetic_branch_raster_v3"
EXISTING_MERGED = ROOT / "build/topo_synthetic_merged_raster"
OLD_EXP = ROOT / "build/topo_synthetic_expansion_raster"
BRANCH_EXP = ROOT / "build/topo_synthetic_branch_expansion_raster"
EXPANDED = ROOT / "build/topo_synthetic_expanded_raster"
CLEAN = ROOT / "build/topo_clean_restart"
SPLIT_PATH = CLEAN / "expanded_split.json"
AUDIT_PATH = CLEAN / "expanded_split_audit.json"
MARKER_PATH = CLEAN / "EXPANSION_COMPLETE.json"
PRE_HASH_PATH = CLEAN / "expansion_generator_hashes_pre.json"
LEGAL_VERIFICATION = (
    ROOT / "build/archive/2026-11-02-post-augmentation/"
    "LEGAL_DATA_VERIFICATION_POST.json"
)
OUT_PATH = CLEAN / "expansion_verification.json"
MIN_RES = 16
RESOLUTIONS = {8, 12, 16, 24, 32, 48}
TRAIN_RESOLUTIONS = {16, 24, 32, 48}
GROUPS = {1, 2, 3, 4, 5, 6}
NOMINAL = {1: 0.0, 2: 10.0, 3: 20.0, 4: 30.0, 5: 45.0, 6: 60.0}
SOURCE_GROUP = {
    "old": "s", "new": "b", "old_expansion": "sA",
    "branch_expansion": "bA",
}
SOURCE_ROOT = {
    "old": EXISTING_MERGED,
    "new": EXISTING_MERGED,
    "old_expansion": OLD_EXP,
    "branch_expansion": BRANCH_EXP,
}
EXPECTED_STRUCTURES = {
    "s": {f"s{index:03d}" for index in range(100)},
    "sA": {f"sA{index:03d}" for index in range(100)},
    "b": {f"b{index:03d}" for index in range(100)},
    "bA": {f"bA{index:03d}" for index in range(100)},
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def case_hash(mask) -> str:
    return hashlib.sha256((mask > 0.5).astype("uint8").tobytes()).hexdigest()


def rows(path: Path) -> list[dict]:
    return list(csv.DictReader(path.open(encoding="utf-8"), delimiter="\t"))


def header(path: Path) -> list[str]:
    with path.open(encoding="utf-8") as stream:
        return next(csv.reader(stream, delimiter="\t"))


def check(condition: bool, message: str, failures: list[str]) -> None:
    if not condition:
        failures.append(message)


def constant_set(data: list[dict], column: str) -> set[str]:
    return {row[column] for row in data}


def check_old_corpus(failures: list[str]) -> dict:
    existing = rows(EXISTING_OLD / "manifest.tsv")
    new = rows(OLD_EXP / "manifest.tsv")
    check(header(EXISTING_OLD / "manifest.tsv")
          == header(OLD_EXP / "manifest.tsv"),
          "old manifest header differs", failures)
    check(len(existing) == 3600, "existing old rows != 3600", failures)
    check(len(new) == 3600, "new old rows != 3600", failures)
    check({row["structure"] for row in new}
          == {f"s{index:03d}" for index in range(100)},
          "new old structure names", failures)
    for root, label, data in ((EXISTING_OLD, "existing", existing),
                              (OLD_EXP, "new", new)):
        check(len(list((root / "templates").glob("*_template.png"))) == 100,
              f"{label} old template files", failures)
        check(len(list((root / "cases").glob("*.png"))) == 3600,
              f"{label} old case files", failures)
        check(len(list(root.glob("s*_contact.png"))) == 100,
              f"{label} old contact sheets", failures)
        check(len({(row["structure"], row["resolution"], row["group"])
                   for row in data}) == 3600,
              f"{label} old duplicate case keys", failures)
        check(Counter(row["structure"] for row in data)
              == Counter({f"s{index:03d}": 36 for index in range(100)}),
              f"{label} old rows per structure", failures)
        for column in ("template_connected", "template_size", "width",
                       "position_jitter", "curve_jitter", "radial_jitter",
                       "connected"):
            check(constant_set(data, column)
                  == constant_set(existing, column),
                  f"{label} old {column} differs", failures)
        check({int(row["resolution"]) for row in data} == RESOLUTIONS,
              f"{label} old resolutions", failures)
        check({int(row["group"]) for row in data} == GROUPS,
              f"{label} old groups", failures)
        for row in data:
            group = int(row["group"])
            delta = float(row["rotation"]) - NOMINAL[group]
            check(delta >= -1e-9 and abs(delta / 0.25 - round(delta / 0.25))
                  < 1e-6, f"{label} old rotation {row['path']}", failures)
    existing_sizes = {
        Image.open(path).size
        for path in sorted(EXISTING_OLD.glob("s*_contact.png"))}
    new_sizes = {
        Image.open(path).size
        for path in sorted(OLD_EXP.glob("s*_contact.png"))}
    check(new_sizes == existing_sizes, "old contact dimensions differ", failures)
    filtered = [row for row in new if int(row["resolution"]) >= MIN_RES]
    check(len(filtered) == 2400, "new old filtered rows != 2400", failures)
    check(len({row["structure"] for row in filtered}) == 100,
          "new old filtered structures", failures)
    return {
        "existing_rows": len(existing),
        "new_rows": len(new),
        "new_filtered_rows": len(filtered),
        "new_structures": len({row["structure"] for row in new}),
        "new_templates": len(list((OLD_EXP / "templates").glob("*_template.png"))),
        "new_cases": len(list((OLD_EXP / "cases").glob("*.png"))),
        "new_contact_sheets": len(list(OLD_EXP.glob("s*_contact.png"))),
        "constant_columns": {
            column: sorted(constant_set(new, column))
            for column in ("template_connected", "template_size", "width",
                           "position_jitter", "curve_jitter",
                           "radial_jitter", "connected")
        },
        "contact_dimensions": sorted(new_sizes),
    }


def check_branch_corpus(failures: list[str]) -> dict:
    existing = rows(EXISTING_BRANCH / "manifest.tsv")
    new = rows(BRANCH_EXP / "manifest.tsv")
    check(header(EXISTING_BRANCH / "manifest.tsv")
          == header(BRANCH_EXP / "manifest.tsv"),
          "branch manifest header differs", failures)
    check(len(existing) == 3600, "existing branch rows != 3600", failures)
    check(len(new) == 3600, "new branch rows != 3600", failures)
    check({row["structure"] for row in new}
          == {f"b{index:03d}" for index in range(100)},
          "new branch structure names", failures)
    for root, label, data in ((EXISTING_BRANCH, "existing", existing),
                              (BRANCH_EXP, "new", new)):
        check(len(list((root / "templates").glob("*_template.png"))) == 100,
              f"{label} branch template files", failures)
        check(len(list((root / "cases").glob("*.png"))) == 3600,
              f"{label} branch case files", failures)
        check(len(list(root.glob("b*_contact.png"))) == 100,
              f"{label} branch contact sheets", failures)
        check(len({(row["structure"], row["resolution"], row["group"])
                   for row in data}) == 3600,
              f"{label} branch duplicate case keys", failures)
        check(Counter(row["structure"] for row in data)
              == Counter({f"b{index:03d}": 36 for index in range(100)}),
              f"{label} branch rows per structure", failures)
        for column in ("template_connected", "template_size", "width",
                       "position_jitter", "curve_jitter", "radial_jitter",
                       "source", "connected", "uncropped_border_px"):
            check(constant_set(data, column)
                  == constant_set(existing, column),
                  f"{label} branch {column} differs", failures)
        check({int(row["resolution"]) for row in data} == RESOLUTIONS,
              f"{label} branch resolutions", failures)
        check({int(row["group"]) for row in data} == GROUPS,
              f"{label} branch groups", failures)
        for row in data:
            group = int(row["group"])
            delta = float(row["rotation"]) - NOMINAL[group]
            check(delta >= -1e-9 and abs(delta / 0.25 - round(delta / 0.25))
                  < 1e-6, f"{label} branch rotation {row['path']}", failures)
    check(header(EXISTING_BRANCH / "initial_metadata.tsv")
          == header(BRANCH_EXP / "initial_metadata.tsv"),
          "branch initial metadata header differs", failures)
    check(header(EXISTING_BRANCH / "branch_metadata.tsv")
          == header(BRANCH_EXP / "branch_metadata.tsv"),
          "branch branch metadata header differs", failures)
    initial = rows(BRANCH_EXP / "initial_metadata.tsv")
    branch = rows(BRANCH_EXP / "branch_metadata.tsv")
    check(len(initial) == 250, "new branch initial records != 250", failures)
    check(len(branch) == 493, "new branch branch records != 493", failures)
    check({row["strict_isolation"] for row in initial} == {"1"},
          "new branch initial strict isolation", failures)
    check({row["validation"] for row in initial} == {"PASS"},
          "new branch initial validation", failures)
    check({row["nonparent_adjacent_pixels"] for row in initial} == {"0"},
          "new branch initial nonparent", failures)
    check({row["strict_isolation"] for row in branch} == {"1"},
          "new branch strict isolation", failures)
    check({row["validation"] for row in branch} == {"PASS"},
          "new branch validation", failures)
    check({row["nonparent_adjacent_pixels"] for row in branch} == {"0"},
          "new branch nonparent", failures)
    check({row["attach_offset"] for row in branch}
          == {row["attach_offset"] for row in rows(
              EXISTING_BRANCH / "branch_metadata.tsv")},
          "branch attach_offset differs", failures)
    structures = json.loads(
        (BRANCH_EXP / "structures.json").read_text(encoding="utf-8"))
    check(sorted(structures) == [f"b{index:03d}" for index in range(100)],
          "branch structures.json names", failures)
    k_counts = Counter(int(item["initial_count"])
                       for item in structures.values())
    n_counts = Counter(len(item["branches"])
                       for item in structures.values())
    check(k_counts == Counter({2: 50, 3: 50}), "new branch k distribution",
          failures)
    check(set(n_counts) == {3, 4, 5, 6, 7}, "new branch n values", failures)
    check(set(int(row["initial_count"]) for row in new) == {2, 3},
          "new branch manifest k values", failures)
    check({len(row["branch_kinds"].split(",")) for row in new}
          <= {3, 4, 5, 6, 7}, "new branch manifest n values", failures)
    existing_sizes = {
        Image.open(path).size
        for path in sorted(EXISTING_BRANCH.glob("b*_contact.png"))}
    new_sizes = {
        Image.open(path).size
        for path in sorted(BRANCH_EXP.glob("b*_contact.png"))}
    check(new_sizes == existing_sizes, "branch contact dimensions differ",
          failures)
    validation = json.loads(
        (BRANCH_EXP / "validation.json").read_text(encoding="utf-8"))
    check(validation["verdict"] == "PASS", "branch validator verdict",
          failures)
    filtered = [row for row in new if int(row["resolution"]) >= MIN_RES]
    check(len(filtered) == 2400, "new branch filtered rows != 2400", failures)
    check(len({row["structure"] for row in filtered}) == 100,
          "new branch filtered structures", failures)
    return {
        "existing_rows": len(existing),
        "new_rows": len(new),
        "new_filtered_rows": len(filtered),
        "new_structures": len({row["structure"] for row in new}),
        "new_templates": len(list((BRANCH_EXP / "templates").glob("*_template.png"))),
        "new_cases": len(list((BRANCH_EXP / "cases").glob("*.png"))),
        "new_contact_sheets": len(list(BRANCH_EXP.glob("b*_contact.png"))),
        "initial_records": len(initial),
        "branch_records": len(branch),
        "k_distribution": dict(sorted(k_counts.items())),
        "n_distribution": dict(sorted(n_counts.items())),
        "validator_verdict": validation["verdict"],
        "constant_columns": {
            column: sorted(constant_set(new, column))
            for column in ("template_connected", "template_size", "width",
                           "position_jitter", "curve_jitter",
                           "radial_jitter", "source", "connected",
                           "uncropped_border_px")
        },
        "contact_dimensions": sorted(new_sizes),
    }


def check_expanded(failures: list[str]) -> dict:
    manifest_path = EXPANDED / "manifest.tsv"
    data = rows(manifest_path)
    check(header(manifest_path) == header(EXISTING_MERGED / "manifest.tsv"),
          "expanded manifest header differs", failures)
    check(len(data) == 9600, "expanded rows != 9600", failures)
    names = {row["structure"] for row in data}
    expected_names = set().union(*EXPECTED_STRUCTURES.values())
    check(names == expected_names, "expanded structure names", failures)
    check(len(list((EXPANDED / "templates").glob("*_template.png"))) == 400,
          "expanded template files", failures)
    check(len(list((EXPANDED / "cases").glob("*.png"))) == 9600,
          "expanded case files", failures)
    by_group = defaultdict(set)
    by_group_source = defaultdict(Counter)
    for row in data:
        group = SOURCE_GROUP[row["source"]]
        by_group[group].add(row["structure"])
        by_group_source[group][row["source"]] += 1
        check(int(row["resolution"]) in TRAIN_RESOLUTIONS,
              f"expanded resolution {row['path']}", failures)
    for group, expected in EXPECTED_STRUCTURES.items():
        check(by_group[group] == expected,
              f"expanded group {group} names", failures)
        check(sum(1 for row in data
                  if SOURCE_GROUP[row["source"]] == group) == 2400,
              f"expanded group {group} cases", failures)
    check(Counter(row["source_structure"] for row in data
                  if row["source"] == "old_expansion")
          == Counter({f"s{index:03d}": 24 for index in range(100)}),
          "expanded sA source names", failures)
    check(Counter(row["source_structure"] for row in data
                  if row["source"] == "branch_expansion")
          == Counter({f"b{index:03d}": 24 for index in range(100)}),
          "expanded bA source names", failures)

    hashes = Counter()
    hash_structures = defaultdict(set)
    copy_mismatches = []
    template_hashes = {}
    for row in data:
        mask, _, _, _ = prepare(EXPANDED / row["path"])
        digest = case_hash(mask)
        hashes[digest] += 1
        hash_structures[digest].add(row["structure"])
        check(digest == row["prepared_sha256"],
              f"expanded prepared hash {row['path']}", failures)
        source_root = SOURCE_ROOT[row["source"]]
        source_case = (
            source_root / "cases" /
            f"{row['source_structure']}_{int(row['resolution']):03d}"
            f"_g{int(row['group']):02d}.png")
        if sha256_file(source_case) != sha256_file(EXPANDED / row["path"]):
            copy_mismatches.append(row["path"])
        source_template = (
            source_root / "templates" /
            f"{row['source_structure']}_template.png")
        template_hashes[row["structure"]] = row["template_sha256"]
        if sha256_file(source_template) != sha256_file(
                EXPANDED / row["template"]):
            copy_mismatches.append(row["template"])
    for digest, count in hashes.items():
        if count > 1:
            check(len(hash_structures[digest]) == 1,
                  f"cross-structure prepared duplicate {digest}", failures)
    check(len(hashes) == 9600, "expanded unique prepared hashes != 9600",
          failures)
    check(not copy_mismatches,
          f"expanded copied bytes differ: {copy_mismatches[:5]}", failures)
    for name, digest in template_hashes.items():
        _, _, _, _ = prepare(EXPANDED / "templates" / f"{name}_template.png")
        computed = case_hash(prepare(
            EXPANDED / "templates" / f"{name}_template.png")[0])
        check(computed == digest, f"expanded template hash {name}", failures)
    check(len(set(template_hashes.values())) == 400,
          "expanded unique template hashes != 400", failures)

    dedupe = rows(EXPANDED / "dedupe.tsv")
    check(len(dedupe) == 9600, "dedupe rows != 9600", failures)
    check({row["status"] for row in dedupe} == {"kept"},
          "dedupe non-kept statuses", failures)
    check(len(rows(EXPANDED / "template_duplicates.tsv")) == 0,
          "template duplicate rows", failures)
    check(len(rows(EXPANDED / "dropped_structures.tsv")) == 0,
          "dropped structure rows", failures)

    split = json.loads(SPLIT_PATH.read_text(encoding="utf-8"))
    audit = json.loads(AUDIT_PATH.read_text(encoding="utf-8"))
    check(split["seed"] == 2701, "split seed", failures)
    check(len(split["train"]) == 320, "split train structures != 320", failures)
    check(len(split["val"]) == 80, "split val structures != 80", failures)
    check(split["counts"]["train_cases"] == 7680,
          "split train cases != 7680", failures)
    check(split["counts"]["val_cases"] == 1920,
          "split val cases != 1920", failures)
    check(split["train_by_group"] == {"s": 80, "sA": 80, "b": 80, "bA": 80},
          "split train by group", failures)
    check(split["val_by_group"] == {"s": 20, "sA": 20, "b": 20, "bA": 20},
          "split val by group", failures)
    check(not (set(split["train"]) & set(split["val"])),
          "split structure overlap", failures)
    train_cases = {row["prepared_sha256"] for row in data
                   if row["structure"] in set(split["train"])}
    val_cases = {row["prepared_sha256"] for row in data
                 if row["structure"] in set(split["val"])}
    train_templates = {row["template_sha256"] for row in data
                       if row["structure"] in set(split["train"])}
    val_templates = {row["template_sha256"] for row in data
                     if row["structure"] in set(split["val"])}
    check(not (train_cases & val_cases), "split case hash overlap", failures)
    check(not (train_templates & val_templates),
          "split template hash overlap", failures)
    for key in ("structure_overlap", "case_hash_overlap",
                "template_hash_overlap"):
        check(audit[key] == 0, f"audit {key}", failures)
    check(audit["structures"] == 400 and audit["cases"] == 9600,
          "audit counts", failures)
    check(audit["train_structures"] == 320 and audit["val_structures"] == 80,
          "audit split structures", failures)
    check(audit["train_cases"] == 7680 and audit["val_cases"] == 1920,
          "audit split cases", failures)
    check(audit["duplicate_case_groups"] == 0
          and audit["duplicate_case_count"] == 0,
          "audit duplicates", failures)
    check(audit["template_duplicate_groups"] == 0,
          "audit template duplicates", failures)
    check(audit["dropped_structures"] == 0, "audit dropped structures",
          failures)
    return {
        "structures": len(names),
        "cases": len(data),
        "templates": 400,
        "cases_by_group": {
            group: sum(1 for row in data
                       if SOURCE_GROUP[row["source"]] == group)
            for group in ("s", "sA", "b", "bA")
        },
        "unique_prepared_hashes": len(hashes),
        "cross_structure_prepared_duplicates": sum(
            1 for digest, count in hashes.items()
            if count > 1 and len(hash_structures[digest]) > 1),
        "unique_template_hashes": len(set(template_hashes.values())),
        "byte_identical_copies": not copy_mismatches,
        "dedupe_statuses": dict(Counter(row["status"] for row in dedupe)),
        "template_duplicate_groups": 0,
        "dropped_structures": 0,
        "split": {
            "seed": split["seed"],
            "train_structures": len(split["train"]),
            "val_structures": len(split["val"]),
            "train_cases": split["counts"]["train_cases"],
            "val_cases": split["counts"]["val_cases"],
            "train_by_group": split["train_by_group"],
            "val_by_group": split["val_by_group"],
            "structure_overlap": audit["structure_overlap"],
            "case_hash_overlap": audit["case_hash_overlap"],
            "template_hash_overlap": audit["template_hash_overlap"],
        },
    }


def check_legal(failures: list[str]) -> dict:
    verification = json.loads(
        LEGAL_VERIFICATION.read_text(encoding="utf-8"))
    checked = 0
    mismatches = []
    for entry in verification["paths"]:
        path = ROOT / entry["path"]
        if entry.get("is_dir"):
            for record in entry["files"]:
                file_path = path / record["path"]
                if not file_path.exists():
                    mismatches.append(f"missing {file_path}")
                    continue
                if file_path.stat().st_size != record["size"]:
                    mismatches.append(f"size {file_path}")
                    continue
                if sha256_file(file_path) != record["sha256"].upper():
                    mismatches.append(f"sha {file_path}")
                checked += 1
        else:
            if not path.exists():
                mismatches.append(f"missing {path}")
                continue
            if sha256_file(path) != entry["sha256"].upper():
                mismatches.append(f"sha {path}")
            checked += 1
    check(not mismatches, f"legal data changed: {mismatches[:5]}", failures)
    return {
        "recorded_files_checked": checked,
        "mismatches": len(mismatches),
        "source": str(LEGAL_VERIFICATION),
    }


def main() -> int:
    failures = []
    pre = json.loads(PRE_HASH_PATH.read_text(encoding="utf-8"))
    marker = json.loads(MARKER_PATH.read_text(encoding="utf-8"))
    generator_paths = {
        "old_approved": ROOT / "tools/topo_synthetic_generator.py",
        "branch_v3": ROOT / "tools/topo_branch_generator_v3.py",
    }
    current = {
        name: sha256_file(path) for name, path in generator_paths.items()
    }
    check(current == pre["sha256"], "generator hash differs from pre",
          failures)
    check(all(marker["generator_hashes"][name]["sha256_before"]
              == marker["generator_hashes"][name]["sha256_after"]
              == current[name] for name in generator_paths),
          "generator hash marker mismatch", failures)
    old = check_old_corpus(failures)
    branch = check_branch_corpus(failures)
    expanded = check_expanded(failures)
    legal = check_legal(failures)
    result = {
        "status": "PASS" if not failures else "FAIL",
        "generator_hashes": {
            name: {
                "path": str(path),
                "sha256": current[name],
                "unchanged_from_pre": current[name] == pre["sha256"][name],
            }
            for name, path in generator_paths.items()
        },
        "new_old_corpus": old,
        "new_branch_corpus": branch,
        "expanded_corpus": expanded,
        "legal_data": legal,
        "augmentation": "none",
        "note": (
            "Only seeds, output directories, and merged namespace remapping "
            "differ; generator code/constants/parameters and output schemas "
            "are unchanged. Expanded files are byte-identical copies of "
            "source files."
        ),
        "failures": failures,
    }
    OUT_PATH.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": result["status"],
        "generator_hashes": {
            name: value["sha256"]
            for name, value in result["generator_hashes"].items()
        },
        "old": old,
        "branch": branch,
        "expanded": expanded,
        "legal": legal,
        "failures": failures,
    }, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
