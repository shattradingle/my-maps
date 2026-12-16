"""The Nearby Radar, the Going Out briefing, and one person's dossier.

Orchestration only: read the stores through social.py, let radar_buckets do the
distance and time maths, and hand back plain dicts the phone can draw.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime

from . import places, social, transit
from .radar_buckets import (
    DAY_NAMES,
    habit_bucket,
    live_bucket,
    recent_bucket,
    spikes_bucket,
)

__all__ = ["DAY_NAMES", "brief", "person", "radar"]


def _keep(
    handle: str | list[str],
    filt: str,
    watch: set[str],
    statuses: dict[str, str],
    taste: dict[str, bool],
    is_watchlist: bool = False,
) -> bool:
    handles = [handle] if isinstance(handle, str) else handle
    if filt == "watchlist":
        return is_watchlist or any(h in watch for h in handles)
    if filt == "taste":
        return any(taste.get(h) for h in handles)
    if filt == "met":
        return any(statuses.get(h) == "met" for h in handles)
    return True


def radar(
    lat: float,
    lon: float,
    radius_m: float = 3000,
    mode: str = "all",
    filter: str = "all",
    hour: int | None = None,
    dow: int | None = None,
    notes: dict[str, dict] | None = None,
) -> dict:
    """The four buckets, already filtered. `mode` chooses which are computed."""
    now = social.now_ts()
    centre = (lat, lon)
    items = social.items()
    stories = social.ledger()
    people = social.people()
    watch = social.watchlist() | {
        handle for handle, person in people.items() if person.is_watchlist
    }
    statuses = {
        handle: row.get("status", "seen") for handle, row in (notes or {}).items()
    }
    filt = filter
    taste = social.taste_map()
    hour = datetime.now(UTC).hour if hour is None else hour
    dow = datetime.now(UTC).weekday() if dow is None else dow

    live: list[dict] = []
    recent: list[dict] = []
    habit: list[dict] = []
    spikes: list[dict] = []
    skip: set[tuple[str, str]] = set()
    if mode in ("all", "live", "recent"):
        # recent only needs live for its de-dupe keys; it does not return live rows
        live, skip = live_bucket(
            centre, radius_m, now, items, stories, watch, people, statuses, taste
        )
        live = (
            [
                r
                for r in live
                if _keep(r["handle"], filt, watch, statuses, taste, r["is_watchlist"])
            ]
            if mode in ("all", "live")
            else []
        )
    if mode in ("all", "recent"):
        recent = recent_bucket(
            centre, radius_m, now, items, skip, watch, people, statuses, taste
        )
        recent = [
            r
            for r in recent
            if _keep(r["handle"], filt, watch, statuses, taste, r["is_watchlist"])
        ]
    if mode in ("all", "habit"):
        habit = [
            r
            for r in habit_bucket(centre, radius_m, dow, hour, items)
            if _keep(r["handle"], filt, watch, statuses, taste)
        ]
    if mode in ("all", "spikes"):
        spikes = [
            r
            for r in spikes_bucket(
                centre, radius_m, now, social.cluster_alerts(), items
            )
            if _keep(r["handles"], filt, watch, statuses, taste)
        ]
    return {
        "ok": True,
        "center": {"lat": lat, "lon": lon},
        "radius_m": radius_m,
        "mode": mode,
        "filter": filt,
        "live": live,
        "recent": recent,
        "habit": habit,
        "spikes": spikes,
        "counts": {
            "live": len(live),
            "recent": len(recent),
            "habit": len(habit),
            "spikes": len(spikes),
        },
    }


def _minutes(route_result: dict) -> int | None:
    if not route_result.get("ok"):
        return None
    return max(1, round(route_result.get("seconds", 0) / 60))


def _avoid_rows(to_pt: tuple[float, float], notes: dict[str, dict]) -> list[dict]:
    avoid_handles = {h for h, row in notes.items() if row.get("status") == "avoid"}
    if not avoid_handles:
        return []
    rows = []
    for item in social.items():
        if item.person not in avoid_handles or item.ts is None:
            continue
        if not _in_reach(to_pt, item.lat, item.lon):
            continue
        rows.append(
            {
                "handle": item.person,
                "place": item.place,
                "distance_m": round(
                    places.distance_m(to_pt[0], to_pt[1], item.lat, item.lon)
                ),
                "last_seen": item.posted_at,
            }
        )
    rows.sort(key=lambda r: r["distance_m"])
    return rows


def _in_reach(
    to_pt: tuple[float, float],
    lat: float | None,
    lon: float | None,
    radius_m: float = 1500,
) -> bool:
    if lat is None or lon is None:
        return False
    return places.distance_m(to_pt[0], to_pt[1], lat, lon) <= radius_m


def brief(
    from_pt: tuple[float, float],
    to_pt: tuple[float, float],
    label: str = "",
    hour: int | None = None,
    dow: int | None = None,
    spots: list[dict] | None = None,
    notes: dict[str, dict] | None = None,
) -> dict:
    """Everything needed to decide 'shall I go': travel, crowd, spots, avoid."""
    journey = transit.journeys(from_pt, to_pt)
    top = journey["journeys"][0] if journey.get("journeys") else None
    travel = {
        "ok": bool(top),
        "duration_min": top["duration_min"] if top else None,
        "arrival_time": top["arrival_time"] if top else None,
        "legs": [
            leg["summary"] or f"{leg['mode']} {leg['line']}".strip()
            for leg in (top["legs"] if top else [])
        ],
        "walk_min": _minutes(places.route(from_pt, to_pt, "foot")),
        "bike_min": _minutes(places.route(from_pt, to_pt, "bike")),
    }
    near_radar = radar(to_pt[0], to_pt[1], 1500, "all", "all", hour, dow, notes=notes)
    near_spots = [
        dict(
            spot,
            distance_m=round(
                places.distance_m(to_pt[0], to_pt[1], spot["lat"], spot["lon"])
            ),
        )
        for spot in (spots or [])
        if _in_reach(to_pt, spot.get("lat"), spot.get("lon"))
    ]
    near_spots.sort(key=lambda s: s["distance_m"])
    return {
        "ok": True,
        "label": label,
        "transit": travel,
        "radar": near_radar,
        "spots": near_spots,
        "avoid": _avoid_rows(to_pt, notes or {}),
    }


def _clock_peak(stamps: list[float]) -> dict:
    days = Counter(datetime.fromtimestamp(s, UTC).weekday() for s in stamps)
    hours = Counter(datetime.fromtimestamp(s, UTC).hour for s in stamps)
    top_days = [{"day": DAY_NAMES[d], "count": n} for d, n in days.most_common(3)]
    top_hours = [{"hour": h, "count": n} for h, n in hours.most_common(3)]
    return {
        "days": top_days,
        "hours": top_hours,
        "top_day": top_days[0]["day"] if top_days else "",
        "top_hour": top_hours[0]["hour"] if top_hours else None,
    }


def _circle(handle: str, edges: list[social.Edge]) -> list[dict]:
    acc: dict[tuple[str, str], int] = Counter()
    for edge in edges:
        if handle not in (edge.a, edge.b):
            continue
        other = edge.b if edge.a == handle else edge.a
        acc[(other, edge.kind)] += max(1, edge.item_count)
    ranked = sorted(acc.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
    return [
        {"handle": other, "kind": kind, "count": count}
        for (other, kind), count in ranked
    ]


def person(handle: str, notes: dict[str, dict] | None = None) -> dict:
    """One person's dossier: who, when, where, who with, and what research says."""
    notes = notes or {}
    profile = social.dossier().get(handle) or {}
    info = social.people().get(handle)
    mine = [i for i in social.items() if i.person == handle]
    placed = [i for i in mine if i.lat is not None and i.lon is not None]
    stamps = [i.ts for i in mine if i.ts is not None]
    places_count = Counter(i.place for i in placed if i.place)
    note_row = notes.get(handle, {})
    taste = profile.get("taste") if isinstance(profile.get("taste"), dict) else None
    return {
        "handle": handle,
        "full_name": info.full_name if info else "",
        "is_watchlist": bool(info and info.is_watchlist),
        "follower_count": info.follower_count if info else None,
        "status": note_row.get("status", "seen"),
        "note": note_row.get("note", ""),
        "highlights_count": int(profile.get("highlights") or 0)
        or sum(1 for i in mine if i.source == "highlight"),
        "has_story_ring": bool(profile.get("has_story_ring")),
        "taste_info": taste,
        "top_places": [
            {"place": name, "count": n} for name, n in places_count.most_common(5)
        ],
        "clock_peak": _clock_peak(stamps),
        "circle": _circle(handle, social.edges()),
        "vault_excerpt": social.vault_excerpt(handle),
        "pins": [
            {
                "id": item.item_id,
                "lat": item.lat,
                "lon": item.lon,
                "place": item.place,
                "posted_at": item.posted_at,
                "source": item.source,
                "confidence": round(item.confidence, 2),
                "thumb": social.thumb_url(item.thumbnail),
            }
            for item in placed
        ],
    }
