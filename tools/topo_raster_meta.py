"""Read-only manifest metadata for the synthetic raster corpus.

The shared `topo_raster_data.prepare()` path is not changed. This helper only
joins evaluation/report rows to manifest fields (rotation, resolution, group)
that the dataclass intentionally does not carry.
"""

from __future__ import annotations

import csv
from pathlib import Path

from topo_raster_data import SYNTHETIC_DIR


def load_synthetic_metadata() -> dict[str, dict[str, str]]:
    """Map prepared relative path ("cases/foo.png") to manifest row."""
    manifest = SYNTHETIC_DIR / "manifest.tsv"
    rows = list(csv.DictReader(manifest.open(encoding="utf-8"), delimiter="\t"))
    return {row["path"].replace("\\", "/"): row for row in rows}


def relative_path(item) -> str:
    return item.path.relative_to(SYNTHETIC_DIR).as_posix()
