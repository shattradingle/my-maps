"""Read the people-pins out of insta_map's store.

Read-only, by design: the store is somebody else's writer. This module only ever
opens it with `mode=ro`, and every failure turns into an honest gap (an empty
list plus a reason) instead of an exception the map has to hide.
"""

from __future__ import annotations

import math
import sqlite3
import time
from pathlib import Path

from . import clock, config

#: caption length that survives a phone popup
CAPTION_CHARS = 220


def _store(path: Path | None = None) -> sqlite3.Connection:
    path = path or config.INSTA_STORE
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _iso_to_ts(posted: str | None) -> float | None:
    return clock.epoch(posted)


def _thumb_url(thumb: str | None) -> str:
    if not thumb:
        return ""
    try:
        p = Path(thumb).resolve()
    except OSError:
        return ""
    for prefix, root in (
        ("/media/", config.INSTA_THUMBS.resolve()),
        ("/story-media/", (config.STORY_DIR / "runs").resolve()),
        ("/story-raw/", (config.STORY_DIR / "media").resolve()),
    ):
        try:
            rel = p.relative_to(root)
            return f"{prefix}{rel.as_posix()}"
        except ValueError:
            continue
    return ""


def pins(
    days: float | None = None, sure_only: bool = False, limit: int = 5000,
    path: Path | None = None,
) -> list[dict]:
    """Every placed pin, newest first.

    `days` cuts by posted_at; `sure_only` drops the guesses (confidence below the
    line the map draws as uncertain). Both are display choices, not deletions.
    """
    now = time.time()
    cutoff = now - days * 86400 if days else None
    try:
        con = _store(path)
        cols = {row[1] for row in con.execute("PRAGMA table_info(items)")}
        # older stores predate `source`; the phone still needs a value for it
        source = "source" if "source" in cols else "'post' AS source"
        rows = con.execute(
            "SELECT item_id, person, posted_at, lat, lon, place, confidence, how,"
            f" caption, thumbnail, tagged, {source} FROM items"
            " WHERE lat IS NOT NULL AND lon IS NOT NULL"
            " AND (? = 0 OR COALESCE(confidence, 0) >= ?)"
            " ORDER BY posted_at DESC",
            (1 if sure_only else 0, config.CONF_SURE),
        ).fetchall()
        con.close()
    except sqlite3.Error:  # missing store, locked, schema drift
        return []

    out = []
    for r in rows:
        if len(out) >= max(1, int(limit)):
            break
        ts = _iso_to_ts(r["posted_at"])
        # compare instants, not strings: a "+01:00" stamp and its UTC twin sort
        # differently as text and made the cutoff an hour out in summer
        if cutoff is not None and (ts is None or ts < cutoff):
            continue
        age = None
        if ts is not None:
            age = max(0.0, (now - ts) / 86400.0)
        conf = float(r["confidence"] or 0.0)
        out.append(
            {
                "id": r["item_id"],
                "person": r["person"],
                "lat": float(r["lat"]),
                "lon": float(r["lon"]),
                "place": r["place"] or "",
                "caption": (r["caption"] or "")[:CAPTION_CHARS],
                "posted_at": r["posted_at"] or "",
                "age_days": round(age, 1) if age is not None else None,
                "fresh": age is not None and age <= config.FRESH_DAYS,
                "confidence": round(conf, 2),
                "sure": conf >= config.CONF_SURE,
                "source": r["source"] or "post",
                "how": r["how"] or "",
                "thumb": _thumb_url(r["thumbnail"]),
                "tagged": _json_list(r["tagged"]),
                "url": f"https://www.instagram.com/{r['person']}/",
            }
        )
    return out


def _json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        import json

        val = json.loads(raw)
        return [str(x) for x in val] if isinstance(val, list) else []
    except ValueError:
        return []


def heat(pin_list: list[dict], cell_m: float = 250.0) -> list[dict]:
    """Pins counted into square cells, for the heatmap and for "where is it busy".

    Fixed-size cells in metres, so the weights mean the same thing at every zoom.
    """
    if not pin_list:
        return []
    lat0 = pin_list[0]["lat"]
    dlat = cell_m / 111_320.0
    dlon = cell_m / (111_320.0 * max(0.2, math.cos(math.radians(lat0))))
    cells: dict[tuple[int, int], dict] = {}
    for p in pin_list:
        key = (round(p["lat"] / dlat), round(p["lon"] / dlon))
        c = cells.setdefault(key, {"lat": 0.0, "lon": 0.0, "n": 0, "fresh": 0, "people": set()})
        c["lat"] += p["lat"]
        c["lon"] += p["lon"]
        c["n"] += 1
        c["fresh"] += 1 if p["fresh"] else 0
        c["people"].add(p["person"])
    out = []
    for c in cells.values():
        n = c["n"]
        out.append(
            {
                "lat": round(c["lat"] / n, 5),
                "lon": round(c["lon"] / n, 5),
                "count": n,
                "fresh": c["fresh"],
                "stale": n - c["fresh"],
                "people": len(c["people"]),
            }
        )
    out.sort(key=lambda c: c["count"], reverse=True)
    return out


def people(pin_list: list[dict]) -> list[dict]:
    """One row per person: how many pins, where the middle of them is, how fresh."""
    acc: dict[str, dict] = {}
    for p in pin_list:
        a = acc.setdefault(p["person"], {"person": p["person"], "count": 0, "lat": 0.0,
                                         "lon": 0.0, "places": set(), "fresh": 0,
                                         "last": ""})
        a["count"] += 1
        a["lat"] += p["lat"]
        a["lon"] += p["lon"]
        a["fresh"] += 1 if p["fresh"] else 0
        if p["place"]:
            a["places"].add(p["place"])
        a["last"] = max(a["last"], p["posted_at"])
    out = []
    for a in acc.values():
        out.append(
            {
                "person": a["person"],
                "count": a["count"],
                "fresh": a["fresh"],
                "lat": round(a["lat"] / a["count"], 5),
                "lon": round(a["lon"] / a["count"], 5),
                "places": sorted(a["places"])[:5],
                "last": a["last"],
            }
        )
    out.sort(key=lambda a: (a["count"], a["last"]), reverse=True)
    return out
