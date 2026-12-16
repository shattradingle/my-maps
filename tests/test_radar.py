"""Radar buckets, filters, the Going Out brief, dossiers, and the upgraded index."""

import json
import sqlite3
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from my_maps import config, places, places_search, radar, server, social

CENTRE = (51.5074, -0.1278)


def _iso(hours_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()


def _epoch(hours_ago: float) -> float:
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).timestamp()


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def _write_store(tmp_path):
    store = tmp_path / "store.db"
    con = sqlite3.connect(store)
    con.executescript(
        """
        CREATE TABLE items (
            item_id TEXT PRIMARY KEY, person TEXT, source TEXT, posted_at TEXT,
            placed_at TEXT, pulled_at TEXT, lat REAL, lon REAL, place TEXT,
            caption TEXT, thumbnail TEXT, confidence REAL, how TEXT, tagged TEXT
        );
        CREATE TABLE people (
            username TEXT PRIMARY KEY, full_name TEXT, is_watchlist INTEGER,
            follower_count INTEGER, profile_pic TEXT
        );
        CREATE TABLE edges (
            a TEXT, b TEXT, kind TEXT, confidence REAL, confirmed INTEGER, items TEXT
        );
        CREATE TABLE zones (
            zone_id TEXT PRIMARY KEY, name TEXT, lat REAL, lon REAL, radius_m REAL,
            created_at TEXT, retired INTEGER
        );
        """
    )
    items = [
        ("story:alice:s1", "alice", "story", _iso(2), _iso(2), _iso(2),
         51.5080, -0.1280, "Soho", "", "", 0.7, "ocr", "[]"),
        ("p1", "alice", "post", _iso(3), _iso(3), _iso(3),
         51.5085, -0.1290, "Soho", "", "", 0.9, "sign", "[]"),
        ("p2", "bob", "tagged", _iso(30), _iso(30), _iso(30),
         51.5090, -0.1300, "Covent Garden", "", "", 0.8, "tag", "[]"),
        ("p3", "carol", "post", _iso(480), _iso(480), _iso(480),
         52.0000, -0.1000, "Elsewhere", "", "", 0.9, "sign", "[]"),
        ("p4", "dave", "post", _iso(1), _iso(1), _iso(1),
         52.1000, -0.1000, "Far away", "", "", 0.9, "sign", "[]"),
        ("c1", "carol", "post", _iso(1.5), _iso(1.5), _iso(1.5),
         51.5082, -0.1279, "Soho", "", "", 0.9, "sign", "[]"),
        ("c2", "carol", "post", _iso(2.5), _iso(2.5), _iso(2.5),
         51.5081, -0.1278, "Soho", "", "", 0.9, "sign", "[]"),
        ("f1", "frank", "post", _iso(5), _iso(5), _iso(5),
         51.5120, -0.1200, "Barbican", "", "", 0.9, "sign", "[]"),
        ("g1", "gina", "post", _iso(6), _iso(6), _iso(6),
         51.51205, -0.12005, "Barbican", "", "", 0.9, "sign", "[]"),
    ]
    con.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", items)
    con.executemany(
        "INSERT INTO people VALUES (?,?,?,?,?)",
        [
            ("alice", "Alice A", 1, 1000, ""),
            ("bob", "Bob B", 0, 200, ""),
            ("carol", "Carol C", 0, 300, ""),
            ("dave", "Dave D", 0, 400, ""),
            ("erin", "Erin E", 0, 500, ""),
            ("frank", "Frank F", 0, 600, ""),
            ("gina", "Gina G", 0, 700, ""),
        ],
    )
    con.executemany(
        "INSERT INTO edges VALUES (?,?,?,?,?,?)",
        [
            ("alice", "bob", "tag", 1.0, 1, '["1","2","3"]'),
            ("alice", "carol", "coframe", 0.7, 0, '["9"]'),
            ("dave", "alice", "follow", 0.5, 0, "[]"),
        ],
    )
    con.executemany(
        "INSERT INTO zones VALUES (?,?,?,?,?,?,?)",
        [
            ("soho", "soho", 51.513, -0.132, 250.0, "2026-12-01T00:00:00+00:00", 0),
            ("gone", "gone", 51.5, -0.1, 100.0, "2026-12-01T00:00:00+00:00", 1),
        ],
    )
    con.commit()
    con.close()
    return store


