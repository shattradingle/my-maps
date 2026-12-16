"""The four radar buckets: live, recent, habit and spikes.

Pure assembly over dataclasses handed in by social.py. Distance is computed
before anything else, because "nearby" is the whole point and a far pin must
never leak into a close answer.
"""

from __future__ import annotations

import math
from collections import Counter
from datetime import UTC, datetime

from . import places, social

LIVE_HOURS = 24.0
RECENT_DAYS = 14.0
SPIKE_HOURS = 72.0
SPIKE_DAYS = 7.0
HABIT_RADIUS_HOURS = 3
CELL_M = 250.0
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _haversine(centre: tuple[float, float], lat: float, lon: float) -> float:
    return round(places.distance_m(centre[0], centre[1], lat, lon))


def _age_hours(ts: float | None, now: float) -> float | None:
    if ts is None:
        return None
    return round(max(0.0, (now - ts) / 3600.0), 1)


def _in_radius(centre: tuple[float, float], lat: float | None, lon: float | None,
               radius_m: float) -> bool:
    if lat is None or lon is None:
        return False
    return _haversine(centre, lat, lon) <= radius_m


def _flag(handle: str, watch: set[str], people: dict[str, social.Person]) -> bool:
    person = people.get(handle)
    return handle in watch or bool(person and person.is_watchlist)


def _common_row(
    centre: tuple[float, float], handle: str, lat: float, lon: float,
    watch: set[str], people: dict[str, social.Person],
    statuses: dict[str, str], taste: dict[str, bool],
) -> dict:
    return {
        "handle": handle,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "distance_m": _haversine(centre, lat, lon),
        "is_watchlist": _flag(handle, watch, people),
        "status": statuses.get(handle, "seen"),
        "taste_pass": bool(taste.get(handle)),
    }


def live_bucket(
    centre: tuple[float, float], radius_m: float, now: float,
    items: list[social.Item], stories: list[social.Story],
    watch: set[str], people: dict[str, social.Person],
    statuses: dict[str, str], taste: dict[str, bool],
) -> tuple[list[dict], set[tuple[str, str]]]:
    """Stories posted in the last 24 hours, newest first, then nearest."""
    cutoff = now - LIVE_HOURS * 3600
    seen: set[tuple[str, str]] = set()
    rows: list[dict] = []
    for story in stories:
        if story.ts < cutoff or not _in_radius(centre, story.lat, story.lon, radius_m):
            continue
        seen.add((story.handle, story.story_id))
        row = _common_row(centre, story.handle, story.lat, story.lon,
                          watch, people, statuses, taste)
        row.update(
            age_hours=_age_hours(story.ts, now),
            place=story.label,
            tier=story.tier,
            confidence=None,
            source="story",
            thumb=social.thumb_url(story.thumb),
        )
        rows.append(row)
    for item in items:
        if item.source != "story" or item.ts is None or item.ts < cutoff:
            continue
        if not _in_radius(centre, item.lat, item.lon, radius_m):
            continue
        short = item.item_id.rsplit(":", 1)[-1]
        if (item.person, short) in seen:
            continue
        row = _common_row(centre, item.person, item.lat, item.lon,
                          watch, people, statuses, taste)
        row.update(
            age_hours=_age_hours(item.ts, now),
            place=item.place,
            tier="",
            confidence=round(item.confidence, 2),
            source="story",
            thumb=social.thumb_url(item.thumbnail),
        )
        rows.append(row)
    rows.sort(key=lambda r: (r["age_hours"], r["distance_m"]))
    return rows, seen


def recent_bucket(
    centre: tuple[float, float], radius_m: float, now: float,
    items: list[social.Item], skip: set[tuple[str, str]],
    watch: set[str], people: dict[str, social.Person],
    statuses: dict[str, str], taste: dict[str, bool],
) -> list[dict]:
    """Posts, tags and older stories from the last 14 days, newest first."""
    cutoff = now - RECENT_DAYS * 86400
    rows: list[dict] = []
    for item in items:
        if item.source not in social.PLACED_SOURCES or item.ts is None:
            continue
        if item.ts < cutoff or not _in_radius(centre, item.lat, item.lon, radius_m):
            continue
        short = item.item_id.rsplit(":", 1)[-1]
        if (item.person, short) in skip:
            continue
        row = _common_row(centre, item.person, item.lat, item.lon,
                          watch, people, statuses, taste)
        row.update(
            age_hours=_age_hours(item.ts, now),
            place=item.place,
            confidence=round(item.confidence, 2),
            source=item.source,
            thumb=social.thumb_url(item.thumbnail),
        )
        rows.append(row)
    rows.sort(key=lambda r: (r["age_hours"], r["distance_m"]))
    return rows


