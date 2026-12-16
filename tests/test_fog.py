"""Fog-of-war PNG tests (offline, fictional coordinates)."""
from __future__ import annotations

import io

from PIL import Image

from my_maps import fog

BBOX = (0.0, 0.0, 0.1, 0.1)


def test_fog_png_is_rgba_and_opaque_without_walks() -> None:
    data = fog.png([], BBOX, w=64, h=64, radius_m=100)
    img = Image.open(io.BytesIO(data)).convert("RGBA")
    assert img.size == (64, 64)
    assert img.getchannel("A").getextrema() == (255, 255)


def test_fog_opens_hole_around_walked_point() -> None:
    data = fog.png([{"lat": 0.05, "lon": 0.05}], BBOX, w=64, h=64, radius_m=800)
    img = Image.open(io.BytesIO(data)).convert("RGBA")
    center = img.getpixel((32, 32))[3]
    corner = img.getpixel((0, 0))[3]
    assert center < corner
    assert center < 200


def test_fog_ignores_out_of_bounds_points_safely() -> None:
    data = fog.png([{"lat": -50, "lon": -100}], BBOX, w=32, h=32, radius_m=100)
    img = Image.open(io.BytesIO(data)).convert("RGBA")
    assert img.getpixel((0, 0))[3] == 255


def test_fog_walk_points_reader_uses_local_store(seeded) -> None:
    from my_maps import db

    con = db.connect()
    points = fog.walk_points(con)
    con.close()
    assert len(points) == 60
    assert all(0.0 <= p["lat"] <= 0.2 and 0.0 <= p["lon"] <= 0.2 for p in points)
