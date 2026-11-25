#!/usr/bin/env python3
"""Localhost-only visual editor server for vector symbol templates.

The server accepts JSON vector metadata only. Pixel uploads/imports are
rejected at the HTTP boundary and raster fields are rejected by the template
validator. Rendered PNG previews are outputs, never inputs.

No GPU, training, production Java, approved corpora, or shared data paths are
touched. Bind address is fixed to 127.0.0.1.
"""
from __future__ import annotations

import argparse
import base64
import copy
import io
import json
import math
import os
import re
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

from topo_vector_template import (  # noqa: E402
    CASE_STROKE_MAX_DEFAULT, CASE_STROKE_MIN_DEFAULT, DEFAULT_GENERATION,
    MAX_CASE_STROKE_WIDTH_32, SPLITS, TRAIN_SPLITS, TemplateError,
    effective_generation, load_template, reject_raster_file,
    render_template, template_json, validate_template,
)
from topo_synthetic_generator import (  # noqa: E402
    CASE_CURVE_JITTER, CASE_POSITION_JITTER, CASE_RADIAL_JITTER,
)
from topo_vector_raster import (  # noqa: E402
    border_pixels, connected_components,
)
from topo_vector_template_corpus import (  # noqa: E402
    DEFAULT_GROUPS, DEFAULT_ROTATIONS, DIAGNOSTIC_RESOLUTIONS,
    TRAIN_RESOLUTIONS, OutputViolation, ResolutionViolation, SplitViolation,
    ensure_build_output, generate_corpus, parse_resolutions,
    template_mode_resolutions,
)

HTML_FILE = Path(__file__).with_name("topo_vector_editor.html")
UI_TEST_FILE = Path(__file__).with_name("topo_vector_editor_ui_test.html")
DEFAULT_TEMPLATES = ROOT / "build/topo_vector_templates/user"
SAMPLES_TEMPLATES = ROOT / "build/topo_vector_templates/samples"
DEFAULT_OUT = ROOT / "build/topo_vector_editor"
SAFE_JSON = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.json$")
MAX_BODY = 4 * 1024 * 1024
LIBRARY_LOCK = threading.Lock()
RASTER_MAGIC = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"BM",
    b"RIFF",
)


