#!/usr/bin/env python3
"""End-to-end checks for WI-30 vector templates, corpus CLI, and editor server.

CPU only. No training/GPU. The server is started on a loopback ephemeral port,
exercised over HTTP, and stopped in all cases.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable
SAMPLES = ROOT / "build/topo_vector_templates/samples"
USER_LIBRARY = ROOT / "build/topo_vector_templates/user"
RECOVERY = ROOT / "build/topo_vector_editor/recovery_20261107"
TEST_ROOT = ROOT / "build/topo_vector_editor/tests"
TEST_ROOT.mkdir(parents=True, exist_ok=True)
RUN_ROOT = Path(tempfile.mkdtemp(prefix="wi33_run_", dir=TEST_ROOT))
CLI_TRAIN = RUN_ROOT / "cli_train"
CLI_DIAGNOSTIC = RUN_ROOT / "cli_diagnostic"
CLI_BLOCKED = RUN_ROOT / "cli_blocked"
CLI_LIBRARY = RUN_ROOT / "cli_library"
SERVER_LIBRARY = RUN_ROOT / "library"
SERVER_OUT = RUN_ROOT / "server_out"
UI_TEST_ROOT = RUN_ROOT / "ui"
sys.path.insert(0, str(ROOT / "tools"))
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII=")
RESULTS = []


def record(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'} {name}{': ' + detail if detail else ''}")


def directory_json_hashes(*directories: Path) -> dict[str, str]:
    hashes = {}
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            hashes[str(path.resolve())] = hashlib.sha256(
                path.read_bytes()).hexdigest()
    return hashes


def template_data(template_id: str, **overrides) -> dict:
    data = {
        "schema_version": 1,
        "id": template_id,
        "name": template_id,
        "symbol": f"gyromancy:{template_id}",
        "split": "train",
        "seed": 1,
        "stroke_width_32": 1.0,
        "nodes": [],
        "edges": [],
        "primitives": [],
    }
    data.update(overrides)
    return data


def validation_of(data: dict, render_check: bool = False,
                  strict_overlap: bool = False) -> dict:
    from topo_vector_template import validate_template
    return validate_template(
        data, render_check=render_check, strict_overlap=strict_overlap)


def run_unit_checks() -> None:
    from topo_vector_template import load_template

    samples_ok = True
    for path in sorted(SAMPLES.glob("sample_*.json")):
        report = load_template(path, render_check=True)
        samples_ok = samples_ok and report.get("id") == path.stem
    record("valid samples pass overlap validation", samples_ok,
           f"{len(list(SAMPLES.glob('sample_*.json')))} samples")

    shared = template_data(
        "wi32_shared",
        nodes=[{"id": 0, "x": 0.2, "y": 0.5},
               {"id": 1, "x": 0.5, "y": 0.3},
               {"id": 2, "x": 0.8, "y": 0.5}],
        edges=[{"a": 0, "b": 1, "kind": "line"},
               {"a": 1, "b": 2, "kind": "line"}])
    report = validation_of(shared)
    record("shared-endpoint edges remain valid", report["valid"],
           "; ".join(report["errors"]))

    overlapping = template_data(
        "wi32_overlap",
        nodes=[{"id": 0, "x": 0.2, "y": 0.5},
               {"id": 1, "x": 0.8, "y": 0.5}],
        edges=[{"a": 0, "b": 1, "kind": "line"}],
        primitives=[{"kind": "line", "anchor": 0, "size": 0.1,
                     "line_end": [0.8, 0.5]}])
    report = validation_of(overlapping)
    record("overlapping line strokes valid with non-blocking warnings",
           report["valid"] and report["overlap_count"] >= 1
           and not report["errors"]
           and any("overlap" in warning for warning in
                   report["overlap_warnings"]),
           f"overlaps={report['overlap_count']} "
           f"warnings={report['overlap_warnings']}")
    strict = validation_of(overlapping, strict_overlap=True)
    record("strict overlap mode rejects overlapping lines",
           not strict["valid"]
           and any("overlap" in error for error in strict["errors"]),
           "; ".join(strict["errors"]))

    identical = template_data(
        "wi32_identical",
        nodes=[{"id": 0, "x": 0.2, "y": 0.5}],
        primitives=[
            {"kind": "line", "anchor": 0, "size": 0.1,
             "line_end": [0.8, 0.5]},
            {"kind": "line", "anchor": 0, "size": 0.1,
             "line_end": [0.8, 0.5]}])
    report = validation_of(identical)
    record("identical line strokes valid with non-blocking warnings",
           report["valid"] and report["overlap_count"] >= 1
           and not report["errors"]
           and any("overlap" in warning for warning in
                   report["overlap_warnings"]),
           f"overlaps={report['overlap_count']}")

    crossing = template_data(
        "wi32_crossing",
        nodes=[{"id": 0, "x": 0.2, "y": 0.5},
               {"id": 1, "x": 0.8, "y": 0.5}],
        edges=[{"a": 0, "b": 1, "kind": "curve",
                "c1": [0.2, 0.1], "c2": [0.8, 0.1]}],
        primitives=[{"kind": "line", "anchor": 0, "size": 0.1,
                     "line_end": [0.3, 0.1]}])
    report = validation_of(crossing)
    record("crossing line/curve valid with non-blocking warnings",
           report["valid"] and report["overlap_count"] >= 1
           and not report["errors"]
           and any("crossing" in warning for warning in
                   report["overlap_warnings"]),
           f"overlaps={report['overlap_count']} "
           f"warnings={report['overlap_warnings']}")
    strict = validation_of(crossing, strict_overlap=True)
    record("strict overlap mode rejects crossing line/curve",
           not strict["valid"]
           and any("crossing" in error for error in strict["errors"]),
           "; ".join(strict["errors"]))

    circle_line = template_data(
        "wi32_circle_line",
        nodes=[{"id": 0, "x": 0.4, "y": 0.5},
               {"id": 1, "x": 0.1, "y": 0.5}],
        primitives=[
            {"kind": "circle", "anchor": 0, "size": 0.2},
            {"kind": "line", "anchor": 1, "size": 0.1,
             "line_end": [0.9, 0.5]}])
    report = validation_of(circle_line)
    record("overlapping circle/line valid with non-blocking warnings",
           report["valid"] and report["overlap_count"] >= 1
           and not report["errors"]
           and any("crossing" in warning for warning in
                   report["overlap_warnings"]),
           f"overlaps={report['overlap_count']}")

    inside_circle = template_data(
        "wi32_inside_circle",
        nodes=[{"id": 0, "x": 0.4, "y": 0.4},
               {"id": 1, "x": 0.55, "y": 0.4}],
        primitives=[
            {"kind": "circle", "anchor": 0, "size": 0.2},
            {"kind": "line", "anchor": 1, "size": 0.1,
             "line_end": [0.65, 0.4]}])
    report = validation_of(inside_circle)
    record("line contained inside a circle valid with warnings",
           report["valid"] and report["overlap_count"] >= 1
           and not report["errors"]
           and any("lies inside" in warning for warning in
                   report["overlap_warnings"]),
           f"overlaps={report['overlap_count']}")

    direct_circle_over_line = template_data(
        "wi33_direct_circle",
        nodes=[{"id": 0, "x": 0.2, "y": 0.5},
               {"id": 1, "x": 0.8, "y": 0.5},
               {"id": 2, "x": 0.35, "y": 0.5}],
        edges=[{"a": 0, "b": 1, "kind": "line"}],
        primitives=[{"kind": "circle", "anchor": 2, "size": 0.15}])
    report = validation_of(direct_circle_over_line, render_check=True)
    record("direct circle over an edge is valid despite a separate anchor",
           report["valid"] and report["overlap_count"] >= 1
           and not report["errors"]
           and report["metrics"]["render_32"]["components"] == 1,
           f"valid={report['valid']} overlaps={report['overlap_count']} "
           f"errors={'; '.join(report['errors'])}")

    crossing_lines = template_data(
        "wi33_crossing_lines",
        nodes=[{"id": 0, "x": 0.2, "y": 0.2},
               {"id": 1, "x": 0.8, "y": 0.8},
               {"id": 2, "x": 0.2, "y": 0.8},
               {"id": 3, "x": 0.8, "y": 0.2}],
        edges=[{"a": 0, "b": 1, "kind": "line"},
               {"a": 2, "b": 3, "kind": "line"}])
    report = validation_of(crossing_lines, render_check=True)
    record("directly drawn crossing edges validate with non-blocking warnings",
           report["valid"] and report["overlap_count"] >= 1
           and not report["errors"]
           and report["metrics"]["render_32"]["components"] == 1,
           f"valid={report['valid']} overlaps={report['overlap_count']} "
           f"errors={'; '.join(report['errors'])}")

    big_square = template_data(
        "wi32_big_square",
        nodes=[{"id": 0, "x": 0.2, "y": 0.2}],
        primitives=[{"kind": "square", "anchor": 0, "size": 0.6}])
    report = validation_of(big_square)
    record("square primitive size above 0.5 is valid", report["valid"]
           and report["metrics"]["span"][0] > 0.5,
           "; ".join(report["errors"]))

    clipped_square = template_data(
        "wi32_clipped_square",
        nodes=[{"id": 0, "x": 0.6, "y": 0.6}],
        primitives=[{"kind": "square", "anchor": 0, "size": 0.6}])
    report = validation_of(clipped_square)
    record("square primitive beyond canvas is rejected", not report["valid"]
           and any("clipped" in error for error in report["errors"]),
           "; ".join(report["errors"]))

    original = USER_LIBRARY / "recovered_new_template.json"
    migrated = USER_LIBRARY / "recovered_new_template_v2.json"
    original_raw = json.loads(original.read_text(encoding="utf-8-sig"))
    migrated_raw = json.loads(migrated.read_text(encoding="utf-8-sig"))
    geometry_same = (
        original_raw.get("nodes") == migrated_raw.get("nodes")
        and original_raw.get("edges") == migrated_raw.get("edges")
        and original_raw.get("primitives") == migrated_raw.get("primitives")
    )
    record("recovered template preserved and migrated read-only",
           "stroke_width_32" not in original_raw
           and migrated_raw.get("stroke_width_32") == 1.0
           and geometry_same
           and (RECOVERY / "snapshots").is_dir(),
           "original and v2 geometry unchanged; backup present")
    original_report = validation_of(original_raw, render_check=True)
    migrated_report = validation_of(migrated_raw, render_check=True)
    record("recovered templates valid with overlap warnings",
           original_report["valid"] and original_report["overlap_count"] >= 1
           and migrated_report["valid"]
           and migrated_report["overlap_count"] >= 1
           and not original_report["errors"]
           and not migrated_report["errors"],
           f"original={original_report['overlap_count']} "
           f"v2={migrated_report['overlap_count']}")

    user_results = {}
    for path in sorted(USER_LIBRARY.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        user_results[path.name] = validation_of(data, render_check=True)
    user_ok = all(
        report["valid"] and not report["errors"]
        and (report["overlap_count"] == 0
             or bool(report["overlap_warnings"]))
        for report in user_results.values())
    record("user templates valid, unmodified; overlaps non-blocking",
           user_ok,
           ", ".join(
               f"{name}:{report['overlap_count']}"
               for name, report in user_results.items()))

    from topo_vector_template import TemplateError, effective_generation
    generation_template = template_data(
        "wi34_generation",
        nodes=[{"id": 0, "x": 0.2, "y": 0.5},
               {"id": 1, "x": 0.8, "y": 0.5}],
        edges=[{"a": 0, "b": 1, "kind": "line"}],
        generation={
            "resolutions": [24, 32],
            "groups": 2,
            "rotations": [0, 15],
            "position_jitter": 0.01,
            "curve_jitter": 0.02,
            "radial_jitter": 0.03,
            "stroke_min": 1.4,
            "stroke_max": 2.4,
        })
    generation_report = validation_of(generation_template)
    generation_ok = False
    if generation_report["valid"]:
        effective = effective_generation(
            generation_report["template"], resolutions=(16, 24),
            groups=4, rotations=(0, 10, 20), stroke_min=1.0,
            stroke_max=1.0)
        generation_ok = (
            effective["resolutions"] == [24, 32]
            and effective["groups"] == 2
            and effective["rotations"] == [0.0, 15.0]
            and effective["stroke_min"] == 1.4
            and effective["stroke_max"] == 2.4
            and generation_report["template"]["generation"][
                "resolutions"] == [24, 32])
    record("explicit per-template generation overrides shared defaults",
           generation_ok,
           f"valid={generation_report['valid']} "
           f"errors={'; '.join(generation_report['errors'])}")

    partial = template_data(
        "wi34_partial_generation",
        nodes=[{"id": 0, "x": 0.2, "y": 0.5},
               {"id": 1, "x": 0.8, "y": 0.5}],
        edges=[{"a": 0, "b": 1, "kind": "line"}],
        generation={"stroke_max": 2.0})
    partial_report = validation_of(partial)
    partial_ok = False
    if partial_report["valid"]:
        effective = effective_generation(
            partial_report["template"], stroke_min=1.5, stroke_max=1.0)
        partial_ok = (partial_report["template"]["generation"]
                      == {"stroke_max": 2.0}
                      and effective["stroke_min"] == 1.5
                      and effective["stroke_max"] == 2.0)
    record("partial generation inherits shared defaults, explicit value wins",
           partial_ok,
           f"valid={partial_report['valid']} "
           f"errors={'; '.join(partial_report['errors'])}")

    partial_range = template_data(
        "wi34_partial_range",
        nodes=[{"id": 0, "x": 0.2, "y": 0.5},
               {"id": 1, "x": 0.8, "y": 0.5}],
        edges=[{"a": 0, "b": 1, "kind": "line"}],
        generation={"stroke_min": 4.0})
    partial_range_report = validation_of(partial_range)
    partial_range_ok = False
    if partial_range_report["valid"]:
        default_range_rejected = False
        try:
            effective_generation(partial_range_report["template"])
        except TemplateError:
            default_range_rejected = True
        effective = effective_generation(
            partial_range_report["template"], stroke_max=5.0)
        partial_range_ok = (
            default_range_rejected
            and effective["stroke_min"] == 4.0
            and effective["stroke_max"] == 5.0)
    record("partial stroke range validates against shared fallback",
           partial_range_ok,
           f"valid={partial_range_report['valid']} "
           f"errors={'; '.join(partial_range_report['errors'])}")

    invalid_generations = [
        {"resolutions": [7]},
        {"groups": 0},
        {"rotations": []},
        {"position_jitter": 0.6},
        {"stroke_min": 3.0, "stroke_max": 2.0},
    ]
    invalid_ok = True
    for generation in invalid_generations:
        data = template_data(
            "wi34_invalid_generation",
            nodes=[{"id": 0, "x": 0.2, "y": 0.5}],
            primitives=[{"kind": "line", "anchor": 0, "size": 0.6,
                         "line_end": [0.8, 0.5]}],
            generation=generation)
        invalid_ok = invalid_ok and not validation_of(data)["valid"]
    record("invalid generation parameters are rejected", invalid_ok,
           f"{len(invalid_generations)} cases")

    from migrate_topo_vector_generation import scan_runs
    migration_root = RUN_ROOT / "migration_scan"
    migration_run = migration_root / "run_multi"
    migration_run.mkdir(parents=True, exist_ok=True)
    summary_generation = {
        "status": "complete",
        "resolutions": [16, 24, 32, 48],
        "groups": [1, 2, 3, 4, 5, 6],
        "rotations": [0, 10, 20, 30, 45, 60],
        "jitter": {"position": 0.018, "curve": 0.12, "radial": 0.12},
        "stroke_width": {"case_min": 1.0, "case_max": 3.0},
        "generated_utc": "2026-11-07T00:00:00+00:00",
        "templates": [{"id": "multi_special"}, {"id": "multi_default"}],
    }
    (migration_run / "generation.json").write_text(
        json.dumps(summary_generation, indent=2) + "\n", encoding="utf-8")
    (migration_run / "templates.json").write_text(json.dumps({
        "multi_special": {
            "template": {"id": "multi_special"},
            "generation": {
                "resolutions": [24, 32],
                "groups": 2,
                "rotations": [0, 15],
                "position_jitter": 0.01,
                "curve_jitter": 0.02,
                "radial_jitter": 0.03,
                "stroke_min": 1.5,
                "stroke_max": 2.5,
            },
        },
        "multi_default": {
            "template": {"id": "multi_default"},
        },
    }, indent=2) + "\n", encoding="utf-8")
    migration_runs, migration_errors = scan_runs(migration_root)
    special_scan = migration_runs.get("multi_special", [{}])[-1].get(
        "generation", {})
    default_scan = migration_runs.get("multi_default", [{}])[-1].get(
        "generation", {})
    record("migration prefers per-template generation records",
           not migration_errors
           and special_scan.get("resolutions") == [24, 32]
           and special_scan.get("stroke_max") == 2.5
           and default_scan.get("stroke_max") == 3.0,
           f"errors={migration_errors} special={special_scan.get('stroke_max')} "
           f"default={default_scan.get('stroke_max')}")

    expected_specials = {
        "t0012": (2.0, [16, 24, 32, 48]),
        "t0028": (2.7, [16, 24, 32, 48]),
        "t0034": (2.7, [16, 24, 32, 48]),
        "t0047": (2.9, [16, 24, 32, 48]),
        "t0065": (2.0, [24, 32, 48]),
    }
    actual_specials = {}
    generation_metadata_ok = True
    for path in sorted(USER_LIBRARY.glob("*.json")):
        if path.name.startswith("recovered_"):
            continue
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if "generation" not in raw:
            generation_metadata_ok = False
        template = load_template(path, render_check=False)
        generation = effective_generation(template)
        if template["id"] in expected_specials:
            actual_specials[template["id"]] = (
                generation["stroke_max"], generation["resolutions"])
    specials_ok = all(actual_specials.get(key) == value
                      for key, value in expected_specials.items())
    record("user library carries independent generation metadata and specials",
           generation_metadata_ok and specials_ok,
           f"specials={actual_specials}")


def run_cli(arguments: list[str], timeout: int = 180):
    return subprocess.run(
        [PYTHON] + arguments, cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def http_request(port: int, method: str, path: str, body=None, *,
                 raw: bytes | None = None,
                 content_type: str = "application/json", timeout: int = 60):
    data = raw
    if data is None and body is not None:
        data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method)
    request.add_header("Connection", "close")
    if data is not None:
        request.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(), response.headers.get_content_type()
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers.get_content_type()


def json_body(payload: bytes) -> dict:
    return json.loads(payload.decode("utf-8"))


def expected_stroke_px(stroke_width_32, resolution) -> float:
    return max(float(stroke_width_32) * int(resolution) / 32.0, 1.0)


def stroke_rows_ok(rows, low: float, high: float) -> bool:
    for row in rows:
        if row.get("template_stroke_width_32") != "1.0":
            return False
        width = float(row["stroke_width_32"])
        resolution = int(row["resolution"])
        if not low - 1e-9 <= width <= high + 1e-9:
            return False
        expected = expected_stroke_px(width, resolution)
        if abs(float(row["effective_width_px"]) - expected) > 0.011:
            return False
        if row.get("connected") != "1" or row.get("border_pixels") != "0":
            return False
    return bool(rows)


def wait_for_health(port: int) -> dict:
    last_error = None
    for _ in range(120):
        try:
            status, payload, _ = http_request(port, "GET", "/api/health", timeout=2)
            if status == 200:
                return json_body(payload)
        except (OSError, urllib.error.URLError) as error:
            last_error = error
        time.sleep(0.1)
    raise RuntimeError(f"server did not become healthy: {last_error}")


def find_chrome():
    candidates = [
        os.environ.get("CHROME_PATH"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "google-chrome",
        "chromium",
        "chromium-browser",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if path.is_file():
            return str(path)
        found = shutil.which(candidate)
        if found:
            return found
    return None


def run_browser_ui_test(port: int) -> None:
    chrome = find_chrome()
    if chrome is None:
        source = (ROOT / "tools/topo_vector_editor.html").read_text(
            encoding="utf-8")
        required = [
            "function canvasPoint(event)",
            "function hitTest(sx, sy)",
            "function nodeAt(sx, sy",
            "capturePointer(event.pointerId)",
            "touch-action: none",
            "overflow: hidden",
            'canvas.addEventListener("contextmenu"',
        ]
        ok = all(token in source for token in required)
        record("UI interaction regression (static fallback)", ok,
               "headless browser unavailable; checked pointer/layout wiring")
        return
    profile = RUN_ROOT / "chrome_profile"
    if profile.exists():
        shutil.rmtree(profile)
    command = [
        chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
        f"--user-data-dir={profile}", "--virtual-time-budget=30000",
        "--dump-dom", f"http://127.0.0.1:{port}/ui-test",
    ]
    try:
        result = subprocess.run(
            command, cwd=ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180)
    except (OSError, subprocess.TimeoutExpired) as error:
        record("browser UI regression", False,
               f"headless browser failed: {error}")
        shutil.rmtree(profile, ignore_errors=True)
        return
    dom = result.stdout
    for raw_line in dom.splitlines():
        match = re.match(r"^(PASS|FAIL|ERROR) (.+)$", raw_line.strip())
        if match:
            record("UI " + match.group(2), match.group(1) == "PASS")
    if not any(item["name"].startswith("UI ") for item in RESULTS):
        (RUN_ROOT / "ui_test_dom.html").write_text(dom, encoding="utf-8")
    ui_checks = [item for item in RESULTS if item["name"].startswith("UI ")]
    passed = sum(1 for item in ui_checks if item["ok"])
    record("browser UI regression", bool(ui_checks)
           and passed == len(ui_checks) and "UITEST PASS" in dom,
           f"ui_checks={len(ui_checks)} passed={passed} "
           f"chrome_returncode={result.returncode}")
    shutil.rmtree(profile, ignore_errors=True)


def port_is_free(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False


def run_launcher_test() -> None:
    launcher = ROOT / "tools/start-topo-vector-editor.bat"
    if not launcher.is_file():
        record("launcher exists", False, str(launcher))
        return
    record("launcher exists", True, str(launcher))
    port = free_port()
    environment = os.environ.copy()
    environment["WI30_NO_BROWSER"] = "1"
    process = subprocess.Popen(
        ["cmd.exe", "/c", str(launcher), str(SERVER_LIBRARY), str(port)],
        cwd=ROOT, env=environment, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True)
    try:
        wait_for_health(port)
        status, payload, content_type = http_request(port, "GET", "/")
        record("launcher serves editor HTTP 200", status == 200
               and content_type == "text/html"
               and b"Vector Template Editor" in payload,
               f"status={status} port={port}")
    except Exception as error:
        record("launcher serves editor HTTP 200", False, str(error))
    finally:
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True, text=True)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        log = process.stdout.read() if process.stdout is not None else ""
        (RUN_ROOT / "launcher.log").write_text(log, encoding="utf-8")
    free = False
    for _ in range(60):
        if port_is_free(port):
            free = True
            break
        time.sleep(0.1)
    record("launcher stops without a leftover server",
           free and process.poll() is not None,
           f"port_free={free} returncode={process.returncode}")


def main() -> int:
    started = time.time()
    TEST_ROOT.mkdir(parents=True, exist_ok=True)
    if not SAMPLES.is_dir():
        record("samples exist", False, str(SAMPLES))
        return 1
    record("samples exist", True, f"{len(list(SAMPLES.glob('*.json')))} JSON files")
    if not USER_LIBRARY.is_dir():
        record("user library exists", False, str(USER_LIBRARY))
        return 1
    record("user library exists", True,
           f"{len(list(USER_LIBRARY.glob('*.json')))} JSON files")
    protected_before = directory_json_hashes(USER_LIBRARY, SAMPLES)

    from topo_vector_editor_server import (
        DEFAULT_TEMPLATES as SERVER_DEFAULT_TEMPLATES,
        is_read_only_library,
    )
    from topo_vector_template_corpus import (
        DEFAULT_TEMPLATES as CORPUS_DEFAULT_TEMPLATES,
    )
    record("server and CLI default to the user library",
           SERVER_DEFAULT_TEMPLATES == USER_LIBRARY
           and CORPUS_DEFAULT_TEMPLATES == USER_LIBRARY,
           f"{SERVER_DEFAULT_TEMPLATES} / {CORPUS_DEFAULT_TEMPLATES}")
    record("samples library is read-only",
           is_read_only_library(SAMPLES)
           and not is_read_only_library(USER_LIBRARY),
           f"samples={is_read_only_library(SAMPLES)}")
    launcher_text = (
        (ROOT / "tools/start-topo-vector-editor.bat").read_text(encoding="utf-8")
        + (ROOT / "tools/start-topo-vector-editor.ps1").read_text(
            encoding="utf-8"))
    record("launchers default to the user library",
           "topo_vector_templates\\user" in launcher_text
           and "topo_vector_templates\\samples" in launcher_text,
           "user default present; samples documented")

    run_unit_checks()

    image_path = RUN_ROOT / "not_a_template.png"
    image_path.write_bytes(PNG_1X1)
    CLI_LIBRARY.mkdir(parents=True, exist_ok=True)
    for path in sorted(SAMPLES.glob("sample_*.json")):
        shutil.copy2(path, CLI_LIBRARY / path.name)
    validate_command = [str(ROOT / "tools/topo_vector_template_corpus.py"),
                        "--validate", str(CLI_LIBRARY)]
    result = run_cli(validate_command)
    record("CLI validate samples", result.returncode == 0
           and '"all_valid": true' in result.stdout,
           f"returncode={result.returncode}")
    result = run_cli([str(ROOT / "tools/topo_vector_template_corpus.py"),
                      "--validate", str(image_path)])
    record("CLI rejects pixel file", result.returncode != 0
           and "pixel image" in (result.stderr + result.stdout).lower(),
           f"returncode={result.returncode}")

    cli_overlap_path = RUN_ROOT / "cli_overlap.json"
    cli_overlap_path.write_text(json.dumps(template_data(
        "cli_overlap",
        nodes=[{"id": 0, "x": 0.2, "y": 0.5},
               {"id": 1, "x": 0.8, "y": 0.5}],
        edges=[{"a": 0, "b": 1, "kind": "line"}],
        primitives=[{"kind": "line", "anchor": 0, "size": 0.1,
                     "line_end": [0.8, 0.5]}]), indent=2) + "\n",
        encoding="utf-8")
    default_result = run_cli([
        str(ROOT / "tools/topo_vector_template.py"),
        "--validate", str(cli_overlap_path),
    ])
    strict_result = run_cli([
        str(ROOT / "tools/topo_vector_template.py"),
        "--validate", str(cli_overlap_path), "--strict-overlap",
    ])
    record("CLI overlap default allows; strict flag rejects",
           default_result.returncode == 0
           and '"all_valid": true' in default_result.stdout
           and '"overlap_count": 1' in default_result.stdout
           and strict_result.returncode == 1
           and '"all_valid": false' in strict_result.stdout
           and "overlap" in strict_result.stdout.lower(),
           f"default={default_result.returncode} "
           f"strict={strict_result.returncode}")

    result = run_cli([
        str(ROOT / "tools/topo_vector_template_corpus.py"),
        "--templates", str(CLI_LIBRARY), "--out", str(CLI_TRAIN),
        "--mode", "train", "--resolutions", "16,24", "--groups", "2",
        "--force",
    ])
    manifest = CLI_TRAIN / "manifest.tsv"
    rows = []
    if manifest.is_file():
        lines = manifest.read_text(encoding="utf-8").splitlines()
        header = lines[0].split("\t")
        rows = [dict(zip(header, line.split("\t"))) for line in lines[1:] if line]
    train_ok = (result.returncode == 0 and manifest.is_file() and rows
                and all(row["split"] in ("train", "calibration") for row in rows)
                and all(row["source"] == "vector_real_template" for row in rows)
                and all(int(row["resolution"]) >= 16 for row in rows)
                and all(row["training_eligible"] == "1" for row in rows)
                and stroke_rows_ok(rows, 1.0, 3.0)
                and len({row["prepared_sha256"] for row in rows}) == len(rows)
                and (CLI_TRAIN / "sample_primitive_curve_contact.png").is_file()
                and (CLI_TRAIN / "sample_square_line_curve_contact.png").is_file()
                and (CLI_TRAIN / "sample_primitive_only_contact.png").is_file()
                and (CLI_TRAIN / "sample_curve_only_contact.png").is_file()
                and not (CLI_TRAIN / "DIAGNOSTIC_ONLY.json").exists())
    record("CLI train corpus", bool(train_ok),
           f"returncode={result.returncode} rows={len(rows)}")

    generation_library = RUN_ROOT / "generation_library"
    generation_out = RUN_ROOT / "generation_out"
    generation_library.mkdir(parents=True, exist_ok=True)
    base_sample = json.loads(
        (CLI_LIBRARY / "sample_primitive_curve.json").read_text(
            encoding="utf-8"))
    special = json.loads(json.dumps(base_sample))
    special["id"] = "gen_special"
    special["name"] = "gen_special"
    special["symbol"] = "gyromancy:gen_special"
    special["generation"] = {
        "resolutions": [24, 32],
        "groups": 1,
        "rotations": [0],
        "stroke_min": 1.5,
        "stroke_max": 1.5,
    }
    default = json.loads(json.dumps(base_sample))
    default["id"] = "gen_default"
    default["name"] = "gen_default"
    default["symbol"] = "gyromancy:gen_default"
    default.pop("generation", None)
    limited = json.loads(json.dumps(base_sample))
    limited["id"] = "gen_limited"
    limited["name"] = "gen_limited"
    limited["symbol"] = "gyromancy:gen_limited"
    limited["generation"] = {
        "resolutions": [8, 16],
        "groups": 1,
        "rotations": [0],
    }
    (generation_library / "gen_special.json").write_text(
        json.dumps(special, indent=2) + "\n", encoding="utf-8")
    (generation_library / "gen_default.json").write_text(
        json.dumps(default, indent=2) + "\n", encoding="utf-8")
    (generation_library / "gen_limited.json").write_text(
        json.dumps(limited, indent=2) + "\n", encoding="utf-8")
    result = run_cli([
        str(ROOT / "tools/topo_vector_template_corpus.py"),
        "--template", str(generation_library / "gen_special.json"),
        "--template", str(generation_library / "gen_default.json"),
        "--template", str(generation_library / "gen_limited.json"),
        "--out", str(generation_out), "--mode", "train",
        "--resolutions", "16,24", "--groups", "2", "--rotations", "0",
        "--stroke-min", "1.0", "--stroke-max", "1.0",
        "--force", "--no-previews",
    ])
    generation_rows = {}
    generation_manifest = generation_out / "manifest.tsv"
    if generation_manifest.is_file():
        lines = generation_manifest.read_text(encoding="utf-8").splitlines()
        header = lines[0].split("\t")
        for line in lines[1:]:
            row = dict(zip(header, line.split("\t")))
            generation_rows.setdefault(row["template_id"], []).append(row)
    special_rows = generation_rows.get("gen_special", [])
    default_rows = generation_rows.get("gen_default", [])
    limited_rows = generation_rows.get("gen_limited", [])
    cli_generation_ok = (
        result.returncode == 0
        and {int(row["resolution"]) for row in special_rows} == {24, 32}
        and {int(row["group"]) for row in special_rows} == {1}
        and {float(row["stroke_width_32"]) for row in special_rows} == {1.5}
        and {int(row["resolution"]) for row in default_rows} == {16, 24}
        and {int(row["group"]) for row in default_rows} == {1, 2}
        and {float(row["stroke_width_32"]) for row in default_rows} == {1.0}
        and {int(row["resolution"]) for row in limited_rows} == {16}
    )
    generation_json = {}
    if (generation_out / "generation.json").is_file():
        generation_json = json.loads(
            (generation_out / "generation.json").read_text(encoding="utf-8"))
    templates_json = {}
    if (generation_out / "templates.json").is_file():
        templates_json = json.loads(
            (generation_out / "templates.json").read_text(encoding="utf-8"))
    cli_generation_ok = cli_generation_ok and (
        generation_json.get("per_template_generation") is True
        and generation_json.get("mixed_generation") is True
        and set(generation_json.get("resolutions", [])) == {16, 24, 32}
        and generation_json.get("stroke_width", {}).get("case_min") == 1.0
        and generation_json.get("stroke_width", {}).get("case_max") == 1.5
        and generation_json.get("template_generations", {}).get(
            "gen_special", {}).get("stroke_max") == 1.5
        and generation_json.get("template_generations", {}).get(
            "gen_default", {}).get("stroke_max") == 1.0
        and generation_json.get("template_run_generations", {}).get(
            "gen_limited", {}).get("resolutions") == [16]
        and templates_json.get("gen_special", {}).get(
            "metrics", {}).get("generation", {}).get(
            "stroke_max") == 1.5)
    record("CLI uses explicit template generation before shared defaults",
           bool(cli_generation_ok),
           f"returncode={result.returncode} "
           f"special={len(special_rows)} default={len(default_rows)} "
           f"limited={len(limited_rows)}")

    invalid_library = RUN_ROOT / "invalid_library"
    invalid_out = RUN_ROOT / "invalid_out"
    invalid_library.mkdir(parents=True, exist_ok=True)
    shutil.copy2(CLI_LIBRARY / "sample_primitive_curve.json",
                 invalid_library / "sample_primitive_curve.json")
    invalid_template = template_data(
        "cli_invalid_shape",
        nodes=[{"id": 0, "x": 0.5, "y": 0.5}],
        edges=[], primitives=[])
    (invalid_library / "cli_invalid_shape.json").write_text(
        json.dumps(invalid_template, indent=2) + "\n", encoding="utf-8")
    result = run_cli([
        str(ROOT / "tools/topo_vector_template_corpus.py"),
        "--templates", str(invalid_library), "--out", str(invalid_out),
        "--mode", "train", "--resolutions", "16", "--groups", "1",
        "--force", "--no-previews",
    ])
    record("CLI skips invalid templates discovered in a directory",
           result.returncode == 0
           and "excluded" in result.stderr.lower()
           and (invalid_out / "manifest.tsv").is_file(),
           f"returncode={result.returncode}")

    result = run_cli([
        str(ROOT / "tools/topo_vector_template_corpus.py"),
        "--template", str(CLI_LIBRARY / "sample_holdout_guard.json"),
        "--out", str(CLI_BLOCKED), "--mode", "train", "--force",
    ])
    record("CLI refuses holdout training", result.returncode == 3
           and "holdout" in result.stderr.lower()
           and not CLI_BLOCKED.exists(),
           f"returncode={result.returncode}")

    result = run_cli([
        str(ROOT / "tools/topo_vector_template_corpus.py"),
        "--template", str(CLI_LIBRARY / "sample_holdout_guard.json"),
        "--out", str(CLI_DIAGNOSTIC), "--mode", "diagnostic",
        "--resolutions", "8,16", "--groups", "1", "--force",
    ])
    diag_manifest = CLI_DIAGNOSTIC / "manifest.tsv"
    diag_rows = []
    if diag_manifest.is_file():
        lines = diag_manifest.read_text(encoding="utf-8").splitlines()
        header = lines[0].split("\t")
        diag_rows = [dict(zip(header, line.split("\t")))
                     for line in lines[1:] if line]
    diag_ok = (result.returncode == 0
               and (CLI_DIAGNOSTIC / "DIAGNOSTIC_ONLY.json").is_file()
               and diag_rows
               and all(row["training_eligible"] == "0" for row in diag_rows)
               and any(row["resolution"] == "8" for row in diag_rows))
    record("CLI diagnostic corpus", bool(diag_ok),
           f"returncode={result.returncode} rows={len(diag_rows)}")

    force_library = RUN_ROOT / "force_library"
    force_out = RUN_ROOT / "force_out"
    force_library.mkdir(parents=True, exist_ok=True)
    low_only = json.loads(json.dumps(base_sample))
    low_only["id"] = "gen_low_only"
    low_only["name"] = "gen_low_only"
    low_only["symbol"] = "gyromancy:gen_low_only"
    low_only["generation"] = {"resolutions": [8]}
    (force_library / "gen_low_only.json").write_text(
        json.dumps(low_only, indent=2) + "\n", encoding="utf-8")
    force_out.mkdir(parents=True, exist_ok=True)
    (force_out / "generation.json").write_text(
        json.dumps({"work_item": "WI-34"}) + "\n", encoding="utf-8")
    sentinel = force_out / "sentinel.txt"
    sentinel.write_text("keep\n", encoding="utf-8")
    result = run_cli([
        str(ROOT / "tools/topo_vector_template_corpus.py"),
        "--template", str(force_library / "gen_low_only.json"),
        "--out", str(force_out), "--mode", "train",
        "--resolutions", "16", "--groups", "1", "--force", "--no-previews",
    ])
    record("CLI validates template generation before --force clears output",
           result.returncode == 4
           and sentinel.is_file()
           and (force_out / "generation.json").is_file(),
           f"returncode={result.returncode} sentinel={sentinel.is_file()}")

    if SERVER_LIBRARY.exists():
        shutil.rmtree(SERVER_LIBRARY)
    SERVER_LIBRARY.mkdir(parents=True)
    for path in sorted(SAMPLES.glob("sample_*.json")):
        shutil.copy2(path, SERVER_LIBRARY / path.name)
    if SERVER_OUT.exists():
        shutil.rmtree(SERVER_OUT)
    SERVER_OUT.mkdir(parents=True)
    record("temp test library prepared",
           len(list(SERVER_LIBRARY.glob("*.json"))) >= 4,
           f"{SERVER_LIBRARY}")
    temp_library_before = directory_json_hashes(SERVER_LIBRARY)

    guard = subprocess.run(
        [PYTHON, str(ROOT / "tools/topo_vector_editor_server.py"),
         "--templates", str(SERVER_LIBRARY),
         "--out", str(ROOT / "build/topo_synthetic_raster"),
         "--port", str(free_port()), "--no-browser"],
        cwd=ROOT, capture_output=True, text=True, timeout=30)
    guard_text = (guard.stderr + guard.stdout).lower()
    record("server refuses protected output", guard.returncode == 2
           and "protected legal corpus" in guard_text,
           f"returncode={guard.returncode}")

    port = free_port()
    server_log_path = RUN_ROOT / "server.log"
    server_log = server_log_path.open("w", encoding="utf-8")
    server = subprocess.Popen(
        [PYTHON, "-u", str(ROOT / "tools/topo_vector_editor_server.py"),
         "--templates", str(SERVER_LIBRARY), "--out", str(SERVER_OUT),
         "--port", str(port), "--no-browser"],
        cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT, text=True)
    try:
        health = wait_for_health(port)
        record("server health", health.get("ok") is True
               and health.get("device") == "cpu"
               and health.get("gpu") is False
               and health.get("training") is False
               and health.get("pixel_input") is False
               and health.get("read_only") is False
               and Path(health.get("template_dir", "")) == SERVER_LIBRARY,
               f"device={health.get('device')} "
               f"pixel_input={health.get('pixel_input')} "
               f"template_dir={health.get('template_dir')}")

        status, payload, content_type = http_request(port, "GET", "/")
        record("server serves editor HTML", status == 200
               and content_type == "text/html"
               and b"Vector Template Editor" in payload,
               f"status={status} content_type={content_type}")

        status, payload, _ = http_request(port, "GET", "/api/library")
        library = json_body(payload) if status == 200 else {}
        templates = library.get("templates", [])
        record("server list library", status == 200
               and len(templates) >= 4
               and any(item.get("split") == "holdout" for item in templates)
               and any(item.get("split") == "test" for item in templates),
               f"status={status} templates={len(templates)}")

        status, payload, _ = http_request(port, "GET", "/api/next-id")
        next_id = json_body(payload).get("id", "") if status == 200 else ""
        record("server next id is a free tNNNN",
               status == 200 and bool(re.fullmatch(r"t\d{4}", next_id))
               and not (SERVER_LIBRARY / f"{next_id}.json").exists(),
               f"status={status} next={next_id}")

        run_browser_ui_test(port)

        train_template = json.loads(
            (SERVER_LIBRARY / "sample_primitive_curve.json").read_text(
                encoding="utf-8"))
        status, payload, _ = http_request(
            port, "POST", "/api/validate", {"template": train_template})
        validation = json_body(payload) if status == 200 else {}
        record("server validate", status == 200
               and validation.get("valid") is True,
               f"status={status}")

        invalid_stroke = json.loads(json.dumps(train_template))
        invalid_stroke["stroke_width_32"] = 2.0
        status, payload, _ = http_request(
            port, "POST", "/api/validate", {"template": invalid_stroke})
        invalid_report = json_body(payload) if status == 200 else {}
        record("server rejects non-1.0 template stroke", status == 200
               and invalid_report.get("valid") is False
               and any("fixed at 1.0" in error
                       for error in invalid_report.get("errors", [])),
               f"status={status}")

        for sample_name in ("sample_primitive_only.json",
                            "sample_curve_only.json"):
            sample_data = json.loads(
                (SERVER_LIBRARY / sample_name).read_text(encoding="utf-8"))
            status, payload, _ = http_request(
                port, "POST", "/api/validate", {"template": sample_data})
            sample_validation = json_body(payload) if status == 200 else {}
            record(f"server validates {sample_name}", status == 200
                   and sample_validation.get("valid") is True,
                   f"status={status}")

        no_shape = {
            "schema_version": 1, "id": "no_shape", "name": "No shape",
            "symbol": "gyromancy:no_shape", "split": "train", "seed": 1,
            "nodes": [{"id": 0, "x": 0.5, "y": 0.5}],
            "edges": [], "primitives": [],
        }
        status, payload, _ = http_request(
            port, "POST", "/api/validate", {"template": no_shape})
        no_shape_validation = json_body(payload) if status == 200 else {}
        record("server rejects no-shape template", status == 200
               and no_shape_validation.get("valid") is False
               and any("drawable shape" in error
                       for error in no_shape_validation.get("errors", [])),
               f"status={status}")

        overlap_template = template_data(
            "server_overlap",
            nodes=[{"id": 0, "x": 0.2, "y": 0.5},
                   {"id": 1, "x": 0.8, "y": 0.5}],
            edges=[{"a": 0, "b": 1, "kind": "line"}],
            primitives=[{"kind": "line", "anchor": 0, "size": 0.1,
                         "line_end": [0.8, 0.5]}])
        status, payload, _ = http_request(
            port, "POST", "/api/validate", {"template": overlap_template})
        overlap_validation = json_body(payload) if status == 200 else {}
        record("server accepts overlapping strokes with warnings",
               status == 200
               and overlap_validation.get("valid") is True
               and overlap_validation.get("overlap_count", 0) >= 1
               and not overlap_validation.get("errors")
               and bool(overlap_validation.get("overlap_warnings")),
               f"status={status} "
               f"overlaps={overlap_validation.get('overlap_count')}")

        status, payload, _ = http_request(
            port, "POST", "/api/preview", {"template": overlap_template})
        overlap_preview = json_body(payload) if status == 200 else {}
        record("server preview accepts overlapping template",
               status == 200
               and overlap_preview.get("validation", {}).get(
                   "overlap_count", 0) >= 1
               and bool(overlap_preview.get("previews", {}).get("32", {}).get(
                   "png")),
               f"status={status}")

        saved_overlap = json.loads(json.dumps(overlap_template))
        saved_overlap["id"] = "server_overlap_saved"
        saved_overlap["name"] = "server_overlap_saved"
        saved_overlap["symbol"] = "gyromancy:server_overlap_saved"
        status, payload, _ = http_request(
            port, "POST", "/api/template",
            {"template": saved_overlap, "overwrite": True})
        overlap_saved = json_body(payload) if status == 200 else {}
        record("server save accepts overlapping template",
               status == 200
               and overlap_saved.get("validation", {}).get(
                   "overlap_count", 0) >= 1
               and (SERVER_LIBRARY / "server_overlap_saved.json").is_file(),
               f"status={status}")
        http_request(port, "POST", "/api/delete",
                     {"file": "server_overlap_saved.json"})

        status, payload, _ = http_request(
            port, "POST", "/api/generate",
            {"template": overlap_template, "mode": "train",
             "resolutions": [16], "groups": 1, "rotations": "0",
             "position_jitter": 0.0, "curve_jitter": 0.0,
             "radial_jitter": 0.0, "stroke_min": 1.0, "stroke_max": 1.0})
        overlap_generation = json_body(payload) if status == 200 else {}
        overlap_manifest = Path(overlap_generation.get("manifest", ""))
        overlap_rows = []
        if overlap_manifest.is_file():
            lines = overlap_manifest.read_text(encoding="utf-8").splitlines()
            header = lines[0].split("\t")
            overlap_rows = [dict(zip(header, line.split("\t")))
                            for line in lines[1:] if line]
        record("server generate accepts overlapping template",
               status == 200
               and overlap_generation.get("training_eligible") is True
               and overlap_generation.get("overlap_count", 0) >= 1
               and overlap_rows
               and all(row["training_eligible"] == "1"
                       for row in overlap_rows)
               and all(row["overlap_count"] == "1"
                       for row in overlap_rows),
               f"status={status} "
               f"cases={overlap_generation.get('cases')}")

        big_square = template_data(
            "server_big_square",
            nodes=[{"id": 0, "x": 0.2, "y": 0.2}],
            primitives=[{"kind": "square", "anchor": 0, "size": 0.6}])
        status, payload, _ = http_request(
            port, "POST", "/api/validate", {"template": big_square})
        big_square_validation = json_body(payload) if status == 200 else {}
        record("server validates square size above 0.5", status == 200
               and big_square_validation.get("valid") is True,
               f"status={status}")

        saved_template = json.loads(json.dumps(train_template))
        saved_template["id"] = "test_saved_template"
        saved_template["name"] = "Server saved template"
        saved_template["symbol"] = "gyromancy:test_saved_template"
        saved_template["generation"] = {
            "resolutions": [24, 32],
            "groups": 2,
            "rotations": [0, 15],
            "position_jitter": 0.01,
            "curve_jitter": 0.02,
            "radial_jitter": 0.03,
            "stroke_min": 1.5,
            "stroke_max": 2.5,
        }
        status, payload, _ = http_request(
            port, "POST", "/api/template",
            {"template": saved_template, "overwrite": True})
        saved = json_body(payload) if status == 200 else {}
        record("server save JSON", status == 200
               and (SERVER_LIBRARY / "test_saved_template.json").is_file()
               and saved.get("file") == "test_saved_template.json"
               and saved.get("template", {}).get("generation", {}).get(
                   "stroke_max") == 2.5,
               f"status={status}")

        status, payload, _ = http_request(
            port, "POST", "/api/template",
            {"template": saved_template, "overwrite": False})
        overwrite_guard = json_body(payload) if status != 200 else {}
        record("server save requires explicit overwrite", status == 409
               and overwrite_guard.get("code") == "already_exists",
               f"status={status} code={overwrite_guard.get('code')}")

        status, payload, _ = http_request(
            port, "GET", "/api/template?file=test_saved_template.json")
        loaded = json_body(payload) if status == 200 else {}
        record("server load JSON", status == 200
               and loaded.get("template", {}).get("id") == "test_saved_template"
               and loaded.get("template", {}).get("generation", {}).get(
                   "resolutions") == [24, 32]
               and loaded.get("template", {}).get("generation", {}).get(
                   "stroke_max") == 2.5,
               f"status={status}")

        status, payload, _ = http_request(
            port, "POST", "/api/duplicate",
            {"file": "test_saved_template.json",
             "id": "test_saved_template", "name": "collision attempt",
             "symbol": "gyromancy:explicit_duplicate"})
        duplicated = json_body(payload) if status == 200 else {}
        duplicate_id = duplicated.get("template", {}).get("id", "")
        duplicate_ok = (status == 200
                        and bool(re.fullmatch(r"t\d{4}", duplicate_id))
                        and duplicate_id != "test_saved_template"
                        and duplicated.get("template", {}).get("name")
                        == duplicate_id
                         and duplicated.get("template", {}).get("symbol")
                         == "gyromancy:explicit_duplicate"
                         and duplicated.get("template", {}).get(
                             "generation", {}).get("stroke_max") == 2.5
                         and duplicated.get("file") == f"{duplicate_id}.json"
                         and (SERVER_LIBRARY / f"{duplicate_id}.json").is_file())
        record("server duplicate allocates tNNNN with explicit symbol",
               bool(duplicate_ok),
               f"status={status} id={duplicate_id}")

        status2, payload2, _ = http_request(
            port, "POST", "/api/duplicate",
            {"file": "test_saved_template.json"})
        duplicated2 = json_body(payload2) if status2 == 200 else {}
        duplicate2_id = duplicated2.get("template", {}).get("id", "")
        duplicate2_ok = (status2 == 200
                         and bool(re.fullmatch(r"t\d{4}", duplicate2_id))
                         and duplicate2_id != duplicate_id
                         and duplicated2.get("template", {}).get("name")
                         == duplicate2_id
                         and duplicated2.get("template", {}).get("symbol")
                         == f"gyromancy:{duplicate2_id}"
                         and (SERVER_LIBRARY / f"{duplicate2_id}.json").is_file())
        record("server duplicate defaults symbol and never collides",
               bool(duplicate2_ok),
               f"status={status2} id={duplicate2_id}")
        source_still_present = (
            SERVER_LIBRARY / "test_saved_template.json").is_file()
        record("server duplicate preserves the source template",
               source_still_present,
               "test_saved_template.json")

        inline_source = template_data(
            "wi33_inline_source",
            nodes=[{"id": 0, "x": 0.2, "y": 0.5},
                   {"id": 1, "x": 0.8, "y": 0.5}],
            edges=[{"a": 0, "b": 1, "kind": "line"}])
        status3, payload3, _ = http_request(
            port, "POST", "/api/duplicate", {"template": inline_source})
        duplicated3 = json_body(payload3) if status3 == 200 else {}
        duplicate3_id = duplicated3.get("template", {}).get("id", "")
        duplicate3_ok = (
            status3 == 200
            and bool(re.fullmatch(r"t\d{4}", duplicate3_id))
            and duplicated3.get("template", {}).get("name") == duplicate3_id
            and duplicated3.get("template", {}).get("symbol")
            == f"gyromancy:{duplicate3_id}"
            and duplicated3.get("file") == f"{duplicate3_id}.json"
            and (SERVER_LIBRARY / f"{duplicate3_id}.json").is_file()
            and not (SERVER_LIBRARY / "wi33_inline_source.json").exists())
        record("server duplicate accepts an inline template and allocates tNNNN",
               bool(duplicate3_ok),
               f"status={status3} id={duplicate3_id}")
        if duplicate3_id and (SERVER_LIBRARY / f"{duplicate3_id}.json").is_file():
            http_request(port, "POST", "/api/delete",
                         {"file": f"{duplicate3_id}.json"})

        for duplicate_file in (f"{duplicate_id}.json",
                               f"{duplicate2_id}.json"):
            if duplicate_file != ".json" \
                    and (SERVER_LIBRARY / duplicate_file).is_file():
                http_request(port, "POST", "/api/delete",
                             {"file": duplicate_file})

        status, payload, _ = http_request(
            port, "POST", "/api/preview", {"template": train_template})
        preview = json_body(payload) if status == 200 else {}
        preview_ok = False
        if status == 200:
            previews = preview.get("previews", {})
            for size in ("32", "128"):
                image = base64.b64decode(previews.get(size, {}).get("png", ""))
                preview_ok = preview_ok or image.startswith(
                    b"\x89PNG\r\n\x1a\n")
            preview_ok = preview_ok and all(
                previews.get(size, {}).get("components") == 1
                and previews.get(size, {}).get("border_pixels") == 0
                and previews.get(size, {}).get("stroke_width_32") == 1.0
                for size in ("32", "128"))
            preview_ok = preview_ok \
                and previews.get("32", {}).get("width_px") == 1.0 \
                and previews.get("128", {}).get("width_px") == 4.0
        record("server vector preview", bool(preview_ok), f"status={status}")

        status, payload, content_type = http_request(
            port, "GET",
            "/api/preview?file=sample_primitive_curve.json&size=32")
        record("server GET preview PNG", status == 200
               and content_type == "image/png"
               and payload.startswith(b"\x89PNG\r\n\x1a\n"),
               f"status={status} content_type={content_type}")

        status, payload, _ = http_request(
            port, "POST", "/api/generate",
            {"template": train_template, "mode": "train",
             "resolutions": [16, 24], "groups": 1, "rotations": "0,10",
             "position_jitter": 0.018, "curve_jitter": 0.12,
             "radial_jitter": 0.12,
             "stroke_min": 1.5, "stroke_max": 1.5})
        generated = json_body(payload) if status == 200 else {}
        generated_manifest = Path(generated.get("manifest", ""))
        generated_rows = []
        if generated_manifest.is_file():
            lines = generated_manifest.read_text(encoding="utf-8").splitlines()
            header = lines[0].split("\t")
            generated_rows = [dict(zip(header, line.split("\t")))
                              for line in lines[1:] if line]
        record("server train generate", status == 200
               and generated.get("training_eligible") is True
               and generated.get("device") == "cpu"
               and generated.get("gpu") is False
               and generated.get("training") is False
               and generated.get("jitter", {}).get("position") == 0.018
               and generated.get("stroke_width", {}).get("case_min") == 1.5
               and generated.get("stroke_width", {}).get("case_max") == 1.5
               and generated.get("template_stroke_width_32") == 1.0
               and generated_rows
               and all(row["split"] == "train" for row in generated_rows)
               and stroke_rows_ok(generated_rows, 1.5, 1.5)
               and bool(generated.get("contact_sheet_png")),
               f"status={status} cases={generated.get('cases')}")

        special_template = json.loads(json.dumps(train_template))
        special_template["generation"] = {
            "resolutions": [24],
            "groups": 1,
            "rotations": [0],
            "stroke_min": 1.7,
            "stroke_max": 1.7,
        }
        status, payload, _ = http_request(
            port, "POST", "/api/generate",
            {"template": special_template, "mode": "train",
             "resolutions": [16, 24], "groups": 2, "rotations": "0,10",
             "position_jitter": 0.0, "curve_jitter": 0.0,
             "radial_jitter": 0.0, "stroke_min": 1.0, "stroke_max": 1.0})
        special_generated = json_body(payload) if status == 200 else {}
        special_manifest = Path(special_generated.get("manifest", ""))
        special_rows = []
        if special_manifest.is_file():
            lines = special_manifest.read_text(encoding="utf-8").splitlines()
            header = lines[0].split("\t")
            special_rows = [dict(zip(header, line.split("\t")))
                            for line in lines[1:] if line]
        record("server uses explicit template generation before request fields",
               status == 200
               and special_generated.get("per_template_generation") is False
               and special_generated.get("mixed_generation") is False
               and special_generated.get("resolutions") == [24]
               and special_rows
               and {int(row["resolution"]) for row in special_rows} == {24}
               and {int(row["group"]) for row in special_rows} == {1}
               and {float(row["stroke_width_32"]) for row in special_rows}
               == {1.7}
               and special_generated.get("stroke_width", {}).get(
                   "case_min") == 1.7,
               f"status={status} cases={special_generated.get('cases')}")

        limited_template = json.loads(json.dumps(train_template))
        limited_template["generation"] = {
            "resolutions": [8, 16],
            "groups": 1,
            "rotations": [0],
        }
        status, payload, _ = http_request(
            port, "POST", "/api/generate",
            {"template": limited_template, "mode": "train",
             "resolutions": [16], "groups": 1})
        limited_generated = json_body(payload) if status == 200 else {}
        limited_manifest = Path(limited_generated.get("manifest", ""))
        limited_rows = []
        if limited_manifest.is_file():
            lines = limited_manifest.read_text(encoding="utf-8").splitlines()
            header = lines[0].split("\t")
            limited_rows = [dict(zip(header, line.split("\t")))
                            for line in lines[1:] if line]
        record("server train generation drops diagnostic-only resolutions",
               status == 200
               and limited_generated.get("resolutions") == [16]
               and limited_generated.get("mixed_generation") is False
               and limited_rows
               and {int(row["resolution"]) for row in limited_rows} == {16}
               and not any(int(row["resolution"]) < 16
                           for row in limited_rows),
               f"status={status} cases={limited_generated.get('cases')}")

        holdout_template = json.loads(
            (SERVER_LIBRARY / "sample_holdout_guard.json").read_text(
                encoding="utf-8"))
        status, payload, _ = http_request(
            port, "POST", "/api/generate",
            {"template": holdout_template, "mode": "train",
             "resolutions": [16], "groups": 1})
        blocked = json_body(payload) if status != 200 else {}
        record("server refuses holdout training", status == 403
               and blocked.get("code") == "split_refused",
               f"status={status}")

        status, _, _ = http_request(
            port, "POST", "/api/generate",
            {"template": holdout_template, "mode": "diagnostic",
             "resolutions": [8, 16], "groups": 1})
        record("server diagnostic needs acknowledgement", status == 400,
               f"status={status}")

        status, payload, _ = http_request(
            port, "POST", "/api/generate",
            {"template": holdout_template, "mode": "diagnostic",
             "resolutions": [8, 16], "groups": 1,
             "acknowledge_diagnostic": True})
        diagnostic = json_body(payload) if status == 200 else {}
        diagnostic_manifest = Path(diagnostic.get("manifest", ""))
        diagnostic_rows = []
        if diagnostic_manifest.is_file():
            lines = diagnostic_manifest.read_text(encoding="utf-8").splitlines()
            header = lines[0].split("\t")
            diagnostic_rows = [dict(zip(header, line.split("\t")))
                               for line in lines[1:] if line]
        record("server diagnostic generate", status == 200
               and diagnostic.get("training_eligible") is False
               and diagnostic.get("mode") == "diagnostic"
               and diagnostic_rows
               and all(row["training_eligible"] == "0"
                       for row in diagnostic_rows)
               and (diagnostic_manifest.parent / "DIAGNOSTIC_ONLY.json").is_file(),
               f"status={status} cases={diagnostic.get('cases')}")

        multipart = (b"--boundary\r\nContent-Disposition: form-data; "
                     b"name=\"file\"; filename=\"x.png\"\r\n"
                     b"Content-Type: image/png\r\n\r\n" + PNG_1X1
                     + b"\r\n--boundary--\r\n")
        status, payload, _ = http_request(
            port, "POST", "/api/template", raw=multipart,
            content_type="multipart/form-data; boundary=boundary")
        record("reject multipart image", status == 415, f"status={status}")

        status, payload, _ = http_request(
            port, "POST", "/api/template", raw=PNG_1X1,
            content_type="application/json")
        rejected = json_body(payload) if status != 200 else {}
        record("reject PNG bytes", status == 400
               and rejected.get("code") == "pixel_input_rejected",
               f"status={status}")

        raster_template = json.loads(json.dumps(train_template))
        raster_template["image"] = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB"
        status, payload, _ = http_request(
            port, "POST", "/api/template",
            {"template": raster_template, "overwrite": True})
        rejected = json_body(payload) if status != 200 else {}
        record("reject raster field", status == 400
               and rejected.get("code") == "pixel_input_rejected",
               f"status={status}")

        status, payload, _ = http_request(
            port, "POST", "/api/import", raw=PNG_1X1,
            content_type="image/png")
        rejected = json_body(payload) if status != 200 else {}
        record("reject import endpoint", status == 403
               and rejected.get("code") == "pixel_import_rejected",
               f"status={status}")

        status, payload, _ = http_request(
            port, "POST", "/api/delete", {"file": "test_saved_template.json"})
        record("server delete JSON", status == 200
               and not (SERVER_LIBRARY / "test_saved_template.json").exists(),
               f"status={status}")
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
        server_log.close()
        record("server stopped", server.poll() is not None,
               f"returncode={server.returncode}")

    strict_out = RUN_ROOT / "strict_out"
    strict_out.mkdir(parents=True, exist_ok=True)
    strict_port = free_port()
    strict_log = (RUN_ROOT / "strict_server.log").open("w", encoding="utf-8")
    strict_process = subprocess.Popen(
        [PYTHON, "-u", str(ROOT / "tools/topo_vector_editor_server.py"),
         "--templates", str(SERVER_LIBRARY), "--out", str(strict_out),
         "--port", str(strict_port), "--no-browser", "--strict-overlap"],
        cwd=ROOT, stdout=strict_log, stderr=subprocess.STDOUT, text=True)
    try:
        strict_health = wait_for_health(strict_port)
        status, payload, _ = http_request(
            strict_port, "POST", "/api/validate",
            {"template": overlap_template})
        strict_report = json_body(payload) if status == 200 else {}
        status_save, _, _ = http_request(
            strict_port, "POST", "/api/template",
            {"template": saved_overlap, "overwrite": True})
        record("server strict-overlap option rejects overlaps",
               strict_health.get("strict_overlap") is True
               and status == 200
               and strict_report.get("valid") is False
               and any("overlap" in error for error in
                       strict_report.get("errors", []))
               and status_save == 400,
               f"status={status} save={status_save}")
    finally:
        strict_process.terminate()
        try:
            strict_process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            strict_process.kill()
            strict_process.wait(timeout=5)
        strict_log.close()

    run_launcher_test()

    protected_after = directory_json_hashes(USER_LIBRARY, SAMPLES)
    record("user library and samples unchanged by tests",
           protected_before == protected_after,
           f"files={len(protected_before)}")
    record("temp test library files preserved",
           temp_library_before == directory_json_hashes(SERVER_LIBRARY),
           f"files={len(temp_library_before)}")

    passed = sum(1 for item in RESULTS if item["ok"])
    report = {
        "status": "pass" if passed == len(RESULTS) else "fail",
        "checks": RESULTS,
        "passed": passed,
        "total": len(RESULTS),
        "runtime_sec": round(time.time() - started, 3),
        "device": "cpu",
        "gpu": False,
        "training": False,
    }
    output = TEST_ROOT / "test_report.json"
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\n{passed}/{len(RESULTS)} checks passed; report {output}")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())