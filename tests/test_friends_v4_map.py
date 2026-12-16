"""Backend v4: public map-app endpoints on the friends port."""

import urllib.request

from my_maps import places, transit
from friends_v4_support import call, joined

# ---- public map endpoints -------------------------------------------------


def test_search_forwards_kind_and_limit_and_returns_hours_postcode(
    friends_live, friends_room, search_db
):
    assert search_db.is_file()
    token = joined(friends_live, friends_room[1], "a")
    status, body = call(
        friends_live,
        "GET",
        "/f/search?q=brick&kind=coffee&limit=1&lat=51.5245&lon=-0.0716",
        token=token,
    )
    assert status == 200
    found = body["places"]
    assert len(found) == 1 and found[0]["name"] == "HOKO Cafe"
    assert found[0]["hours"] == "Mo-Su 08:00-20:00"
    assert found[0]["postcode"] == "E1 6PU"
    # a kind chip that matches nothing still never returns unfiltered rows
    assert (
        call(friends_live, "GET", "/f/search?q=brick&kind=gym", token=token)[1][
            "places"
        ]
        == []
    )
    assert (
        call(friends_live, "GET", "/f/search?q=brick&limit=abc", token=token)[0] == 400
    )


def test_route_returns_turn_by_turn_steps(friends_live, friends_room, monkeypatch):
    token = joined(friends_live, friends_room[1], "a")
    steps = [
        {"text": "Turn left", "street": "Brick Lane", "distance_m": 40, "seconds": 30}
    ]
    monkeypatch.setattr(
        places,
        "route",
        lambda _o, _d, _m="foot": {
            "ok": True,
            "seconds": 120,
            "distance_m": 140.0,
            "line": [[51.5, -0.1], [51.501, -0.1]],
            "steps": steps,
        },
    )
    status, body = call(
        friends_live,
        "GET",
        "/f/route?from_lat=51.5&from_lon=-0.1&to_lat=51.501&to_lon=-0.1&mode=foot",
        token=token,
    )
    assert status == 200 and body["steps"] == steps and body["minutes"] == 2.0


def test_route_transit_forwards_time_and_adds_journeys(
    friends_live, friends_room, monkeypatch
):
    token = joined(friends_live, friends_room[1], "a")
    seen: list = []

    def journeys(start, end, when=None):
        seen.append((start, end, when))
        return {
            "ok": True,
            "journeys": [
                {
                    "duration_min": 18,
                    "start_time": "2026-01-01T09:30:00",
                    "arrival_time": "2026-01-01T09:48:00",
                    "fare_pence": 280,
                    "legs": [
                        {"line": "Central", "coords": [[51.5, -0.1], [51.51, -0.1]]}
                    ],
                },
                {"duration_min": 25, "legs": []},
            ],
        }

    monkeypatch.setattr(transit, "journeys", journeys)
    status, body = call(
        friends_live,
        "GET",
        "/f/route?from_lat=51.5&from_lon=-0.1&to_lat=51.51&to_lon=-0.1"
        "&mode=transit&time=0930",
        token=token,
    )
    assert status == 200 and seen == [((51.5, -0.1), (51.51, -0.1), "0930")]
    assert body["minutes"] == 18.0 and body["summary"] == "Central · 18 min"
    assert len(body["journeys"]) == 2 and body["journeys"][0]["fare_pence"] == 280
    assert (
        call(
            friends_live,
            "GET",
            "/f/route?from_lat=51.5&from_lon=-0.1&to_lat=51.51&to_lon=-0.1"
            "&mode=transit&time=9am",
            token=token,
        )[0]
        == 400
    )


