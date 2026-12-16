"""The standalone friends server over real HTTP: auth, joins, spots, isolation."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from my_maps import friends_db as store
from my_maps import friends_server


@pytest.fixture(autouse=True)
def _clean_limits():
    """The limiters are process-wide: one test must not starve the next."""
    for limiter in (friends_server.JOIN_LIMITER, friends_server.TOKEN_LIMITER):
        limiter.clear()
    friends_server.WRITE_LIMITER.clear()
    yield
    for limiter in (friends_server.JOIN_LIMITER, friends_server.TOKEN_LIMITER):
        limiter.clear()
    friends_server.WRITE_LIMITER.clear()


@pytest.fixture()
def con(tmp_path):
    connection = store.connect(tmp_path / "friends.db")
    yield connection
    connection.close()


@pytest.fixture()
def room(con):
    return store.create_room(con, "the mandem", "ABCD-1234")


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


def joined(base, code, name):
    """Join a room over HTTP and hand back the bearer token."""
    status, body = call(base, "POST", "/f/join", {"invite_code": code, "name": name})
    assert status == 200
    return body["member_token"]


# ---- rooms, joins, auth --------------------------------------------------


def test_join_http_roundtrip(live, room):
    created, code = room
    status, body = call(
        live, "POST", "/f/join", {"invite_code": code.lower(), "name": "sam"}
    )
    assert status == 200 and body["room_id"] == created.id
    assert body["room_name"] == "the mandem" and len(body["member_token"]) > 30
    status, state = call(live, "GET", "/f/state", token=body["member_token"])
    assert status == 200 and state["members"][0]["name"] == "sam"


def test_leave_takes_a_bearer_token_and_still_401s_afterwards(live, room):
    token = joined(live, room[1], "a")
    assert call(live, "POST", "/f/leave", {})[0] == 401  # no token, no leave
    request = urllib.request.Request(live + "/f/leave", data=b"{}", method="POST")
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=10) as resp:
        assert resp.status == 200
    assert call(live, "GET", "/f/state", token=token)[0] == 401


def test_join_and_auth_failures(live, room):
    _, code = room
    assert (
        call(live, "POST", "/f/join", {"invite_code": "WRONG-CODE", "name": "x"})[0]
        == 403
    )
    assert call(live, "POST", "/f/join", {"invite_code": code, "name": ""})[0] == 400
    assert call(live, "GET", "/f/state")[0] == 401
    assert call(live, "GET", "/f/state", token="nope")[0] == 401


def test_healthz_and_malformed_body(live, room):
    status, health = call(live, "GET", "/f/healthz")
    assert status == 200 and health["ok"] is True
    assert health["service"] == "friends" and health["db_ok"] is True
    token = joined(live, room[1], "a")
    request = urllib.request.Request(live + "/f/ping", data=b"{not json", method="POST")
    request.add_header("X-Friend-Token", token)
    try:
        urllib.request.urlopen(request, timeout=10)
    except urllib.error.HTTPError as exc:
        assert exc.code == 400
    else:  # pragma: no cover - the request must fail
        raise AssertionError("malformed json was accepted")


def test_tiles_require_token_and_shape(live, room):
    assert call(live, "GET", "/f/tiles/12/2047/1362.mvt")[0] == 401
    token = joined(live, room[1], "a")
    assert call(live, "GET", "/f/tiles/nope/1/2.mvt", token=token)[0] == 404


# ---- pings and state -----------------------------------------------------


def test_ping_state_roundtrip(live, room):
    token = joined(live, room[1], "a")
    status, body = call(
        live,
        "POST",
        "/f/ping",
        {"lat": 51.5000, "lon": -0.1000, "speed_mps": 1.2},
        token,
    )
    assert status == 200 and "active_linkups" in body
    status, state = call(live, "GET", "/f/state", token=token)
    mine = state["members"][0]
    assert mine["lat"] == 51.5 and mine["lon"] == -0.1
    assert mine["arrived_at"] is not None


def test_ping_rejects_bad_coordinates(live, room):
    _, code = room
    token = joined(live, code, "a")
    assert call(live, "POST", "/f/ping", {"lat": 91, "lon": 0}, token)[0] == 400
    assert call(live, "POST", "/f/ping", {"lat": "abc", "lon": 0}, token)[0] == 400
    assert call(live, "POST", "/f/ping", {"lat": 51.5}, token)[0] == 400
    assert (
        call(
            live,
            "POST",
            "/f/ping",
            {"lat": 51.5, "lon": -0.1, "ghost_mode": True},
            token,
        )[0]
        == 200
    )


# ---- spots and bumps over HTTP ------------------------------------------


def test_spots_and_bumps_over_http(live, room):
    _created, code = room
    owner = joined(live, code, "a")
    mate = joined(live, code, "b")
    status, body = call(
        live, "POST", "/f/spots", {"name": "Nando's", "lat": 51.5, "lon": -0.1}, owner
    )
    assert status == 200
    spot_id = body["spot"]["id"]
    assert call(live, "POST", f"/f/spots/{spot_id}/like", {}, mate)[1]["liked"] is True
    assert call(live, "DELETE", f"/f/spots/{spot_id}", token=mate)[0] == 404
    assert call(live, "DELETE", f"/f/spots/{spot_id}", token=owner)[0] == 200
    assert (
        call(live, "POST", "/f/bump", {"to_id": "nobody", "emoji": "👋"}, owner)[0]
        == 404
    )
    target = call(live, "GET", "/f/state", token=mate)[1]["members"]
    mate_id = next(m["id"] for m in target if m["name"] == "b")
    assert (
        call(
            live,
            "POST",
            "/f/bump",
            {"to_id": mate_id, "emoji": "👋", "text": "yo"},
            owner,
        )[0]
        == 200
    )


def test_meet_halfway_http_needs_two_members(live, room):
    token = joined(live, room[1], "a")
    call(live, "POST", "/f/ping", {"lat": 51.5, "lon": -0.1}, token)
    assert call(live, "GET", "/f/meet-halfway", token=token)[0] == 400
    assert call(live, "GET", "/f/meet-halfway?mode=teleport", token=token)[0] == 400


# ---- isolation -----------------------------------------------------------


def test_personal_routes_do_not_exist(live):
    for route in ("/v2/delta", "/api/pins", "/v2/radar"):
        assert call(live, "GET", route)[0] == 404
