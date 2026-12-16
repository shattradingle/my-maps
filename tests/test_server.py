"""HTTP server tests over a real socket with fictional data."""
from __future__ import annotations

import io
import json
import urllib.error

import pytest
from PIL import Image

from tests.conftest import get


def test_state_pins_spots_and_walks(live):
    base, _ = live
    status, _, body = get(f"{base}/api/state")
    assert status == 200
    state = json.loads(body)
    assert state["town"].startswith("Alderwick")
    assert state["counts"]["pins"] == 4
    assert state["counts"]["walk_points"] == 60

    pins_body = json.loads(get(f"{base}/api/pins")[2])
    assert len(pins_body["pins"]) == 4
    sure = json.loads(get(f"{base}/api/pins?sure=1")[2])
    assert len(sure["pins"]) == 3
    recent = json.loads(get(f"{base}/api/pins?days=30")[2])
    assert {p["id"] for p in recent["pins"]} == {"p1", "p2", "p3"}

    spots = json.loads(get(f"{base}/api/spots")[2])["spots"]
    assert len(spots) == 2
    walks = json.loads(get(f"{base}/api/walks")[2])["points"]
    assert len(walks) == 60


def test_fog_png_endpoint(live):
    base, _ = live
    status, headers, body = get(f"{base}/api/fog.png")
    assert status == 200
    assert headers["Content-Type"] == "image/png"
    img = Image.open(io.BytesIO(body)).convert("RGBA")
    assert img.size == (512, 512)
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{base}/api/fog.png?bbox=1,2,3")
    assert err.value.code == 400


def test_add_and_delete_spot(live):
    base, _ = live
    payload = json.dumps({"lat": 0.044, "lon": 0.046, "name": "Fiction Pier", "note": "demo"}).encode()
    status, _, body = get(f"{base}/api/spots", "POST", payload,
                          {"Content-Type": "application/json"})
    assert status == 201
    made = json.loads(body)["spot"]
    assert made["name"] == "Fiction Pier"
    spots = json.loads(get(f"{base}/api/spots")[2])["spots"]
    assert any(s["name"] == "Fiction Pier" for s in spots)

    status, _, _ = get(f"{base}/api/spots/{made['id']}", "DELETE")
    assert status == 200
    spots = json.loads(get(f"{base}/api/spots")[2])["spots"]
    assert all(s["name"] != "Fiction Pier" for s in spots)


def test_bad_coordinates_and_unknown_routes(live):
    base, _ = live
    for payload in ({"lat": "x", "lon": 0.04}, {"lat": 91, "lon": 0.04},
                    {"lat": True, "lon": 0.04}):
        raw = json.dumps(payload).encode()
        with pytest.raises(urllib.error.HTTPError) as err:
            get(f"{base}/api/spots", "POST", raw, {"Content-Type": "application/json"})
        assert err.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{base}/api/nope")
    assert err.value.code == 404
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{base}/api/spots/not-a-number", "DELETE")
    assert err.value.code == 400


def test_static_ui_and_path_traversal(live):
    base, _ = live
    status, headers, body = get(f"{base}/")
    assert status == 200
    assert "Alderwick" in body.decode()
    assert "text/html" in headers["Content-Type"]
    status, js_headers, js_body = get(f"{base}/app.js")
    assert status == 200
    assert "javascript" in js_headers["Content-Type"]
    js = js_body.decode()
    assert "/api/fog.png" in js and "maplibre" not in js.lower()
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{base}/../../etc/passwd")
    assert err.value.code == 404


def test_server_does_not_read_real_basemap_paths(live):
    base, _ = live
    state = json.loads(get(f"{base}/api/state")[2])
    assert all(0.0 <= v <= 0.2 for v in state["bbox"])


@pytest.mark.parametrize("path", ["/api/pins?days=nan", "/api/pins?days=abc"])
def test_invalid_days_returns_bad_request(live, path):
    with pytest.raises(urllib.error.HTTPError) as err:
        get(live[0] + path)
    assert err.value.code == 400


@pytest.mark.parametrize("length", ["bad", "-1"])
def test_invalid_content_length(live, length):
    import http.client
    from urllib.parse import urlsplit

    conn = http.client.HTTPConnection(urlsplit(live[0]).netloc, timeout=2)
    try:
        conn.request("POST", "/api/spots", headers={"Content-Length": length})
        assert conn.getresponse().status == 400
    finally:
        conn.close()


def test_cross_origin_write_denied(live):
    base, _ = live
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{base}/api/spots", "POST", b'{"lat":0,"lon":0}', {"Origin": "https://example.org"})
    assert err.value.code == 403


def test_oversized_numeric_coordinate(live):
    base, _ = live
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{base}/api/spots", "POST", json.dumps({"lat": 10**400, "lon": 0}).encode())
    assert err.value.code == 400
