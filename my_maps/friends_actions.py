"""Room mutations: pings, profiles, geofences, trips, check-ins, spots.

Split from friends_server so the HTTP plumbing and the route table stay one
screen. Everything here writes only the isolated friend-room database.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from urllib.parse import urlparse

from . import friends_db as store
from . import friends_events as events
from . import friends_logic, friends_places, friends_trips, place_intel
from . import friends_model as model
from . import friends_social as social

__all__ = [
    "h_bump",
    "h_checkin",
    "h_geofence_create",
    "h_geofence_delete",
    "h_geofence_list",
    "h_ping",
    "h_place_review",
    "h_profile",
    "h_spot_create",
    "h_spot_delete",
    "h_spot_like",
    "h_state",
    "h_trip_clear",
    "h_trip_set",
]

#: a phone that sits in a room all evening must not fire a low-battery card every
LOW_BATTERY_PCT = 15
LOW_BATTERY_DEBOUNCE_S = 30 * 60
_LOW_BATTERY: dict[str, float] = {}
_LOW_BATTERY_LOCK = threading.Lock()


def h_state(handler, member, _body, _query):
    with handler.lock:
        state = social.room_state(handler.con, member.room_id, member.id)
    return handler._json({"ok": True, **state})


def _room_spots(handler, room_id: str) -> list[dict]:
    with handler.lock:
        return [
            dict(row)
            for row in handler.con.execute(
                "SELECT name, lat, lon FROM spots WHERE room_id = ? AND deleted = 0",
                (room_id,),
            )
        ]


def _low_battery(room_id: str, member_id: str, ping: model.PingInput) -> bool:
    """True once per 30 min per member, not on every 15%-battery ping."""
    if ping.battery_pct is None or ping.charging:
        return False
    if ping.battery_pct >= LOW_BATTERY_PCT:
        return False
    key = f"{room_id}:{member_id}"
    now = time.monotonic()
    with _LOW_BATTERY_LOCK:
        last = _LOW_BATTERY.get(key)
        if last is not None and now - last < LOW_BATTERY_DEBOUNCE_S:
            return False
        _LOW_BATTERY[key] = now
    return True


def h_ping(handler, member, body: dict, _query):
    ping = model.PingInput.from_body(body)  # parse and bound at the boundary
    # naming happens outside the lock: the London index may need a disk read
    spots = _room_spots(handler, member.room_id)
    ping = replace(
        ping,
        place_name=friends_logic.nearest_place_label(ping.lat, ping.lon, spots=spots),
    )
    now = model.now_s(None)
    with handler.lock:
        result = store.record_ping(handler.con, member, ping, label_linkup=False)
        pending = result.pop("pending_linkup_labels", [])
    if pending:
        labels = [
            (
                row["id"],
                friends_logic.nearest_place_label(row["lat"], row["lon"], spots=spots),
            )
            for row in pending
        ]
        with handler.lock:
            store.label_linkups(handler.con, labels)
            result["active_linkups"] = store.active_linkups(handler.con, member.room_id)
    if result.get("ghost_mode"):
        # a ghost's background pings stay dark; only the moment they vanish is
        # announced, so mates see the dot leave without a live position trail
        if not member.ghost_mode:
            events.BUS.publish(member.room_id, "profile", member.id)
        return handler._json({"ok": True, **result})
    with handler.lock:
        stored = friends_places.evaluate(handler.con, member, ping.lat, ping.lon, now)
        friends_trips.expire_stale(handler.con, member.room_id, now)
        arrived = friends_trips.arrive_if_near(
            handler.con, member, ping.lat, ping.lon, now
        )
    for _event in stored:
        events.BUS.publish(member.room_id, "place_event", member.id)
    if arrived:
        events.BUS.publish(member.room_id, "trip", member.id)
    if _low_battery(member.room_id, member.id, ping):
        events.BUS.publish(member.room_id, "low_battery", member.id)
    events.BUS.publish(member.room_id, "ping", member.id)
    if result["active_linkups"]:
        events.BUS.publish(member.room_id, "linkup", member.id)
    return handler._json({"ok": True, **result})


def h_profile(handler, member, body: dict, _query):
    with handler.lock:
        updated = store.update_profile(
            handler.con,
            member,
            name=body.get("name"),
            emoji=body.get("emoji"),
            color=body.get("color"),
            status_text=body.get("status_text"),
            ghost_mode=body.get("ghost_mode"),
        )
    events.BUS.publish(member.room_id, "profile", member.id)
    return handler._json({"ok": True, "member": updated.as_dict()})


def h_geofence_list(handler, member, _body, _query):
    with handler.lock:
        places = friends_places.list_places(handler.con, member.room_id)
        seen = friends_places.place_events(
            handler.con, member.room_id, me_id=member.id
        )
    return handler._json({"ok": True, "geofences": places, "place_events": seen})


def h_geofence_create(handler, member, body: dict, _query):
    place = friends_places.PlaceInput.from_body(body)
    with handler.lock:
        created = friends_places.create_place(handler.con, member, place)
    events.BUS.publish(member.room_id, "geofence", member.id)
    return handler._json({"ok": True, "geofence": created})


def h_geofence_delete(handler, member, _body, _query):
    place_id = urlparse(handler.path).path[len("/f/geofences/") :].strip("/")
    with handler.lock:
        deleted = friends_places.delete_place(handler.con, member, place_id)
    if not deleted:
        return handler._error(404, "no geofence of yours with that id")
    events.BUS.publish(member.room_id, "geofence", member.id)
    return handler._json({"ok": True, "deleted": True})


def h_trip_set(handler, member, body: dict, _query):
    trip = friends_trips.TripInput.from_body(body, model.now_s(None))
    with handler.lock:
        result = friends_trips.set_trip(handler.con, member, trip, model.now_s(None))
    events.BUS.publish(member.room_id, "trip", member.id)
    return handler._json({"ok": True, "trip": result})


def h_trip_clear(handler, member, _body, _query):
    with handler.lock:
        cleared = friends_trips.clear_trip(handler.con, member)
    events.BUS.publish(member.room_id, "trip", member.id)
    return handler._json({"ok": True, "cleared": cleared})


def h_checkin(handler, member, body: dict, _query):
    checkin = friends_places.CheckinInput.from_body(body)
    with handler.lock:
        result = friends_places.record_checkin(handler.con, member, checkin)
    events.BUS.publish(member.room_id, "checkin", member.id)
    return handler._json({"ok": True, "checkin": result})


def h_bump(handler, member, body: dict, _query):
    with handler.lock:
        result = social.send_bump(
            handler.con,
            member,
            body.get("to_id"),
            body.get("emoji"),
            body.get("text") or "",
            lat=body.get("lat"),
            lon=body.get("lon"),
        )
    events.BUS.publish(member.room_id, "bump", member.id)
    return handler._json({"ok": True, **result})


def h_spot_create(handler, member, body: dict, _query):
    with handler.lock:
        spot = social.create_spot(
            handler.con,
            member,
            body.get("name"),
            note=body.get("note") or "",
            category=body.get("category") or "spot",
            lat=body.get("lat"),
            lon=body.get("lon"),
        )
    events.BUS.publish(member.room_id, "spot", member.id)
    return handler._json({"ok": True, "spot": spot})


def h_spot_like(handler, member, _body, _query):
    route = urlparse(handler.path).path
    spot_id = route[len("/f/spots/") : -len("/like")].strip("/")
    with handler.lock:
        result = social.toggle_like(handler.con, member, spot_id)
    events.BUS.publish(member.room_id, "spot", member.id)
    return handler._json({"ok": True, **result})


def h_spot_delete(handler, member, _body, _query):
    route = urlparse(handler.path).path
    spot_id = route[len("/f/spots/") :].strip("/")
    with handler.lock:
        deleted = social.delete_spot(handler.con, member, spot_id)
    if not deleted:
        return handler._error(404, "no spot of yours with that id")
    events.BUS.publish(member.room_id, "spot", member.id)
    return handler._json({"ok": True, "deleted": True})


def h_place_review(handler, member, body: dict, _query):
    lat, lon = model.clean_point(body.get("lat"), body.get("lon"))
    name = str(body.get("name") or "")
    pkey = place_intel.place_key(lat, lon, name)
    rating = body.get("rating")
    with handler.lock:
        created = place_intel.add_review(
            handler.con,
            pkey,
            member.name,
            rating,
            str(body.get("text") or ""),
            body.get("tags") if isinstance(body.get("tags"), list) else [],
            room_id=member.room_id,
        )
        summary = place_intel.list_reviews(handler.con, pkey, room_id=member.room_id)
    return handler._json({"ok": True, "review": created, **summary})
