"""Build a skeleton point cache for the synthetic topo corpus."""

from __future__ import annotations

import csv
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATASET = ROOT / "build/topo_synthetic"


def build(path_text: str) -> tuple[str, int]:
    path = Path(path_text)
    cache = path.with_suffix(".skel.npz")
    if cache.exists():
        return str(cache), 0
    from train.topo_pairwise_train import image_points

    with Image.open(path) as image:
        mask = (np.asarray(image.convert("L")) < 128).astype(np.uint8)
    features = image_points(mask, max(mask.shape[0], mask.shape[1]))
    np.savez_compressed(cache, features=features)
    return str(cache), len(features)


def main() -> None:
    rows = list(csv.DictReader((DATASET / "manifest.tsv").open(encoding="utf-8"),
                               delimiter="\t"))
    paths = set()
    for row in rows:
        paths.add(str(DATASET / row["template"]))
        paths.add(str(DATASET / row["path"]))
    paths = sorted(paths)
    print("cache", len(paths))
    with ProcessPoolExecutor(max_workers=8) as pool:
        for index, (cache, size) in enumerate(pool.map(build, paths, chunksize=8), 1):
            if index % 100 == 0:
                print("cached", index, len(paths), cache, size, flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
