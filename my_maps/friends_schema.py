"""Friend-room DDL: the whole schema in one place, applied idempotently."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY, name TEXT NOT NULL,
    invite_code_hash TEXT NOT NULL UNIQUE, invite_code_hint TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL, name TEXT NOT NULL,
    emoji TEXT NOT NULL, color TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
    lat REAL, lon REAL, accuracy_m REAL, speed_mps REAL, heading REAL,
    battery_pct INTEGER, charging INTEGER, motion TEXT, place_name TEXT,
    arrived_at INTEGER, status_text TEXT, ghost_mode INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER, device_id TEXT, left_at INTEGER);
CREATE INDEX IF NOT EXISTS members_room ON members(room_id);
CREATE INDEX IF NOT EXISTS members_token ON members(token_hash);
CREATE TABLE IF NOT EXISTS pings (
    id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL,
    member_id TEXT NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL,
    speed_mps REAL, motion TEXT, ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS pings_room_ts ON pings(room_id, ts);
CREATE TABLE IF NOT EXISTS fog_cells (
    room_id TEXT NOT NULL, member_id TEXT NOT NULL, gx INTEGER NOT NULL,
    gy INTEGER NOT NULL, first_seen INTEGER NOT NULL,
    PRIMARY KEY (room_id, member_id, gx, gy)
);
CREATE TABLE IF NOT EXISTS linkups (
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL, member_ids TEXT NOT NULL,
    lat REAL NOT NULL, lon REAL NOT NULL, place_name TEXT,
    started_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS bumps (
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL, from_id TEXT NOT NULL,
    to_id TEXT NOT NULL, emoji TEXT NOT NULL, text TEXT NOT NULL DEFAULT '',
    lat REAL, lon REAL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS spots (
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL, member_id TEXT NOT NULL,
    name TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'spot', lat REAL NOT NULL,
    lon REAL NOT NULL, created_at INTEGER NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS spot_likes (
    spot_id TEXT NOT NULL, member_id TEXT NOT NULL, created_at INTEGER NOT NULL,
    PRIMARY KEY (spot_id, member_id)
);
CREATE TABLE IF NOT EXISTS places_geo (
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL, name TEXT NOT NULL,
    kind TEXT NOT NULL, icon TEXT NOT NULL DEFAULT '', lat REAL NOT NULL,
    lon REAL NOT NULL, radius_m REAL NOT NULL, created_by TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS places_geo_room ON places_geo(room_id);
CREATE TABLE IF NOT EXISTS member_place_state (
    room_id TEXT NOT NULL, member_id TEXT NOT NULL, place_id TEXT NOT NULL,
    entered_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    PRIMARY KEY (room_id, member_id, place_id)
);
CREATE TABLE IF NOT EXISTS place_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL,
    member_id TEXT NOT NULL, place_id TEXT NOT NULL, place_name TEXT NOT NULL,
    event_type TEXT NOT NULL, ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS place_events_room_ts ON place_events(room_id, ts);
CREATE TABLE IF NOT EXISTS trips (
    member_id TEXT PRIMARY KEY, room_id TEXT NOT NULL,
    dest_name TEXT NOT NULL, dest_lat REAL NOT NULL, dest_lon REAL NOT NULL,
    mode TEXT NOT NULL, eta_ts INTEGER NOT NULL, remaining_m REAL NOT NULL,
    started_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS trips_room ON trips(room_id);
CREATE TABLE IF NOT EXISTS checkins (
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL, member_id TEXT NOT NULL,
    place_name TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
    lat REAL NOT NULL, lon REAL NOT NULL, ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS checkins_room_ts ON checkins(room_id, ts);

CREATE TABLE IF NOT EXISTS place_reviews (
    id         TEXT PRIMARY KEY,
    room_id    TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    place_key  TEXT NOT NULL,
    author     TEXT NOT NULL,
    rating     INTEGER NOT NULL,
    text       TEXT NOT NULL DEFAULT '',
    tags       TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS place_reviews_room_key ON place_reviews(room_id, place_key, created_at);
"""

#: never index a column that _migrate adds here: an existing DB reaches this
#: SCHEMA before the ALTER TABLE, so the CREATE INDEX would fail on open.
MIGRATED_COLUMNS = {"members": ("battery_updated_at",), "pings": ("place_name",)}
