import sqlite3
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from my_maps import config, db, server


@pytest.fixture(autouse=True)
def _never_touch_the_real_store(tmp_path, monkeypatch):
    """No test may write to the map that lives on this machine."""
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "mymaps.db")
    monkeypatch.setattr(config, "TOKEN_PATH", tmp_path / "token")


@pytest.fixture(autouse=True)
def _cold_fog_cache():
    """The fog cache is process-wide: a mocked render must not leak into the
    next test that asks for real bytes."""
    server.clear_fog()
    yield
    server.clear_fog()


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Every test runs in its own data dir, so nothing touches the real map."""
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "mymaps.db")
    monkeypatch.setattr(config, "TOKEN_PATH", tmp_path / "token")
    return tmp_path


@pytest.fixture()
def insta_store(tmp_path, monkeypatch):
    """A tiny stand-in for insta_map's store, with the columns pins.py reads."""
    path = tmp_path / "store.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE items (
            item_id TEXT PRIMARY KEY, person TEXT, posted_at TEXT, lat REAL, lon REAL,
            place TEXT, confidence REAL, how TEXT, caption TEXT, thumbnail TEXT,
            tagged TEXT
        );
        """
    )
    rows = [
        (
            "a",
            "fresh_person",
            "2026-12-01T10:00:00+00:00",
            51.5888,
            -0.0740,
            "Tottenham",
            0.9,
            "sign",
            "a shop",
            "",
            '["friend"]',
        ),
        (
            "b",
            "guess_person",
            "2026-12-05T10:00:00+00:00",
            51.5900,
            -0.0700,
            "Seven Sisters",
            0.3,
            "ocr",
            "",
            "",
            "[]",
        ),
        (
            "c",
            "old_person",
            "2026-01-02T10:00:00+00:00",
            51.5000,
            -0.1200,
            "Soho",
            0.8,
            "tag",
            "",
            "",
            "[]",
        ),
        (
            "d",
            "nowhere",
            "2026-12-01T10:00:00+00:00",
            None,
            None,
            "",
            0.9,
            "",
            "",
            "",
            "[]",
        ),
    ]
    con.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    monkeypatch.setattr(config, "INSTA_STORE", path)
    return path


@pytest.fixture()
def live(home, insta_store):
    """A real server on a real socket, against a fixture store."""
    con = db.connect()
    handler = type("T", (server.Handler,), {"con": con, "lock": threading.Lock()})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base
    httpd.shutdown()
    httpd.server_close()
    con.close()


# ---- friend-room fixtures shared by the v4 modules ------------------------


@pytest.fixture()
def friends_con(tmp_path):
    from my_maps import friends_db

    connection = friends_db.connect(tmp_path / "friends.db")
    yield connection
    connection.close()


@pytest.fixture()
def friends_room(friends_con):
    from my_maps import friends_db

    return friends_db.create_room(friends_con, "the mandem", "ABCD-1234")


@pytest.fixture()
def friends_live(friends_con):
    import threading
    from http.server import ThreadingHTTPServer

    from my_maps import friends_server

    for limiter in (
        friends_server.JOIN_LIMITER,
        friends_server.TOKEN_LIMITER,
        friends_server.WRITE_LIMITER,
        friends_server.READ_LIMITER,
        friends_server.STATE_LIMITER,
        friends_server.GEOFENCE_LIMITER,
    ):
        limiter.clear()
    handler = type(
        "FriendsHandler",
        (friends_server.Handler,),
        {"con": friends_con, "lock": threading.Lock()},
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()
    friends_server.READ_LIMITER.clear()
    friends_server.STATE_LIMITER.clear()
    friends_server.GEOFENCE_LIMITER.clear()


@pytest.fixture()
def search_db(tmp_path, monkeypatch):
    import sqlite3

    from my_maps import offline, places

    path = tmp_path / "search.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE places (id INTEGER PRIMARY KEY, name TEXT, kind TEXT, lat REAL,
            lon REAL, detail TEXT, hours TEXT, postcode TEXT);
        CREATE VIRTUAL TABLE places_fts USING fts5(name, detail, content='places',
            content_rowid='id');
        """
    )
    rows = [
        (
            "HOKO Cafe",
            "cafe",
            51.5246,
            -0.0715,
            "224 Brick Lane",
            "Mo-Su 08:00-20:00",
            "E1 6PU",
        ),
        ("Brick Lane Beigel", "bakery", 51.5249, -0.0720, "159 Brick Lane", "", ""),
        ("Somewhere", "address", 51.5010, -0.1416, "1 Downing Street", "", "SW1A 1AA"),
        ("Victoria Park", "park", 51.5360, -0.0390, "", "", ""),
    ]
    con.executemany(
        "INSERT INTO places (name, kind, lat, lon, detail, hours, postcode)"
        " VALUES (?,?,?,?,?,?,?)",
        rows,
    )
    con.execute(
        "INSERT INTO places_fts(rowid, name, detail)"
        " SELECT id, name, detail FROM places"
    )
    con.commit()
    con.close()
    monkeypatch.setattr(places, "SEARCH_DB", path)
    monkeypatch.setattr(offline, "SEARCH_DB", path)
    return path
