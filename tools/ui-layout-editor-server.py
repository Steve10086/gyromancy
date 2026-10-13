#!/usr/bin/env python3
"""Serve the Gyromancy layout editor with a localhost-only project file API."""

from __future__ import annotations

import argparse
from functools import lru_cache
import json
import os
import re
import tempfile
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAYOUT_DIR = PROJECT_ROOT / "src/main/resources/assets/gyromancy/ui/layouts"
RESOURCE_ASSET_DIR = PROJECT_ROOT / "src/main/resources/assets"
EDITOR_FILE = Path(__file__).resolve().with_name("ui-layout-editor.html")
LAYOUT_ID = re.compile(r"^[A-Za-z0-9_-]+$")
RESOURCE_LOCATION = re.compile(r"^(?P<namespace>[a-z0-9_.-]+):(?P<path>[a-z0-9_./-]+)$")
LANGUAGE_ID = re.compile(r"^[a-z0-9_]+$")


def gradle_cache_root() -> Path:
    configured = os.environ.get("GRADLE_USER_HOME")
    return Path(configured) if configured else Path.home() / ".gradle"


def minecraft_version() -> str:
    properties = PROJECT_ROOT / "gradle.properties"
    for line in properties.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() == "minecraft_version":
            return value.strip()
    raise FileNotFoundError("minecraft_version is missing from gradle.properties")


def client_jar_path() -> Path:
    version = minecraft_version()
    return gradle_cache_root() / "caches/neoformruntime/artifacts" / f"minecraft_{version}_client.jar"


@lru_cache(maxsize=128)
def read_game_asset(asset_path: str) -> bytes:
    """Read a single bundled vanilla asset from the project's Minecraft cache."""
    jar_path = client_jar_path()
    jar_entry = f"assets/minecraft/{asset_path}"
    if jar_path.is_file():
        try:
            with zipfile.ZipFile(jar_path) as jar:
                return jar.read(jar_entry)
        except KeyError:
            pass

    index_path = gradle_cache_root() / "caches/minecraft/assets/indexes/asset-index.json"
    if index_path.is_file():
        index = json.loads(index_path.read_text(encoding="utf-8"))
        entry = index.get("objects", {}).get(f"minecraft/{asset_path}")
        if entry:
            digest = entry["hash"]
            object_path = (gradle_cache_root() / "caches/minecraft/assets/objects"
                           / digest[:2] / digest)
            return object_path.read_bytes()
    raise FileNotFoundError(f"Minecraft asset is not available: {asset_path}")


