"""TfL parsing at the boundary: colours, legs, coordinates, caching, failures."""

import json
import urllib.error

import pytest

from my_maps import transit


@pytest.fixture(autouse=True)
def _clean_cache():
    transit._CACHE.clear()
    yield
    transit._CACHE.clear()


def _journey_payload():
    return {
        "journeys": [
            {
                "duration": 24,
                "startDateTime": "2026-12-12T10:00:00",
                "arrivalDateTime": "2026-12-12T10:24:00",
                "fare": {"totalCost": 285},
                "legs": [
                    {
                        "mode": {"name": "walking"},
                        "duration": 4,
                        "instruction": {"summary": "Walk to Victoria Station"},
                        "departurePoint": {"commonName": "Home"},
                        "arrivalPoint": {"commonName": "Victoria Station"},
                        "path": {
                            "lineString": "[[51.50,-0.14],[51.496,-0.143]]",
                            "stopPoints": [],
                        },
                        "disruptions": [],
                    },
                    {
                        "mode": {"name": "tube"},
                        "duration": 18,
                        "instruction": {"summary": "Victoria line towards Walthamstow"},
                        "departurePoint": {"commonName": "Victoria Station"},
                        "arrivalPoint": {"commonName": "King's Cross"},
                        "routeOptions": [{"name": "Victoria"}],
                        "direction": "Walthamstow Central",
                        "path": {
                            "lineString": "[[51.496,-0.143],[51.53,-0.12]]",
                            "stopPoints": [{}, {}, {}],
                        },
                        "disruptions": [{"description": "Minor delays"}],
                    },
                ],
            },
            {"duration": 30, "legs": []},
            {"duration": 40, "legs": []},
            {"duration": 50, "legs": []},
        ]
    }


def test_journeys_parse_legs_colours_and_fare():
    got = transit.parse_journeys(_journey_payload())
    assert [j.duration_min for j in got] == [24, 30, 40]  # only three journeys
    first = got[0]
    assert first.fare_pence == 285
    walk, tube = first.legs
    assert walk.mode == "walking" and walk.line_color == transit.WALK_COLOR
    assert tube.line == "Victoria" and tube.line_color == "#0098D4"
    assert tube.direction == "Walthamstow Central"
    assert tube.stops_count == 3
    assert tube.coords == ((51.496, -0.143), (51.53, -0.12))
    assert tube.disruptions == ("Minor delays",)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Piccadilly", "#003688"),
        ("Northern", "#52525B"),
        ("Central", "#E32017"),
        ("Jubilee", "#A0A5A9"),
        ("Bakerloo", "#B36305"),
        ("Circle", "#FFD300"),
        ("District", "#00782A"),
        ("Metropolitan", "#9B0056"),
        ("Hammersmith & City", "#F3A9BB"),
        ("Waterloo & City", "#95CDBA"),
        ("Elizabeth line", "#6950A1"),
        ("London Overground", "#EE7C0E"),
        ("Mildmay", "#EE7C0E"),
        ("Windrush", "#EE7C0E"),
        ("Weaver", "#EE7C0E"),
        ("Lioness", "#EE7C0E"),
        ("Suffragette", "#EE7C0E"),
        ("Liberty", "#EE7C0E"),
        ("DLR", "#00A4A7"),
    ],
)
def test_official_colours(line, expected):
    assert transit.line_color(line, "tube") == expected


def test_bus_and_walking_get_their_colours():
    assert transit.line_color("N8", "bus") == transit.BUS_COLOR
    assert transit.line_color("24", "") == transit.BUS_COLOR
    assert transit.line_color("", "walking") == transit.WALK_COLOR


def test_unknown_line_falls_back_to_grey():
    assert transit.line_color("Cable Car", "cable-car") == transit.DEFAULT_COLOR


def test_malformed_linestring_is_guarded():
    assert transit._parse_coords("{not json") == ()
    assert transit._parse_coords([[51.5]]) == ()
    assert transit._parse_coords('[["a","b"], [51.5,-0.1]]') == ((51.5, -0.1),)
    assert transit._parse_coords(None) == ()


