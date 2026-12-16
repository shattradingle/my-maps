"""Friend rooms: joins, pings, ghost privacy, fog, linkups, spots, halfway."""

import http.client
import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from my_maps import (
    friends_cli,
    friends_events,
    friends_limits,
    friends_logic,
    friends_reads,
    friends_server,
    friends_trails,
    places,
)
from my_maps import friends_db as store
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
    """The rate limiters are process-wide; one test must not starve the next."""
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


def call(base, method, path, body=None, token=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method=method)
    if data:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("X-Friend-Token", token)
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def joined(base, code, name):
    status, body = call(base, "POST", "/f/join", {"invite_code": code, "name": name})
    assert status == 200
    return body["member_token"]


def ping(con, member, lat, lon, now=None, **fields):
    fix = model.PingInput.from_body({"lat": lat, "lon": lon, **fields})
    return store.record_ping(con, member, fix, now=now)


def patch_routes(monkeypatch, hubs, journeys, route=None):
    monkeypatch.setattr(friends_logic, "candidate_hubs", lambda _centre, _limit=4: hubs)
    monkeypatch.setattr(friends_logic.transit, "journeys", journeys)
    monkeypatch.setattr(
        friends_logic.routing,
        "route",
        route or (lambda _origin, _dest, _mode="foot": {"ok": False}),
    )


# ---- pings and dwell -----------------------------------------------------


def test_dwell_and_each_fix_overwrites_stale_fields(con, room):
    _created, code = room
    member, _ = store.join_room(con, code, "a")
    ping(
        con,
        member,
        51.5000,
        -0.1000,
        speed_mps=3,
        heading=90,
        motion="walking",
        now=1000,
    )
    same = ping(con, member, 51.5005, -0.1000, now=1100)
    assert same["arrived_at"] == 1000  # ~55m: same dwell
    moved = ping(con, member, 51.5200, -0.1000, now=1200)
    assert moved["arrived_at"] == 1200  # ~2.2km: new dwell
    row = con.execute(
        "SELECT speed_mps, heading, motion FROM members WHERE id = ?", (member.id,)
    ).fetchone()
    assert tuple(row) == (None, None, None)  # stale speed/motion never sticks


def test_ping_validation_rejects_bools_and_bad_bands():
    for body in (
        {"lat": 91, "lon": 0},
        {"lat": 0, "lon": 181},
        {"lat": "abc", "lon": 0},
        {"lat": None, "lon": None},
        {"lat": 51.5, "lon": 1e400},
        {"lat": True, "lon": False},
        {"lat": 51.5, "lon": -0.1, "battery_pct": -5},
        {"lat": 51.5, "lon": -0.1, "battery_pct": 999},
        {"lat": 51.5, "lon": -0.1, "accuracy_m": -1},
        {"lat": 51.5, "lon": -0.1, "speed_mps": -1},
        {"lat": 51.5, "lon": -0.1, "heading": 361},
    ):
        with pytest.raises((ValueError, TypeError)):
            model.PingInput.from_body(body)
    assert model.clean_color("#38bdf8") == "#38BDF8"
    with pytest.raises(ValueError):
        model.clean_color("red")


# ---- ghost privacy -------------------------------------------------------


def test_ghost_hides_a_position_pinged_while_ghosted(con, room):
    created, code = room
    ghost, ghost_token = store.join_room(con, code, "ghost")
    watcher, _ = store.join_room(con, code, "watcher")
    store.update_profile(con, ghost, ghost_mode=True)
    ghost = store.member_by_token(con, ghost_token)
    ping(
        con,
        ghost,
        51.5000,
        -0.1000,
        speed_mps=3,
        heading=90,
        motion="walking",
        battery_pct=55,
        charging=False,
        accuracy_m=20,
        place_name="at Oxford Circus",
        now=1000,
    )
    ping(con, watcher, 51.9000, -0.3000, now=1000)
    state = social.room_state(con, created.id, watcher.id, now=1050)
    seen = next(m for m in state["members"] if m["id"] == ghost.id)
    assert seen["ghost_mode"] is True
    for field in (
        "lat",
        "lon",
        "speed_mps",
        "heading",
        "place_name",
        "arrived_at",
        "motion",
        "battery_pct",
        "charging",
        "accuracy_m",
    ):
        assert seen[field] is None
    assert seen["name"] == "ghost" and seen["emoji"]
    assert state["linkups"] == []
    assert ghost.id not in {row["member_id"] for row in state["fog"]["leaderboard"]}
    own = social.room_state(con, created.id, ghost.id, now=1050)
    assert next(m for m in own["members"] if m["id"] == ghost.id)["ghost_mode"] is True
    assert own["fog"]["my_cells"] == []  # nothing painted while ghosted


