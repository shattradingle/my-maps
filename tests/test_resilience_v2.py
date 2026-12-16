"""Failure modes, not happy paths: dead readers, bad input, resumed downloads."""

import json
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from my_maps import db, pack, places, server, tiles


def get(url, **kw):
    """urlopen refuses headers=, so lift them onto a Request first."""
    headers = kw.pop("headers", None)
    if headers:
        url = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(url, timeout=10, **kw)


def get_json(url):
    return json.loads(get(url).read())


def post(url, body, headers=None):
    return urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", **(headers or {})},
    )


def status_of(url, **kw):
    try:
        return get(url, **kw).status
    except urllib.error.HTTPError as err:
        return err.code


def body_of(url, **kw):
    try:
        return get(url, **kw).read()
    except urllib.error.HTTPError as err:
        return err.read()


def test_v2_tiles_serves_valid_mvt_and_rejects_bad_paths(live, monkeypatch, tmp_path):
    archive = tmp_path / "test.pmtiles"
    archive.touch()
    monkeypatch.setattr(tiles, "path", lambda: archive)
    seen = []
    tok = server.token()

    def fake_proxy(handler, zxy):
        seen.append(zxy)
        handler._send(200, b"\x1aMVT", "application/x-protobuf")
        return True

    monkeypatch.setattr(tiles, "proxy", fake_proxy)
    for base in ("/tiles", "/v2/tiles"):
        resp = get(f"{live}{base}/14/8188/5442.mvt?k={tok}")
        assert resp.status == 200
        assert resp.read() == b"\x1aMVT"
    assert seen == ["14/8188/5442.mvt", "14/8188/5442.mvt"]

    for bad in ("/v2/tiles/14/abc/1.mvt", "/v2/tiles/1/2.mvt",
                "/v2/tiles/a/b/c.mvt", "/tiles/1/2/3/4.mvt"):
        assert status_of(f"{live}{bad}?k={tok}") == 404


def test_tiles_down_retries_once_then_answers_503_json(live, monkeypatch, tmp_path):
    archive = tmp_path / "test.pmtiles"
    archive.touch()
    monkeypatch.setattr(tiles, "path", lambda: archive)
    calls = []
    monkeypatch.setattr(tiles, "proxy", lambda handler, zxy: calls.append(zxy) or False)
    monkeypatch.setattr(tiles, "ensure_running", lambda: "failed to start")
    tok = server.token()
    try:
        get(f"{live}/v2/tiles/0/0/0.mvt?k={tok}")
        raise AssertionError("expected 503")
    except urllib.error.HTTPError as err:
        assert err.code == 503
        payload = json.loads(err.read())
    assert payload == {
        "ok": False, "error": "tile reader not up",
        "error_code": "TILES_DOWN", "retryable": True,
    }
    assert len(calls) == 2  # first try, then one retry after ensure_running


def test_backend_resilience_fog_lock_health_bearer_and_router_503(
    live, monkeypatch, tmp_path,
):
    tok = server.token()
    req = urllib.request.Request(
        f"{live}/v2/health", headers={"Authorization": f"Bearer {tok}"}
    )
    health = json.loads(get(req).read())
    assert set(health) == {
        "ok", "tiles_ready", "router_ready", "db_ok", "pack_exists",
        "pack_bytes", "pack_etag", "server_time", "apk_available",
        "apk_version_code", "apk_version_name", "apk_bytes", "apk_sha256",
        "apk_etag", "apk_notes",
    }

    public = get_json(f"{live}/healthz")
    assert public["ok"] is True and "tiles" in public and "router" in public
    assert isinstance(server._FOG_LOCK, type(threading.Lock()))

    renders = []
    monkeypatch.setattr(server.fog, "available", lambda: True)
    monkeypatch.setattr(
        server.fog, "png", lambda pts, bbox, w, h: renders.append(1) or b"PNG"
    )
    # b"PNG" is not a real png: it must not outlive this test in the cache
    server.clear_fog()
    try:
        url = f"{live}/api/fog.png?k={tok}&bbox=-0.2,51.5,0.0,51.6&size=128"
        with ThreadPoolExecutor(max_workers=6) as pool:
            assert list(pool.map(lambda _: status_of(url), range(6))) == [200] * 6
        assert len(server.FOG_CACHE) == 1
        assert renders
    finally:
        server.clear_fog()

    monkeypatch.setattr(
        places, "route",
        lambda a, b, mode: {"ok": False, "error": "down",
                            "error_code": "ROUTER_DOWN", "retryable": True},
    )
    url = f"{live}/v2/route?k={tok}&from_lat=51.5&from_lon=-0.1&to_lat=51.6&to_lon=-0.1"
    assert status_of(url) == 503
    assert json.loads(body_of(url))["error_code"] == "ROUTER_DOWN"