def _write_story(story):
    story.mkdir()
    ledger = [
        {"ts": _iso(2), "epoch": _epoch(2), "handle": "alice", "story_id": "s1",
         "lat": 51.5080, "lon": -0.1280, "label": "Soho", "zone": "Central",
         "tier": "OCR_PIN", "proof_png": "", "posted_at": _iso(2)},
        {"ts": _iso(1), "epoch": _epoch(1), "handle": "erin", "story_id": "e1",
         "lat": 51.5100, "lon": -0.1310, "label": "Soho", "zone": "Central",
         "tier": "PLAUSIBLE", "proof_png": "", "posted_at": ""},
        {"ts": _iso(1), "epoch": _epoch(1), "handle": "dave", "story_id": "d1",
         "lat": 52.1, "lon": -0.1, "label": "Far", "zone": "Outside London",
         "tier": "OCR_PIN", "proof_png": "", "posted_at": ""},
    ]
    (story / "ledger.jsonl").write_text(
        "\n".join(json.dumps(row) for row in ledger) + "\nnot json\n"
    )
    _write_json(story / "watchlist.json", {"handles": ["bob"]})
    _write_json(story / "cluster_alerts.json", {
        "bob+carol@51.5090_-0.1300": _epoch(2),
        "stale_pair@51.5100_-0.1300": _epoch(100),
        "far_pair@52.0000_-0.1000": _epoch(1),
    })
    _write_json(story / "dossier.json", {
        "profiles": {
            "alice": {
                "taste": {"meets_mtb": True, "taste_score": 80},
                "highlights": 5, "has_story_ring": True,
            },
            "bob": {"taste": {"meets_mtb": False, "taste_score": 10}},
        }
    })


@pytest.fixture()
def insta_store(tmp_path, monkeypatch):
    """A rich stand-in for insta_map and story_radar, with two sources of truth."""
    store = _write_store(tmp_path)
    story = tmp_path / "story_radar"
    _write_story(story)
    vault = tmp_path / "dossiers"
    (vault / "instagram").mkdir(parents=True)
    (vault / "instagram" / "alice.md").write_text(
        "---\ntitle: alice\n---\n\nAlice is a photographer in Soho who shoots at night.\n"
    )
    monkeypatch.setattr(config, "INSTA_STORE", store)
    monkeypatch.setattr(config, "STORY_DIR", story)
    monkeypatch.setattr(config, "VAULT_DOSSIERS", vault)
    monkeypatch.setattr(config, "INSTA_THUMBS", tmp_path / "thumbs")
    return store


def test_live_bucket_keeps_one_row_per_story(insta_store):
    out = radar.radar(*CENTRE, mode="live")
    handles = [row["handle"] for row in out["live"]]
    assert handles.count("alice") == 1
    assert "erin" in handles
    assert "dave" not in handles
    row = next(r for r in out["live"] if r["handle"] == "alice")
    assert row["source"] == "story"
    assert row["tier"] == "OCR_PIN"
    assert row["age_hours"] <= 3
    assert row["distance_m"] < 200
    for key in ("lat", "lon", "is_watchlist", "status", "taste_pass", "place"):
        assert key in row


def test_recent_bucket_excludes_live_dupes_and_old_pins(insta_store):
    out = radar.radar(*CENTRE, mode="all")
    recent = {(r["handle"], r["source"]) for r in out["recent"]}
    assert ("alice", "story") not in recent  # already in live
    assert ("alice", "post") in recent
    assert ("bob", "tagged") in recent
    assert "dave" not in {r["handle"] for r in out["recent"]}


def test_recent_mode_also_dedupes_a_live_story(insta_store):
    out = radar.radar(*CENTRE, mode="recent")
    assert ("alice", "story") not in {(r["handle"], r["source"]) for r in out["recent"]}
    assert out["counts"]["live"] == 0


def test_habit_clock_finds_the_usual_window(insta_store):
    now = datetime.now(UTC)
    out = radar.radar(*CENTRE, mode="habit", dow=now.weekday(), hour=now.hour)
    carol = next(r for r in out["habit"] if r["handle"] == "carol")
    assert carol["hits"] == 2
    assert carol["top_place"] == "Soho"
    item_days = {radar.DAY_NAMES[(now - timedelta(hours=h)).weekday()] for h in (1.5, 2.5)}
    assert any(day in carol["usual_window"] for day in item_days)
    assert carol["distance_m"] < 200