class RequestError(ValueError):
    def __init__(self, status: int, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.status = status
        self.code = code


def safe_template_path(template_dir: Path, filename: str) -> Path:
    if not isinstance(filename, str) or not SAFE_JSON.fullmatch(filename):
        raise RequestError(400, "template file must be a safe .json filename")
    path = (template_dir / filename).resolve()
    if path.parent != template_dir.resolve():
        raise RequestError(400, "template path escapes the library directory")
    return path


def atomic_write(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def create_exclusive(path: Path, text: str) -> bool:
    """Create a new file without ever replacing an existing one."""
    try:
        with open(path, "x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return True
    except FileExistsError:
        return False


def is_read_only_library(template_dir: Path) -> bool:
    return Path(template_dir).resolve() == SAMPLES_TEMPLATES.resolve()


def next_template_id(template_dir: Path) -> str:
    """Return the next free tNNNN id for a library directory."""
    template_dir = Path(template_dir)
    used: set[str] = set()
    highest = 0
    for path in template_dir.glob("*.json"):
        values = [path.stem]
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, dict) and isinstance(raw.get("id"), str):
            values.append(raw["id"])
        for value in values:
            used.add(value)
            match = re.fullmatch(r"t(\d+)", value)
            if match:
                highest = max(highest, int(match.group(1)))
    index = max(1, highest + 1)
    while True:
        candidate = f"t{index:04d}"
        if candidate not in used \
                and not (template_dir / f"{candidate}.json").exists():
            return candidate
        index += 1


def png_raw(mask) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(mask).save(buffer, format="PNG")
    return buffer.getvalue()


def png_bytes(mask) -> str:
    return base64.b64encode(png_raw(mask)).decode("ascii")


def library_items(template_dir: Path,
                  strict_overlap: bool = False) -> list[dict]:
    items = []
    for path in sorted(template_dir.glob("*.json")):
        try:
            template = load_template(
                path, render_check=False,
                strict_overlap=strict_overlap)
            report = validate_template(
                template, render_check=True,
                strict_overlap=strict_overlap)
            item = {
                "file": path.name,
                "id": template["id"],
                "name": template["name"],
                "symbol": template["symbol"],
                "split": template["split"],
                "seed": template["seed"],
                "valid": report["valid"],
                "errors": report["errors"],
                "warnings": report["warnings"],
                "overlap_count": report.get("overlap_count", 0),
                "overlap_warnings": report.get("overlap_warnings", []),
                "metrics": report["metrics"],
                "generation": effective_generation(template),
                "training_allowed": template["split"] in TRAIN_SPLITS,
            }
        except (TemplateError, OSError, ValueError) as error:
            item = {
                "file": path.name,
                "valid": False,
                "errors": [str(error)],
                "warnings": [],
                "overlap_count": 0,
                "overlap_warnings": [],
                "metrics": None,
                "training_allowed": False,
            }
        items.append(item)
    return items


def extract_template_payload(payload, template_dir: Path):
    if not isinstance(payload, dict):
        raise RequestError(400, "request body must be a JSON object")
    if "template" in payload:
        return payload["template"]
    if "file" in payload:
        path = safe_template_path(template_dir, payload["file"])
        if not path.is_file():
            raise FileNotFoundError(path.name)
        return json.loads(reject_raster_file(path))
    if "nodes" in payload and "edges" in payload \
            and "primitives" in payload:
        return payload
    raise RequestError(400, "request must contain template or file")


def previews(template: dict) -> dict:
    result = {}
    for size in (32, 128):
        rendered = render_template(template, size)
        mask = rendered.mask
        result[str(size)] = {
            "png": png_bytes(mask),
            "width": int(mask.shape[1]),
            "height": int(mask.shape[0]),
            "width_px": rendered.width_px,
            "method": rendered.method,
            "reference": rendered.reference,
            "stroke_width_32": template["stroke_width_32"],
            "components": int(connected_components(mask)),
            "border_pixels": int(border_pixels(mask)),
        }
    return result


def parse_int_list(value, default, what: str) -> tuple[int, ...]:
    if value is None:
        return tuple(default)
    if isinstance(value, str):
        items = [item for item in value.split(",") if item.strip()]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise RequestError(400, f"{what} must be a list or comma string")
    try:
        numbers = tuple(int(item) for item in items)
    except (TypeError, ValueError) as error:
        raise RequestError(400, f"{what} must contain integers") from error
    if not numbers:
        raise RequestError(400, f"{what} must not be empty")
    return numbers


def parse_float_list(value, default) -> tuple[float, ...]:
    if value is None:
        return tuple(default)
    if isinstance(value, str):
        items = [item for item in value.split(",") if item.strip()]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise RequestError(400, "rotations must be a list or comma string")
    try:
        numbers = tuple(float(item) for item in items)
    except (TypeError, ValueError) as error:
        raise RequestError(400, "rotations must contain numbers") from error
    if not numbers:
        raise RequestError(400, "rotations must not be empty")
    return numbers


def parse_jitter(value, default, what: str) -> float:
    if value is None:
        return float(default)
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise RequestError(400, f"{what} must be a number") from error
    if not math.isfinite(number) or not 0.0 <= number <= 0.5:
        raise RequestError(400, f"{what} must be in [0, 0.5]")
    return number


def parse_stroke_width(value, default, what: str) -> float:
    if value is None:
        return float(default)
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise RequestError(400, f"{what} must be a number") from error
    if not math.isfinite(number) or not 0.1 <= number \
            <= MAX_CASE_STROKE_WIDTH_32:
        raise RequestError(
            400, f"{what} must be in [0.1, {MAX_CASE_STROKE_WIDTH_32}]")
    return number


def read_json_body(handler: BaseHTTPRequestHandler):
    content_type = handler.headers.get("Content-Type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise RequestError(
            415, "only application/json vector metadata is accepted; "
                 "pixel/image uploads are rejected", "unsupported_media_type")
    length_header = handler.headers.get("Content-Length", "0")
    try:
        length = int(length_header)
    except ValueError as error:
        raise RequestError(400, "invalid Content-Length") from error
    if length <= 0:
        raise RequestError(400, "request body is empty")
    if length > MAX_BODY:
        raise RequestError(413, "request body is too large")
    raw = handler.rfile.read(length)
    for magic in RASTER_MAGIC:
        if raw.startswith(magic):
            raise RequestError(
                400, "raster/image content is not accepted; "
                     "templates are JSON vector metadata only",
                "pixel_input_rejected")
    lowered = raw.lower()
    if b"data:image/" in lowered:
        raise RequestError(
            400, "embedded image data is not accepted; "
                 "templates are JSON vector metadata only",
            "pixel_input_rejected")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as error:
        raise RequestError(400, f"invalid JSON: {error}") from error


class EditorHandler(BaseHTTPRequestHandler):
    server_version = "GyromancyVectorTemplateEditor/1.0"

    def __init__(self, *args, template_dir: Path, out_dir: Path,
                 strict_overlap: bool = False, **kwargs):
        self.template_dir = template_dir
        self.out_dir = out_dir
        self.strict_overlap = bool(strict_overlap)
        super().__init__(*args, **kwargs)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: object) -> None:
        self._send(status,
                   json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _send_png(self, data: bytes) -> None:
        self._send(200, data, "image/png")

    def _require_writable(self) -> None:
        if is_read_only_library(self.template_dir):
            raise RequestError(
                403, "the samples library is read-only reference data; "
                     "open build/topo_vector_templates/user or copy a sample "
                     "there before editing", "read_only_library")

    def do_GET(self) -> None:  # noqa: N802
        request = urlsplit(self.path)
        if request.path in ("/", "/topo_vector_editor.html"):
            self._send(200, HTML_FILE.read_bytes(), "text/html; charset=utf-8")
            return
        if request.path in ("/ui-test", "/ui-test.html"):
            if not UI_TEST_FILE.is_file():
                self._send_json(404, {"error": "UI test page not found"})
                return
            self._send(200, UI_TEST_FILE.read_bytes(),
                       "text/html; charset=utf-8")
            return
        if request.path == "/api/health":
            self._send_json(200, {
                "ok": True,
                "server": self.server_version,
                "device": "cpu",
                "gpu": False,
                "training": False,
                "pixel_input": False,
                "bind": "127.0.0.1",
                "template_dir": str(self.template_dir),
                "out_dir": str(self.out_dir),
                "read_only": is_read_only_library(self.template_dir),
                "strict_overlap": self.strict_overlap,
                "train_splits": list(TRAIN_SPLITS),
                "splits": list(SPLITS),
                "train_resolutions": list(TRAIN_RESOLUTIONS),
                "diagnostic_resolutions": list(DIAGNOSTIC_RESOLUTIONS),
                "default_generation": DEFAULT_GENERATION,
            })
            return
        if request.path == "/api/library":
            items = library_items(
                self.template_dir, strict_overlap=self.strict_overlap)
            self._send_json(200, {
                "template_dir": str(self.template_dir),
                "out_dir": str(self.out_dir),
                "read_only": is_read_only_library(self.template_dir),
                "strict_overlap": self.strict_overlap,
                "train_splits": list(TRAIN_SPLITS),
                "splits": list(SPLITS),
                "templates": items,
            })
            return
        if request.path == "/api/next-id":
            with LIBRARY_LOCK:
                template_id = next_template_id(self.template_dir)
            self._send_json(200, {"id": template_id})
            return
        if request.path == "/api/template":
            filename = parse_qs(request.query).get("file", [""])[0]
            try:
                path = safe_template_path(self.template_dir, filename)
                if not path.is_file():
                    raise FileNotFoundError(filename)
                data = json.loads(reject_raster_file(path))
                report = validate_template(
                    data, render_check=True,
                    strict_overlap=self.strict_overlap)
                self._send_json(200, {
                    "file": path.name,
                    "template": report.get("template", data),
                    "validation": report,
                })
            except RequestError as error:
                self._send_json(error.status,
                                {"error": str(error), "code": error.code})
            except FileNotFoundError:
                self._send_json(404, {"error": "template not found"})
            except (TemplateError, OSError, ValueError) as error:
                self._send_json(400, {"error": str(error)})
            return
        if request.path == "/api/preview":
            query = parse_qs(request.query)
            filename = query.get("file", [""])[0]
            try:
                size = int(query.get("size", ["32"])[0])
                if size not in (32, 128):
                    raise RequestError(400, "preview size must be 32 or 128")
                path = safe_template_path(self.template_dir, filename)
                if not path.is_file():
                    raise FileNotFoundError(filename)
                template = load_template(
                    path, render_check=True,
                    strict_overlap=self.strict_overlap)
                rendered = render_template(template, size)
                self._send_png(png_raw(rendered.mask))
            except RequestError as error:
                self._send_json(error.status,
                                {"error": str(error), "code": error.code})
            except FileNotFoundError:
                self._send_json(404, {"error": "template not found"})
            except (TemplateError, OSError, ValueError) as error:
                self._send_json(400, {"error": str(error)})
            return
        if request.path == "/api/artifact":
            value = parse_qs(request.query).get("path", [""])[0]
            try:
                path = (self.out_dir / value).resolve()
                if path != self.out_dir.resolve() \
                        and self.out_dir.resolve() not in path.parents:
                    raise RequestError(400, "artifact path escapes output")
                if path.suffix.lower() != ".png":
                    raise RequestError(400, "only PNG artifacts are served")
                if not path.is_file():
                    raise FileNotFoundError(value)
                self._send_png(path.read_bytes())
            except RequestError as error:
                self._send_json(error.status,
                                {"error": str(error), "code": error.code})
            except FileNotFoundError:
                self._send_json(404, {"error": "artifact not found"})
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/api/import":
            self._send_json(403, {
                "error": "pixel image upload/import is not supported; "
                         "templates are JSON vector metadata only",
                "code": "pixel_import_rejected",
            })
            return
        try:
            payload = read_json_body(self)
            if path == "/api/template":
                self._post_template(payload)
            elif path == "/api/delete":
                self._post_delete(payload)
            elif path == "/api/duplicate":
                self._post_duplicate(payload)
            elif path == "/api/validate":
                self._post_validate(payload)
            elif path == "/api/preview":
                self._post_preview(payload)
            elif path == "/api/generate":
                self._post_generate(payload)
            else:
                self._send_json(404, {"error": "not found"})
        except RequestError as error:
            self._send_json(error.status,
                            {"error": str(error), "code": error.code})
        except SplitViolation as error:
            self._send_json(403, {"error": str(error), "code": "split_refused"})
        except (ResolutionViolation, OutputViolation, TemplateError,
                FileNotFoundError, OSError, ValueError) as error:
            self._send_json(400, {"error": str(error)})

    def _post_template(self, payload) -> None:
        self._require_writable()
        data = extract_template_payload(payload, self.template_dir)
        report = validate_template(
            data, render_check=True,
            strict_overlap=self.strict_overlap)
        if not report["valid"]:
            text = " ".join(report["errors"]).lower()
            if any(token in text for token in
                   ("raster", "image", "base64")):
                raise RequestError(400, "; ".join(report["errors"]),
                                   "pixel_input_rejected")
            raise RequestError(400, "; ".join(report["errors"]))
        template = report["template"]
        filename = payload.get("filename") or f"{template['id']}.json"
        path = safe_template_path(self.template_dir, filename)
        overwrite = payload.get("overwrite", False)
        if not isinstance(overwrite, bool):
            raise RequestError(400, "overwrite must be boolean")
        if path.exists() and not overwrite:
            raise RequestError(
                409, f"{path.name} already exists; retry with overwrite=true",
                "already_exists")
        atomic_write(path, template_json(template))
        self._send_json(200, {"saved": True, "file": path.name,
                              "template": template, "validation": report})

    def _post_delete(self, payload) -> None:
        self._require_writable()
        filename = payload.get("file")
        path = safe_template_path(self.template_dir, filename)
        if not path.is_file():
            raise FileNotFoundError(filename)
        path.unlink()
        self._send_json(200, {"deleted": True, "file": path.name})

    def _post_duplicate(self, payload) -> None:
        self._require_writable()
        filename = payload.get("file")
        inline = payload.get("template")
        if inline is not None:
            report = validate_template(
                inline, render_check=True,
                strict_overlap=self.strict_overlap)
            if not report["valid"]:
                raise RequestError(400, "; ".join(report["errors"]))
            source = report["template"]
        elif filename:
            source_path = safe_template_path(self.template_dir, filename)
            if not source_path.is_file():
                raise FileNotFoundError(filename)
            source = load_template(
                source_path, render_check=False,
                strict_overlap=self.strict_overlap)
        else:
            raise RequestError(400, "file or template is required")
        symbol = payload.get("symbol")
        if symbol is not None and not isinstance(symbol, str):
            raise RequestError(400, "symbol must be a string")
        with LIBRARY_LOCK:
            for _attempt in range(64):
                template_id = next_template_id(self.template_dir)
                clone = copy.deepcopy(source)
                clone["id"] = template_id
                clone["name"] = template_id
                clone["symbol"] = (
                    symbol if symbol and symbol.strip()
                    else f"gyromancy:{template_id}")
                report = validate_template(
                    clone, render_check=True,
                    strict_overlap=self.strict_overlap)
                if not report["valid"]:
                    raise RequestError(400, "; ".join(report["errors"]))
                template = report["template"]
                target = safe_template_path(
                    self.template_dir, f"{template_id}.json")
                if target.exists():
                    continue
                if create_exclusive(target, template_json(template)):
                    self._send_json(200, {
                        "saved": True, "file": target.name,
                        "template": template, "validation": report})
                    return
            raise RequestError(
                409, "could not allocate a free template id after repeated "
                     "attempts", "id_allocation_failed")

    def _post_validate(self, payload) -> None:
        data = extract_template_payload(payload, self.template_dir)
        report = validate_template(
            data, render_check=True,
            strict_overlap=self.strict_overlap)
        text = " ".join(report["errors"]).lower()
        if any(token in text for token in ("raster", "image", "base64")):
            raise RequestError(400, "; ".join(report["errors"]),
                               "pixel_input_rejected")
        self._send_json(200, report)

    def _post_preview(self, payload) -> None:
        data = extract_template_payload(payload, self.template_dir)
        report = validate_template(
            data, render_check=True,
            strict_overlap=self.strict_overlap)
        if not report["valid"]:
            raise RequestError(400, "; ".join(report["errors"]))
        template = report["template"]
        self._send_json(200, {
            "validation": report,
            "previews": previews(template),
            "training_allowed": template["split"] in TRAIN_SPLITS,
        })

    def _post_generate(self, payload) -> None:
        data = extract_template_payload(payload, self.template_dir)
        report = validate_template(
            data, render_check=True,
            strict_overlap=self.strict_overlap)
        if not report["valid"]:
            raise RequestError(400, "; ".join(report["errors"]))
        template = report["template"]
        mode = payload.get("mode", "train")
        if mode not in ("train", "diagnostic"):
            raise RequestError(400, "mode must be train or diagnostic")
        if mode == "train" and template["split"] not in TRAIN_SPLITS:
            raise SplitViolation(
                f"refusing training generation for template "
                f"{template['id']!r} with split={template['split']}; "
                f"training corpora may use only {', '.join(TRAIN_SPLITS)}")
        if mode == "diagnostic" \
                and payload.get("acknowledge_diagnostic") is not True:
            raise RequestError(
                400, "diagnostic generation requires "
                     "acknowledge_diagnostic=true and is never training")
        default_resolutions = (TRAIN_RESOLUTIONS if mode == "train"
                               else DIAGNOSTIC_RESOLUTIONS)
        raw_resolutions = parse_int_list(
            payload.get("resolutions"), default_resolutions, "resolutions")
        fallback_resolutions = parse_resolutions(
            ",".join(str(item) for item in raw_resolutions), mode)
        groups_value = payload.get("groups", DEFAULT_GROUPS)
        if isinstance(groups_value, str):
            try:
                groups_value = int(groups_value)
            except ValueError as error:
                raise RequestError(400, "groups must be an integer") from error
        if isinstance(groups_value, bool) or not isinstance(groups_value, int) \
                or not 1 <= groups_value <= 24:
            raise RequestError(400, "groups must be an integer in [1, 24]")
        fallback_groups = tuple(range(1, groups_value + 1))
        fallback_rotations = parse_float_list(
            payload.get("rotations"), DEFAULT_ROTATIONS)
        fallback_position_jitter = parse_jitter(
            payload.get("position_jitter"), CASE_POSITION_JITTER,
            "position_jitter")
        fallback_curve_jitter = parse_jitter(
            payload.get("curve_jitter"), CASE_CURVE_JITTER, "curve_jitter")
        fallback_radial_jitter = parse_jitter(
            payload.get("radial_jitter"), CASE_RADIAL_JITTER, "radial_jitter")
        fallback_stroke_min = parse_stroke_width(
            payload.get("stroke_min"), CASE_STROKE_MIN_DEFAULT, "stroke_min")
        fallback_stroke_max = parse_stroke_width(
            payload.get("stroke_max"), CASE_STROKE_MAX_DEFAULT, "stroke_max")
        if fallback_stroke_min > fallback_stroke_max:
            raise RequestError(400, "stroke_min must be <= stroke_max")
        template_generation = effective_generation(
            template, resolutions=fallback_resolutions,
            groups=fallback_groups, rotations=fallback_rotations,
            position_jitter=fallback_position_jitter,
            curve_jitter=fallback_curve_jitter,
            radial_jitter=fallback_radial_jitter,
            stroke_min=fallback_stroke_min,
            stroke_max=fallback_stroke_max)
        resolutions = template_mode_resolutions(
            template_generation["resolutions"], mode)
        groups = tuple(range(1, int(template_generation["groups"]) + 1))
        rotations = tuple(template_generation["rotations"])
        position_jitter = float(template_generation["position_jitter"])
        curve_jitter = float(template_generation["curve_jitter"])
        radial_jitter = float(template_generation["radial_jitter"])
        stroke_min = float(template_generation["stroke_min"])
        stroke_max = float(template_generation["stroke_max"])
        if stroke_min > stroke_max:
            raise RequestError(400, "stroke_min must be <= stroke_max")
        if isinstance(template_generation["groups"], bool) \
                or not 1 <= int(template_generation["groups"]) <= 24:
            raise RequestError(400, "groups must be an integer in [1, 24]")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        run_id = f"{stamp}_{template['id']}_{mode}_{os.getpid()}"
        out_dir = ensure_build_output(
            self.out_dir / "generated" / run_id)
        library = self.template_dir.resolve()
        output = out_dir.resolve()
        if output == library or library in output.parents \
                or output in library.parents:
            raise RequestError(
                400, "generation output must not overlap the template "
                     "library", "output_inside_library")
        generation = generate_corpus(
            [template], out_dir, mode=mode, resolutions=resolutions,
            groups=groups, rotations=rotations, overwrite=False,
            write_previews=True,
            position_jitter=position_jitter, curve_jitter=curve_jitter,
            radial_jitter=radial_jitter, stroke_min=stroke_min,
            stroke_max=stroke_max, strict_overlap=self.strict_overlap)
        contact = out_dir / f"{template['id']}_contact.png"
        generation["output"] = str(out_dir)
        generation["manifest"] = str(out_dir / "manifest.tsv")
        generation["contact_sheet"] = str(contact)
        if contact.is_file():
            generation["contact_sheet_png"] = base64.b64encode(
                contact.read_bytes()).decode("ascii")
        self._send_json(200, generation)

    def do_PUT(self) -> None:  # noqa: N802
        self._send_json(405, {"error": "method not allowed"})

    def do_PATCH(self) -> None:  # noqa: N802
        self._send_json(405, {"error": "method not allowed"})

    def do_DELETE(self) -> None:  # noqa: N802
        self._send_json(405, {"error": "method not allowed"})

    def log_message(self, format: str, *args: object) -> None:
        print(f"[VectorTemplateEditor] {format % args}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--templates", default=str(DEFAULT_TEMPLATES),
                        help="template library directory (JSON only); "
                             "defaults to build/topo_vector_templates/user")
    parser.add_argument("--out", default=str(DEFAULT_OUT),
                        help="editor output directory under build/")
    parser.add_argument("--port", type=int, default=8771,
                        help="localhost port")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--strict-overlap", action="store_true",
                        help="treat stroke overlap findings as errors "
                             "(off by default; tests only)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    template_dir = Path(args.templates).expanduser().resolve()
    template_dir.mkdir(parents=True, exist_ok=True)
    try:
        out_dir = ensure_build_output(Path(args.out).expanduser())
    except OutputViolation as error:
        print(f"[VectorTemplateEditor] {error}", file=sys.stderr)
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)

    def handler(*handler_args, **kwargs):
        return EditorHandler(*handler_args, template_dir=template_dir,
                             out_dir=out_dir,
                             strict_overlap=args.strict_overlap, **kwargs)

    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    except OSError as error:
        print(f"[VectorTemplateEditor] Cannot bind 127.0.0.1:{args.port}: "
              f"{error}", file=sys.stderr)
        print("[VectorTemplateEditor] The port may already be in use; "
              "choose another --port or pass a different second launcher "
              "argument.", file=sys.stderr)
        return 3
    url = f"http://127.0.0.1:{args.port}/"
    print(f"[VectorTemplateEditor] Templates: {template_dir}")
    print(f"[VectorTemplateEditor] Output: {out_dir}")
    print(f"[VectorTemplateEditor] Vector JSON only; pixel uploads rejected")
    print(f"[VectorTemplateEditor] CPU only; no training, no GPU")
    print(f"[VectorTemplateEditor] Overlap policy: "
          f"{'strict errors' if args.strict_overlap else 'warnings (default)'}")
    print(f"[VectorTemplateEditor] Open {url}")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
