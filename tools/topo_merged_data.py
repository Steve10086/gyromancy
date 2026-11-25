"""Merged synthetic raster loader/split for WI-17.

Reads build/topo_synthetic_merged_raster/manifest.tsv and uses the shared
topo_raster_data.prepare() path unchanged. Does not modify the source corpora
or the shared data module.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path

from topo_raster_data import prepare

ROOT = Path(__file__).resolve().parent.parent
MERGED_DIR = ROOT / "build/topo_synthetic_merged_raster"
DEFAULT_SPLIT = MERGED_DIR / "split.json"


@dataclass(frozen=True)
class MergedItem:
    label: str
    structure: str
    path: Path
    template_path: Path
    mask: object
    template_mask: object
    native_width: int
    native_height: int
    extent: int
    template_native_width: int
    template_native_height: int
    template_extent: int
    source: str
    resolution: int
    group: int
    rotation: float
    nominal_rotation: float


def load_merged() -> list[MergedItem]:
    manifest = MERGED_DIR / "manifest.tsv"
    if not manifest.exists():
        raise FileNotFoundError(
            f"missing {manifest}; run tools/build_topo_merged.py first")
    rows = list(csv.DictReader(manifest.open(encoding="utf-8"), delimiter="\t"))
    templates = {}
    for row in rows:
        structure = row["structure"]
        if structure in templates:
            continue
        template_path = MERGED_DIR / row["template"]
        template_mask, template_w, template_h, template_extent = prepare(
            template_path)
        templates[structure] = (template_path, template_mask, template_w,
                                template_h, template_extent)
    items = []
    for row in rows:
        structure = row["structure"]
        path = MERGED_DIR / row["path"]
        canvas, native_w, native_h, extent = prepare(path)
        template_path, template_mask, template_w, template_h, template_extent = \
            templates[structure]
        items.append(MergedItem(
            label=structure, structure=structure, path=path,
            template_path=template_path, mask=canvas,
            template_mask=template_mask, native_width=native_w,
            native_height=native_h, extent=extent,
            template_native_width=template_w, template_native_height=template_h,
            template_extent=template_extent, source=row["source"],
            resolution=int(row["resolution"]), group=int(row["group"]),
            rotation=float(row["rotation"]),
            nominal_rotation=float(row["nominal_rotation"]),
        ))
    return items


def split_merged(items: list[MergedItem],
                 split_path: str | Path = DEFAULT_SPLIT):
    split = json.loads(Path(split_path).read_text(encoding="utf-8"))
    train_structures = sorted(split["train"])
    val_structures = sorted(split["val"])
    present = {item.structure for item in items}
    missing = (set(train_structures) | set(val_structures)) - present
    if missing:
        raise ValueError(f"split references missing structures: {sorted(missing)}")
    train_set, val_set = set(train_structures), set(val_structures)
    if train_set & val_set:
        raise ValueError("train/validation structure overlap in split")
    train = [item for item in items if item.structure in train_set]
    val = [item for item in items if item.structure in val_set]
    return train, val, train_structures, val_structures


def load_merged_metadata() -> dict[str, dict[str, str]]:
    manifest = MERGED_DIR / "manifest.tsv"
    rows = list(csv.DictReader(manifest.open(encoding="utf-8"), delimiter="\t"))
    return {row["path"].replace("\\", "/"): row for row in rows}


def verify_split(items: list[MergedItem], split_path: str | Path = DEFAULT_SPLIT):
    """Return an audit dict for structure and exact-pixel leakage."""
    train, val, train_structures, val_structures = split_merged(items, split_path)
    import hashlib
    def digest(mask):
        return hashlib.sha256((mask > 0.5).astype("uint8").tobytes()).hexdigest()
    train_hashes = {digest(item.mask) for item in train}
    val_hashes = {digest(item.mask) for item in val}
    train_templates = {digest(item.template_mask) for item in train}
    val_templates = {digest(item.template_mask) for item in val}
    return {
        "train_structures": len(train_structures),
        "val_structures": len(val_structures),
        "train_cases": len(train),
        "val_cases": len(val),
        "structure_overlap": len(set(train_structures) & set(val_structures)),
        "case_hash_overlap": len(train_hashes & val_hashes),
        "template_hash_overlap": len(train_templates & val_templates),
        "train_sources": sorted({item.source for item in train}),
        "val_sources": sorted({item.source for item in val}),
    }