def _match_window(ts: float, dow: int, hour: int) -> bool:
    stamp = datetime.fromtimestamp(ts, UTC)
    day_ok = (stamp.weekday() - dow) % 7 in (0, 1, 6)
    diff = abs(stamp.hour - hour)
    return day_ok and min(diff, 24 - diff) <= HABIT_RADIUS_HOURS


def _window_label(stamps: list[datetime]) -> str:
    days = sorted({s.weekday() for s in stamps})
    hours = [s.hour for s in stamps]
    if not days or not hours:
        return ""
    first, last = DAY_NAMES[days[0]], DAY_NAMES[days[-1]]
    return f"{first}-{last} {min(hours):02d}:00-{max(hours):02d}:00"


def habit_bucket(
    centre: tuple[float, float], radius_m: float, dow: int, hour: int,
    items: list[social.Item],
) -> list[dict]:
    """People who are reliably in this box at this time of the week."""
    by_person: dict[str, list[social.Item]] = {}
    for item in items:
        if item.ts is None or not _in_radius(centre, item.lat, item.lon, radius_m):
            continue
        by_person.setdefault(item.person, []).append(item)
    rows = []
    for handle, person_items in by_person.items():
        hits = [i for i in person_items if _match_window(i.ts, dow, hour)]
        if len(hits) < 2:
            continue
        stamps = [datetime.fromtimestamp(i.ts, UTC) for i in hits if i.ts]
        lat = sum(i.lat for i in hits) / len(hits)
        lon = sum(i.lon for i in hits) / len(hits)
        places_count = Counter(i.place for i in person_items if i.place)
        rows.append(
            {
                "handle": handle,
                "hits": len(hits),
                "usual_window": _window_label(stamps),
                "top_place": places_count.most_common(1)[0][0] if places_count else "",
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "distance_m": _haversine(centre, lat, lon),
            }
        )
    rows.sort(key=lambda r: (-r["hits"], r["distance_m"]))
    return rows


def _parse_alert(key: str) -> tuple[list[str], float, float] | None:
    if "@" not in key:
        return None
    handles, coord = key.rsplit("@", 1)
    if "_" not in coord:
        return None
    lat_text, lon_text = coord.split("_", 1)
    try:
        return ([h for h in handles.split("+") if h], float(lat_text), float(lon_text))
    except ValueError:
        return None


def _alert_rows(centre: tuple[float, float], radius_m: float, now: float,
                alerts: dict[str, float]) -> list[dict]:
    rows = []
    for key, epoch in alerts.items():
        parsed = _parse_alert(key)
        if parsed is None:
            continue
        handles, lat, lon = parsed
        if not _in_radius(centre, lat, lon, radius_m):
            continue
        age = _age_hours(epoch, now)
        if age is None or age > SPIKE_HOURS:
            continue
        rows.append(
            {
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "distance_m": _haversine(centre, lat, lon),
                "handles": handles,
                "count": len(handles),
                "age_hours": age,
                "label": "hotspot",
                "source": "alert",
            }
        )
    return rows


def _cell_rows(centre: tuple[float, float], radius_m: float, now: float,
               items: list[social.Item]) -> list[dict]:
    cutoff = now - SPIKE_DAYS * 86400
    lat0 = centre[0]
    dlat = CELL_M / 111_320.0
    dlon = CELL_M / (111_320.0 * max(0.2, abs(math.cos(math.radians(lat0)))))
    cells: dict[tuple[int, int], dict] = {}
    for item in items:
        if item.ts is None or item.ts < cutoff:
            continue
        if not _in_radius(centre, item.lat, item.lon, radius_m):
            continue
        key = (round(item.lat / dlat), round(item.lon / dlon))
        cell = cells.setdefault(key, {"lat": 0.0, "lon": 0.0, "n": 0,
                                      "people": set(), "newest": item.ts})
        cell["lat"] += item.lat
        cell["lon"] += item.lon
        cell["n"] += 1
        cell["people"].add(item.person)
        cell["newest"] = max(cell["newest"], item.ts)
    rows = []
    for cell in cells.values():
        if len(cell["people"]) < 2:
            continue
        lat, lon = cell["lat"] / cell["n"], cell["lon"] / cell["n"]
        rows.append(
            {
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "distance_m": _haversine(centre, lat, lon),
                "handles": sorted(cell["people"]),
                "count": len(cell["people"]),
                "age_hours": _age_hours(cell["newest"], now),
                "label": "",
                "source": "cell",
            }
        )
    return rows


def spikes_bucket(centre: tuple[float, float], radius_m: float, now: float,
                  alerts: dict[str, float], items: list[social.Item]) -> list[dict]:
    rows = _alert_rows(centre, radius_m, now, alerts) + _cell_rows(
        centre, radius_m, now, items
    )
    seen: set[tuple[float, float]] = set()
    unique = []
    for row in rows:
        key = (row["lat"], row["lon"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    unique.sort(key=lambda r: (-r["count"], r["age_hours"]))
    return unique
