"""Fog of war: a transparent PNG over the map wherever I have not walked.

A raster is the honest way to do this — a vector polygon with thousands of holes
would either kill the phone or lie. One image per viewport, generated on the PC
from the local walk points, cached by viewport.
"""

from __future__ import annotations

import io
import math
import sqlite3

from . import db

try:
    from PIL import Image, ImageDraw, ImageFilter
except ImportError:  # the app still runs, the fog layer just says why it cannot
    Image = None

#: how far from a point still counts as "walked"
DEFAULT_RADIUS_M = 220.0
CACHE_MAX = 24


def available() -> bool:
    return Image is not None


def _mercator(lat: float) -> float:
    """Normalised Web Mercator Y (0 at the north pole, 1 at the south)."""
    lat = max(-85.05112878, min(85.05112878, lat))
    rad = math.radians(lat)
    return (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0


def _xy(lat: float, lon: float, bbox: tuple[float, float, float, float],
        w: int, h: int) -> tuple[float, float]:
    """Pixel inside the image for a coordinate.

    The demo canvas lays the fog image out in Web Mercator, so latitude must be
    projected the same way. A straight linear stretch put every hole slightly
    north of the street it belongs to.
    """
    west, south, east, north = bbox
    x = (lon - west) / max(1e-9, east - west) * w
    top, bottom = _mercator(north), _mercator(south)
    y = (_mercator(lat) - top) / max(1e-9, bottom - top) * h
    return x, y


def png(points: list[dict], bbox: tuple[float, float, float, float],
        w: int = 1024, h: int = 1024, radius_m: float = DEFAULT_RADIUS_M) -> bytes:
    """Dark everywhere, clear where I have been, blurred at the edge."""
    if Image is None:
        raise RuntimeError("pillow not installed")
    west, south, east, north = bbox
    # metres per pixel, so the hole size does not change with the viewport
    mid_lat = (south + north) / 2
    width_m = max(1.0, (east - west) * 111_320.0 * math.cos(math.radians(mid_lat)))
    px_per_m = w / width_m
    r_px = max(4.0, radius_m * px_per_m)

    holes = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(holes)
    for p in points:
        x, y = _xy(p["lat"], p["lon"], bbox, w, h)
        if -r_px < x < w + r_px and -r_px < y < h + r_px:
            draw.ellipse([x - r_px, y - r_px, x + r_px, y + r_px], fill=255)
    holes = holes.filter(ImageFilter.GaussianBlur(r_px * 0.45))

    fog = Image.new("RGBA", (w, h), (4, 6, 9, 255))
    fog.putalpha(holes.point(lambda v: int(255 - v * 0.86)))
    buf = io.BytesIO()
    fog.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def walk_points(con: sqlite3.Connection, limit: int = 200_000) -> list[dict]:
    return [{"lat": p["lat"], "lon": p["lon"]} for p in db.walk_points(con, limit)]
