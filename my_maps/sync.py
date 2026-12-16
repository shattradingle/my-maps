"""What the phone is allowed to know, and how it learns about change.

The people data is somebody else's store, read-only. This module turns it into a
delta stream with a cursor and real tombstones, so the phone can sync by asking
"what changed since X" instead of downloading the world every time.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from . import clock, config, social

LEDGER = """
CREATE TABLE IF NOT EXISTS sync_ledger (
    kind  TEXT NOT NULL,
    ref   TEXT NOT NULL,
    rev   INTEGER NOT NULL,
    PRIMARY KEY (kind, ref)
);
"""


def ledger(con: sqlite3.Connection) -> None:
    con.executescript(LEDGER)


def _rev(placed_at: str | None, posted_at: str | None, pulled_at: str | None) -> int:
    for stamp in (placed_at, posted_at, pulled_at):
        ts = clock.epoch(stamp)
        if ts is not None:
            return int(ts)
    return 0


def pin_rows(store: Path | None = None) -> list[dict]:
    """Every placed pin, with the revision the phone syncs against."""
    store = store or config.INSTA_STORE
    path = Path(store)
    if not path.exists():
        return []
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(items)")}
        # a store written before `source` existed still syncs, as a plain post
        source = "source" if "source" in cols else "'post' AS source"
        rows = con.execute(
            "SELECT item_id, person, lat, lon, place, caption, thumbnail, posted_at,"
            f" placed_at, pulled_at, confidence, how, {source} FROM items"
            " WHERE lat IS NOT NULL AND lon IS NOT NULL"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()

    now = time.time()
    out = []
    for r in rows:
        rev = _rev(r["placed_at"], r["posted_at"], r["pulled_at"])
        age_days = None
        ts = clock.epoch(r["posted_at"])
        if ts is not None:
            age_days = (now - ts) / 86400.0
        conf = float(r["confidence"] or 0.0)
        out.append(
            {
                "id": r["item_id"],
                "person": r["person"],
                "lat": float(r["lat"]),
                "lon": float(r["lon"]),
                "place": r["place"] or "",
                "caption": (r["caption"] or "")[:220],
                "thumb": r["item_id"] if r["thumbnail"] else "",
                "posted_at": r["posted_at"] or "",
                "source": r["source"] or "post",
                "confidence": round(conf, 2),
                "how": r["how"] or "",
                "sure": conf >= config.CONF_SURE,
                "fresh": age_days is not None and age_days <= config.FRESH_DAYS,
                "updated_at": rev,
                "deleted": False,
            }
        )
    return out


def person_rows(pin_list: list[dict], watchlist: set[str] | None = None) -> list[dict]:
    watch = watchlist or set()
    acc: dict[str, dict] = {}
    for p in pin_list:
        a = acc.setdefault(
            p["person"],
            {"handle": p["person"], "count": 0, "lat": 0.0, "lon": 0.0, "last": "", "rev": 0},
        )
        a["count"] += 1
        a["lat"] += p["lat"]
        a["lon"] += p["lon"]
        a["last"] = max(a["last"], p["posted_at"])
        a["rev"] = max(a["rev"], p["updated_at"])
    for a in acc.values():
        a["lat"] = round(a["lat"] / a["count"], 5)
        a["lon"] = round(a["lon"] / a["count"], 5)
        a["updated_at"] = a["rev"]
        a["is_watchlist"] = a["handle"] in watch
        a["deleted"] = False
        a.pop("rev")
    return sorted(acc.values(), key=lambda a: a["count"], reverse=True)


def place_rows(pin_list: list[dict]) -> list[dict]:
    acc: dict[str, dict] = {}
    for p in pin_list:
        if not p["place"]:
            continue
        key = f"{p['place']}|{round(p['lat'], 3)}|{round(p['lon'], 3)}"
        a = acc.setdefault(
            key,
            {"id": key, "name": p["place"], "lat": p["lat"], "lon": p["lon"], "count": 0, "rev": 0},
        )
        a["count"] += 1
        a["rev"] = max(a["rev"], p["updated_at"])
    out = []
    for a in acc.values():
        a["updated_at"] = a["rev"]
        a["deleted"] = False
        a.pop("rev")
        out.append(a)
    return sorted(out, key=lambda a: a["count"], reverse=True)


def tombstones(
    con: sqlite3.Connection, kind: str, live_ids: set[str], now: int | None = None,
) -> list[dict]:
    """Ids the phone was told about and must now forget."""
    now = now or int(time.time())
    seen = {
        row[0]
        for row in con.execute("SELECT ref FROM sync_ledger WHERE kind=?", (kind,)).fetchall()
    }
    gone = seen - live_ids
    for ref in gone:
        con.execute("DELETE FROM sync_ledger WHERE kind=? AND ref=?", (kind, ref))
    con.commit()
    return [{"id": ref, "updated_at": now, "deleted": True} for ref in sorted(gone)]


def remember(con: sqlite3.Connection, kind: str, rows: list[dict]) -> None:
    con.executemany(
        "INSERT INTO sync_ledger (kind, ref, rev) VALUES (?,?,?)"
        " ON CONFLICT(kind, ref) DO UPDATE SET rev=excluded.rev",
        [(kind, str(r.get("id") or r.get("handle")), int(r["updated_at"])) for r in rows],
    )
    con.commit()


def _page(rows: list[dict], limit: int) -> tuple[list[dict], bool]:
    """One page, in revision order, never cutting a revision in half.

    Slicing at `limit` and then asking for "everything newer than the last row"
    loses every other row that shares that row's timestamp. Keeping the whole
    tie group makes the next cursor safe: it is the last row actually sent, so
    the next request neither repeats nor skips a pin.
    """
    ordered = sorted(rows, key=lambda row: row["updated_at"])
    if len(ordered) <= limit:
        return ordered, False
    boundary = ordered[limit - 1]["updated_at"]
    page = [row for row in ordered if row["updated_at"] <= boundary]
    return page, len(page) < len(ordered)


def delta(
    con: sqlite3.Connection,
    since: int,
    limit: int = 2000,
    store: Path | None = None,
    now: int | None = None,
) -> dict:
    """Rows changed after `since`, plus the given tombstones, plus a new cursor."""
    ledger(con)
    pin_list = pin_rows(store)
    watch = {
        handle for handle, person in social.people(store).items() if person.is_watchlist
    }
    people = person_rows(pin_list, watch)
    places = place_rows(pin_list)

    dead_pins = tombstones(con, "pins", {p["id"] for p in pin_list}, now)
    dead_people = tombstones(con, "people", {p["handle"] for p in people}, now)

    new_pins = [p for p in pin_list if p["updated_at"] > since]
    new_people = [p for p in people if p["updated_at"] > since]
    new_places = [p for p in places if p["updated_at"] > since]
    dead_pins = [p for p in dead_pins if p["updated_at"] > since]
    dead_people = [p for p in dead_people if p["updated_at"] > since]

    new_pins, pins_more = _page(new_pins, limit)
    new_people, people_more = _page(new_people, limit)
    new_places, places_more = _page(new_places, limit)

    # Only what this response actually carried. Remembering the rows a limit
    # truncated would make the tombstone check treat unseen pins as known.
    remember(con, "pins", new_pins)
    remember(con, "people", new_people)

    marks = [since]
    marks += [p["updated_at"] for p in new_pins]
    marks += [p["updated_at"] for p in new_people]
    marks += [p["updated_at"] for p in new_places]
    marks += [p["updated_at"] for p in dead_pins + dead_people]

    cursor = max(marks)
    # A kind that still has rows pushes the cursor back to its own boundary.
    # Otherwise a high revision in places/people would skip the pins still
    # waiting on a later page.
    for page, more in ((new_pins, pins_more), (new_people, people_more),
                       (new_places, places_more)):
        if more and page:
            cursor = min(cursor, page[-1]["updated_at"])

    return {
        "cursor": cursor,
        "pins": new_pins + [dict(p, person="", lat=0.0, lon=0.0) for p in dead_pins],
        "people": new_people + [dict(p, lat=0.0, lon=0.0) for p in dead_people],
        "places": new_places,
        "zones": social.zones(store),
    }


def thumb_path(item_id: str, store: Path | None = None) -> Path | None:
    """The cached copy of an item's picture, if the collector kept one."""
    store = Path(store or config.INSTA_STORE)
    if not store.exists():
        return None
    con = sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=10)
    try:
        row = con.execute(
            "SELECT thumbnail FROM items WHERE item_id=?", (item_id,)
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    if not row or not row[0]:
        return None
    path = Path(row[0])
    return path if path.is_file() else None
