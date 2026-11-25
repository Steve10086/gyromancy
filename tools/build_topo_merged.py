"""Build the merged old+new synthetic raster corpus (WI-17).

Reads both source manifests, filters resolution >= 16, copies the source
templates/cases into a new merged corpus, computes prepared-canvas hashes with
the shared topo_raster_data.prepare() path, removes exact duplicates, drops
empty/ambiguous structures, and writes a fresh stratified split.
"""
from __future__ import annotations

import csv
import hashlib
import json
import random
import shutil
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from topo_raster_data import prepare

SOURCES = {
    "old": ROOT / "build/topo_synthetic_raster",
    "new": ROOT / "build/topo_synthetic_branch_raster_v3",
}
OUT = ROOT / "build/topo_synthetic_merged_raster"
TRAIN_OUT = ROOT / "build/topo_merged_train"
SEED = 1701
MIN_RES = 16
NOMINAL = {1: 0.0, 2: 10.0, 3: 20.0, 4: 30.0, 5: 45.0, 6: 60.0}


def case_hash(mask):
    return hashlib.sha256((mask > 0.5).astype("uint8").tobytes()).hexdigest()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "templates").mkdir(exist_ok=True)
    (OUT / "cases").mkdir(exist_ok=True)
    TRAIN_OUT.mkdir(parents=True, exist_ok=True)

    rows = []
    for source, src in SOURCES.items():
        manifest = src / "manifest.tsv"
        for row in csv.DictReader(manifest.open(encoding="utf-8"), delimiter="\t"):
            if int(row["resolution"]) < MIN_RES:
                continue
            row = dict(row)
            row["source"] = source
            row["source_root"] = str(src)
            rows.append(row)
    print(f"filtered rows: {len(rows)}")

    # Template hashes and cross-structure template duplicates.
    template_rows = {}
    for row in rows:
        structure = row["structure"]
        if structure in template_rows:
            continue
        template_path = Path(row["source_root"]) / row["template"]
        _, _, _, extent = prepare(template_path)
        template_rows[structure] = {
            "source": row["source"],
            "path": template_path,
            "hash": case_hash(prepare(template_path)[0]),
            "extent": extent,
        }
    by_template_hash = defaultdict(list)
    for structure, info in template_rows.items():
        by_template_hash[info["hash"]].append(structure)
    template_duplicates = []
    ambiguous_structures = set()
    for digest, structures in by_template_hash.items():
        if len(structures) > 1:
            template_duplicates.append({
                "template_sha256": digest,
                "structures": sorted(structures),
            })
            ambiguous_structures.update(structures)
    if template_duplicates:
        print(f"cross-structure template duplicate groups: {len(template_duplicates)}")
    else:
        print("cross-structure template duplicate groups: 0")

    # Case hashes and dedupe.
    prepared = []
    for row in rows:
        mask, native_w, native_h, extent = prepare(
            Path(row["source_root"]) / row["path"])
        prepared.append({
            "row": row,
            "hash": case_hash(mask),
        })
    by_case_hash = defaultdict(list)
    for entry in prepared:
        by_case_hash[entry["hash"]].append(entry)
    keep = []
    dedupe_records = []
    cross_ambiguous_hashes = set()
    same_structure_removed = 0
    for digest, entries in by_case_hash.items():
        structures = sorted({entry["row"]["structure"] for entry in entries})
        if len(structures) > 1:
            cross_ambiguous_hashes.add(digest)
            for entry in entries:
                dedupe_records.append({
                    "prepared_sha256": digest,
                    "structure": entry["row"]["structure"],
                    "source": entry["row"]["source"],
                    "path": entry["row"]["path"],
                    "status": "cross_structure_ambiguous_removed",
                    "other_structures": ",".join(
                        s for s in structures if s != entry["row"]["structure"]),
                })
            continue
        entries.sort(key=lambda entry: (entry["row"]["group"], entry["row"]["path"]))
        keep.append(entries[0])
        dedupe_records.append({
            "prepared_sha256": digest,
            "structure": entries[0]["row"]["structure"],
            "source": entries[0]["row"]["source"],
            "path": entries[0]["row"]["path"],
            "status": "kept",
            "other_structures": "",
        })
        for entry in entries[1:]:
            same_structure_removed += 1
            dedupe_records.append({
                "prepared_sha256": digest,
                "structure": entry["row"]["structure"],
                "source": entry["row"]["source"],
                "path": entry["row"]["path"],
                "status": "same_structure_duplicate_removed",
                "other_structures": "",
            })
    print(f"cross-structure ambiguous case groups: {len(cross_ambiguous_hashes)}")
    print(f"same-structure duplicate cases removed: {same_structure_removed}")

    # Drop structures with no kept cases or ambiguous templates.
    kept_by_structure = defaultdict(list)
    for entry in keep:
        kept_by_structure[entry["row"]["structure"]].append(entry)
    dropped = []
    kept_structures = []
    for structure in sorted(template_rows):
        if structure in ambiguous_structures:
            dropped.append({
                "structure": structure, "source": template_rows[structure]["source"],
                "reason": "cross_structure_template_duplicate",
                "cases_kept": len(kept_by_structure.get(structure, [])),
            })
            continue
        if not kept_by_structure.get(structure):
            dropped.append({
                "structure": structure, "source": template_rows[structure]["source"],
                "reason": "no_cases_after_dedupe", "cases_kept": 0,
            })
            continue
        kept_structures.append(structure)
    print(f"kept structures: {len(kept_structures)}; dropped: {len(dropped)}")

    # Copy files and write manifest.
    manifest_rows = []
    for structure in kept_structures:
        info = template_rows[structure]
        template_rel = f"templates/{structure}_template.png"
        shutil.copy2(info["path"], OUT / template_rel)
        for entry in kept_by_structure[structure]:
            row = entry["row"]
            case_name = Path(row["path"]).name
            case_rel = f"cases/{case_name}"
            shutil.copy2(Path(row["source_root"]) / row["path"], OUT / case_rel)
            manifest_rows.append({
                "structure": structure,
                "template": template_rel,
                "template_size": row.get("template_size", ""),
                "resolution": int(row["resolution"]),
                "group": int(row["group"]),
                "rotation": float(row["rotation"]),
                "nominal_rotation": NOMINAL[int(row["group"])],
                "source": row["source"],
                "source_structure": structure,
                "path": case_rel,
                "prepared_sha256": entry["hash"],
                "template_sha256": info["hash"],
            })
    manifest_rows.sort(key=lambda row: (row["source"], row["structure"],
                                        row["resolution"], row["group"], row["path"]))
    fields = ["structure", "template", "template_size", "resolution", "group",
              "rotation", "nominal_rotation", "source", "source_structure",
              "path", "prepared_sha256", "template_sha256"]
    with (OUT / "manifest.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, delimiter="\t")
        writer.writeheader()
        writer.writerows(manifest_rows)
    with (OUT / "dedupe.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["prepared_sha256", "structure", "source", "path",
                                "status", "other_structures"], delimiter="\t")
        writer.writeheader()
        writer.writerows(dedupe_records)
    with (OUT / "template_duplicates.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["template_sha256", "structures"])
        for record in template_duplicates:
            writer.writerow([record["template_sha256"],
                             ",".join(record["structures"])])
    with (OUT / "dropped_structures.tsv").open(
            "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["structure", "source", "reason", "cases_kept"],
            delimiter="\t")
        writer.writeheader()
        writer.writerows(dropped)

    # Stratified split by structure, per source.
    structures_by_source = defaultdict(list)
    for structure in kept_structures:
        structures_by_source[template_rows[structure]["source"]].append(structure)
    rng = random.Random(SEED)
    train, val = [], []
    train_by_source, val_by_source = {}, {}
    for source in sorted(structures_by_source):
        names = sorted(structures_by_source[source])
        rng.shuffle(names)
        cut = int(round(0.8 * len(names)))
        train.extend(names[:cut])
        val.extend(names[cut:])
        train_by_source[source] = len(names[:cut])
        val_by_source[source] = len(names[cut:])
    split = {
        "seed": SEED,
        "method": "per-source structure shuffle, 80/20",
        "source_manifests": {source: str(path / "manifest.tsv")
                             for source, path in SOURCES.items()},
        "min_resolution": MIN_RES,
        "nominal_rotations": {"1": 0.0, "2": 10.0, "3": 20.0,
                              "4": 30.0, "5": 45.0, "6": 60.0},
        "train": sorted(train),
        "val": sorted(val),
        "train_by_source": train_by_source,
        "val_by_source": val_by_source,
        "counts": {
            "structures": len(kept_structures),
            "cases": len(manifest_rows),
            "train_structures": len(train),
            "val_structures": len(val),
            "train_cases": sum(1 for row in manifest_rows
                               if row["structure"] in set(train)),
            "val_cases": sum(1 for row in manifest_rows
                             if row["structure"] in set(val)),
            "dropped_structures": len(dropped),
            "cross_structure_ambiguous_case_groups": len(cross_ambiguous_hashes),
            "same_structure_duplicate_cases_removed": same_structure_removed,
            "template_duplicate_groups": len(template_duplicates),
        },
        "previous_selection_note": (
            "WI-11/12/13 selected on the old s080-s099 validation split. "
            "This is a fresh merged split; merged synthetic validation is "
            "selection data, real/shape remain untouched evaluation data."),
    }
    (OUT / "split.json").write_text(json.dumps(split, indent=2), encoding="utf-8")
    (TRAIN_OUT / "split.json").write_text(json.dumps(split, indent=2),
                                          encoding="utf-8")

    # Audit: no structure or exact-pixel leakage.
    train_set, val_set = set(train), set(val)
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
        "train_sources": sorted({row["source"] for row in manifest_rows
                                 if row["structure"] in train_set}),
        "val_sources": sorted({row["source"] for row in manifest_rows
                               if row["structure"] in val_set}),
        "train_cases_by_source": {
            source: sum(1 for row in manifest_rows
                        if row["structure"] in train_set and row["source"] == source)
            for source in SOURCES},
        "val_cases_by_source": {
            source: sum(1 for row in manifest_rows
                        if row["structure"] in val_set and row["source"] == source)
            for source in SOURCES},
        "unique_case_hash_groups": len(by_case_hash),
        "duplicate_case_groups": sum(
            1 for entries in by_case_hash.values() if len(entries) > 1),
        "duplicate_case_count": sum(
            len(entries) - 1 for entries in by_case_hash.values()),
    }
    (OUT / "split_audit.json").write_text(json.dumps(audit, indent=2),
                                          encoding="utf-8")
    (TRAIN_OUT / "split_audit.json").write_text(json.dumps(audit, indent=2),
                                                encoding="utf-8")
    print(json.dumps(audit, indent=2))


if __name__ == "__main__":
    main()

