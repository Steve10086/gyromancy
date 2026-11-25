"""Build a deduplicated real-capture manifest for the raster matcher.

Raw captures are never modified. Exact canonical-pixel groups are collapsed to
one deterministic capture. Groups whose labels disagree are excluded and
recorded until resolved manually. The output contains no train/holdout split:
the single available session cannot support a cross-session claim.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from topo_raster_data import read_mask  # noqa: E402

CAPTURE_DIR = ROOT / "run/topo_dataset/captures"
LABELS = ROOT / "run/topo_dataset/labels.tsv"
CAPTURES = ROOT / "run/topo_dataset/captures.tsv"
SYMBOL_DIR = ROOT / "src/main/resources/assets/gyromancy/textures/symbol"
DEFAULT_OUT = ROOT / "build/topo_real_clean"


def read_labels() -> tuple[dict[str, str], list[tuple[str, str]]]:
    labels = {}
    issues = []
    with LABELS.open(encoding="utf-8") as stream:
        for index, line in enumerate(stream):
            if index and "\t" in line:
                key, value = line.rstrip("\n").split("\t", 1)
                if key in labels:
                    issues.append((key, f"duplicate label id; keeping {labels[key]!r}"))
                    continue
                labels[key] = value
    return labels, issues


def canonical_pixel_hash(path: Path) -> str:
    """Hash decoded binary pixels, not file bytes or line endings."""
    mask = read_mask(path)
    digest = hashlib.sha256()
    digest.update(f"{mask.shape[0]}x{mask.shape[1]}".encode("ascii"))
    digest.update(mask.tobytes())
    return digest.hexdigest()


def valid_label(label: str, symbols: set[str]) -> bool:
    if label == "none":
        return True
    if not label.startswith("gyromancy:"):
        return False
    return label.split(":", 1)[1] in symbols


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    (out / "captures").mkdir(parents=True)
    labels, label_issues = read_labels()
    label_issue_ids = {capture_id for capture_id, _ in label_issues}
    symbols = {path.stem for path in SYMBOL_DIR.glob("*.png")}
    raw_rows = 0
    issues = list(label_issues)
    rows = []
    with CAPTURES.open(encoding="utf-8") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            raw_rows += 1
            capture_id = row["id"]
            if capture_id in label_issue_ids:
                issues.append((capture_id, "capture excluded because its label id is unresolved"))
                continue
            if capture_id not in labels:
                issues.append((capture_id, "missing label"))
                continue
            label = labels[capture_id]
            if not valid_label(label, symbols):
                issues.append((capture_id, f"invalid label {label!r}"))
                continue
            source_file = CAPTURE_DIR / row["file"]
            if not source_file.exists():
                issues.append((capture_id, "missing capture file"))
                continue
            rows.append({
                **row,
                "label": label,
                "source_path": str(source_file),
                "sha": canonical_pixel_hash(source_file),
            })

    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        groups[row["sha"]].append(row)

    conflicts = []
    canonical = []
    excluded = []
    for digest, members in sorted(groups.items()):
        names = {member["label"] for member in members}
        if len(names) > 1:
            for member in sorted(members, key=lambda item: item["id"]):
                conflicts.append({
                    "sha256": digest,
                    "id": member["id"],
                    "label": member["label"],
                    "width": member["width"],
                    "height": member["height"],
                })
                excluded.append(member)
            continue
        members.sort(key=lambda member: member["created"])
        chosen = members[0]
        chosen["duplicates"] = len(members) - 1
        canonical.append(chosen)

    canonical.sort(key=lambda row: row["id"])
    for row in canonical:
        source = Path(row["source_path"])
        shutil.copy2(source, out / "captures" / row["file"])
        text = source.with_suffix(".txt")
        if text.exists():
            shutil.copy2(text, out / "captures" / text.name)

    with (out / "manifest.tsv").open("w", encoding="utf-8", newline="") as stream:
        fields = ["id", "file", "session", "created", "width", "height", "pixels",
                  "source", "style", "label", "sha256", "duplicates", "source_path"]
        writer = csv.DictWriter(stream, fieldnames=fields, delimiter="\t")
        writer.writeheader()
        for row in canonical:
            values = {field: row.get(field, "") for field in fields}
            values["sha256"] = row["sha"]
            values["source_path"] = row["source_path"]
            writer.writerow(values)

    with (out / "conflicts.tsv").open("w", encoding="utf-8", newline="") as stream:
        fields = ["sha256", "id", "label", "width", "height"]
        writer = csv.DictWriter(stream, fieldnames=fields, delimiter="\t")
        writer.writeheader()
        writer.writerows(conflicts)

    with (out / "issues.tsv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["id", "issue"])
        writer.writerows(issues)

    class_counts = Counter(row["label"] for row in canonical)
    tiny = [row for row in canonical
            if max(int(row["width"]), int(row["height"])) <= 3]
    sessions = Counter(row["session"] for row in canonical)
    with (out / "summary.txt").open("w", encoding="utf-8") as stream:
        stream.write(f"raw_rows={raw_rows}\n")
        stream.write(f"usable_rows={len(rows)}\n")
        stream.write(f"unique_rows={len(canonical)}\n")
        stream.write(f"removed_duplicate_rows={len(rows) - len(canonical) - len(excluded)}\n")
        stream.write(f"excluded_conflict_rows={len(excluded)}\n")
        stream.write(f"conflict_groups={len({row['sha256'] for row in conflicts})}\n")
        stream.write(f"issues={len(issues)}\n")
        stream.write(f"tiny_rows={len(tiny)}\n")
        stream.write("sessions=" + ",".join(f"{k}:{v}" for k, v in sorted(sessions.items())) + "\n")
        stream.write("classes:\n")
        for label, count in sorted(class_counts.items()):
            stream.write(f"  {label}: {count}\n")

    print("raw", raw_rows, "usable", len(rows), "unique", len(canonical),
          "excluded conflicts", len(excluded), "conflict groups", len({row['sha256'] for row in conflicts}),
          "issues", len(issues), "tiny", len(tiny))
    print("sessions", sessions)
    print("classes", dict(sorted(class_counts.items())))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