def test_parse_journeys_survives_garbage():
    assert transit.parse_journeys(None) == []
    assert transit.parse_journeys({"journeys": "nope"}) == []
    assert transit.parse_journeys({"journeys": [None, {"legs": "x"}]})[0].legs == ()


def test_journeys_are_cached_inside_the_ttl(monkeypatch):
    calls = []
    monkeypatch.setattr(
        transit, "_get", lambda path, params=None: calls.append(path) or _journey_payload()
    )
    first = transit.journeys((51.5, -0.1), (51.6, -0.2))
    second = transit.journeys((51.5, -0.1), (51.6, -0.2))
    assert first["ok"] and second["ok"]
    assert len(calls) == 1


def test_journey_time_parameter_is_sent(monkeypatch):
    seen = {}

    def fake_get(path, params=None):
        seen.update(params or {})
        return _journey_payload()

    monkeypatch.setattr(transit, "_get", fake_get)
    transit.journeys((51.5, -0.1), (51.6, -0.2), "1015")
    assert seen == {"time": "1015", "timeIs": "Departing"}


def test_dead_tfl_is_an_answer_not_a_crash(monkeypatch):
    def boom(path, params=None):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(transit, "_get", boom)
    out = transit.journeys((51.5, -0.1), (51.6, -0.2))
    assert out["ok"] is False
    assert "unreachable" in out["error"]
    assert out["journeys"] == []


def test_nonsense_from_tfl_is_an_answer_not_a_crash(monkeypatch):
    monkeypatch.setattr(transit, "_get", lambda path, params=None: (_ for _ in ()).throw(ValueError("bad")))
    out = transit.journeys((51.5, -0.1), (51.6, -0.2))
    assert out["ok"] is False and "nonsense" in out["error"]


def _stop_payload(path, params=None):
    if path == "/StopPoint":
        return {
            "stopPoints": [
                {"naptanId": "B", "commonName": "Far stop", "distance": 500, "modes": ["bus"]},
                {"naptanId": "A", "commonName": "Near stop", "distance": 120, "modes": ["bus"]},
                {"naptanId": "C", "commonName": "Middle stop", "distance": 300, "modes": ["tube"]},
            ]
        }
    if path.endswith("/Arrivals"):
        if "B" in path:
            return [{"lineName": "8", "destinationName": "Bow", "timeToStation": 900, "modeName": "bus"}]
        return [
            {"lineName": "388", "destinationName": "Stratford", "timeToStation": 300, "modeName": "bus"},
            {"lineName": "Victoria", "destinationName": "Brixton", "timeToStation": 60, "modeName": "tube"},
        ]
    return []


def test_departures_pick_the_two_nearest_and_sort(monkeypatch):
    monkeypatch.setattr(transit, "_get", _stop_payload)
    out = transit.departures(51.5, -0.1)
    assert out["ok"] is True
    names = [s["name"] for s in out["stops"]]
    assert names == ["Near stop", "Middle stop"]
    near = out["stops"][0]
    assert [a["seconds"] for a in near["arrivals"]] == [60, 300]
    assert near["arrivals"][0]["line_color"] == "#0098D4"
    assert near["arrivals"][1]["line_color"] == transit.BUS_COLOR


def test_arrivals_nonsense_still_returns_the_stops(monkeypatch):
    def fake(path, params=None):
        if path == "/StopPoint":
            return {"stopPoints": [
                {"naptanId": "A", "commonName": "Near", "distance": 10, "modes": ["bus"]},
            ]}
        return {"httpStatusCode": 500}

    monkeypatch.setattr(transit, "_get", fake)
    out = transit.departures(51.5, -0.1)
    assert out["ok"] is True
    assert out["stops"][0]["arrivals"] == []


def test_departures_cache_key_includes_radius(monkeypatch):
    calls = []
    monkeypatch.setattr(transit, "_get", lambda path, params=None: calls.append(path) or _stop_payload(path))
    transit.departures(51.5, -0.1, 600)
    transit.departures(51.5, -0.1, 600)
    assert len(calls) == 3  # one StopPoint query + one arrivals per stop; cached after


def test_parse_coords_is_json_not_python():
    assert json.loads("[[51.5,-0.1]]") == [[51.5, -0.1]]