def test_pack_range_resume_etag_and_416(live, monkeypatch, tmp_path):
    archive = tmp_path / "london15.pmtiles"
    archive.write_bytes(b"0123456789")
    monkeypatch.setattr("my_maps.config.TILES_DIR", tmp_path)
    tok = server.token()
    tag = pack.etag(archive)
    assert tag and tag.startswith('"')

    req = urllib.request.Request(
        f"{live}/v2/pack?k={tok}", headers={"Range": "bytes=4-"}
    )
    resp = get(req)
    assert resp.status == 206
    assert resp.headers["Content-Range"] == "bytes 4-9/10"
    assert resp.headers["ETag"] == tag
    assert resp.read() == b"456789"

    req = urllib.request.Request(
        f"{live}/v2/pack?k={tok}", headers={"Range": "bytes=99-"}
    )
    try:
        get(req)
        raise AssertionError("expected 416")
    except urllib.error.HTTPError as err:
        assert err.code == 416
        assert err.headers["Content-Range"] == "bytes */10"

    req = urllib.request.Request(
        f"{live}/v2/pack?k={tok}", headers={"If-None-Match": tag}
    )
    assert status_of(req) == 304


def test_input_validation_malformed_json_bad_coords_bad_query_params_and_shot_traversal(
    live, monkeypatch, tmp_path,
):
    tok = server.token()
    try:
        get(post(f"{live}/api/spots?k={tok}", b"{not json"))
        raise AssertionError("expected 400")
    except urllib.error.HTTPError as err:
        assert err.code == 400
        assert "malformed json body" in json.loads(err.read())["error"]

    bad_point = json.dumps({"lat": 999, "lon": 999}).encode()
    try:
        get(post(f"{live}/api/spots?k={tok}", bad_point))
        raise AssertionError("expected 400")
    except urllib.error.HTTPError as err:
        assert err.code == 400

    assert status_of(f"{live}/api/pins?k={tok}&days=abc") == 400
    assert status_of(f"{live}/api/fog.png?k={tok}&bbox=-0.2,51.5,0,51.6&size=abc") == 400

    sink = tmp_path / "shots"
    sink.mkdir()
    monkeypatch.setenv("MYMAPS_TEST_SINK", str(sink))
    evil = post(
        f"{live}/api/test/screenshot?k={tok}", b"\x89PNG",
        {"X-Shot-Name": "../../escape"},
    )
    assert status_of(evil) == 400
    assert not (tmp_path / "escape.png").exists()

    good = post(
        f"{live}/api/test/screenshot?k={tok}", b"\x89PNG", {"X-Shot-Name": "shot-1"}
    )
    assert status_of(good) == 200
    assert (sink / "shot-1.png").read_bytes() == b"\x89PNG"


def test_db_wal_mode_and_state_count_fast_path(live, monkeypatch):
    con = db.connect()
    mode = con.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"
    assert con.execute("PRAGMA busy_timeout").fetchone()[0] == 10000

    db.add_walk_point(con, 51.5, -0.1, "2026-12-01T10:00:00Z")
    db.upsert_pushed_walk(con, {
        "id": "w1", "day": "2026-12-02",
        "points": [[51.6, -0.1], [51.7, -0.2]], "distance_m": 10.0,
    })
    con.commit()
    assert db.walk_point_count(con) == 3
    con.close()

    def explode(*args, **kwargs):
        raise AssertionError("state must not materialise walk points")

    monkeypatch.setattr(db, "walk_points", explode)
    state = get_json(f"{live}/api/state?k={server.token()}")
    assert state["walks"] == 3


def test_duplicate_cache_control_prevented(live):
    tok = server.token()
    resp = get(f"{live}/?k={tok}")
    resp.read()
    values = resp.headers.get_all("Cache-Control")
    assert values == ["no-cache"]


JS_FILES = ("net.js", "studio.js", "route.js", "search.js", "fog.js", "cards.js")


def test_web_client_serves_and_its_scripts_parse(live):
    tok = server.token()
    index = get(f"{live}/?k={tok}")
    assert index.status == 200
    html = index.read().decode()
    # net.js defines api() for everyone else, so it has to come first
    assert html.index("/net.js") < html.index("/studio.js")

    js = get(f"{live}/studio.js?k={tok}")
    assert js.status == 200
    assert "javascript" in js.headers["Content-Type"]
    assert "function loadAll" in js.read().decode()

    # the pill reads exactly these keys: a rename here blinds the header
    health = get_json(f"{live}/v2/health?k={tok}")
    for key in ("tiles_ready", "router_ready", "db_ok"):
        assert key in health, key
    net = get(f"{live}/net.js?k={tok}")
    assert net.status == 200 and "window.Net" in net.read().decode()

    for name in JS_FILES:
        assert (server.WEB_DIR / name).is_file(), name

    node = shutil.which("node")
    if not node:  # node is only a bonus gate; the files must still ship
        return
    for name in JS_FILES:
        path = server.WEB_DIR / name
        done = subprocess.run(
            [node, "--check", str(path)],
            check=False, capture_output=True, text=True, timeout=30,
        )
        assert done.returncode == 0, f"{name}: {done.stderr}"