def test_ghosting_after_activity_clears_and_unghost_never_reveals(con, room):
    created, code = room
    ghost, ghost_token = store.join_room(con, code, "ghost")
    mate, _ = store.join_room(con, code, "mate")
    ping(con, ghost, 51.5000, -0.1000, speed_mps=1.2, accuracy_m=10, now=1000)
    ping(con, mate, 51.5003, -0.1000, now=1000)  # they were linked up
    social.send_bump(con, ghost, mate.id, "👋", "yo", lat=51.5, lon=-0.1, now=1000)
    store.update_profile(con, ghost, ghost_mode=True)
    row = con.execute(
        "SELECT lat, lon, accuracy_m, speed_mps, heading, motion, place_name, arrived_at"
        " FROM members WHERE id = ?",
        (ghost.id,),
    ).fetchone()
    assert all(value is None for value in tuple(row))
    assert store.active_linkups(con, created.id, now=1000) == []
    state = social.room_state(con, created.id, mate.id, now=1100)
    # ghosting hides the live dot, never the ground they already walked
    assert ghost.id in {row["member_id"] for row in state["fog"]["leaderboard"]}
    assert {tuple(c) for c in state["fog"]["my_cells"]} <= {
        tuple(c) for c in state["fog"]["group_cells"]
    }
    assert state["bumps"][0]["lat"] is None and state["bumps"][0]["lon"] is None
    # a ping while ghosted is never stored, so un-ghosting cannot reveal it
    ping(con, ghost, 51.6000, -0.2000, now=1200)
    store.update_profile(con, store.member_by_token(con, ghost_token), ghost_mode=False)
    after = social.room_state(con, created.id, mate.id, now=1300)
    mine = next(m for m in after["members"] if m["id"] == ghost.id)
    assert mine["ghost_mode"] is False and mine["lat"] is None and mine["lon"] is None
    stored = con.execute(
        "SELECT COUNT(*) FROM pings WHERE member_id = ?", (ghost.id,)
    ).fetchone()[0]
    assert stored == 1  # only the pre-ghost fix
    assert store.active_linkups(con, created.id, now=1000) == []  # linkup stays gone
    assert store.update_profile(con, mate, ghost_mode="false").ghost_mode == 0
    with pytest.raises(ValueError):
        store.update_profile(con, mate, ghost_mode="maybe")


# ---- linkups and fog -----------------------------------------------------


def test_linkup_only_when_close_and_fresh(con, room):
    _created, code = room
    first, _ = store.join_room(con, code, "a")
    second, _ = store.join_room(con, code, "b")
    ping(con, first, 51.5000, -0.1000, now=1000)
    result = ping(con, second, 51.5003, -0.1000, now=1000)
    assert len(result["active_linkups"]) == 1
    assert set(result["active_linkups"][0]["member_ids"]) == {first.id, second.id}
    _stale_room, stale_code = store.create_room(con, "stale", "STALE-CODE")
    old, _ = store.join_room(con, stale_code, "old")
    fresh, _ = store.join_room(con, stale_code, "fresh")
    ping(con, old, 51.5000, -0.1000, now=1000)
    # 20 minutes later the first ping is outside the freshness window
    assert ping(con, fresh, 51.5000, -0.1000, now=2200)["active_linkups"] == []
    wide_room, wide_code = store.create_room(con, "wide", "WIDE-CODE")
    left, _ = store.join_room(con, wide_code, "c")
    right, _ = store.join_room(con, wide_code, "d")
    ping(con, left, 51.5000, -0.1000, now=2000)
    ping(con, right, 51.5020, -0.1000, now=2000)  # ~222m apart
    assert store.active_linkups(con, wide_room.id, now=2000) == []


def test_fog_cells_and_leaderboard(con, room):
    created, code = room
    walker, _ = store.join_room(con, code, "a")
    driver, _ = store.join_room(con, code, "b")
    ping(con, walker, 51.5000, -0.1000, speed_mps=1.4, accuracy_m=10, now=1000)
    ping(con, driver, 51.5300, -0.1000, speed_mps=20, accuracy_m=10, now=1000)
    state = social.room_state(con, created.id, walker.id, now=1000)
    board = {row["member_id"]: row["cells"] for row in state["fog"]["leaderboard"]}
    assert board[walker.id] == 5  # cell plus four neighbours while walking
    # a 20 m/s fix is a car corridor, not the room's walking map: it paints none
    assert driver.id not in board
    assert len(state["fog"]["my_cells"]) == 5
    assert len(state["fog"]["group_cells"]) == 5
    ping(con, walker, 51.5, -0.1, accuracy_m=500, now=1100)
    assert (
        len(social.room_state(con, created.id, walker.id, now=1100)["fog"]["my_cells"])
        == 5
    )


# ---- rooms, bumps and spots ---------------------------------------------


