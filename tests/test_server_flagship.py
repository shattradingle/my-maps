"""Flagship endpoints: walks, both kinds of spot, thumb safety, resumable pack."""

import json
import sqlite3
import urllib.error
import urllib.request

import pytest

from my_maps import config, server, tiles


def get(url, **kw):
    return urllib.request.urlopen(url, timeout=10, **kw)


def get_json(url):
    return json.loads(get(url).read())


def post_json(url, data, method="POST"):
    req = urllib.request.Request(
        url, data=json.dumps(data).encode(), method=method,
        headers={"Content-Type": "application/json"},
    )
    return json.loads(get(req).read())


def test_walks_carry_segmented_geojson(live):
    tok = server.token()
    post_json(f"{live}/v2/push?k={tok}", {"walks": [{
        "id": "w1", "day": "2026-12-01", "updated_at": 1,
        "points": json.dumps([[51.50, -0.10], [51.51, -0.11], [51.52, -0.12]]),
    }]})
    data = get_json(f"{live}/api/walks?k={tok}")
    assert set(data) >= {"points", "coverage", "total", "geojson"}
    assert data["total"] == 3
    assert len(data["geojson"]["features"]) == 1
    feature = data["geojson"]["features"][0]
    assert feature["geometry"]["type"] == "LineString"
    assert feature["properties"]["id"] == "w1"


def test_pushing_a_walk_drops_the_fog_cache(live):
    server.FOG_CACHE["stale"] = b"png"
    post_json(f"{live}/v2/push?k={server.token()}", {"walks": [{
        "id": "w1", "day": "", "updated_at": 1, "points": "[[51.5,-0.1],[51.6,-0.2]]",
    }]})
    assert server.FOG_CACHE == {}


def test_fog_uses_pushed_walks(live):
    pytest.importorskip("PIL")
    tok = server.token()
    post_json(f"{live}/v2/push?k={tok}", {"walks": [{
        "id": "w1", "day": "", "updated_at": 1, "points": "[[51.55,-0.1],[51.56,-0.11]]",
    }]})
    resp = get(f"{live}/api/fog.png?k={tok}&bbox=-0.2,51.5,0.0,51.6&size=128")
    assert resp.read().startswith(b"\x89PNG")


def test_pc_spot_visited_then_deleted(live):
    tok = server.token()
    made = post_json(f"{live}/api/spots?k={tok}", {"lat": 51.5, "lon": -0.1})
    marked = post_json(f"{live}/api/spots/{made['id']}/visited?k={tok}", {})
    assert marked["visited"]
    assert post_json(f"{live}/api/spots/{made['id']}?k={tok}", {}, "DELETE") == {
        "deleted": True
    }


def test_phone_spot_visited_and_soft_deleted_by_its_string_id(live):
    tok = server.token()
    post_json(f"{live}/v2/push?k={tok}", {"spots": [{
        "id": "phone-1", "name": "bench", "lat": 51.5, "lon": -0.1,
        "created": "x", "updated_at": 1,
    }]})
    marked = post_json(f"{live}/api/spots/phone-1/visited?k={tok}", {})
    assert marked["visited"]
    assert post_json(f"{live}/api/spots/phone-1?k={tok}", {}, "DELETE") == {
        "deleted": True
    }
    assert get_json(f"{live}/api/spots?k={tok}")["spots"] == []
    req = urllib.request.Request(
        f"{live}/api/spots/phone-1/visited?k={tok}", data=b"{}", method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as err:
        get(req)
    assert err.value.code == 404


def test_unknown_spot_is_a_json_404_not_a_valueerror(live):
    tok = server.token()
    req = urllib.request.Request(f"{live}/api/spots/not-there?k={tok}", method="DELETE")
    with pytest.raises(urllib.error.HTTPError) as err:
        get(req)
    assert err.value.code == 404
    assert json.loads(err.value.read())["error"] == "no such spot"


def test_thumb_must_live_under_the_thumb_root(live, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "INSTA_THUMBS", tmp_path / "thumbs")
    evil = config.INSTA_STORE
    con = sqlite3.connect(evil)
    con.execute(
        "INSERT INTO items (item_id, person, thumbnail) VALUES ('evil', 'x', '/etc/passwd')"
    )
    con.commit()
    con.close()
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{live}/v2/thumb/evil?k={server.token()}")
    assert err.value.code == 404


def test_thumb_inside_the_root_is_served(live, monkeypatch, tmp_path):
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    (thumbs / "ok.jpg").write_bytes(b"\xff\xd8jpeg")
    monkeypatch.setattr(config, "INSTA_THUMBS", thumbs)
    con = sqlite3.connect(config.INSTA_STORE)
    con.execute(
        "INSERT INTO items (item_id, person, thumbnail) VALUES ('ok', 'x', ?)",
        (str(thumbs / "ok.jpg"),),
    )
    con.commit()
    con.close()
    resp = get(f"{live}/v2/thumb/ok?k={server.token()}")
    assert resp.read() == b"\xff\xd8jpeg"


@pytest.mark.parametrize(
    ("header", "status", "body"),
    [
        ("bytes=-5", 206, b"56789"),
        ("bytes=2-", 206, b"23456789"),
        ("bytes=99-", 416, b""),
        ("bytes=5-2", 416, b""),
        ("bytes=abc", 416, b""),
    ],
)
def test_pack_range_edges(live, monkeypatch, tmp_path, header, status, body):
    archive = tmp_path / "london15.pmtiles"
    archive.write_bytes(b"0123456789")
    monkeypatch.setattr(config, "TILES_DIR", tmp_path)
    req = urllib.request.Request(
        f"{live}/v2/pack?k={server.token()}", headers={"Range": header}
    )
    try:
        resp = get(req)
    except urllib.error.HTTPError as err:
        assert status == 416
        assert err.code == 416
        return
    assert resp.status == status
    assert resp.read() == body


def test_pack_head_sends_headers_and_no_body(live, monkeypatch, tmp_path):
    archive = tmp_path / "london15.pmtiles"
    archive.write_bytes(b"0123456789")
    monkeypatch.setattr(config, "TILES_DIR", tmp_path)
    req = urllib.request.Request(
        f"{live}/v2/pack?k={server.token()}", method="HEAD"
    )
    resp = get(req)
    assert resp.status == 200
    assert resp.headers["Content-Length"] == "10"
    assert resp.read() == b""


def test_serve_args_binds_like_the_installed_build_allows(monkeypatch):
    monkeypatch.setattr(tiles, "_serve_help", lambda exe: "--interface=STRING --port=8080")
    assert "--interface=127.0.0.1" in tiles.serve_args("pmtiles")
    monkeypatch.setattr(tiles, "_serve_help", lambda exe: "--host=STRING --port=8080")
    assert "--host=127.0.0.1" in tiles.serve_args("pmtiles")
    monkeypatch.setattr(tiles, "_serve_help", lambda exe: "--port=8080")
    args = tiles.serve_args("pmtiles")
    assert not any(arg.startswith(("--host=", "--interface=")) for arg in args)
