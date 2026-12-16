"""Static cartography and the basemap archive for the friends port."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

from . import config, pack, tiles

__all__ = ["GLYPH_PREFIX", "h_app_asset", "h_glyph", "h_pack", "h_style"]

GLYPH_PREFIX = "/f/glyphs/"
WEB_DIR = Path(
    os.environ.get("MYMAPS_WEB") or Path(__file__).resolve().parent.parent / "web"
)
FRIENDS_WEB_DIR = Path(__file__).resolve().parent.parent / "web_friends"
IPA_PATH = Path(
    os.environ.get("MYMAPS_IPA") or config.HOME / "Maps.ipa"
)
GLYPHS_ROOT = WEB_DIR / "vendor" / "glyphs"
GLYPH_RANGE = re.compile(r"^\d+-\d+\.pbf$")
GLYPH_FONT = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")

_APP_ASSETS: dict[str, tuple[Path, str, str]] = {
    "/": (FRIENDS_WEB_DIR / "index.html", "text/html; charset=utf-8", "no-cache"),
    "/manifest.webmanifest": (
        FRIENDS_WEB_DIR / "manifest.webmanifest",
        "application/manifest+json",
        "no-cache",
    ),
    "/f/app/app.css": (FRIENDS_WEB_DIR / "app.css", "text/css; charset=utf-8", "no-cache"),
    "/f/app/app.js": (
        FRIENDS_WEB_DIR / "app.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/f/app/place_sheet.js": (
        FRIENDS_WEB_DIR / "place_sheet.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/f/app/icon.png": (
        FRIENDS_WEB_DIR / "icon.png",
        "image/png",
        "public, max-age=86400",
    ),
    "/f/app/maplibre-gl.js": (
        WEB_DIR / "vendor" / "maplibre-gl.js",
        "application/javascript; charset=utf-8",
        "public, max-age=604800",
    ),
    "/f/app/maplibre-gl.css": (
        WEB_DIR / "vendor" / "maplibre-gl.css",
        "text/css; charset=utf-8",
        "public, max-age=604800",
    ),
    "/f/app/Maps.ipa": (
        IPA_PATH,
        "application/octet-stream",
        "no-cache",
    ),
}


def _style_doc() -> dict:
    """The shared dark style, pointed at this server's proxies, not the root."""
    path = WEB_DIR / "style.json"
    try:
        style = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise LookupError("style.json is missing or unreadable") from exc
    if not isinstance(style, dict):
        raise LookupError("style.json is not a JSON object")
    basemap = (style.get("sources") or {}).get("basemap")
    if isinstance(basemap, dict):
        basemap["tiles"] = ["/f/tiles/{z}/{x}/{y}.mvt"]
    style["glyphs"] = "/f/glyphs/{fontstack}/{range}.pbf"
    return style


def h_style(handler, _member=None, _body=None, _query=None):
    """Static cartography: no room data, so a map can boot before any join."""
    return handler._send(
        200,
        json.dumps(_style_doc()).encode(),
        "application/json",
        {"Cache-Control": "no-cache"},
    )


def h_glyph(handler, _member=None, _body=None, _query=None):
    raw = urlparse(handler.path).path[len(GLYPH_PREFIX) :]
    parts = raw.split("/")
    if len(parts) != 2:
        return handler._error(404, "glyphs are /f/glyphs/{fontstack}/{range}.pbf")
    font, range_file = parts
    if not GLYPH_FONT.match(font) or not GLYPH_RANGE.match(range_file):
        return handler._error(404, "no such glyph range")
    root = GLYPHS_ROOT.resolve()
    target = (root / font / range_file).resolve()
    # the URL is attacker-controlled: never let it climb out of the glyph tree
    if not target.is_relative_to(root) or not target.is_file():
        return handler._error(404, "no such glyph range")
    return handler._send(
        200,
        target.read_bytes(),
        "application/x-protobuf",
        {"Cache-Control": "public, max-age=604800"},
    )


def h_app_asset(handler, route: str) -> bool:
    """Serve strictly whitelisted mobile PWA assets for the friends port."""
    spec = _APP_ASSETS.get(route)
    if spec is None:
        return False
    path, ctype, cache = spec
    if not path.is_file():
        handler._error(404, "missing app asset")
        return True
    extra = {"Cache-Control": cache}
    if route == "/f/app/Maps.ipa":
        extra["Content-Disposition"] = 'attachment; filename="Maps.ipa"'
    handler._send(200, path.read_bytes(), ctype, extra)
    return True


def h_pack(handler, _member, _body, _query):
    return pack.send(handler, tiles.path())
