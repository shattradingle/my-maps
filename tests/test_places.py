"""Search over the local index, and routing through the local router."""

import sqlite3
from unittest import mock

import pytest

from my_maps import places, places_search, routing


@pytest.fixture()
def index(tmp_path):
    db = tmp_path / "search.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE places (id INTEGER PRIMARY KEY, name TEXT, kind TEXT, lat REAL, lon REAL, detail TEXT);
        CREATE VIRTUAL TABLE places_fts USING fts5(name, detail, content='places', content_rowid='id');
        """
    )
    rows = [
        ("Tottenham Hale", "station", 51.5882, -0.0627, ""),
        ("Tottenham Green Leisure Centre", "sports centre", 51.5884, -0.0742, ""),
        ("Tottenham Court Road", "station", 51.5165, -0.1309, ""),
        ("Tottenham Police Station", "police", 51.5900, -0.0700, "High Road"),
        ("Sainsbury's Local", "supermarket", 51.5880, -0.0745, "Seven Sisters Road"),
    ]
    con.executemany("INSERT INTO places (name, kind, lat, lon, detail) VALUES (?,?,?,?,?)", rows)
    con.execute("INSERT INTO places_fts(rowid, name, detail) SELECT id, name, detail FROM places;")
    con.commit()
    con.close()
    return db


def test_prefix_search_finds_names(index):
    got = places.search("tottenham", db=index)
    assert {r["name"] for r in got} >= {"Tottenham Hale", "Tottenham Court Road"}


def test_short_queries_do_nothing(index):
    assert places.search("t", db=index) == []


def test_near_puts_the_closest_first(index):
    got = places.search("tottenham", near=(51.5888, -0.0740), db=index)
    assert got[0]["name"] == "Tottenham Green Leisure Centre"
    assert got[0]["distance_m"] < 200


def test_missing_index_is_empty_not_an_error(tmp_path):
    assert places.search("tottenham", db=tmp_path / "nope.db") == []


def test_limit_is_respected(index):
    assert len(places.search("tottenham", limit=1, db=index)) == 1


def test_route_normalises_what_the_router_says():
    body = {
        "paths": [{
            "distance": 1234.6,
            "time": 900_000,
            "points": {"coordinates": [[-0.0740, 51.5888], [-0.1278, 51.5074]]},
            "instructions": [
                {"text": "Turn left", "street_name": "High Road", "distance": 300.0, "time": 200_000},
                {"text": "Arrive", "street_name": "", "distance": 2.0, "time": 1000},
            ],
        }],
    }
    with mock.patch.object(routing.urllib.request, "urlopen") as opened:
        opened.return_value.__enter__.return_value.read.return_value = __import__("json").dumps(body).encode()
        out = places.route((51.5888, -0.0740), (51.5074, -0.1278), "walk")
    assert out["ok"] is True
    assert out["distance_m"] == 1235
    assert out["seconds"] == 900
    assert out["line"][0] == [51.5888, -0.074]
    # the "arrive" step is noise at 2 m
    assert [s["text"] for s in out["steps"]] == ["Turn left"]


def test_route_with_a_dead_router_says_so():
    with mock.patch.object(routing.urllib.request, "urlopen", side_effect=OSError("refused")):
        out = places.route((51.5, -0.1), (51.6, -0.1), "foot")
    assert out["ok"] is False
    assert "router unreachable" in out["error"]


def test_route_with_no_path_is_an_answer_not_a_crash():
    import json
    with mock.patch.object(routing.urllib.request, "urlopen") as opened:
        opened.return_value.__enter__.return_value.read.return_value = json.dumps({"message": "no route"}).encode()
        out = places.route((51.5, -0.1), (51.6, -0.1), "car")
    assert out["ok"] is False
    assert "no route" in out["error"]


def test_multi_word_query_needs_every_word(index):
    got = places.search("tottenham station", db=index)
    assert [r["name"] for r in got] == ["Tottenham Police Station"]


def test_quotes_and_punctuation_are_words_not_syntax(index):
    for query in ('"tottenham', "tottenham'", '"tottenham station"', "tottenham*"):
        assert places.search(query, db=index), query


def test_apostrophe_search_still_finds_the_shop(index):
    assert {r["name"] for r in places.search("sainsbury's", db=index)} == {
        "Sainsbury's Local"
    }


def test_operator_words_do_not_raise(index):
    for query in ("NEAR(tottenham)", "tottenham AND", "OR OR", "-- ; --", "!!!"):
        assert isinstance(places.search(query, db=index), list)


def test_operator_words_are_ignored_not_required(index):
    assert [r["name"] for r in places.search("tottenham AND station", db=index)] == [
        "Tottenham Police Station"
    ]
    assert places.search("and", db=index) == []


def test_underscore_only_is_not_a_query(index):
    assert places.search("_", db=index) == []
    assert places.search("__", db=index) == []


def test_only_punctuation_finds_nothing(index):
    assert places.search("...", db=index) == []
