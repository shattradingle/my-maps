"""Backend v4: geofences, live trips, check-ins, timeline and fog guards."""

from datetime import datetime

import pytest

from my_maps import friends_trails, friends_trips
from my_maps import friends_model as model
from my_maps import friends_db as store
from friends_v4_support import call, joined


def ping(con, member, lat, lon, now=None, **fields):
    fix = model.PingInput.from_body({"lat": lat, "lon": lon, **fields})
    return store.record_ping(con, member, fix, now=now)


# ---- geofences, trips, check-ins -----------------------------------------


def test_geofence_arrival_and_departure_hysteresis(friends_live, friends_room):
    token = joined(friends_live, friends_room[1], "a")
    status, body = call(
        friends_live,
        "POST",
        "/f/geofences",
        {"name": "Home", "kind": "home", "lat": 51.5, "lon": -0.1, "radius_m": 100},
        token,
    )
    assert status == 200 and body["geofence"]["radius_m"] == 100
    place_id = body["geofence"]["id"]
    call(friends_live, "POST", "/f/ping", {"lat": 51.5, "lon": -0.1}, token)
    state = call(friends_live, "GET", "/f/state", token=token)[1]
    assert [event["event_type"] for event in state["place_events"]] == ["arrived"]
    assert state["geofences"][0]["id"] == place_id
    # 120m is outside the radius but inside radius + 35m: no departure flap
    call(friends_live, "POST", "/f/ping", {"lat": 51.5011, "lon": -0.1}, token)
    state = call(friends_live, "GET", "/f/state", token=token)[1]
    assert [event["event_type"] for event in state["place_events"]] == ["arrived"]
    call(friends_live, "POST", "/f/ping", {"lat": 51.5030, "lon": -0.1}, token)
    state = call(friends_live, "GET", "/f/state", token=token)[1]
    kinds = sorted(event["event_type"] for event in state["place_events"])
    assert kinds == ["arrived", "departed"]
    assert (
        call(friends_live, "DELETE", f"/f/geofences/{place_id}", token=token)[0] == 200
    )
    assert call(friends_live, "GET", "/f/geofences", token=token)[1]["geofences"] == []


def test_geofence_validation_and_caps(friends_live, friends_room):
    token = joined(friends_live, friends_room[1], "a")
    assert (
        call(
            friends_live,
            "POST",
            "/f/geofences",
            {"name": "x", "kind": "moon", "lat": 51.5, "lon": -0.1},
            token,
        )[0]
        == 400
    )
    assert (
        call(
            friends_live,
            "POST",
            "/f/geofences",
            {"name": "x", "kind": "home", "lat": 51.5, "lon": -0.1, "radius_m": 5000},
            token,
        )[0]
        == 400
    )
    assert call(friends_live, "DELETE", "/f/geofences/nope", token=token)[0] == 404


def test_live_trip_is_shared_and_clears_on_arrival(friends_live, friends_room):
    token = joined(friends_live, friends_room[1], "a")
    status, body = call(
        friends_live,
        "POST",
        "/f/trip",
        {
            "dest_name": "Home",
            "dest_lat": 51.501,
            "dest_lon": -0.1,
            "mode": "foot",
            "eta_minutes": 12,
            "remaining_m": 800,
        },
        token,
    )
    assert status == 200 and body["trip"]["dest_name"] == "Home"
    member = call(friends_live, "GET", "/f/state", token=token)[1]["members"][0]
    assert member["trip"]["dest_name"] == "Home"
    # a ping inside 80m of the destination ends the trip
    call(friends_live, "POST", "/f/ping", {"lat": 51.501001, "lon": -0.1}, token)
    member = call(friends_live, "GET", "/f/state", token=token)[1]["members"][0]
    assert member["trip"] is None
    # start again, then clear explicitly
    call(
        friends_live,
        "POST",
        "/f/trip",
        {
            "dest_name": "Park",
            "dest_lat": 51.6,
            "dest_lon": -0.2,
            "mode": "bike",
            "eta_ts": 4_000_000_000,
        },
        token,
    )
    assert call(friends_live, "DELETE", "/f/trip", token=token)[1]["cleared"] is True
    assert (
        call(
            friends_live,
            "POST",
            "/f/trip",
            {"dest_name": "x", "dest_lat": 51.6, "dest_lon": -0.2},
            token,
        )[0]
        == 400
    )


def test_trip_auto_expires_after_four_hours(friends_con, friends_room):
    _created, code = friends_room
    member, _ = store.join_room(friends_con, code, "a")
    trip = friends_trips.TripInput.from_body(
        {"dest_name": "Home", "dest_lat": 51.5, "dest_lon": -0.1, "eta_minutes": 5},
        now=1000,
    )
    friends_trips.set_trip(friends_con, member, trip, 1000)
    assert set(friends_trips.active_trips(friends_con, member.room_id, 1000)) == {
        member.id
    }
    stale = 1000 + friends_trips.MAX_TRIP_AGE_S + 1
    assert friends_trips.active_trips(friends_con, member.room_id, stale) == {}
    # direct sweep at the stale instant is idempotent
    friends_trips.expire_stale(friends_con, member.room_id, stale)
    assert friends_con.execute("SELECT COUNT(*) FROM trips").fetchone()[0] == 0


