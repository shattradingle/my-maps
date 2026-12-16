"""Regression tests for the privacy, concurrency, query and validation bug sweep."""

import json
import math
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from datetime import datetime
from zoneinfo import ZoneInfo

from my_maps import db, friends_db, friends_server, place_hours, place_intel, places


@pytest.fixture(autouse=True)
def _clean_limits():
    for limiter in (
        friends_server.JOIN_LIMITER,
        friends_server.TOKEN_LIMITER,
        friends_server.WRITE_LIMITER,
        friends_server.READ_LIMITER,
    ):
        limiter.clear()
    yield
    for limiter in (
        friends_server.JOIN_LIMITER,
        friends_server.TOKEN_LIMITER,
        friends_server.WRITE_LIMITER,
        friends_server.READ_LIMITER,
    ):
        limiter.clear()


@pytest.fixture()
def fcon(tmp_path):
    con = friends_db.connect(tmp_path / "friends.db")
    yield con
    con.close()


@pytest.fixture()
def flive(fcon):
    handler = type(
        "FriendsSweepHandler",
        (friends_server.Handler,),
        {"con": fcon, "lock": threading.Lock()},
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def _call(base, method, path, body=None, token=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Friend-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_ghost_timeline_and_place_privacy(flive, fcon):
    _, code = friends_db.create_room(fcon, "privacy-test", "PRIV-1111")
    s1, a = _call(flive, "POST", "/f/join", {"invite_code": code, "name": "Alice"})
    s2, b = _call(flive, "POST", "/f/join", {"invite_code": code, "name": "Bob"})
    assert s1 == 200 and s2 == 200
    tok_a, id_a = a["member_token"], a["member_id"]
    tok_b = b["member_token"]

    # Create a geofence and ping Alice inside it
    s, gf = _call(
        flive,
        "POST",
        "/f/geofences",
        {"name": "Spot", "lat": 51.5074, "lon": -0.1278, "radius_m": 200},
        token=tok_a,
    )
    assert s == 200
    s, _ = _call(flive, "POST", "/f/ping", {"lat": 51.5074, "lon": -0.1278}, token=tok_a)
    assert s == 200

    # Non-creator cannot delete Alice's geofence
    gf_id = gf["geofence"]["id"]
    s, _ = _call(flive, "DELETE", f"/f/geofences/{gf_id}", token=tok_b)
    assert s == 404

    # Alice turns ghost mode on
    s, _ = _call(flive, "POST", "/f/profile", {"ghost_mode": True}, token=tok_a)
    assert s == 200

    # Bob cannot read Alice's timeline, checkins, or place_events
    s, tl = _call(flive, "GET", f"/f/timeline?member_id={id_a}&date=2026-12-14", token=tok_b)
    assert s == 200
    assert tl["stops"] == [] and tl["legs"] == []

    # Alice can still read her own timeline
    s, own_tl = _call(flive, "GET", f"/f/timeline?member_id={id_a}&date=2026-12-14", token=tok_a)
    assert s == 200

    # Bob's state and geofences do not expose ghosted Alice in checkins or place_events
    s, state_b = _call(flive, "GET", "/f/state", token=tok_b)
    assert s == 200
    assert all(c["member_id"] != id_a for c in state_b.get("checkins", []))
    assert all(ev["member_id"] != id_a for ev in state_b.get("place_events", []))

    s, gfs_b = _call(flive, "GET", "/f/geofences", token=tok_b)
    assert s == 200
    assert all(c["member_id"] != id_a for c in gfs_b.get("checkins", []))


def test_departures_radius_and_nan_validation(flive, fcon):
    _, code = friends_db.create_room(fcon, "rad-test", "RADI-2222")
    s, a = _call(flive, "POST", "/f/join", {"invite_code": code, "name": "Z"})
    assert s == 200
    tok = a["member_token"]
    s, body = _call(flive, "GET", "/f/departures?lat=51.5&lon=-0.1&radius=abc", token=tok)
    assert s == 400
    assert "radius" in body.get("error", "")

    s, _ = _call(flive, "GET", "/f/search?q=coffee&lat=nan&lon=-0.1", token=tok)
    assert s == 400

    s, _ = _call(flive, "GET", "/f/places?bbox=nan,-0.1,51.6,0.1", token=tok)
    assert s == 400


def test_db_rejects_nan_and_bool_pushed_rows(tmp_path):
    con = db.connect(tmp_path / "personal.db")
    try:
        with pytest.raises(ValueError):
            db.upsert_pushed_spot(con, {"id": "s1", "lat": float("nan"), "lon": -0.1})
        with pytest.raises(ValueError):
            db.upsert_pushed_spot(con, {"id": "s2", "lat": True, "lon": -0.1})
        with pytest.raises(ValueError):
            db.upsert_pushed_walk(con, {"id": "w1", "distance_m": float("inf")})
        with pytest.raises(ValueError):
            db.upsert_pushed_walk(con, {"id": "w2", "distance_m": True})
    finally:
        con.close()


def test_distance_m_antipodal_and_empty_kinds(tmp_path):
    # Antipodal points must not raise ValueError in asin/sqrt
    d = places.distance_m(0.0, 0.0, 0.0, 180.0)
    assert math.isfinite(d) and d > 20_000_000
    # Empty kinds returns [] without needing an open DB
    assert places.nearest_by_kind((), (51.5, -0.1), 10, db=tmp_path / "missing.db") == []


def test_place_hours_open_closed_and_overnight():
    tz = ZoneInfo("Europe/London")
    # Monday 12:30 inside Mo-Fr 09:00-18:00 -> open
    r1 = place_hours.evaluate_hours("Mo-Fr 09:00-18:00; Sa 10:00-16:00; Su off", datetime(2026, 12, 14, 12, 30, tzinfo=tz))
    assert r1["open_now"] is True
    assert "18:00" in r1["status_label"]
    # Sunday -> closed
    r2 = place_hours.evaluate_hours("Mo-Fr 09:00-18:00; Su off", datetime(2026, 12, 13, 12, 30, tzinfo=tz))
    assert r2["open_now"] is False
    # 24/7
    r3 = place_hours.evaluate_hours("24/7", datetime(2026, 12, 14, 3, 0, tzinfo=tz))
    assert r3["open_now"] is True
    # Overnight bar: Fri 18:00-02:00 checked Sat 01:00 -> still open
    r4 = place_hours.evaluate_hours("Fr 18:00-02:00", datetime(2026, 12, 12, 1, 0, tzinfo=tz))
    assert r4["open_now"] is True


def test_place_intel_ssrf_and_reviews(flive, fcon, tmp_path):
    assert place_intel._is_public_url("http://127.0.0.1/admin") is False
    assert place_intel._is_public_url("http://169.254.169.254/latest/meta-data") is False
    assert place_intel._is_public_url("file:///etc/passwd") is False

    # Offline cached detail shape
    d = place_intel.place_detail(51.5152, -0.1419, "Oxford Circus", db_path=tmp_path / "intel.db", skip_network=True)
    assert "gsv_url" in d and "51.515200,-0.141900" in d["gsv_url"]

    # Room place reviews roundtrip over HTTP
    _, code = friends_db.create_room(fcon, "rev-room", "REVS-3333")
    s, a = _call(flive, "POST", "/f/join", {"invite_code": code, "name": "Alex"})
    assert s == 200
    tok = a["member_token"]
    s, rev = _call(
        flive,
        "POST",
        "/f/place-review",
        {"lat": 51.5130, "lon": -0.1398, "name": "Dishoom", "rating": 5, "text": "black daal unreal", "tags": ["banger"]},
        token=tok,
    )
    assert s == 200
    assert rev["rating_avg"] == 5.0 and rev["rating_count"] == 1
    assert rev["reviews"][0]["text"] == "black daal unreal"

    # Reject invalid rating
    s, _ = _call(
        flive,
        "POST",
        "/f/place-review",
        {"lat": 51.5130, "lon": -0.1398, "name": "Dishoom", "rating": 9, "text": "nope"},
        token=tok,
    )
    assert s == 400
