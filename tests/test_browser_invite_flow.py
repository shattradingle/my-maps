"""Targeted checks for the browser invite -> meetup -> directions milestone.

Covers clean join on a throwaway fixture room, viewing a meetup spot and
requesting directions without a native install, cross-room isolation, old or
revoked invites/tokens, and switching rooms via a second-outing ?code= link.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from my_maps import friends_db as store
from my_maps import friends_reads, friends_server

APP_JS = Path(__file__).resolve().parent.parent / "web_friends" / "app.js"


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
    con = store.connect(tmp_path / "friends_invite_fixture.db")
    handler = type(
        "BrowserInviteFixtureHandler",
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


def _call(base: str, method: str, path: str, body=None, token: str | None = None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Friend-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_browser_invite_join_meetup_directions_and_isolation(
    isolated_friends, monkeypatch
):
    base, con = isolated_friends

    # Deterministic offline route response so the test never needs external APIs.
    monkeypatch.setattr(
        friends_reads.transit,
        "journeys",
        lambda start, end, when=None: {
            "ok": True,
            "journeys": [
                {
                    "duration_min": 12,
                    "arrival_time": "2026-12-14T19:00:00Z",
                    "fare_pence": 185,
                    "legs": [
                        {
                            "mode": "tube",
                            "line": "Northern",
                            "line_color": "#000000",
                            "coords": [[start[0], start[1]], [end[0], end[1]]],
                        }
                    ],
                }
            ],
        },
    )

    # Seed throwaway Room A (meetup + backup) and Room B (private fixture).
    _, code_a = store.create_room(con, "Outing Fixture A", "MEET-7788")
    host_a, _ = store.join_room(con, code_a, "Alex", "👋", "#38BDF8")
    spot_a = store.create_spot(
        con,
        host_a,
        "Soho Square Meetup",
        lat=51.5152,
        lon=-0.1322,
        category="meetup",
        note="7pm by the hut",
    )

    _, code_b = store.create_room(con, "Private Fixture B", "PRIV-9944")
    host_b, tok_b = store.join_room(con, code_b, "SecretB", "🔥", "#F472B6")
    spot_b = store.create_spot(
        con,
        host_b,
        "Secret Room B Pin",
        lat=51.5014,
        lon=-0.1419,
        category="secret",
        note="isolated",
    )

    # 1. Browser invite page loads with no native app required.
    with urllib.request.urlopen(f"{base}/?code={code_a}", timeout=5) as resp:
        html = resp.read().decode()
        assert resp.status == 200
        assert 'id="join-code"' in html
        assert "/f/app/app.js" in html

    # 2. Old / invalid invite code is rejected cleanly.
    status, bad = _call(
        base, "POST", "/f/join", {"invite_code": "DEAD-0000", "name": "Guest1"}
    )
    assert status == 403
    assert "not a room" in bad.get("error", "").lower()

    # 3. Clean join on Room A, view meetup spot without sharing live location,
    #    and request transit directions to the meetup spot.
    status, joined = _call(
        base,
        "POST",
        "/f/join",
        {"invite_code": code_a, "name": "Guest1", "device_id": "browser-guest-1"},
    )
    assert status == 200
    tok_guest = joined["member_token"]
    assert joined["room_name"] == "Outing Fixture A"

    status, state_a = _call(base, "GET", "/f/state", token=tok_guest)
    assert status == 200
    spot_names_a = [s["name"] for s in state_a["spots"]]
    member_names_a = [m["name"] for m in state_a["members"]]
    assert "Soho Square Meetup" in spot_names_a
    assert "Alex" in member_names_a and "Guest1" in member_names_a

    # 4. Cross-room isolation: Room A cannot see or mutate Room B data.
    assert "Secret Room B Pin" not in spot_names_a
    assert "SecretB" not in member_names_a
    status, _ = _call(base, "DELETE", f"/f/spots/{spot_b['id']}", token=tok_guest)
    assert status == 404
    status, _ = _call(base, "POST", f"/f/spots/{spot_b['id']}/like", token=tok_guest)
    assert status == 404
    # Room B spot is still intact for Room B.
    status, state_b = _call(base, "GET", "/f/state", token=tok_b)
    assert status == 200
    assert [s["name"] for s in state_b["spots"]] == ["Secret Room B Pin"]
    assert spot_a["name"] not in [s["name"] for s in state_b["spots"]]

    # 5. Directions to the meetup spot work without live GPS.
    status, route = _call(
        base,
        "GET",
        "/f/route?from_lat=51.5072&from_lon=-0.1276&to_lat=51.5152&to_lon=-0.1322&mode=transit",
        token=tok_guest,
    )
    assert status == 200
    assert route["ok"] is True
    assert route["minutes"] == 12
    assert len(route["journeys"]) == 1

    # 6. Token revocation via /f/leave immediately blocks state and routing.
    status, left = _call(base, "POST", "/f/leave", {}, token=tok_guest)
    assert status == 200 and left["ok"] is True
    status, _ = _call(base, "GET", "/f/state", token=tok_guest)
    assert status == 401
    status, _ = _call(
        base,
        "GET",
        "/f/route?from_lat=51.5072&from_lon=-0.1276&to_lat=51.5152&to_lon=-0.1322&mode=transit",
        token=tok_guest,
    )
    assert status == 401

    # Reclaiming with the same device rotates the token and revokes the previous one.
    status, rejoined = _call(
        base,
        "POST",
        "/f/join",
        {"invite_code": code_a, "name": "Guest1", "device_id": "browser-guest-1"},
    )
    assert status == 200
    tok_new = rejoined["member_token"]
    assert tok_new != tok_guest
    assert _call(base, "GET", "/f/state", token=tok_guest)[0] == 401
    assert _call(base, "GET", "/f/state", token=tok_new)[0] == 200


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_browser_boot_honors_new_invite_code_over_stored_session():
    """Opening /?code=<NEW> while holding an old room session must show join."""
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");

function runBoot(search, storedSession) {
  const els = new Map();
  function makeEl(id) {
    const classes = new Set(id === "join-screen" || id === "hud" ? ["hidden"] : []);
    return {
      id,
      value: "",
      textContent: "",
      innerHTML: "",
      style: {},
      dataset: {},
      classList: {
        add: (...c) => c.forEach((x) => classes.add(x)),
        remove: (...c) => c.forEach((x) => classes.delete(x)),
        contains: (c) => classes.has(c),
        toggle: (c, f) => (f ? classes.add(c) : classes.delete(c)),
      },
      querySelectorAll: () => [],
      addEventListener: () => {},
    };
  }
  const store = new Map();
  if (storedSession) store.set("maps_friends_session_v1", JSON.stringify(storedSession));
  const sandbox = {
    window: { location: { origin: "http://localhost:18845", search }, matchMedia: () => ({ matches: false }), navigator: {} },
    location: { origin: "http://localhost:18845", search },
    navigator: { userAgent: "Mozilla/5.0" },
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
    document: {
      visibilityState: "visible",
      getElementById: (id) => {
        if (!els.has(id)) els.set(id, makeEl(id));
        return els.get(id);
      },
      addEventListener: () => {},
    },
    URLSearchParams,
    maplibregl: { Map: function () { return { on() {}, remove() {} }; } },
    fetch: () => new Promise(() => {}),
    setInterval: () => 1,
    clearInterval: () => {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    console,
  };
  vm.runInNewContext(src, sandbox);
  return {
    joinVisible: !sandbox.document.getElementById("join-screen").classList.contains("hidden"),
    hudVisible: !sandbox.document.getElementById("hud").classList.contains("hidden"),
    joinCode: sandbox.document.getElementById("join-code").value,
    joinBtnBound: typeof sandbox.document.getElementById("join-btn").onclick === "function",
  };
}

const existing = { member_token: "tok1", member_id: "m1", room_id: "r1", room_name: "Outing 1", invite_code: "MEET-7788" };
const diff = runBoot("?code=OUT2-9999", existing);
const same = runBoot("?code=meet7788", existing);
const bare = runBoot("", existing);
process.stdout.write(JSON.stringify({ diff, same, bare }));
"""
    proc = subprocess.run(
        ["node", "-e", harness, str(APP_JS)],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    out = json.loads(proc.stdout)
    assert out["diff"] == {"joinVisible": True, "hudVisible": False, "joinCode": "OUT2-9999", "joinBtnBound": True}
    assert out["same"] == {"joinVisible": False, "hudVisible": True, "joinCode": "MEET7788", "joinBtnBound": True}
    assert out["bare"] == {"joinVisible": False, "hudVisible": True, "joinCode": "", "joinBtnBound": True}
