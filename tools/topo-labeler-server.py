#!/usr/bin/env python3
"""Localhost-only labeler for raw glyphs exported by the symbol debug output."""

from __future__ import annotations

import argparse
import json
import os
import re
import struct
import tempfile
import webbrowser
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


PROJECT_ROOT = Path(__file__).resolve().parent.parent
HTML_FILE = Path(__file__).with_name("topo-labeler.html")
TEMPLATE_DIR = PROJECT_ROOT / "src/main/resources/assets/gyromancy/textures/symbol"
EXPORT_DIRS = (
    PROJECT_ROOT / "run/build/skeleton_viz/raw_glyph",
    PROJECT_ROOT / "build/skeleton_viz/raw_glyph",
)
DEFAULT_DATASET_DIR = PROJECT_ROOT / "run/topo_dataset"
LABEL_FILE = "labels.tsv"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
SYMBOL_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


def template_symbols() -> list[dict[str, str]]:
    symbols = []
    if not TEMPLATE_DIR.is_dir():
        return symbols
    for path in sorted(TEMPLATE_DIR.glob("*.png")):
        if not SYMBOL_NAME.fullmatch(path.stem):
            continue
        symbols.append({
            "id": f"gyromancy:{path.stem}",
            "name": path.stem,
            "template": path.stem,
        })
    return symbols


SYMBOLS = template_symbols()
VALID_LABELS = {entry["id"] for entry in SYMBOLS} | {"none", "skip"}


def resolve_input(value: str | None) -> Path:
    if value:
        path = Path(value).expanduser().resolve()
        if path.is_dir():
            return path
    for candidate in EXPORT_DIRS:
        if candidate.is_dir():
            return candidate.resolve()
    return EXPORT_DIRS[0].resolve()


def png_size(path: Path) -> tuple[int, int]:
    with path.open("rb") as stream:
        header = stream.read(24)
    if len(header) < 24 or header[:8] != PNG_SIGNATURE or header[12:16] != b"IHDR":
        raise ValueError(f"Not a supported PNG: {path.name}")
    return struct.unpack(">II", header[16:24])


def matrix_from_text(path: Path, width: int, height: int) -> list[list[int]]:
    rows = path.read_text(encoding="utf-8").splitlines()
    matrix = []
    for y in range(min(height, len(rows))):
        line = rows[y].strip()
        matrix.append([
            0 if x >= len(line) or line[x] == "0" else 1
            for x in range(width)
        ])
    while len(matrix) < height:
        matrix.append([0] * width)
    return matrix