def test_spikes_read_alerts_and_cells(insta_store):
    out = radar.radar(*CENTRE, mode="spikes")
    alert = next(r for r in out["spikes"] if r["source"] == "alert")
    assert set(alert["handles"]) == {"bob", "carol"}
    assert alert["count"] == 2
    cells = [r for r in out["spikes"] if r["source"] == "cell"]
    assert any({"frank", "gina"} <= set(r["handles"]) for r in cells)
    assert not any("stale_pair" in str(r) for r in out["spikes"])


def test_watchlist_filter_keeps_only_the_watchlist(insta_store):
    out = radar.radar(*CENTRE, filter="watchlist")
    assert {r["handle"] for r in out["live"]} == {"alice"}
    assert "erin" not in {r["handle"] for r in out["live"]}
    assert {r["handle"] for r in out["recent"]} <= {"alice", "bob"}
    assert {r["handle"] for r in out["habit"]} == {"alice"}


def test_met_filter_uses_my_notes(insta_store):
    notes = {"alice": {"status": "met", "note": ""}}
    out = radar.radar(*CENTRE, filter="met", notes=notes)
    assert {r["handle"] for r in out["live"]} == {"alice"}
    assert {r["handle"] for r in out["recent"]} == {"alice"}


def test_taste_filter_uses_the_dossier(insta_store):
    out = radar.radar(*CENTRE, filter="taste")
    assert {r["handle"] for r in out["live"]} == {"alice"}
    assert "bob" not in {r["handle"] for r in out["recent"]}


def test_brief_combines_transit_radar_spots_and_avoid(insta_store, monkeypatch):
    monkeypatch.setattr(radar.transit, "journeys", lambda a, b: {
        "ok": True, "journeys": [{
            "duration_min": 18, "arrival_time": "2026-12-12T10:18:00",
            "legs": [{"summary": "Victoria line", "mode": "tube", "line": "Victoria"}],
        }]
    })
    monkeypatch.setattr(radar.places, "route", lambda a, b, mode: {"ok": True, "seconds": 600})
    spots = [
        {"name": "Bench", "lat": 51.5095, "lon": -0.1310, "kind": "spot"},
        {"name": "Far bench", "lat": 52.0, "lon": -0.1, "kind": "spot"},
    ]
    notes = {"bob": {"status": "avoid", "note": ""}}
    out = radar.brief((51.5, -0.1), (51.5090, -0.1300), "Soho", spots=spots, notes=notes)
    assert out["transit"]["duration_min"] == 18
    assert out["transit"]["legs"] == ["Victoria line"]
    assert out["transit"]["walk_min"] == 10
    assert out["transit"]["bike_min"] == 10
    assert [s["name"] for s in out["spots"]] == ["Bench"]
    assert out["spots"][0]["distance_m"] < 200
    assert out["avoid"] and out["avoid"][0]["handle"] == "bob"


def test_person_dossier_has_circle_clock_and_vault(insta_store):
    person = radar.person("alice", {"alice": {"status": "met", "note": "known"}})
    assert person["full_name"] == "Alice A"
    assert person["is_watchlist"] is True
    assert person["status"] == "met" and person["note"] == "known"
    assert person["highlights_count"] == 5
    assert person["has_story_ring"] is True
    assert person["taste_info"]["meets_mtb"] is True
    assert person["top_places"][0]["place"] == "Soho"
    assert person["clock_peak"]["top_day"]
    assert person["circle"][0] == {"handle": "bob", "kind": "tag", "count": 3}
    assert person["vault_excerpt"].startswith("Alice is a photographer")
    assert {pin["source"] for pin in person["pins"]} == {"post", "story"}


def test_delta_carries_zones_sources_and_watchlist(live):
    data = json.loads(urllib.request.urlopen(
        f"{live}/v2/delta?k={server.token()}&since=0", timeout=10
    ).read())
    assert [z["id"] for z in data["zones"]] == ["soho"]
    zone = data["zones"][0]
    assert set(zone) == {"id", "name", "lat", "lon", "radius_m", "enabled",
                         "updated_at", "deleted"}
    assert zone["enabled"] is True and zone["deleted"] is False
    assert {p["source"] for p in data["pins"]} <= {"post", "tagged", "story"}
    alice = next(p for p in data["people"] if p["handle"] == "alice")
    assert alice["is_watchlist"] is True