def read_mod_language(locale: str) -> dict[str, str]:
    path = RESOURCE_ASSET_DIR / "gyromancy" / "lang" / f"{locale}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def read_game_language(locale: str) -> dict[str, str]:
    try:
        data = json.loads(read_game_asset(f"lang/{locale}.json"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}


def load_translations(locale: str) -> dict[str, str]:
    if not LANGUAGE_ID.fullmatch(locale):
        raise ValueError("Invalid language id")
    translations = read_game_language("en_us")
    if locale != "en_us":
        translations.update(read_game_language(locale))
    translations.update(read_mod_language("en_us"))
    if locale != "en_us":
        translations.update(read_mod_language(locale))
    return translations


def texture_asset_path(location: str) -> tuple[str, str]:
    match = RESOURCE_LOCATION.fullmatch(location)
    if not match:
        raise ValueError("Texture must use namespace:path format")
    namespace, resource_path = match.group("namespace", "path")
    if any(part in ("", ".", "..") for part in resource_path.split("/")):
        raise ValueError("Invalid texture path")
    if resource_path.startswith("textures/"):
        asset_path = resource_path
    else:
        asset_path = f"textures/gui/sprites/{resource_path}.png"
    if not asset_path.endswith(".png"):
        raise ValueError("Only PNG textures can be previewed")
    return namespace, asset_path


def read_texture(location: str) -> bytes:
    namespace, asset_path = texture_asset_path(location)
    if namespace == "minecraft":
        return read_game_asset(asset_path)
    if namespace != "gyromancy":
        raise FileNotFoundError(f"Preview resource namespace is unavailable: {namespace}")
    root = (RESOURCE_ASSET_DIR / namespace).resolve()
    path = (root / asset_path).resolve()
    if path.suffix.lower() != ".png" or not path.is_relative_to(root):
        raise ValueError("Texture path is outside the mod's asset directory")
    return path.read_bytes()


def read_layouts() -> list[dict[str, object]]:
    layouts: list[dict[str, object]] = []
    resource_root = LAYOUT_DIR.resolve()
    for path in sorted(LAYOUT_DIR.glob("*.json")):
        if path.is_symlink() or path.resolve().parent != resource_root:
            continue
        try:
            layout = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(layout, dict):
                raise ValueError("root must be a JSON object")
            layouts.append({"id": path.stem, "file": path.name, "layout": layout})
        except (OSError, json.JSONDecodeError, ValueError) as error:
            layouts.append({"id": path.stem, "file": path.name, "error": str(error)})
    return layouts


def validate_for_save(layout: object, expected_id: str) -> dict[str, object]:
    if not isinstance(layout, dict):
        raise ValueError("Layout must be a JSON object.")
    if layout.get("id") != expected_id:
        raise ValueError(f"Layout id must remain '{expected_id}'.")
    if not isinstance(layout.get("elements"), list):
        raise ValueError("Layout must contain an elements array.")
    ids: set[str] = set()
    for element in layout["elements"]:
        if not isinstance(element, dict):
            raise ValueError("Every element must be a JSON object.")
        element_id = element.get("id")
        if not isinstance(element_id, str) or not element_id:
            raise ValueError("Every element must have a non-empty id.")
        if element_id in ids:
            raise ValueError(f"Duplicate element id: {element_id}")
        ids.add(element_id)
    return layout


class LayoutEditorHandler(BaseHTTPRequestHandler):
    server_version = "GyromancyLayoutEditor/1.0"

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        request = urlsplit(self.path)
        path = request.path
        if path in ("/", "/ui-layout-editor.html"):
            try:
                self._send(200, EDITOR_FILE.read_bytes(), "text/html; charset=utf-8")
            except OSError as error:
                self._send_json(500, {"error": str(error)})
            return
        if path == "/api/layouts":
            self._send_json(200, {"layouts": read_layouts()})
            return
        if path == "/api/translations":
            locale = parse_qs(request.query).get("locale", ["en_us"])[0]
            try:
                self._send_json(200, {"locale": locale, "translations": load_translations(locale)})
            except (ValueError, OSError, zipfile.BadZipFile) as error:
                self._send_json(404, {"error": str(error)})
            return
        if path == "/api/texture":
            location = parse_qs(request.query).get("location", [""])[0]
            try:
                self._send(200, read_texture(location), "image/png")
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
            except (OSError, zipfile.BadZipFile) as error:
                self._send_json(404, {"error": str(error)})
            return
        self._send_json(404, {"error": "Not found"})

    def do_PUT(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        path = urlsplit(self.path).path
        prefix = "/api/layouts/"
        if not path.startswith(prefix):
            self._send_json(404, {"error": "Not found"})
            return
        layout_id = unquote(path[len(prefix):])
        if not LAYOUT_ID.fullmatch(layout_id):
            self._send_json(400, {"error": "Invalid layout id"})
            return
        target = LAYOUT_DIR / f"{layout_id}.json"
        if not target.is_file() or target.resolve().parent != LAYOUT_DIR.resolve():
            self._send_json(404, {"error": "Layout file does not exist in the project resource directory"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2_000_000:
                raise ValueError("Request body is empty or too large.")
            layout = validate_for_save(json.loads(self.rfile.read(length)), layout_id)
            data = (json.dumps(layout, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            fd, temporary_name = tempfile.mkstemp(prefix=f".{layout_id}.", suffix=".tmp", dir=LAYOUT_DIR)
            try:
                with os.fdopen(fd, "wb") as temporary:
                    temporary.write(data)
                    temporary.flush()
                    os.fsync(temporary.fileno())
                os.replace(temporary_name, target)
            finally:
                if os.path.exists(temporary_name):
                    os.unlink(temporary_name)
            self._send_json(200, {"saved": layout_id, "file": target.name})
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as error:
            self._send_json(400, {"error": str(error)})
        except OSError as error:
            self._send_json(500, {"error": str(error)})

    def log_message(self, format: str, *args: object) -> None:
        print(f"[{self.log_date_time_string()}] {format % args}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="localhost port (default: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="print the URL without opening a browser")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if not LAYOUT_DIR.is_dir():
        parser.error(f"layout resource directory does not exist: {LAYOUT_DIR}")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), LayoutEditorHandler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Gyromancy layout editor: {url}")
    print(f"Indexed resource directory: {LAYOUT_DIR}")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping layout editor server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