def test_join_caps_and_codes(con):
    created, code = store.create_room(con, "the mandem", "ABCD-1234")
    member, token = store.join_room(con, code.lower(), "sam")
    assert member.room_id == created.id and len(token) > 30
    assert store.member_by_token(con, token).id == member.id
    with pytest.raises(store.BadInvite):
        store.join_room(con, "WRONG-CODE", "sam")
    with pytest.raises(ValueError):
        store.join_room(con, code, "")
    _, full = store.create_room(con, "full", "FULL-CODE")
    for index in range(store.MAX_MEMBERS_PER_ROOM):
        store.join_room(con, full, f"p{index}")
    with pytest.raises(ValueError):
        store.join_room(con, full, "one-too-many")
    _, other = store.create_room(con, "colours", "COLOUR-CODE")
    with pytest.raises(ValueError):
        store.join_room(con, other, "red-fan", color="red")


def test_bumps_and_spots_keep_permissions(con, room):
    created, code = room
    owner, _ = store.join_room(con, code, "a")
    mate, _ = store.join_room(con, code, "b")
    _, other_code = store.create_room(con, "other", "OTHER-CODE")
    stranger, _ = store.join_room(con, other_code, "c")
    sent = social.send_bump(con, owner, mate.id, "👋", "yo", now=1000)
    assert sent["to_id"] == mate.id
    assert len(social._bumps(con, created.id)) == 1
    with pytest.raises(LookupError):
        social.send_bump(con, owner, stranger.id, "👋")
    spot = social.create_spot(
        con, owner, "Nando's", note="peri peri", lat=51.5, lon=-0.1, now=1000
    )
    assert social.toggle_like(con, mate, spot["id"], now=1001) == {
        "spot_id": spot["id"],
        "liked": True,
        "like_count": 1,
    }
    assert social.toggle_like(con, mate, spot["id"])["like_count"] == 0
    assert social.delete_spot(con, mate, spot["id"]) is False
    assert social.delete_spot(con, owner, spot["id"]) is True
    assert social.room_state(con, created.id, owner.id)["spots"] == []
    with pytest.raises(LookupError):
        social.toggle_like(con, mate, "missing")
    with pytest.raises(ValueError):
        social.create_spot(con, owner, "", lat=51.5, lon=-0.1)
    with pytest.raises(ValueError):
        social.create_spot(con, owner, "nowhere", lat=None, lon=None)


# ---- meet halfway --------------------------------------------------------


def test_meet_halfway_ranks_and_drops_all_failed_hubs(con, room, monkeypatch):
    created, code = room
    left, _ = store.join_room(con, code, "left")
    right, _ = store.join_room(con, code, "right")
    ping(con, left, 51.5000, -0.1200, now=1000)
    ping(con, right, 51.5000, -0.0800, now=1000)
    hubs = [
        friends_logic.Place("Central Hub", "station", 51.5000, -0.1000),
        friends_logic.Place("Far Hub", "cafe", 51.5600, 0.0000),
        friends_logic.Place("Dead Hub", "park", 51.4000, -0.3000),
    ]

    def journeys(_origin, dest):
        if dest == (51.4, -0.3):
            return {"ok": False, "error": "TfL down", "journeys": []}
        minutes = 10 if dest == (51.5, -0.1) else 50
        return {"ok": True, "journeys": [{"duration_min": minutes, "legs": []}]}

    patch_routes(monkeypatch, hubs, journeys)
    result = friends_logic.meet_halfway(con, created.id, [], "transit")
    names = [candidate["name"] for candidate in result["candidates"]]
    assert names[0] == "Central Hub" and "Dead Hub" not in names
    closest = result["candidates"][0]
    assert closest["score"] == pytest.approx(10 * 1.3 + 10)
    assert closest["unreachable_count"] == 0 and len(closest["legs"]) == 2


def test_unreachable_hub_never_beats_a_reachable_one(con, room, monkeypatch):
    created, code = room
    for index, name in enumerate(("a", "b", "c")):
        member, _ = store.join_room(con, code, name)
        ping(con, member, 51.5 + index * 0.01, -0.1, now=1000)
    hubs = [
        friends_logic.Place("Close Hub", "cafe", 51.5, -0.1),
        friends_logic.Place("All Hub", "station", 51.51, -0.1),
    ]

    def journeys(origin, dest):
        if dest == (51.5, -0.1):
            if origin == (51.52, -0.1):  # third member stranded at Close Hub
                return {"ok": False, "journeys": []}
            return {"ok": True, "journeys": [{"duration_min": 5, "legs": []}]}
        return {"ok": True, "journeys": [{"duration_min": 20, "legs": []}]}

    patch_routes(monkeypatch, hubs, journeys)
    result = friends_logic.meet_halfway(con, created.id, [], "transit")
    assert result["candidates"][0]["name"] == "All Hub"
    close = next(c for c in result["candidates"] if c["name"] == "Close Hub")
    assert close["unreachable_count"] == 1


