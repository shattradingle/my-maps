"""The server end to end: the token gate, the pin payload, spots, fog, tiles."""

import json
import urllib.error
import urllib.request

import pytest

from my_maps import config, server


def get(url, **kw):
    return urllib.request.urlopen(url, timeout=10, **kw)


def get_json(url):
    return json.loads(get(url).read())


def test_health_needs_no_token(live):
    assert get_json(f"{live}/healthz")["ok"] is True


def test_api_refuses_without_the_token(live):
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{live}/api/state")
    assert err.value.code == 401


def test_token_in_the_url_is_enough(live):
    tok = server.token()
    data = get_json(f"{live}/api/state?k={tok}")
    assert data["pins"] == 3
    assert data["people"] == 3


def test_the_page_sets_a_cookie_so_the_scripts_load(live):
    tok = server.token()
    resp = get(f"{live}/?k={tok}")
    resp.read()
    assert "k=" in (resp.headers.get("Set-Cookie") or "")


def test_pins_payload_has_the_three_buckets(live):
    data = get_json(f"{live}/api/pins?k={server.token()}")
    assert set(data) == {"pins", "heat", "people"}
    assert len(data["pins"]) == 3


def test_days_filter_travels_through_the_url(live):
    data = get_json(f"{live}/api/pins?k={server.token()}&days=30")
    assert {p["person"] for p in data["pins"]} == {"fresh_person", "guess_person"}


def test_sure_filter_travels_through_the_url(live):
    data = get_json(f"{live}/api/pins?k={server.token()}&sure=1")
    assert "guess_person" not in {p["person"] for p in data["pins"]}


def test_spots_post_list_delete(live):
    tok = server.token()
    body = json.dumps({"lat": 51.5, "lon": -0.1, "name": "x", "note": "y"}).encode()
    req = urllib.request.Request(f"{live}/api/spots?k={tok}", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    made = json.loads(get(req).read())
    assert made["name"] == "x"
    spots = get_json(f"{live}/api/spots?k={tok}")["spots"]
    assert [s["id"] for s in spots] == [made["id"]]
    req = urllib.request.Request(f"{live}/api/spots/{made['id']}?k={tok}", method="DELETE")
    assert json.loads(get(req).read())["deleted"] is True
    assert get_json(f"{live}/api/spots?k={tok}")["spots"] == []


def test_bad_spot_body_is_a_400_not_a_crash(live):
    req = urllib.request.Request(f"{live}/api/spots?k={server.token()}", data=b"{}",
                                 method="POST", headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as err:
        get(req)
    assert err.value.code == 400


def test_person_note_saves(live):
    tok = server.token()
    body = json.dumps({"person": "someone", "note": "met", "status": "met"}).encode()
    req = urllib.request.Request(f"{live}/api/people-notes?k={tok}", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    saved = json.loads(get(req).read())
    assert saved["note"] == "met"
    assert get_json(f"{live}/api/people-notes?k={tok}")["notes"]["someone"]["status"] == "met"


def test_fog_png_is_a_png(live):
    pytest.importorskip("PIL")
    resp = get(f"{live}/api/fog.png?k={server.token()}&bbox=-0.2,51.5,0.0,51.6&size=128")
    assert resp.headers["Content-Type"] == "image/png"
    assert resp.read().startswith(b"\x89PNG")


def test_fog_rejects_a_bad_bbox(live):
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{live}/api/fog.png?k={server.token()}&bbox=nonsense")
    assert err.value.code == 400


def test_tiles_without_an_archive_say_so(live, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TILES_DIR", tmp_path)
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{live}/tiles/0/0/0.mvt?k={server.token()}")
    assert err.value.code in (404, 503)


def test_a_media_path_cannot_escape_its_root(live):
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{live}/media/../../etc/passwd?k={server.token()}")
    assert err.value.code in (401, 404)


def test_pack_streams_the_basemap(live, monkeypatch, tmp_path):
    archive = tmp_path / "london15.pmtiles"
    archive.write_bytes(b"PMTiles" + b"0" * 500)
    monkeypatch.setattr(config, "TILES_DIR", tmp_path)
    resp = get(f"{live}/v2/pack?k={server.token()}")
    assert resp.status == 200
    assert resp.headers["Content-Type"] == "application/octet-stream"
    assert resp.read().startswith(b"PMTiles")


def test_pack_honours_a_range(live, monkeypatch, tmp_path):
    archive = tmp_path / "london15.pmtiles"
    archive.write_bytes(b"0123456789")
    monkeypatch.setattr(config, "TILES_DIR", tmp_path)
    req = urllib.request.Request(
        f"{live}/v2/pack?k={server.token()}", headers={"Range": "bytes=2-5"}
    )
    resp = get(req)
    assert resp.status == 206
    assert resp.read() == b"2345"


def test_pack_without_an_archive_says_so(live, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TILES_DIR", tmp_path)
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{live}/v2/pack?k={server.token()}")
    assert err.value.code == 404


def test_push_stores_a_spot_and_a_note(live):
    tok = server.token()
    body = json.dumps({
        "spots": [{"id": "s1", "name": "bench", "note": "shade", "lat": 51.58, "lon": -0.07,
                   "created": "2026-12-10T01:00:00Z", "updated_at": 1}],
        "people": [{"handle": "ana", "note": "met at the market", "status": "met", "updated_at": 1}],
    }).encode()
    req = urllib.request.Request(f"{live}/v2/push?k={tok}", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    result = json.loads(get(req).read())
    assert sorted(result["accepted"]) == ["ana", "s1"]
    spots = get_json(f"{live}/api/spots?k={tok}")["spots"]
    assert any(s["name"] == "bench" for s in spots)
    notes = get_json(f"{live}/api/people-notes?k={tok}")["notes"]
    assert notes["ana"]["status"] == "met"


def test_push_with_a_broken_row_rejects_it_instead_of_failing_the_batch(live):
    tok = server.token()
    body = json.dumps({
        "spots": [
            {"id": "ok", "name": "fine", "lat": 51.5, "lon": -0.1, "created": "x", "updated_at": 1},
            {"id": "bad", "name": "no coords"},
        ],
    }).encode()
    req = urllib.request.Request(f"{live}/v2/push?k={tok}", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    result = json.loads(get(req).read())
    assert "ok" in result["accepted"]
    assert result["rejected"] == ["bad"]


def test_pushed_spot_can_be_deleted_from_the_phone(live):
    tok = server.token()
    body = json.dumps({"spots": [{"id": "gone", "name": "x", "lat": 51.5, "lon": -0.1,
                                  "created": "x", "updated_at": 1}]}).encode()
    req = urllib.request.Request(f"{live}/v2/push?k={tok}", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    get(req).read()
    body = json.dumps({"spots": [{"id": "gone", "deleted": True, "updated_at": 2,
                                  "name": "", "lat": 0, "lon": 0, "created": "x"}]}).encode()
    req = urllib.request.Request(f"{live}/v2/push?k={tok}", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    get(req).read()
    assert get_json(f"{live}/api/spots?k={tok}")["spots"] == []
