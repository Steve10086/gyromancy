#!/usr/bin/env python3
"""Migrate per-template generation parameters into the user template library.

Existing generated runs are inspected for each template id. The latest run is
used as the template's generation block, so special values (for example a
restricted resolution set or a non-default stroke range) are preserved. The
migration only adds/updates the `generation` metadata; template geometry,
ids, names, symbols, splits, and seeds are not changed. A timestamped backup
of every JSON file is written before any template is modified.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

from topo_vector_template import (  # noqa: E402
    DEFAULT_GENERATION, normalize_generation, normalize_template, template_json,
)

DEFAULT_TEMPLATES = ROOT / "build/topo_vector_templates/user"
DEFAULT_GENERATED = ROOT / "build/topo_vector_editor/generated"
DEFAULT_BACKUP_ROOT = ROOT / "build/topo_vector_editor/recovery_20261107"
GEOMETRY_FIELDS = (
    "schema_version", "id", "name", "symbol", "split", "seed",
    "stroke_width_32", "description", "nodes", "edges", "primitives",
)
RECOVERY_ARTIFACTS = {
    "recovered_new_template.json",
    "recovered_new_template_v2.json",
}


def generated_generation(data: dict) -> dict:
    jitter = data.get("jitter") if isinstance(data.get("jitter"), dict) else {}
    stroke = (data.get("stroke_width")
              if isinstance(data.get("stroke_width"), dict) else {})
    groups = data.get("groups")
    if isinstance(groups, list) and groups:
        group_count = len(groups)
    elif isinstance(groups, int) and not isinstance(groups, bool):
        group_count = groups
    else:
        group_count = DEFAULT_GENERATION["groups"]
    value = {
        "resolutions": data.get("resolutions",
                                DEFAULT_GENERATION["resolutions"]),
        "groups": group_count,
        "rotations": data.get("rotations", DEFAULT_GENERATION["rotations"]),
        "position_jitter": jitter.get(
            "position", DEFAULT_GENERATION["position_jitter"]),
        "curve_jitter": jitter.get(
            "curve", DEFAULT_GENERATION["curve_jitter"]),
        "radial_jitter": jitter.get(
            "radial", DEFAULT_GENERATION["radial_jitter"]),
        "stroke_min": stroke.get(
            "case_min", DEFAULT_GENERATION["stroke_min"]),
        "stroke_max": stroke.get(
            "case_max", DEFAULT_GENERATION["stroke_max"]),
    }
    return normalize_generation(value)


def scan_runs(generated_dir: Path) -> tuple[dict[str, list[dict]], list[dict]]:
    runs: dict[str, list[dict]] = {}
    errors = []
    if not generated_dir.is_dir():
        return runs, [{"path": str(generated_dir), "error": "not found"}]
    for path in sorted(generated_dir.glob("*/generation.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            errors.append({"path": str(path), "error": str(error)})
            continue
        generated_utc = str(data.get("generated_utc") or "")
        fallback_generation = generated_generation(data)
        per_template = {}
        templates_path = path.parent / "templates.json"
        if templates_path.is_file():
            try:
                records = json.loads(
                    templates_path.read_text(encoding="utf-8"))
                for template_id, record in records.items():
                    if isinstance(record, dict) \
                            and isinstance(record.get("generation"), dict):
                        per_template[template_id] = normalize_generation(
                            record["generation"], fill_defaults=True)
            except (OSError, ValueError, TypeError) as error:
                errors.append({"path": str(templates_path),
                               "error": str(error)})
        ids = []
        for row in data.get("templates") or []:
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                ids.append(row["id"])
        for template_id in ids:
            runs.setdefault(template_id, []).append({
                "run": path.parent.name,
                "generated_utc": generated_utc,
                "generation": per_template.get(
                    template_id, fallback_generation),
                "sort_key": f"{generated_utc}|{path.parent.name}",
            })
    for values in runs.values():
        values.sort(key=lambda item: item["sort_key"])
    return runs, errors


def geometry_signature(template: dict) -> dict:
    return {key: copy.deepcopy(template.get(key)) for key in GEOMETRY_FIELDS}


def atomic_write(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--templates", default=str(DEFAULT_TEMPLATES))
    parser.add_argument("--generated", default=str(DEFAULT_GENERATED))
    parser.add_argument("--backup-root", default=str(DEFAULT_BACKUP_ROOT))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    templates_dir = Path(args.templates).resolve()
    if not templates_dir.is_dir():
        print(f"error: template directory not found: {templates_dir}",
              file=sys.stderr)
        return 2
    runs, scan_errors = scan_runs(Path(args.generated).resolve())

    files = sorted(templates_dir.glob("*.json"))
    if not files:
        print(f"error: no JSON templates in {templates_dir}", file=sys.stderr)
        return 2

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = None if args.dry_run else (
        Path(args.backup_root).resolve() / f"generation_migration_{stamp}")
    if backup_dir is not None:
        backup_dir.mkdir(parents=True, exist_ok=False)
        for source in files:
            shutil.copy2(source, backup_dir / source.name)

    report = {
        "templates_dir": str(templates_dir),
        "generated_dir": str(Path(args.generated).resolve()),
        "backup_dir": str(backup_dir) if backup_dir else None,
        "dry_run": bool(args.dry_run),
        "scanned_runs": sum(len(values) for values in runs.values()),
        "scan_errors": scan_errors,
        "templates": [],
        "special": {},
        "conflicts": [],
        "changed": 0,
        "unchanged": 0,
        "preserved_existing": 0,
    }
    for path in files:
        if path.name in RECOVERY_ARTIFACTS:
            report["templates"].append({
                "file": path.name,
                "id": path.stem,
                "status": "preserved_recovery_artifact",
            })
            continue
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        before = normalize_template(raw)
        if isinstance(raw.get("generation"), dict):
            report["preserved_existing"] += 1
            report["templates"].append({
                "file": path.name,
                "id": before["id"],
                "status": "preserved_existing",
            })
            continue
        history = runs.get(before["id"]) or []
        if history:
            chosen = copy.deepcopy(history[-1]["generation"])
            source_run = history[-1]["run"]
            if len({json.dumps(item["generation"], sort_keys=True)
                    for item in history}) > 1:
                report["conflicts"].append({
                    "file": path.name,
                    "id": before["id"],
                    "chosen_run": source_run,
                    "runs": [
                        {"run": item["run"],
                         "generated_utc": item["generated_utc"],
                         "generation": item["generation"]}
                        for item in history
                    ],
                })
            if chosen != normalize_generation(DEFAULT_GENERATION):
                report["special"][before["id"]] = {
                    "run": source_run,
                    "generation": chosen,
                }
        else:
            chosen = normalize_generation(DEFAULT_GENERATION)
            source_run = None
        template = copy.deepcopy(before)
        template["generation"] = chosen
        if geometry_signature(template) != geometry_signature(before):
            raise RuntimeError(
                f"geometry changed while migrating {path.name}")
        if not args.dry_run:
            atomic_write(path, template_json(template))
        report["templates"].append({
            "file": path.name,
            "id": before["id"],
            "status": "written",
            "source_run": source_run,
            "generation": chosen,
        })
        report["changed"] += 1

    output = ROOT / "build/topo_vector_editor/tests/generation_migration.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                      encoding="utf-8")
    print(json.dumps({
        "templates": len(files),
        "changed": report["changed"],
        "preserved_existing": report["preserved_existing"],
        "backup_dir": report["backup_dir"],
        "special": sorted(report["special"]),
        "conflicts": len(report["conflicts"]),
        "report": str(output),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