def test_transit_departures_and_line_status(friends_live, friends_room, monkeypatch):
    token = joined(friends_live, friends_room[1], "a")
    monkeypatch.setattr(
        transit,
        "journeys",
        lambda _start, _end, _when=None: {
            "ok": True,
            "journeys": [{"duration_min": 10, "legs": []}],
        },
    )
    monkeypatch.setattr(
        transit, "departures", lambda _lat, _lon, _radius=600: {"ok": True, "stops": []}
    )
    monkeypatch.setattr(
        transit,
        "line_status",
        lambda: [
            {
                "id": "victoria",
                "name": "Victoria",
                "mode": "tube",
                "status": "Good Service",
                "reason": "",
            }
        ],
    )
    status, body = call(
        friends_live,
        "GET",
        "/f/transit?from=51.5,-0.1&to=51.51,-0.1&time=0930",
        token=token,
    )
    assert status == 200 and body["journeys"][0]["duration_min"] == 10
    assert (
        call(friends_live, "GET", "/f/transit?from=51.5&to=51.51,-0.1", token=token)[0]
        == 400
    )
    status, body = call(
        friends_live, "GET", "/f/departures?lat=51.5&lon=-0.1", token=token
    )
    assert status == 200 and body["stops"] == []
    status, body = call(friends_live, "GET", "/f/line-status", token=token)
    assert status == 200 and body["lines"][0]["name"] == "Victoria"


def test_reverse_and_bbox_places_use_the_public_index(
    friends_live, friends_room, search_db
):
    token = joined(friends_live, friends_room[1], "a")
    status, body = call(
        friends_live, "GET", "/f/reverse?lat=51.5010&lon=-0.1416", token=token
    )
    assert status == 200 and body["street"] == "Somewhere"
    assert body["postcode"] == "SW1A 1AA" and body["label"] == "at Somewhere"
    status, body = call(
        friends_live,
        "GET",
        "/f/places?bbox=51.5240,-0.0730,51.5255,-0.0710&kind=coffee",
        token=token,
    )
    assert status == 200 and [place["name"] for place in body["places"]] == [
        "HOKO Cafe"
    ]
    assert call(friends_live, "GET", "/f/places?bbox=1,2,3", token=token)[0] == 400


def test_offline_places_endpoint(friends_live, friends_room, search_db):
    token = joined(friends_live, friends_room[1], "a")
    status, body = call(friends_live, "GET", "/f/offline-places?limit=10", token=token)
    assert status == 200
    assert {place["name"] for place in body["places"]} == {"Victoria Park"}


def test_style_json_rewrites_tiles_and_glyphs(friends_live, friends_room):
    status, style = call(friends_live, "GET", "/f/style.json")
    assert status == 200
    assert style["sources"]["basemap"]["tiles"] == ["/f/tiles/{z}/{x}/{y}.mvt"]
    assert style["glyphs"] == "/f/glyphs/{fontstack}/{range}.pbf"


def test_glyph_serves_pbf_and_refuses_traversal(friends_live, friends_room):
    request = urllib.request.Request(
        friends_live + "/f/glyphs/NotoSansRegular/0-255.pbf", method="GET"
    )
    with urllib.request.urlopen(request, timeout=10) as resp:
        assert resp.status == 200
        assert resp.headers["Content-Type"] == "application/x-protobuf"
        assert resp.read()
    assert call(friends_live, "GET", "/f/glyphs/../style.json")[0] == 404
    assert call(friends_live, "GET", "/f/glyphs/NotoSansRegular/0-255.txt")[0] == 404


def test_pack_is_a_resumable_archive_or_a_clean_404(
    friends_live, friends_room, tmp_path, monkeypatch
):
    from my_maps import config

    monkeypatch.setattr(config, "TILES_DIR", tmp_path)
    token = joined(friends_live, friends_room[1], "a")
    status, body = call(friends_live, "GET", "/f/pack", token=token)
    assert status == 404 and "basemap" in body["error"]


def test_healthz_reports_real_checks(friends_live, friends_room):
    status, body = call(friends_live, "GET", "/f/healthz")
    assert status == 200
    assert body["service"] == "friends" and body["db_ok"] is True
    assert set(body) == {"ok", "service", "db_ok", "tiles_ok", "router_ok"}