def paeth(a: int, b: int, c: int) -> int:
    estimate = a + b - c
    pa = abs(estimate - a)
    pb = abs(estimate - b)
    pc = abs(estimate - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def decode_png(path: Path) -> list[list[int]]:
    data = path.read_bytes()
    if len(data) < 8 or data[:8] != PNG_SIGNATURE:
        raise ValueError(f"Not a PNG: {path.name}")
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    payload = bytearray()
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(
                ">IIBBBBB", body)
        elif kind == b"IDAT":
            payload.extend(body)
        elif kind == b"IEND":
            break
    if None in (width, height, bit_depth, color_type, interlace):
        raise ValueError(f"Missing PNG header: {path.name}")
    if bit_depth != 8 or interlace != 0 or color_type not in (0, 2, 6):
        raise ValueError(f"Unsupported PNG format: {path.name}")
    channels = {0: 1, 2: 3, 6: 4}[color_type]
    stride = width * channels
    raw = zlib.decompress(payload)
    matrix = []
    previous = bytearray(stride)
    offset = 0
    for _ in range(height):
        filter_type = raw[offset]
        offset += 1
        scan = bytearray(raw[offset:offset + stride])
        offset += stride
        for i in range(stride):
            left = scan[i - channels] if i >= channels else 0
            up = previous[i]
            up_left = previous[i - channels] if i >= channels else 0
            if filter_type == 1:
                scan[i] = (scan[i] + left) & 0xFF
            elif filter_type == 2:
                scan[i] = (scan[i] + up) & 0xFF
            elif filter_type == 3:
                scan[i] = (scan[i] + ((left + up) // 2)) & 0xFF
            elif filter_type == 4:
                scan[i] = (scan[i] + paeth(left, up, up_left)) & 0xFF
            elif filter_type != 0:
                raise ValueError(f"Unsupported PNG filter: {path.name}")
        previous = scan
        row = []
        for x in range(width):
            base = x * channels
            if color_type == 6:
                visible = scan[base + 3] != 0 and (
                    scan[base] + scan[base + 1] + scan[base + 2]) < 480
            elif color_type == 2:
                visible = min(scan[base:base + 3]) < 160
            else:
                visible = scan[base] < 160
            row.append(1 if visible else 0)
        matrix.append(row)
    return matrix


def read_matrix(path: Path, width: int, height: int) -> list[list[int]]:
    sidecar = path.with_suffix(".txt")
    if sidecar.is_file():
        return matrix_from_text(sidecar, width, height)
    return decode_png(path)


def matrix_text(matrix: list[list[int]]) -> str:
    return "".join("".join("1" if value else "0" for value in row) + "\n"
                   for row in matrix)


def load_labels(folder: Path) -> dict[str, str]:
    labels: dict[str, str] = {}
    path = folder / LABEL_FILE
    if not path.is_file():
        return labels
    for index, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if index == 0 or not line.strip():
            continue
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1] in VALID_LABELS:
            labels[parts[0]] = parts[1]
    return labels


def save_labels(folder: Path, labels: dict[str, str]) -> None:
    path = folder / LABEL_FILE
    lines = ["file\tlabel\n"]
    for filename in sorted(labels):
        lines.append(f"{filename}\t{labels[filename]}\n")
    fd, temporary = tempfile.mkstemp(prefix=".labels-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.writelines(lines)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def scan_items(folder: Path) -> list[dict[str, object]]:
    labels = load_labels(folder)
    items = []
    if not folder.is_dir():
        return items
    for path in sorted(folder.glob("*.png")):
        if not path.is_file():
            continue
        try:
            width, height = png_size(path)
        except (OSError, ValueError):
            continue
        try:
            matrix = read_matrix(path, width, height)
        except (OSError, ValueError):
            matrix = None
        items.append({
            "file": path.name,
            "width": width,
            "height": height,
            "pixels": sum(sum(row) for row in matrix) if matrix else None,
            "label": labels.get(path.name),
            "modified": datetime.fromtimestamp(
                path.stat().st_mtime, timezone.utc).isoformat(),
            "url": f"/api/image?file={path.name}",
        })
    return items


def build_dataset(folder: Path, output: Path) -> dict[str, object]:
    labels = load_labels(folder)
    if not folder.is_dir():
        raise ValueError(f"export folder does not exist: {folder}")
    captures_dir = output / "captures"
    captures_dir.mkdir(parents=True, exist_ok=True)
    captures_index = output / "captures.tsv"
    labels_index = output / "labels.tsv"
    existing: set[str] = set()
    if captures_index.is_file():
        for index, line in enumerate(
                captures_index.read_text(encoding="utf-8").splitlines()):
            if index and line:
                existing.add(line.split("\t", 1)[0])
    if not captures_index.is_file() or captures_index.stat().st_size == 0:
        captures_index.write_text(
            "id\tfile\tsession\tcreated\twidth\theight\tpixels\tsource\tstyle\n",
            encoding="utf-8",
        )
    if not labels_index.is_file() or labels_index.stat().st_size == 0:
        labels_index.write_text("id\tlabel\n", encoding="utf-8")

    added = 0
    skipped = 0
    unlabeled = 0
    total_files = len(list(folder.glob("*.png")))
    for path in sorted(folder.glob("*.png")):
        label = labels.get(path.name)
        if not label:
            unlabeled += 1
            skipped += 1
            continue
        if label == "skip":
            skipped += 1
            continue
        try:
            width, height = png_size(path)
            matrix = read_matrix(path, width, height)
        except (OSError, ValueError):
            skipped += 1
            continue
        capture_id = "debug-" + path.stem
        if capture_id not in existing:
            filename = f"{capture_id}.txt"
            (captures_dir / filename).write_text(
                matrix_text(matrix), encoding="utf-8")
            pixels = sum(sum(row) for row in matrix)
            created = datetime.fromtimestamp(
                path.stat().st_mtime, timezone.utc).isoformat()
            parts = path.stem.split("_")
            session = ("debug-" + parts[1][:8]
                       if len(parts) > 1 and len(parts[1]) >= 8
                       else "debug-export")
            with captures_index.open(
                    "a", encoding="utf-8", newline="\n") as stream:
                stream.write("\t".join([
                    capture_id, filename, session, created,
                    str(width), str(height), str(pixels),
                    "debug_export", "export",
                ]) + "\n")
            existing.add(capture_id)
            added += 1
        with labels_index.open(
                "a", encoding="utf-8", newline="\n") as stream:
            stream.write(f"{capture_id}\t{label}\n")
    return {
        "output": str(output),
        "added": added,
        "skipped": skipped,
        "unlabeled": unlabeled,
        "totalFiles": total_files,
    }


def find_item(folder: Path, filename: str) -> Path | None:
    if not SAFE_NAME.fullmatch(filename) or not filename.lower().endswith(".png"):
        return None
    path = (folder / filename).resolve()
    if path.parent != folder.resolve() or not path.is_file():
        return None
    return path


class LabelerHandler(BaseHTTPRequestHandler):
    server_version = "GyromancyTopoLabeler/1.0"

    def __init__(self, *args, input_dir: Path, output_dir: Path, **kwargs):
        self.input_dir = input_dir
        self.output_dir = output_dir
        super().__init__(*args, **kwargs)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: object) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        request = urlsplit(self.path)
        if request.path in ("/", "/topo-labeler.html"):
            self._send(200, HTML_FILE.read_bytes(), "text/html; charset=utf-8")
            return
        if request.path == "/api/items":
            items = scan_items(self.input_dir)
            self._send_json(200, {
                "input": str(self.input_dir),
                "output": str(self.output_dir),
                "items": items,
                "symbols": SYMBOLS,
                "labeled": sum(1 for item in items if item["label"]),
            })
            return
        if request.path == "/api/image":
            filename = parse_qs(request.query).get("file", [""])[0]
            path = find_item(self.input_dir, filename)
            if path is None:
                self._send_json(404, {"error": "Image not found"})
                return
            try:
                self._send(200, path.read_bytes(), "image/png")
            except OSError as error:
                self._send_json(500, {"error": str(error)})
            return
        if request.path == "/api/template":
            name = parse_qs(request.query).get("name", [""])[0]
            if not SYMBOL_NAME.fullmatch(name):
                self._send_json(400, {"error": "Invalid template name"})
                return
            path = TEMPLATE_DIR / f"{name}.png"
            if not path.is_file():
                self._send_json(404, {"error": "Template not found"})
                return
            self._send(200, path.read_bytes(), "image/png")
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 1_000_000:
                raise ValueError("Request body is empty or too large")
            payload = json.loads(self.rfile.read(length))
        except (ValueError, json.JSONDecodeError) as error:
            self._send_json(400, {"error": str(error)})
            return
        if path == "/api/label":
            filename = payload.get("file")
            label = payload.get("label", "")
            if not isinstance(filename, str) or find_item(self.input_dir, filename) is None:
                self._send_json(400, {"error": "Invalid export file"})
                return
            if label and label not in VALID_LABELS:
                self._send_json(400, {"error": "Invalid label"})
                return
            labels = load_labels(self.input_dir)
            if label:
                labels[filename] = label
            else:
                labels.pop(filename, None)
            save_labels(self.input_dir, labels)
            self._send_json(200, {"file": filename, "label": label or None})
            return
        if path == "/api/build":
            try:
                self._send_json(200, build_dataset(self.input_dir, self.output_dir))
            except (OSError, ValueError) as error:
                self._send_json(500, {"error": str(error)})
            return
        self._send_json(404, {"error": "Not found"})

    def log_message(self, format: str, *args: object) -> None:
        print(f"[{self.log_date_time_string()}] {format % args}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", help="raw glyph export folder")
    parser.add_argument("--output", default=str(DEFAULT_DATASET_DIR),
                        help="dataset output folder")
    parser.add_argument("--port", type=int, default=8767, help="localhost port")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    input_dir = resolve_input(args.input)
    output_dir = Path(args.output).expanduser().resolve()
    if not input_dir.is_dir():
        print(f"[TopoLabeler] Warning: export folder does not exist yet: {input_dir}")
        print("[TopoLabeler] Enable enableSymbolMatchDebugOutput in "
              "run/config/gyromancy-common.toml.")
    else:
        print(f"[TopoLabeler] Export folder: {input_dir}")
    print(f"[TopoLabeler] Dataset output: {output_dir}")

    def handler(*args, **kwargs):
        return LabelerHandler(*args, input_dir=input_dir, output_dir=output_dir,
                              **kwargs)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"[TopoLabeler] Open {url}")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