def test_meet_halfway_never_turns_a_tfl_failure_into_a_walk(con, room, monkeypatch):
    created, code = room
    a, _ = store.join_room(con, code, "a")
    b, _ = store.join_room(con, code, "b")
    ping(con, a, 51.5000, -0.1200, now=1000)
    ping(con, b, 51.5000, -0.0800, now=1000)
    hubs = [friends_logic.Place("X", "park", 51.5, -0.1)]
    walked: list[str] = []
    patch_routes(
        monkeypatch,
        hubs,
        lambda _origin, _dest: {"ok": True, "journeys": []},
        route=lambda _origin, _dest, mode="foot": (
            walked.append(mode) or {"ok": True, "seconds": 7200, "line": []}
        ),
    )
    result = friends_logic.meet_halfway(con, created.id, [a.id, b.id], "transit")
    assert walked == []  # no foot substitution behind a TfL failure
    assert result["ok"] is False and result["candidates"] == []
    assert "reachable" in result["reason"] or "no route" in result["reason"]
    with pytest.raises(ValueError):
        friends_logic.meet_halfway(con, created.id, [], "teleport")
    with pytest.raises(ValueError):
        friends_logic.meet_halfway(con, created.id, [a.id], "foot")


def test_nearest_place_label_is_graceful_without_index(monkeypatch):
    monkeypatch.setattr(places, "SEARCH_DB", places.Path("/nonexistent/search.db"))
    assert friends_logic.nearest_place_label(51.5, -0.1) is None


# ---- HTTP boundary -------------------------------------------------------


def test_slow_halfway_does_not_block_ping_or_state(live, room, monkeypatch):
    code = room[1]
    tokens = [joined(live, code, name) for name in ("a", "b")]
    for index, token in enumerate(tokens):
        call(live, "POST", "/f/ping", {"lat": 51.5 + index * 0.01, "lon": -0.1}, token)
    monkeypatch.setattr(
        friends_logic,
        "candidate_hubs",
        lambda _centre, _limit=4: [friends_logic.Place("X", "park", 51.5, -0.1)],
    )
    started = threading.Event()

    def slow_route(_origin, _dest, _mode="foot"):
        started.set()
        time.sleep(0.4)
        return {"ok": True, "seconds": 600, "line": []}

    monkeypatch.setattr(friends_logic.routing, "route", slow_route)
    result: dict = {}
    worker = threading.Thread(
        target=lambda: result.update(
            halfway=call(live, "GET", "/f/meet-halfway?mode=foot", token=tokens[0])
        )
    )
    worker.start()
    assert started.wait(timeout=2)
    began = time.monotonic()
    pinged = call(live, "POST", "/f/ping", {"lat": 51.5, "lon": -0.1}, tokens[0])[0]
    read = call(live, "GET", "/f/state", token=tokens[1])[0]
    elapsed = time.monotonic() - began
    worker.join(timeout=5)
    assert elapsed < 0.15, f"lock held during routes: {elapsed:.2f}s"
    assert pinged == 200 and read == 200 and result["halfway"][0] == 200


def test_ping_validation_over_http(live, room):
    token = joined(live, room[1], "a")
    for body in (
        {"lat": True, "lon": False},
        {"lat": 51.5, "lon": -0.1, "battery_pct": -5},
        {"lat": 51.5, "lon": -0.1, "battery_pct": 999},
        {"lat": 51.5, "lon": -0.1, "heading": 361},
        {"lat": 51.5, "lon": -0.1, "speed_mps": -1},
        {},
    ):
        assert call(live, "POST", "/f/ping", body, token)[0] == 400


def test_ghost_colour_and_token_scoping_over_http(live, room):
    code = room[1]
    owner = joined(live, code, "a")
    mate = joined(live, code, "b")
    status, body = call(
        live,
        "POST",
        "/f/ping",
        {"lat": 51.5, "lon": -0.1, "ghost_mode": "false"},
        owner,
    )
    assert status == 200 and body["ghost_mode"] is False
    assert call(live, "POST", "/f/profile", {"color": "red"}, owner)[0] == 400
    assert call(live, "POST", "/f/profile", {"ghost_mode": "true"}, owner)[0] == 200
    state = call(live, "GET", "/f/state", token=mate)[1]
    seen = next(m for m in state["members"] if m["name"] == "a")
    assert seen["ghost_mode"] is True and seen["lat"] is None
    assert call(live, "GET", f"/f/state?t={owner}")[0] == 401
    assert (
        call(live, "POST", f"/f/ping?t={owner}", {"lat": 51.5, "lon": -0.1})[0] == 401
    )
    assert call(live, "GET", f"/f/tiles/nope/1/2.mvt?t={owner}")[0] != 401


def test_negative_content_length_rejected(live, room):
    token = joined(live, room[1], "a")
    host, port = live[len("http://") :].split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=5)
    conn.putrequest("POST", "/f/ping")
    conn.putheader("X-Friend-Token", token)
    conn.putheader("Content-Type", "application/json")
    conn.putheader("Content-Length", "-5")
    conn.endheaders()
    response = conn.getresponse()
    assert response.status == 400
    assert "negative content length" in json.loads(response.read())["error"]
    conn.close()


