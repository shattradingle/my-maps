"""Shared cross-client contract fixture: backend side.

The fixture under tests/fixtures/friends_contract_v1.json is also consumed by
the Android unit suite and the iOS Linux-side suite. It pins one room join,
the /f/state payload with meetup and backup spots, one foot route plus its
upstream outage, token revocation and old-client handling.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from my_maps import friends_db as store
from my_maps import friends_reads, friends_server

FIXTURE = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "friends_contract_v1.json").read_text()
)


@pytest.fixture(autouse=True)
def _clear_rate_limiters():
    for limiter in (
        friends_server.JOIN_LIMITER,
        friends_server.TOKEN_LIMITER,
        friends_server.WRITE_LIMITER,
        friends_server.READ_LIMITER,
        friends_server.STATE_LIMITER,
    ):
        limiter.clear()
    yield
    for limiter in (
        friends_server.JOIN_LIMITER,
        friends_server.TOKEN_LIMITER,
        friends_server.WRITE_LIMITER,
        friends_server.READ_LIMITER,
        friends_server.STATE_LIMITER,
    ):
        limiter.clear()


@pytest.fixture()
def isolated_friends(tmp_path):
    con = store.connect(tmp_path / "friends_contract_fixture.db")
    handler = type(
        "ContractFixtureHandler",
        (friends_server.Handler,),
        {"con": con, "lock": threading.Lock()},
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", con
    httpd.shutdown()
    httpd.server_close()
    con.close()


def _call(base: str, method: str, path: str, body=None, token=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Friend-Token", token)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}"), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}"), dict(exc.headers)


def _route_path() -> str:
    request = FIXTURE["directions"]["request"]
    query = urllib.parse.urlencode(request["query"])
    return f"{request['path']}?{query}"


def test_shared_contract_fixture_backend_roundtrip(isolated_friends, monkeypatch):
    base, con = isolated_friends

    # Contract identity and old-client behaviour are explicit, not implied.
    assert FIXTURE["contract"] == "mymaps-friends/1"
    assert friends_server.Handler.server_version == FIXTURE["contract"]
    version = FIXTURE["version"]
    assert version["server_header"] == FIXTURE["contract"]
    old = version["old_client"]
    assert old["contract"] == FIXTURE["contract"]
    assert old["rejected"] is False and old["expected_error"] is None
    assert old["response"]["status"] == 200

    # Join with a code; the old-client header is accepted today.
    join = FIXTURE["join"]
    room, code = store.create_room(
        con, join["room_name"], code=join["request"]["body"]["invite_code"]
    )
    assert code == join["request"]["body"]["invite_code"]
    status, joined, headers = _call(
        base,
        join["request"]["method"],
        join["request"]["path"],
        join["request"]["body"],
        headers={old["header"]: old["value"]},
    )
    assert status == old["response"]["status"]
    assert headers.get("Server", "").startswith(version["server_header"])
    assert set(joined) == set(join["response"])
    assert joined["ok"] is True
    assert joined["member_id"] and joined["member_token"]
    assert joined["token"] == joined["member_token"]
    assert joined["invite_code"] == join["response"]["invite_code"]
    assert joined["room_id"] == room.id
    assert joined["room_name"] == join["room_name"]
    token = joined["member_token"]

    # Create the meetup and backup spots from the fixture state, reading them
    # back through /f/state as a new client does.
    expected_state = FIXTURE["state"]["response"]
    spot_fields = FIXTURE["state"]["spot_fields"]
    for spot in expected_state["spots"]:
        status, created, _ = _call(
            base,
            "POST",
            "/f/spots",
            {
                "name": spot["name"],
                "note": spot["note"],
                "category": spot["category"],
                "lat": spot["lat"],
                "lon": spot["lon"],
            },
            token=token,
        )
        assert status == 200 and created["ok"] is True
        assert set(created["spot"]) == set(spot_fields)

    status, state, _ = _call(base, "GET", FIXTURE["state"]["request"]["path"], token=token)
    assert status == 200
    assert set(state) == set(expected_state)
    assert state["ok"] is True
    assert state["room"] == {"id": room.id, "name": expected_state["room"]["name"]}
    assert state["me_id"] == joined["member_id"]
    assert len(state["members"]) == 1
    assert set(state["members"][0]) == set(FIXTURE["state"]["member_fields"])
    assert state["members"][0]["id"] == joined["member_id"]
    assert state["members"][0]["name"] == expected_state["members"][0]["name"]
    assert state["members"][0]["ghost_mode"] is False
    assert state["members"][0]["linkup_count"] == 0
    assert state["members"][0]["trip"] is None
    assert len(state["spots"]) == 2
    for actual, sample in zip(state["spots"], expected_state["spots"], strict=True):
        assert set(actual) == set(spot_fields)
        for key in (
            "name",
            "note",
            "category",
            "lat",
            "lon",
            "creator_name",
            "like_count",
            "liked",
            "deleted",
        ):
            assert actual[key] == sample[key]
    assert [s["category"] for s in state["spots"]] == ["meetup", "backup"]
    assert state["linkups"] == expected_state["linkups"] == []
    assert state["bumps"] == expected_state["bumps"] == []
    assert state["recent_linkups"] == expected_state["recent_linkups"] == []
    assert state["linkup_stats"] == expected_state["linkup_stats"]
    assert state["fog"] == expected_state["fog"]
    for key in ("geofences", "place_events", "checkins"):
        assert state[key] == expected_state[key] == []

    # Directions: a normal foot route maps the router payload to the shared
    # RoutePlan wire names, then an upstream outage fails honestly.
    directions = FIXTURE["directions"]
    upstream = directions["upstream"]
    monkeypatch.setattr(
        friends_reads.places, "route", lambda start, end, mode: upstream
    )
    status, route, _ = _call(
        base, directions["request"]["method"], _route_path(), token=token
    )
    assert status == 200
    assert route == directions["response"]
    assert set(directions["route_plan_fields"]) <= set(route)

    outage = directions["outage"]
    monkeypatch.setattr(
        friends_reads.places, "route", lambda start, end, mode: outage["upstream"]
    )
    status, failed, _ = _call(
        base, directions["request"]["method"], _route_path(), token=token
    )
    assert status == outage["response"]["status"] == 502
    assert failed == outage["response"]["body"]

    # Revocation: /f/leave rotates the token hash; the old token now gets the
    # explicit unknown-token 401, distinct from a missing token.
    revoke = FIXTURE["revoke"]
    status, left, _ = _call(
        base,
        revoke["leave"]["method"],
        revoke["leave"]["path"],
        revoke["leave"]["body"],
        token=token,
    )
    assert status == 200 and left == revoke["leave"]["response"]
    status, revoked, _ = _call(
        base, revoke["request"]["method"], revoke["request"]["path"], token=token
    )
    assert status == revoke["response"]["status"] == 401
    assert revoked == revoke["response"]["body"]
    status, route_denied, _ = _call(
        base, directions["request"]["method"], _route_path(), token=token
    )
    assert status == 401 and route_denied == revoke["response"]["body"]

    missing = FIXTURE["missing_token"]
    status, no_token, _ = _call(
        base, missing["request"]["method"], missing["request"]["path"]
    )
    assert status == missing["response"]["status"] == 401
    assert no_token == missing["response"]["body"]
    assert no_token["error"] != revoked["error"]