def test_checkin_persists_and_shows_in_state(friends_live, friends_room):
    token = joined(friends_live, friends_room[1], "a")
    status, body = call(
        friends_live,
        "POST",
        "/f/checkin",
        {"place_name": "Nando's", "note": "grabbed food", "lat": 51.5, "lon": -0.1},
        token,
    )
    assert status == 200 and body["checkin"]["place_name"] == "Nando's"
    found = call(friends_live, "GET", "/f/state", token=token)[1]["checkins"]
    assert found[0]["place_name"] == "Nando's" and found[0]["note"] == "grabbed food"
    assert (
        call(
            friends_live,
            "POST",
            "/f/checkin",
            {"note": "x", "lat": 51.5, "lon": -0.1},
            token,
        )[0]
        == 400
    )


# ---- timeline, fog guard, linkup leak ------------------------------------


def _at(hour=9, minute=0):
    return int(datetime(2026, 1, 1, hour, minute).timestamp())


def test_timeline_segments_stops_and_legs(friends_con, friends_room):
    _created, code = friends_room
    member, _ = store.join_room(friends_con, code, "a")
    base = _at()
    for offset, lat, place in (
        (0, 51.5000, "Home"),
        (120, 51.5001, "Home"),
        (300, 51.5050, ""),
        (600, 51.5100, ""),
        (900, 51.5100, "Work"),
        (1020, 51.5101, "Work"),
        (1140, 51.5100, "Work"),
    ):
        ping(
            friends_con,
            member,
            lat,
            -0.1,
            now=base + offset,
            accuracy_m=10,
            place_name=place,
        )
    day = friends_trails.timeline(friends_con, member.room_id, member.id, "2026-01-01")
    assert [stop["place_name"] for stop in day["stops"]] == ["Home", "Work"]
    assert day["stops"][0]["dwell_s"] == 120 and day["stops"][1]["dwell_s"] == 540
    assert day["legs"] and day["legs"][0]["distance_m"] > 400
    assert day["legs"][0]["start_ts"] == base + 300
    with pytest.raises(ValueError):
        friends_trails.timeline(friends_con, member.room_id, member.id, "01-01-2026")
    with pytest.raises(LookupError):
        friends_trails.timeline(friends_con, member.room_id, "nobody", "2026-01-01")
    empty = friends_trails.timeline(
        friends_con, member.room_id, member.id, "2026-01-02"
    )
    assert empty["stops"] == [] and empty["legs"] == []


def test_fog_skips_unproven_accuracy_and_vehicle_speed(friends_con, friends_room):
    _created, code = friends_room
    member, _ = store.join_room(friends_con, code, "a")

    def cells():
        return friends_con.execute(
            "SELECT COUNT(*) FROM fog_cells WHERE member_id = ?", (member.id,)
        ).fetchone()[0]

    ping(friends_con, member, 51.50, -0.10, now=1000, speed_mps=1.4)  # no accuracy
    assert cells() == 0
    ping(friends_con, member, 51.50, -0.10, now=1100, speed_mps=1.4, accuracy_m=500)
    assert cells() == 0
    ping(friends_con, member, 51.50, -0.10, now=1200, speed_mps=20, accuracy_m=10)
    assert cells() == 0
    ping(friends_con, member, 51.50, -0.10, now=1300, speed_mps=1.4, accuracy_m=10)
    assert cells() == 5


def test_stale_and_ghosted_linkups_stop_being_active(friends_con, friends_room):
    created, code = friends_room
    first, first_token = store.join_room(friends_con, code, "a")
    second, _ = store.join_room(friends_con, code, "b")
    ping(friends_con, first, 51.5000, -0.1000, now=1000)
    ping(friends_con, second, 51.5003, -0.1000, now=1000)

    def active():
        return friends_con.execute(
            "SELECT COUNT(*) FROM linkups WHERE room_id = ? AND active = 1",
            (created.id,),
        ).fetchone()[0]

    assert active() == 1
    # past the meetup window, a sweep must not leave an `active = 1` row behind
    store.expire_linkups(
        friends_con, created.id, second.id, 1000 + friends_trips.MAX_TRIP_AGE_S
    )
    assert active() == 0
    # a fresh meetup still ends when its member leaves
    ping(friends_con, first, 51.5000, -0.1000, now=2000)
    ping(friends_con, second, 51.5003, -0.1000, now=2000)
    assert active() == 1
    store.leave_room(
        friends_con, store.member_by_token(friends_con, first_token), now=2100
    )
    assert store.active_linkups(friends_con, created.id, now=2100) == []
    assert active() == 0
