"""The delta stream: what the phone learns, in what order, and what it forgets."""

import sqlite3

import pytest

from my_maps import config, db, sync


@pytest.fixture()
def store(tmp_path, monkeypatch):
    path = tmp_path / "store.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE items (
            item_id TEXT PRIMARY KEY, person TEXT, posted_at TEXT, placed_at TEXT,
            pulled_at TEXT, lat REAL, lon REAL, place TEXT, caption TEXT,
            thumbnail TEXT, confidence REAL, how TEXT
        );
        """
    )
    rows = [
        ("p1", "ana", "2026-12-01T10:00:00+00:00", "2026-12-01T10:05:00+00:00",
         "2026-12-01T10:05:00+00:00", 51.5888, -0.0740, "Tottenham", "shop", "/tmp/t1.jpg", 0.9, "sign"),
        ("p2", "ben", "2026-12-02T10:00:00+00:00", "2026-12-02T10:05:00+00:00",
         "2026-12-02T10:05:00+00:00", 51.5900, -0.0700, "Seven Sisters", "", "/tmp/t2.jpg", 0.4, "ocr"),
    ]
    con.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    monkeypatch.setattr(config, "INSTA_STORE", path)
    return path


def test_first_sync_sends_everything(store):
    con = db.connect()
    out = sync.delta(con, 0)
    assert {p["id"] for p in out["pins"]} == {"p1", "p2"}
    assert out["cursor"] > 0
    assert {p["handle"] for p in out["people"]} == {"ana", "ben"}
    assert out["places"]
    con.close()


def test_second_sync_sends_nothing(store):
    con = db.connect()
    first = sync.delta(con, 0)
    second = sync.delta(con, first["cursor"])
    assert second["pins"] == []
    assert second["people"] == []
    assert second["cursor"] == first["cursor"]
    con.close()


def test_a_removed_item_arrives_as_a_tombstone(store):
    con = db.connect()
    first = sync.delta(con, 0)
    cursor = first["cursor"]

    scratch = sqlite3.connect(store)
    scratch.execute("DELETE FROM items WHERE item_id='p2'")
    scratch.commit()
    scratch.close()

    second = sync.delta(con, cursor)
    dead = [p for p in second["pins"] if p["deleted"]]
    assert [p["id"] for p in dead] == ["p2"]
    assert all(p["lat"] == 0.0 for p in dead)
    con.close()


def test_a_tombstone_is_sent_once(store):
    con = db.connect()
    sync.delta(con, 0)
    scratch = sqlite3.connect(store)
    scratch.execute("DELETE FROM items WHERE item_id='p2'")
    scratch.commit()
    scratch.close()

    first = sync.delta(con, 0)
    again = sync.delta(con, first["cursor"])
    assert [p for p in again["pins"] if p["deleted"]] == []
    con.close()


def test_freshness_follows_the_window(store):
    con = db.connect()
    pins = sync.pin_rows()
    assert all(p["fresh"] for p in pins)
    con.close()


def test_confidence_decides_sure(store):
    pins = {p["id"]: p for p in sync.pin_rows()}
    assert pins["p1"]["sure"] is True
    assert pins["p2"]["sure"] is False


def test_thumb_lookup_survives_a_missing_file(store):
    assert sync.thumb_path("p1") is None
    assert sync.thumb_path("nope") is None


def test_delta_on_a_missing_store_is_empty_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "INSTA_STORE", tmp_path / "nope.db")
    con = db.connect()
    out = sync.delta(con, 0)
    assert out["pins"] == [] and out["people"] == []
    con.close()


def test_a_page_never_cuts_a_revision_in_half():
    rows = [
        {"id": "a", "updated_at": 5},
        {"id": "b", "updated_at": 5},
        {"id": "c", "updated_at": 6},
    ]
    page, more = sync._page(rows, 1)
    assert [r["id"] for r in page] == ["a", "b"]
    assert more is True


def test_pagination_walks_every_pin_once(store):
    con = db.connect()
    first = sync.delta(con, 0, limit=1)
    assert len(first["pins"]) == 1
    second = sync.delta(con, first["cursor"], limit=1)
    assert len(second["pins"]) == 1
    third = sync.delta(con, second["cursor"], limit=1)
    assert third["pins"] == []
    seen = {p["id"] for p in first["pins"] + second["pins"]}
    assert seen == {"p1", "p2"}
    con.close()


def test_only_the_page_that_was_sent_is_remembered(store):
    con = db.connect()
    sync.delta(con, 0, limit=1)
    remembered = con.execute(
        "SELECT ref FROM sync_ledger WHERE kind='pins'"
    ).fetchall()
    assert len(remembered) == 1
    con.close()


def test_a_high_revision_in_one_kind_does_not_skip_another_kind(tmp_path, monkeypatch):
    path = tmp_path / "store.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE items (
            item_id TEXT PRIMARY KEY, person TEXT, posted_at TEXT, placed_at TEXT,
            pulled_at TEXT, lat REAL, lon REAL, place TEXT, caption TEXT,
            thumbnail TEXT, confidence REAL, how TEXT
        );
        """
    )
    con.executemany(
        "INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("p1", "ana", "2026-12-01T10:00:00+00:00", "2026-12-01T10:05:00+00:00",
             "2026-12-01T10:05:00+00:00", 51.5, -0.1, "One Place", "", "", 0.9, "sign"),
            ("p2", "ben", "2027-01-01T10:00:00+00:00", "2027-01-01T10:05:00+00:00",
             "2027-01-01T10:05:00+00:00", 51.6, -0.2, "One Place", "", "", 0.9, "sign"),
        ],
    )
    con.commit()
    con.close()
    monkeypatch.setattr(config, "INSTA_STORE", path)
    fresh = db.connect()
    first = sync.delta(fresh, 0, limit=1)
    second = sync.delta(fresh, first["cursor"], limit=1)
    assert "p2" in {p["id"] for p in second["pins"]}
    fresh.close()