# ---- the upgraded search index -------------------------------------------


@pytest.fixture()
def index(tmp_path):
    db = tmp_path / "search.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE places (id INTEGER PRIMARY KEY, name TEXT, kind TEXT, lat REAL,
            lon REAL, detail TEXT, hours TEXT, postcode TEXT);
        CREATE VIRTUAL TABLE places_fts USING fts5(name, detail, content='places',
            content_rowid='id');
        """
    )
    rows = [
        ("HOKO Cafe", "cafe", 51.5246, -0.0715, "224 Brick Lane", "Mo-Su 08:00-20:00", ""),
        ("Brick Lane Beigel", "bakery", 51.5249, -0.0720, "159 Brick Lane", "", ""),
        ("Tottenham Hale", "station", 51.5882, -0.0627, "", "", ""),
        ("Tottenham Court Road", "station", 51.5165, -0.1309, "", "", ""),
        ("Sainsbury's Local", "supermarket", 51.5880, -0.0745, "Seven Sisters Road", "", ""),
        ("Somewhere", "address", 51.5010, -0.1416, "1 Downing Street", "", "SW1A 1AA"),
        ("Victoria Park", "park", 51.5360, -0.0390, "", "", ""),
    ]
    con.executemany(
        "INSERT INTO places (name, kind, lat, lon, detail, hours, postcode)"
        " VALUES (?,?,?,?,?,?,?)", rows,
    )
    con.execute("INSERT INTO places_fts(rowid, name, detail) SELECT id, name, detail FROM places;")
    con.commit()
    con.close()
    return db


def test_empty_query_with_a_chip_returns_nearest(index):
    near = (51.5245, -0.0716)
    got = places.search("", limit=5, near=near, kind="coffee", db=index)
    assert [r["name"] for r in got] == ["HOKO Cafe"]
    assert got[0]["distance_m"] < 100
    food = places.search("", limit=5, near=near, kind="food", db=index)
    assert [r["name"] for r in food] == ["Brick Lane Beigel"]


def test_chip_filters_a_text_query(index):
    got = places.search("tottenham", kind="tube", db=index)
    assert {r["name"] for r in got} == {"Tottenham Hale", "Tottenham Court Road"}


def test_postcode_normalisation():
    assert places.normalize_postcode("sw1a1aa") == "SW1A 1AA"
    assert places.normalize_postcode(" SW1A  1AA ") == "SW1A 1AA"


def test_postcode_is_found_locally(index):
    got = places.search("SW1A 1AA", db=index)
    assert got and got[0]["kind"] == "address"


def test_postcode_falls_back_to_the_resolver(tmp_path, monkeypatch):
    payload = {"status": 200, "result": {
        "postcode": "EC1A 1BB", "latitude": 51.52, "longitude": -0.1,
        "admin_ward": "Farringdon", "admin_district": "City of London",
    }}

    class Fake:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps(payload).encode()

    monkeypatch.setattr(places_search.urllib.request, "urlopen", lambda req, timeout: Fake())
    got = places.search("EC1A 1BB", db=tmp_path / "nope.db")
    assert got[0]["kind"] == "postcode"
    assert got[0]["lat"] == 51.52 and "Farringdon" in got[0]["detail"]


def test_postcode_resolver_failure_is_empty(tmp_path, monkeypatch):
    def boom(req, timeout):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(places_search.urllib.request, "urlopen", boom)
    assert places.search("EC1A 1CC", db=tmp_path / "nope.db") == []


def test_offline_places_are_compact_and_filtered(index):
    got = places.offline_places(limit=10, db=index)
    kinds = {row["kind"] for row in got}
    assert "station" in kinds and "park" in kinds
    assert "supermarket" not in kinds
    assert set(got[0]) == {"name", "kind", "lat", "lon"}


def test_story_ledger_skips_malformed_lines(insta_store):
    stories = social.ledger()
    assert {s.handle for s in stories} == {"alice", "erin", "dave"}