def test_join_rate_limit_hits_429(live, room):
    code = room[1]
    statuses = [
        call(live, "POST", "/f/join", {"invite_code": code, "name": f"n{i}"})[0]
        for i in range(friends_server.JOIN_LIMIT + 1)
    ]
    assert statuses[:-1] == [200] * friends_server.JOIN_LIMIT
    assert statuses[-1] == 429


def test_cli_create_room_prints_group_link(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MYMAPS_FRIENDS_DB", str(tmp_path / "cli.db"))
    assert friends_cli.main(["create-room", "--name", "the mandem"]) == 0
    out = capsys.readouterr().out
    assert "groupmap://join?room=the+mandem" in out
    assert "squadmap" not in out


# ---- live events, trails, labels, fog and history ------------------------


def read_sse(resp, wanted, timeout_s=5.0):
    """Read until one named SSE event arrives, ignoring keepalives."""
    end = time.monotonic() + timeout_s
    name = None
    while time.monotonic() < end:
        line = resp.readline().decode().strip()
        if line.startswith("event: "):
            name = line[len("event: ") :]
        elif line.startswith("data: "):
            if name == wanted:
                return json.loads(line[len("data: ") :])
            name = None
    raise AssertionError(f"no {wanted} event")


def open_stream(base, token):
    request = urllib.request.Request(base + "/f/stream?once=1")
    request.add_header("X-Friend-Token", token)
    return urllib.request.urlopen(request, timeout=10)


def test_stream_needs_a_header_token_and_pushes_room_updates(live, room):
    code = room[1]
    tokens = [joined(live, code, name) for name in ("a", "b")]
    assert call(live, "GET", "/f/stream")[0] == 401
    assert call(live, "GET", f"/f/stream?t={tokens[0]}")[0] == 401
    resp = open_stream(live, tokens[0])
    try:
        hello = read_sse(resp, "hello")
        assert hello == {"ok": True, "room_id": room[0].id}
        assert (
            call(live, "POST", "/f/ping", {"lat": 51.5, "lon": -0.1}, tokens[1])[0]
            == 200
        )
        update = read_sse(resp, "update")
        assert update["kind"] == "ping" and update["actor_id"]
    finally:
        resp.close()


def test_stream_returns_429_when_the_room_is_full(live, room):
    token = joined(live, room[1], "a")
    boxes = [
        friends_events.BUS.subscribe(room[0].id)
        for _ in range(friends_events.MAX_SUBS_PER_ROOM)
    ]
    try:
        assert call(live, "GET", "/f/stream", token=token)[0] == 429
        assert call(live, "GET", f"/f/stream?t={token}")[0] == 401
    finally:
        for box in boxes:
            friends_events.BUS.unsubscribe(room[0].id, box)
    assert friends_events.BUS.subscriber_count(room[0].id) == 0


def test_stream_backpressure_drops_old_events_and_caps_subscribers(room):
    bus = friends_events.RoomEventBus(max_subs=2)
    boxes = [bus.subscribe(room[0].id) for _ in range(2)]
    with pytest.raises(friends_events.RoomBusFull):
        bus.subscribe(room[0].id)
    for index in range(friends_events.QUEUE_SIZE + 3):
        bus.publish(room[0].id, f"k{index}")
    assert boxes[0].qsize() == friends_events.QUEUE_SIZE
    assert boxes[0].get()["kind"] == "k3"  # oldest three were dropped
    for box in boxes:
        bus.unsubscribe(room[0].id, box)
    assert bus.subscriber_count(room[0].id) == 0
    bus.publish(room[0].id, "none")  # an empty room is a no-op, not an error


def test_trails_are_ordered_downsampled_and_never_ghosts(con, room):
    created, code = room
    walker, _ = store.join_room(con, code, "a")
    ghost, _ = store.join_room(con, code, "b")
    for index in range(5):
        ping(con, walker, 51.5000 + index * 0.001, -0.1000, now=1000 + index * 60)
    ping(con, ghost, 51.5100, -0.1000, now=1000)
    store.update_profile(con, ghost, ghost_mode=True)
    trails = store.room_trails(con, created.id, now=1500)
    assert [trail["member_id"] for trail in trails] == [walker.id]
    trail = trails[0]
    assert trail["name"] == "a" and trail["color"] == walker.color
    stamps = [point["ts"] for point in trail["points"]]
    assert stamps == sorted(stamps) and stamps[0] == 1000 and stamps[-1] == 1240
    assert set(trail["points"][0]) == {"lat", "lon", "ts", "speed_mps", "motion"}
    mine = store.room_trails(con, created.id, hours=0.25, member_id=walker.id, now=1240)
    assert len(mine) == 1 and mine[0]["points"][-1]["ts"] == 1240
    assert store.room_trails(con, created.id, hours=0.001, now=1240)[0]["points"]
    assert store.clamp_hours(999.0) == friends_trails.TRAIL_HOURS_MAX
    assert store.clamp_hours(0.001) == friends_trails.TRAIL_HOURS_MIN


def test_trails_route_hides_ghosts_and_reports_clamped_hours(live, room):
    code = room[1]
    first = joined(live, code, "a")
    joined(live, code, "b")
    call(live, "POST", "/f/ping", {"lat": 51.5, "lon": -0.1}, first)
    body = call(live, "GET", "/f/trails?hours=0.001", token=first)[1]
    assert body["hours"] == friends_trails.TRAIL_HOURS_MIN
    assert [trail["name"] for trail in body["trails"]] == ["a"]
    assert call(live, "GET", "/f/trails?hours=nonsense", token=first)[0] == 400


def test_downsample_keeps_the_final_fix_and_caps_long_trails():
    assert friends_trails._downsample([]) == []
    tight = [
        {
            "lat": 51.5,
            "lon": -0.1,
            "ts": 1000 + index * 5,
            "speed_mps": 0,
            "motion": None,
        }
        for index in range(20)
    ]
    assert friends_trails._downsample(tight) == [tight[0], tight[-1]]
    spread = [
        {
            "lat": 51.5 + index * 0.001,
            "lon": -0.1,
            "ts": 1000 + index * 60,
            "speed_mps": 1.0,
            "motion": "walking",
        }
        for index in range(200)
    ]
    sampled = friends_trails._downsample(spread)
    assert len(sampled) <= friends_trails.TRAIL_POINT_CAP
    assert sampled[0] is spread[0] and sampled[-1] is spread[-1]


def test_nearest_place_label_prefers_a_room_spot_then_a_hub(monkeypatch):
    def hits(kinds, _near, _limit, **_ignored):
        if kinds == friends_logic.HUB_KINDS:
            return [{"name": "Westfield", "kind": "mall", "distance_m": 120.0}]
        return [{"name": "Stratford", "kind": "area", "distance_m": 1900.0}]

    monkeypatch.setattr(places, "nearest_by_kind", hits)
    near = [{"name": "Nando's", "lat": 51.5, "lon": -0.1}]
    assert friends_logic.nearest_place_label(51.5, -0.1, spots=near) == "at Nando's"
    far = [{"name": "Nando's", "lat": 51.6, "lon": -0.1}]
    assert friends_logic.nearest_place_label(51.5, -0.1, spots=far) == "near Westfield"
    broken = [{"name": "", "lat": 51.5, "lon": -0.1}, {"lat": "x"}, {}]
    assert (
        friends_logic.nearest_place_label(51.5, -0.1, spots=broken) == "near Westfield"
    )


def test_nearest_place_label_falls_back_to_the_area_within_2_5km(monkeypatch):
    def only_area(_kinds, _near, _limit, **_ignored):
        return [{"name": "Stratford", "kind": "area", "distance_m": 1900.0}]

    def hubless(kinds, near, limit, **_ignored):
        return [] if kinds == friends_logic.HUB_KINDS else only_area(kinds, near, limit)

    monkeypatch.setattr(places, "nearest_by_kind", hubless)
    assert friends_logic.nearest_place_label(51.5, -0.1) == "in Stratford"

    def too_far(kinds, _near, _limit, **_ignored):
        return (
            []
            if kinds == friends_logic.HUB_KINDS
            else [{"name": "Cambridge", "kind": "town", "distance_m": 3000.0}]
        )

    monkeypatch.setattr(places, "nearest_by_kind", too_far)
    assert friends_logic.nearest_place_label(51.5, -0.1) is None


def test_linkup_gets_a_place_name_and_ghosting_keeps_the_history(con, room):
    created, code = room
    first, _ = store.join_room(con, code, "a")
    second, _ = store.join_room(con, code, "b")
    social.create_spot(con, first, "Nando's", lat=51.5000, lon=-0.1000, now=900)
    ping(con, first, 51.5000, -0.1000, now=1000)
    result = ping(con, second, 51.5003, -0.1000, now=1000)
    linkup = result["active_linkups"][0]
    assert linkup["place_name"] == "at Nando's"
    before = social.room_state(con, created.id, first.id, now=1000)
    assert before["linkup_stats"] == {
        "total_linkups": 1,
        "total_minutes": 0,
        "active_count": 1,
    }
    assert {row["linkup_count"] for row in before["members"]} == {1}
    assert before["recent_linkups"][0]["place_name"] == "at Nando's"
    store.update_profile(con, second, ghost_mode=True)
    after = social.room_state(con, created.id, first.id, now=1000)
    assert after["linkups"] == [] and after["linkup_stats"]["total_linkups"] == 0
    assert after["recent_linkups"] == []
    # the row survives as history, it is only hidden from the other members
    rows = con.execute(
        "SELECT * FROM linkups WHERE room_id = ?", (created.id,)
    ).fetchall()
    assert len(rows) == 1
    own = social.room_state(con, created.id, second.id, now=1000)
    assert own["linkup_stats"]["total_linkups"] == 1
    assert own["linkup_stats"]["active_count"] == 0


def test_fog_reports_true_uncapped_totals_and_today(con, room):
    created, code = room
    walker, _ = store.join_room(con, code, "a")
    driver, _ = store.join_room(con, code, "b")
    ping(con, walker, 51.5000, -0.1000, speed_mps=1.4, accuracy_m=10, now=1000)
    ping(con, driver, 51.5300, -0.1000, speed_mps=20, accuracy_m=10, now=1000)
    fog = social.room_state(con, created.id, walker.id, now=1000)["fog"]
    assert fog["total_my_cells"] == 5 and fog["total_group_cells"] == 5
    assert fog["today_my_cells"] == 5 and fog["today_group_cells"] == 5
    assert fog["my_km2"] == round(5 * 0.00804, 2) == 0.04
    assert fog["group_km2"] == round(5 * 0.00804, 2) == 0.04
    assert fog["london_pct"] == 0.003
    board = {row["member_id"]: row for row in fog["leaderboard"]}
    assert board[walker.id]["km2"] == 0.04 and board[walker.id]["today_cells"] == 5
    assert driver.id not in board  # a fast fix is not a walked cell
    assert len(fog["my_cells"]) == 5 and len(fog["group_cells"]) == 5
    stale = social.room_state(con, created.id, walker.id, now=1000 + 90_000)["fog"]
    assert stale["total_my_cells"] == 5 and stale["today_my_cells"] == 0
    assert stale["today_group_cells"] == 0


def test_spots_carry_their_creators_name(con, room):
    created, code = room
    owner, _ = store.join_room(con, code, "a")
    social.create_spot(con, owner, "Nando's", lat=51.5, lon=-0.1, now=1000)
    spots = social.room_state(con, created.id, owner.id, now=1000)["spots"]
    assert [spot["creator_name"] for spot in spots] == ["a"]


# ---- regression: route contract, SSE privacy, caps and proxy keys --------


ROUTE_QUERY = "from_lat=51.5&from_lon=-0.1&to_lat=51.51&to_lon=-0.1"


def test_route_normalises_foot_and_transit_payloads(live, room, monkeypatch):
    token = joined(live, room[1], "a")
    line = [[51.5, -0.1], [51.51, -0.1]]
    monkeypatch.setattr(
        places,
        "route",
        lambda _origin, _dest, _mode="foot": {
            "ok": True,
            "seconds": 720,
            "distance_m": 1500.0,
            "line": line,
            "steps": [],
        },
    )
    status, body = call(live, "GET", f"/f/route?{ROUTE_QUERY}&mode=foot", token=token)
    assert status == 200
    assert body == {
        "ok": True,
        "mode": "foot",
        "minutes": 12.0,
        "distance_m": 1500.0,
        "summary": "Foot · 1.5 km",
        "line": line,
        "steps": [],
    }
    monkeypatch.setattr(
        friends_reads.transit,
        "journeys",
        lambda _origin, _dest, _when=None: {
            "ok": True,
            "journeys": [
                {
                    "duration_min": 24,
                    "legs": [
                        {"line": "Central", "coords": line},
                        {"line": "Central", "coords": line[::-1]},
                    ],
                }
            ],
        },
    )
    status, body = call(
        live, "GET", f"/f/route?{ROUTE_QUERY}&mode=transit", token=token
    )
    assert status == 200 and body["mode"] == "transit"
    assert body["minutes"] == 24.0 and body["summary"] == "Central · 24 min"
    assert body["line"] == line + line[::-1]
    assert 2000 < body["distance_m"] < 2300
    bad = call(live, "GET", f"/f/route?{ROUTE_QUERY}&mode=teleport", token=token)
    assert bad[0] == 400 and "mode" in bad[1]["error"]


def test_ghost_ping_never_emits_a_ping_event(live, room):
    token = joined(live, room[1], "a")
    box = friends_events.BUS.subscribe(room[0].id, "watcher")
    try:
        status, body = call(
            live,
            "POST",
            "/f/ping",
            {"lat": 51.5, "lon": -0.1, "ghost_mode": True},
            token,
        )
        assert status == 200 and body["ghost_mode"] is True
        kinds = []
        while not box.empty():
            kinds.append(box.get_nowait()["kind"])
        assert kinds == ["profile"]  # only the vanish is announced, once
        call(
            live,
            "POST",
            "/f/ping",
            {"lat": 51.5, "lon": -0.1, "ghost_mode": True},
            token,
        )
        assert box.empty()  # a ghost's later background pings stay dark
    finally:
        friends_events.BUS.unsubscribe(room[0].id, box)


def test_head_stream_answers_at_once_and_one_member_is_capped(live, room):
    token = joined(live, room[1], "a")
    began = time.monotonic()
    assert call(live, "HEAD", "/f/stream", token=token)[0] == 200
    assert time.monotonic() - began < 2.0, "HEAD must not open a stream"
    me = call(live, "GET", "/f/state", token=token)[1]["members"][0]["id"]
    boxes = [
        friends_events.BUS.subscribe(room[0].id, me)
        for _ in range(friends_events.MAX_SUBS_PER_MEMBER)
    ]
    try:
        # a fourth stream from one token must not starve the room
        assert call(live, "GET", "/f/stream", token=token)[0] == 429
    finally:
        for box in boxes:
            friends_events.BUS.unsubscribe(room[0].id, box)
    assert friends_events.BUS.subscriber_count(room[0].id) == 0


def test_trails_rejects_non_finite_hours(live, room):
    token = joined(live, room[1], "a")
    for hours in ("nan", "inf", "-inf"):
        status, body = call(live, "GET", f"/f/trails?hours={hours}", token=token)
        assert status == 400 and "hours" in body["error"]
    with pytest.raises(ValueError):
        friends_trails.clamp_hours(float("nan"))


def test_ghosting_sets_linkup_inactive_without_rewriting_the_clock(con, room):
    created, code = room
    first, _ = store.join_room(con, code, "a")
    second, _ = store.join_room(con, code, "b")
    now = int(time.time())
    ping(con, first, 51.5000, -0.1000, now=now)
    ping(con, second, 51.5003, -0.1000, now=now)
    select = "SELECT active, started_at, last_seen_at FROM linkups"
    before = con.execute(select).fetchone()
    assert before["active"] == 1 and before["started_at"] <= before["last_seen_at"]
    store.update_profile(con, second, ghost_mode=True)
    after = con.execute(select).fetchone()
    assert after["active"] == 0
    # the meetup happened: its clock is history and a ghost must not rewrite it
    assert (after["started_at"], after["last_seen_at"]) == (
        before["started_at"],
        before["last_seen_at"],
    )
    assert store.detect_linkups(con, created.id, now=now) == []


def test_zero_minute_leg_is_reachable_not_penalised(con, room, monkeypatch):
    created, code = room
    first, _ = store.join_room(con, code, "a")
    second, _ = store.join_room(con, code, "b")
    ping(con, first, 51.5000, -0.1000, now=1000)
    ping(con, second, 51.5100, -0.1000, now=1000)
    monkeypatch.setattr(
        friends_logic,
        "candidate_hubs",
        lambda _centre, _limit=4: [friends_logic.Place("At A", "park", 51.5, -0.1)],
    )

    def journeys(origin, _dest):
        # the first member is standing at the hub: a real zero-minute leg
        minutes = 0 if origin == (51.5, -0.1) else 6
        return {"ok": True, "journeys": [{"duration_min": minutes, "legs": []}]}

    monkeypatch.setattr(friends_logic.transit, "journeys", journeys)
    result = friends_logic.meet_halfway(con, created.id, [], "transit")
    candidate = result["candidates"][0]
    assert candidate["unreachable_count"] == 0
    assert [leg["minutes"] for leg in candidate["legs"]] == [0.0, 6.0]
    assert candidate["score"] == pytest.approx(6 * 1.3 + 3.0)
    monkeypatch.setattr(
        friends_logic.routing,
        "route",
        lambda *_args, **_kwargs: {"ok": True, "seconds": 0, "line": []},
    )
    assert friends_logic._route_leg((51.5, -0.1), (51.5, -0.1), "foot").minutes == 0.0


def test_forwarded_for_keys_the_join_limit_behind_the_local_proxy(live, room):
    code = room[1]
    # the funnel terminates on this box, so every peer looks like loopback
    forwarded = {"X-Forwarded-For": "9.9.9.9, 5.5.5.5"}
    assert friends_limits.client_key("127.0.0.1", forwarded) == "5.5.5.5"
    assert friends_limits.client_key("10.0.0.7", forwarded) == "10.0.0.7"
    friend = {"X-Forwarded-For": "203.0.113.9"}
    stranger = {"X-Forwarded-For": "198.51.100.4"}
    statuses = [
        call(
            live,
            "POST",
            "/f/join",
            {"invite_code": code, "name": f"n{i}"},
            headers=friend,
        )[0]
        for i in range(friends_server.JOIN_LIMIT)
    ]
    assert set(statuses) == {200}
    spent = call(
        live, "POST", "/f/join", {"invite_code": code, "name": "x"}, headers=friend
    )
    assert spent[0] == 429
    other = call(
        live, "POST", "/f/join", {"invite_code": code, "name": "y"}, headers=stranger
    )
    assert other[0] == 200
