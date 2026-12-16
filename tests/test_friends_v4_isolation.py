"""Backend v4: pre-v4 migration and hard isolation of the friends port."""

import sqlite3

from my_maps import friends_db as store
from my_maps import friends_events, friends_server
from my_maps import friends_model as model
from friends_v4_support import call, joined


# ---- migration and isolation ---------------------------------------------


OLD_SCHEMA = """
CREATE TABLE members (
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL, name TEXT NOT NULL,
    emoji TEXT NOT NULL, color TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
    lat REAL, lon REAL, accuracy_m REAL, speed_mps REAL, heading REAL,
    battery_pct INTEGER, charging INTEGER, motion TEXT, place_name TEXT,
    arrived_at INTEGER, status_text TEXT, ghost_mode INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER);
CREATE TABLE pings (
    id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL,
    member_id TEXT NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL,
    speed_mps REAL, motion TEXT, ts INTEGER NOT NULL);
CREATE TABLE fog_cells (
    room_id TEXT NOT NULL, member_id TEXT NOT NULL, gx INTEGER NOT NULL,
    gy INTEGER NOT NULL, first_seen INTEGER NOT NULL,
    PRIMARY KEY (room_id, member_id, gx, gy));
CREATE TABLE linkups (
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL, member_ids TEXT NOT NULL,
    lat REAL NOT NULL, lon REAL NOT NULL, place_name TEXT,
    started_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL);
INSERT INTO members (id, room_id, name, emoji, color, token_hash)
VALUES ('m1', 'r1', 'old', '🙂', '#38BDF8', 'hash');
INSERT INTO pings (room_id, member_id, lat, lon, ts) VALUES ('r1', 'm1', 51.5, -0.1, 1);
"""


def test_a_pre_v4_database_migrates_cleanly(tmp_path):
    path = tmp_path / "friends.db"
    raw = sqlite3.connect(path)
    raw.executescript(OLD_SCHEMA)
    raw.commit()
    raw.close()
    con = store.connect(path)  # must not raise on the missing columns
    member_cols = {row["name"] for row in con.execute("PRAGMA table_info(members)")}
    assert {"battery_updated_at", "device_id", "left_at"} <= member_cols
    ping_cols = {row["name"] for row in con.execute("PRAGMA table_info(pings)")}
    assert "place_name" in ping_cols
    indexes = {row["name"] for row in con.execute("PRAGMA index_list(pings)")}
    assert "pings_room_member_ts" in indexes
    fog_indexes = {row["name"] for row in con.execute("PRAGMA index_list(fog_cells)")}
    assert "fog_cells_room_first_seen" in fog_indexes
    tables = {
        row[0]
        for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {
        "places_geo",
        "member_place_state",
        "place_events",
        "trips",
        "checkins",
    } <= tables
    assert con.execute("SELECT active FROM linkups").fetchall() == []
    # the migrated member still round-trips through the dataclass
    row = con.execute("SELECT * FROM members WHERE id = 'm1'").fetchone()
    assert model.member_from(row).name == "old"
    con.close()


def test_events_room_cap_is_raised():
    assert friends_events.MAX_SUBS_PER_ROOM == 64


def test_friends_backend_carries_no_personal_modules_or_token():
    source = (__import__("pathlib").Path(friends_server.__file__)).read_text().lower()
    for banned in (
        "db.py",
        "pins.py",
        "social.py",
        "stories.py",
        "radar.py",
        "walks.py",
        "fog.py",
        "sync.py",
        "shot.py",
        "apk.py",
        "httpbase",
        "token_path",
    ):
        assert banned not in source, banned
    assert "from .httpbase" not in source


def test_no_squad_strings_anywhere_in_the_friends_backend():
    root = __import__("pathlib").Path(friends_server.__file__).parent
    for path in root.glob("friends_*.py"):
        text = path.read_text().lower()
        assert "squad" not in text, path.name


def test_personal_endpoints_are_absent_from_the_friends_port(
    friends_live, friends_room
):
    token = joined(friends_live, friends_room[1], "a")
    for route in (
        "/v2/delta",
        "/v2/search",
        "/healthz",
        "/f/apk",
        "/f/pins",
        "/studio.js",
        "/f/app/../studio.js",
        "/f/app/net.js",
    ):
        status, _body = call(friends_live, "GET", route, token=token)
        assert status == 404, route


def test_mobile_pwa_assets_are_served_on_friends_port(friends_live):
    import urllib.request

    for route, ctype in (
        ("/", "text/html"),
        ("/manifest.webmanifest", "application/manifest+json"),
        ("/f/app/app.css", "text/css"),
        ("/f/app/app.js", "application/javascript"),
        ("/f/app/icon.png", "image/png"),
        ("/f/app/maplibre-gl.js", "application/javascript"),
        ("/f/app/maplibre-gl.css", "text/css"),
    ):
        with urllib.request.urlopen(f"{friends_live}{route}", timeout=5) as resp:
            assert resp.status == 200, route
            assert ctype in (resp.headers.get("Content-Type") or ""), route
            assert len(resp.read()) > 100, route
