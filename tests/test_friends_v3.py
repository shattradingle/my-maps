"""Backend v3: device reclaim, leave, real hubs, clustered linkups, fog drift."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from my_maps import friends_db as store
from my_maps import (
    friends_events,
    friends_hubs,
    friends_logic,
    friends_server,
    places,
)
from my_maps import friends_model as model
from my_maps import friends_social as social


@pytest.fixture()
def con(tmp_path):
    connection = store.connect(tmp_path / "friends.db")
    yield connection
    connection.close()


@pytest.fixture()
def room(con):
    return store.create_room(con, "the mandem", "ABCD-1234")


@pytest.fixture(autouse=True)
def _clean_limits():
    for limiter in (friends_server.JOIN_LIMITER, friends_server.TOKEN_LIMITER):
        limiter.clear()
    friends_server.WRITE_LIMITER.clear()
    yield
    for limiter in (friends_server.JOIN_LIMITER, friends_server.TOKEN_LIMITER):
        limiter.clear()
    friends_server.WRITE_LIMITER.clear()


@pytest.fixture()
def live(con):
    handler = type(
        "FriendsHandler",
        (friends_server.Handler,),
        {"con": con, "lock": threading.Lock()},
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def call(base, method, path, body=None, token=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method=method)
    if data:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("X-Friend-Token", token)
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def joined(base, code, name, device_id=None):
    body = {"invite_code": code, "name": name}
    if device_id is not None:
        body["device_id"] = device_id
    status, payload = call(base, "POST", "/f/join", body)
    assert status == 200
    return payload["member_token"]


def ping(con, member, lat, lon, now=None, **fields):
    fix = model.PingInput.from_body({"lat": lat, "lon": lon, **fields})
    return store.record_ping(con, member, fix, now=now)


def fog_cells(con, member_id):
    return con.execute(
        "SELECT COUNT(*) FROM fog_cells WHERE member_id = ?", (member_id,)
    ).fetchone()[0]


# ---- identity reclaim ----------------------------------------------------


def test_device_id_reclaims_the_same_member_and_its_fog(con, room):
    _created, code = room
    first, old_token = store.join_room(con, code, "a", device_id="phone-1", now=1000)
    ping(con, first, 51.5, -0.1, speed_mps=1.4, accuracy_m=10, now=1000)
    walked = fog_cells(con, first.id)
    assert walked == 5
    store.leave_room(con, first, now=1100)
    assert store.member_by_token(con, old_token) is None
    again, token = store.join_room(con, code, "b", device_id="phone-1", now=1200)
    assert again.id == first.id and again.name == "b"
    assert token != old_token
    assert store.member_by_token(con, old_token) is None
    assert store.member_by_token(con, token).id == first.id
    assert fog_cells(con, first.id) == walked  # history survives the leave
    assert con.execute("SELECT COUNT(*) FROM members").fetchone()[0] == 1
    # an active phone that reinstalls rotates its token too
    third, rotated = store.join_room(con, code, "c", device_id="phone-1", now=1300)
    assert third.id == first.id
    assert store.member_by_token(con, token) is None
    assert store.member_by_token(con, rotated).id == first.id
    row = con.execute(
        "SELECT left_at FROM members WHERE id = ?", (first.id,)
    ).fetchone()
    assert row["left_at"] is None


def test_blank_or_short_device_ids_are_ignored_or_bounded(con, room):
    _created, code = room
    blank, _ = store.join_room(con, code, "a", device_id="   ")
    none, _ = store.join_room(con, code, "a", device_id=None)
    assert blank.id != none.id
    long_one, _ = store.join_room(con, code, "a", device_id="x" * 200)
    same, _ = store.join_room(con, code, "a", device_id="x" * 128 + "tail")
    assert long_one.id == same.id


# ---- leaving -------------------------------------------------------------


def test_leave_revokes_the_token_and_keeps_history(con, room):
    created, code = room
    leaver, token = store.join_room(con, code, "a")
    mate, mate_token = store.join_room(con, code, "b")
    leaver = store.member_by_token(con, token)
    ping(con, leaver, 51.5000, -0.1000, accuracy_m=10, now=1000)
    ping(con, mate, 51.5003, -0.1000, now=1000)
    assert len(store.active_linkups(con, created.id, now=1000)) == 1
    store.leave_room(con, leaver, now=1100)
    assert store.member_by_token(con, token) is None
    assert store.member_by_token(con, mate_token).id == mate.id
    crumbs = con.execute(
        "SELECT COUNT(*) FROM pings WHERE member_id = ?", (leaver.id,)
    ).fetchone()[0]
    assert crumbs == 0
    assert fog_cells(con, leaver.id) > 0
    assert store.active_linkups(con, created.id, now=1100) == []
    assert [member.id for member in store.active_members(con, created.id)] == [mate.id]
    state = social.room_state(con, created.id, mate.id, now=1100)
    assert [member["id"] for member in state["members"]] == [mate.id]
    assert state["linkup_stats"]["total_linkups"] == 1  # history, not live state


def test_leave_over_http_is_200_and_401_afterwards(live, room):
    code, room_id = room[1], room[0].id
    token = joined(live, code, "a")
    mate = joined(live, code, "b")
    call(live, "POST", "/f/ping", {"lat": 51.5, "lon": -0.1}, token)
    call(live, "POST", "/f/ping", {"lat": 51.5001, "lon": -0.1}, mate)
    box = friends_events.BUS.subscribe(room_id, "watcher")
    try:
        status, body = call(live, "POST", "/f/leave", {}, token)
        assert (status, body) == (200, {"ok": True})
        kinds = []
        while not box.empty():
            kinds.append(box.get_nowait()["kind"])
        assert "state" in kinds
    finally:
        friends_events.BUS.unsubscribe(room_id, box)
    assert call(live, "GET", "/f/state", token=token)[0] == 401
    assert call(live, "POST", "/f/ping", {"lat": 51.5, "lon": -0.1}, token)[0] == 401
    state = call(live, "GET", "/f/state", token=mate)[1]
    assert [member["name"] for member in state["members"]] == ["b"]
    assert state["linkups"] == []


# ---- halfway hubs --------------------------------------------------------


def test_candidate_hubs_drop_bins_and_dedupe_a_square_behind_a_station(monkeypatch):
    seen_kinds: list[tuple[str, ...]] = []

    def hits(kinds, _near, _limit, **_ignored):
        seen_kinds.append(tuple(kinds))
        return [
            {"name": "Corner Cafe", "kind": "cafe", "lat": 51.5001, "lon": -0.1},
            {"name": "Bus Stop", "kind": "bus_stop", "lat": 51.5002, "lon": -0.1},
            {"name": "Bench", "kind": "bench", "lat": 51.5003, "lon": -0.1},
            {
                "name": "Stratford Station",
                "kind": "station",
                "lat": 51.5030,
                "lon": -0.1,
                "distance_m": 330.0,
            },
            {
                "name": "Stratford Square",
                "kind": "square",
                "lat": 51.5031,
                "lon": -0.1,
                "distance_m": 340.0,
            },
            {
                "name": "Far Park",
                "kind": "park",
                "lat": 51.5200,
                "lon": -0.1,
                "distance_m": 2200.0,
            },
            {
                "name": "Too Far Mall",
                "kind": "mall",
                "lat": 51.5900,
                "lon": -0.1,
                "distance_m": 9900.0,
            },
        ]

    monkeypatch.setattr(places, "nearest_by_kind", hits)
    hubs = friends_logic.candidate_hubs((51.5, -0.1))
    assert [hub.name for hub in hubs] == ["Stratford Station", "Far Park"]
    assert set(seen_kinds[0]) == set(friends_hubs.MEET_HUB_KINDS)
    for banned in ("cafe", "fast_food", "bus_stop", "bench", "subway_entrance"):
        assert banned not in seen_kinds[0]


def test_candidate_hubs_widen_before_the_centroid_fallback(monkeypatch):
    hits = [
        {
            "name": "Edge Park",
            "kind": "park",
            "lat": 51.5250,
            "lon": -0.1,
            "distance_m": 2800,
        }
    ]
    monkeypatch.setattr(places, "nearest_by_kind", lambda *_a, **_k: hits)
    assert [hub.name for hub in friends_logic.candidate_hubs((51.5, -0.1))] == [
        "Edge Park"
    ]
    monkeypatch.setattr(places, "nearest_by_kind", lambda *_a, **_k: [])
    fallback = friends_logic.candidate_hubs((51.5, -0.1))
    assert [hub.kind for hub in fallback] == ["centroid"]


def test_transit_failure_is_unreachable_not_a_two_hour_walk(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(
        friends_logic.transit,
        "journeys",
        lambda origin, dest: (
            calls.append((origin, dest)) or {"ok": False, "journeys": []}
        ),
    )
    walked: list[tuple] = []

    def route(origin, dest, mode="foot"):
        walked.append((origin, dest, mode))
        return {"ok": True, "seconds": 7200, "line": []}

    monkeypatch.setattr(friends_logic.routing, "route", route)
    assert friends_logic._leg((51.5, -0.1), (51.51, -0.1), "transit") is None
    assert len(calls) == 2  # one retry, then the hub is skipped
    assert walked == []


def test_no_hub_reachable_by_everyone_returns_a_reason(con, room, monkeypatch):
    _created, code = room
    left, _ = store.join_room(con, code, "a")
    right, _ = store.join_room(con, code, "b")
    ping(con, left, 51.5000, -0.1000, now=1000)
    ping(con, right, 51.5200, -0.1000, now=1000)
    monkeypatch.setattr(
        friends_logic,
        "candidate_hubs",
        lambda _centre, _limit=4: [friends_logic.Place("Only", "station", 51.5, -0.1)],
    )

    def journeys(origin, _dest):
        if origin == (51.52, -0.1):
            return {"ok": False, "journeys": []}
        return {"ok": True, "journeys": [{"duration_min": 8, "legs": []}]}

    monkeypatch.setattr(friends_logic.transit, "journeys", journeys)
    result = friends_logic.plan_halfway(
        store.active_members(con, _created.id), [], "transit"
    )
    assert result["ok"] is False and result["candidates"] == []
    assert result["reason"] == "no meeting point every member can reach"


# ---- linkups -------------------------------------------------------------


def test_linkup_pairs_at_80m_but_not_across_300s(con, room):
    _created, code = room
    here, _ = store.join_room(con, code, "a")
    there, _ = store.join_room(con, code, "b")
    ping(con, here, 51.5000, -0.1000, now=1000)
    assert ping(con, there, 51.5007, -0.1000, now=1000)["active_linkups"] != []
    _late, late_code = store.create_room(con, "late", "LATE-CODE")
    old, _ = store.join_room(con, late_code, "c")
    now_one, _ = store.join_room(con, late_code, "d")
    ping(con, old, 51.5000, -0.1000, now=1000)
    result = ping(con, now_one, 51.5000, -0.1000, now=1301)  # 301s apart
    assert result["active_linkups"] == []


def test_three_way_meetup_folds_into_one_row_and_counts_once(con, room):
    created, code = room
    a, _ = store.join_room(con, code, "a")
    b, _ = store.join_room(con, code, "b")
    c, _ = store.join_room(con, code, "c")
    ping(con, a, 51.5000, -0.1000, now=1000)
    ping(con, b, 51.5007, -0.1000, now=1000)  # a+b pair first
    result = ping(con, c, 51.5014, -0.1000, now=1000)  # c joins the group
    assert len(result["active_linkups"]) == 1
    assert sorted(result["active_linkups"][0]["member_ids"]) == sorted(
        [a.id, b.id, c.id]
    )
    rows = con.execute(
        "SELECT member_ids, active FROM linkups WHERE room_id = ?", (created.id,)
    ).fetchall()
    assert len(rows) == 1 and rows[0]["active"] == 1
    state = social.room_state(con, created.id, a.id, now=1000)
    assert state["linkup_stats"] == {
        "total_linkups": 1,
        "total_minutes": 0,
        "active_count": 1,
    }
    assert {row["linkup_count"] for row in state["members"]} == {1}


def test_walking_apart_over_200m_ends_the_linkup(con, room):
    created, code = room
    a, _ = store.join_room(con, code, "a")
    b, _ = store.join_room(con, code, "b")
    ping(con, a, 51.5000, -0.1000, now=1000)
    ping(con, b, 51.5003, -0.1000, now=1000)
    ping(con, b, 51.5030, -0.1000, now=1100)  # ~330m away
    row = "SELECT active FROM linkups WHERE room_id = ?"
    assert con.execute(row, (created.id,)).fetchone()["active"] == 0
    assert store.active_linkups(con, created.id, now=1100) == []
