"""Tests for scripts/prepare_outing_room.py: private room outputs + browser flow."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from my_maps import friends_db as store
from my_maps import friends_reads, friends_server

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prepare_outing_room.py"
BASE_URL = "https://outing.example.test"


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


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _args(
    db: Path,
    out: Path,
    *,
    name: str = "Outing 1 - Soho Square",
    code: str | None = "TEST-7788",
    meetup_name: str = "Soho Square",
    meetup_lat: float = 51.5152,
    meetup_lon: float = -0.1322,
    meetup_time: str = "14:00",
    backup_name: str = "Golden Square",
    backup_lat: float = 51.5114,
    backup_lon: float = -0.1372,
) -> list[str]:
    args = [
        "--db", str(db),
        "--name", name,
        "--meetup-name", meetup_name,
        "--meetup-lat", str(meetup_lat),
        "--meetup-lon", str(meetup_lon),
        "--meetup-time", meetup_time,
        "--backup-name", backup_name,
        "--backup-lat", str(backup_lat),
        "--backup-lon", str(backup_lon),
        "--base-url", BASE_URL,
        "--out", str(out),
    ]
    if code is not None:
        args += ["--code", code]
    return args


def test_prepare_outing_room_temp_db_private_artifacts(tmp_path):
    db = tmp_path / "friends.db"
    out = tmp_path / "private" / "room.json"
    draft_out = tmp_path / "private" / "invite_draft.txt"

    proc = _run(_args(db, out))

    assert proc.returncode == 0, proc.stderr
    assert "join link   https://outing.example.test/?code=TEST-7788" in proc.stdout
    assert "Draft invite (not sent):" in proc.stdout
    assert "Soho Square at 14:00" in proc.stdout
    assert "Golden Square" in proc.stdout
    assert out.exists() and draft_out.exists()
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert stat.S_IMODE(draft_out.stat().st_mode) == 0o600
    assert stat.S_IMODE(out.parent.stat().st_mode) == 0o700

    saved = json.loads(out.read_text(encoding="utf-8"))
    draft = draft_out.read_text(encoding="utf-8")
    assert saved["room_name"] == "Outing 1 - Soho Square"
    assert saved["invite_code"] == "TEST-7788"
    assert saved["join_url"] == "https://outing.example.test/?code=TEST-7788"
    assert saved["meetup"]["name"] == "Soho Square"
    assert saved["meetup"]["category"] == "meetup"
    assert "Meet 14:00." in saved["meetup"]["note"]
    assert "Backup: Golden Square." in saved["meetup"]["note"]
    assert saved["backup"]["name"] == "Golden Square"
    assert saved["backup"]["category"] == "backup"
    assert saved["join_url"] in draft
    assert "not sent" in draft.lower()
    assert "TEST-7788" not in proc.stderr

    con = store.connect(db)
    try:
        rooms = con.execute("SELECT * FROM rooms").fetchall()
        spots = con.execute("SELECT * FROM spots ORDER BY category").fetchall()
        members = con.execute("SELECT COUNT(*) FROM members").fetchone()[0]
    finally:
        con.close()
    assert len(rooms) == 1 and rooms[0]["id"] == saved["room_id"]
    assert members == 0
    assert {row["category"] for row in spots} == {"meetup", "backup"}
    meetup = next(row for row in spots if row["category"] == "meetup")
    backup = next(row for row in spots if row["category"] == "backup")
    assert meetup["room_id"] == saved["room_id"]
    assert backup["room_id"] == saved["room_id"]
    assert "14:00" in meetup["note"] and "Golden Square" in meetup["note"]


@pytest.fixture()
def prepared_friends_server(tmp_path, monkeypatch):
    db = tmp_path / "friends_browser.db"
    out = tmp_path / "private" / "room.json"
    proc = _run(_args(db, out, name="Outing Browser Test", code="FLOW-7788"))
    assert proc.returncode == 0, proc.stderr
    con = store.connect(db)

    # A separate private room proves the prepared room is isolated.
    _, secret_code = store.create_room(con, "Secret Fixture", "SECR-9944")
    secret_host, secret_token = store.join_room(
        con, secret_code, "SecretB", "🔥", "#F472B6"
    )
    secret_spot = store.create_spot(
        con,
        secret_host,
        "Secret Room Pin",
        lat=51.5014,
        lon=-0.1419,
        category="spot",
        note="isolated",
    )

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

    handler = type(
        "PrepareOutingFixtureHandler",
        (friends_server.Handler,),
        {"con": con, "lock": threading.Lock()},
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield {
            "base": f"http://127.0.0.1:{httpd.server_address[1]}",
            "db": db,
            "out": out,
            "code": "FLOW-7788",
            "secret_spot": secret_spot,
            "secret_token": secret_token,
        }
    finally:
        httpd.shutdown()
        httpd.server_close()
        con.close()


def _call(base: str, method: str, path: str, body=None, token: str | None = None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("X-Friend-Token", token)
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_prepared_outing_room_browser_join_directions_and_isolation(
    prepared_friends_server,
):
    info = prepared_friends_server
    base = info["base"]
    saved = json.loads(info["out"].read_text(encoding="utf-8"))

    with urllib.request.urlopen(
        f"{base}/?code={info['code']}", timeout=5
    ) as resp:
        html = resp.read().decode()
        assert resp.status == 200
        assert 'id="join-code"' in html
        assert "/f/app/app.js" in html

    status, joined = _call(
        base,
        "POST",
        "/f/join",
        {"invite_code": info["code"], "name": "Guest1"},
    )
    assert status == 200, joined
    token = joined["member_token"]
    assert joined["room_name"] == "Outing Browser Test"

    status, state = _call(base, "GET", "/f/state", token=token)
    assert status == 200, state
    names = {spot["name"] for spot in state["spots"]}
    assert {"Soho Square", "Golden Square"} <= names
    assert "Secret Room Pin" not in names
    assert [m["name"] for m in state["members"]] == ["Guest1"]

    meetup = saved["meetup"]
    status, route = _call(
        base,
        "GET",
        "/f/route?from_lat=51.5072&from_lon=-0.1276"
        f"&to_lat={meetup['lat']}&to_lon={meetup['lon']}&mode=transit",
        token=token,
    )
    assert status == 200, route
    assert route["ok"] is True and route["minutes"] == 12

    # The guest cannot see or touch the unrelated room's spot.
    status, _ = _call(
        base,
        "DELETE",
        f"/f/spots/{info['secret_spot']['id']}",
        token=token,
    )
    assert status == 404
    status, secret_state = _call(
        base, "GET", "/f/state", token=info["secret_token"]
    )
    assert status == 200
    assert [s["name"] for s in secret_state["spots"]] == ["Secret Room Pin"]


def test_duplicate_room_or_code_rejected_without_partial_rows(tmp_path):
    db = tmp_path / "friends.db"
    out = tmp_path / "private" / "room.json"
    proc = _run(_args(db, out, name="Outing Duplicate Check", code="DUP1-7788"))
    assert proc.returncode == 0, proc.stderr
    con = store.connect(db)
    try:
        counts = (
            con.execute("SELECT COUNT(*) FROM rooms").fetchone()[0],
            con.execute("SELECT COUNT(*) FROM spots").fetchone()[0],
            con.execute("SELECT COUNT(*) FROM members").fetchone()[0],
        )
    finally:
        con.close()
    assert counts == (1, 2, 0)

    dup_name = _run(
        _args(
            db,
            tmp_path / "other.json",
            name="Outing Duplicate Check",
            code="DUP2-7788",
        )
    )
    assert dup_name.returncode == 2
    assert "error:" in dup_name.stderr
    assert "room name already exists" in dup_name.stderr

    dup_code = _run(
        _args(
            db,
            tmp_path / "other.json",
            name="Outing Different Name",
            code="DUP1-7788",
        )
    )
    assert dup_code.returncode == 2
    assert "error:" in dup_code.stderr
    assert "invite code already in use" in dup_code.stderr

    con = store.connect(db)
    try:
        after = (
            con.execute("SELECT COUNT(*) FROM rooms").fetchone()[0],
            con.execute("SELECT COUNT(*) FROM spots").fetchone()[0],
            con.execute("SELECT COUNT(*) FROM members").fetchone()[0],
        )
    finally:
        con.close()
    assert after == counts
    assert not (tmp_path / "other.json").exists()


def test_missing_or_blank_spot_fields_rejected_without_partial_rows(tmp_path):
    db = tmp_path / "friends.db"
    # Pre-create an empty DB so we can assert it stays empty.
    con = store.connect(db)
    con.close()
    out = tmp_path / "private" / "room.json"

    missing = _run(
        [
            "--db", str(db),
            "--name", "Outing Missing Field",
            "--meetup-lat", "51.5152",
            "--meetup-lon", "-0.1322",
            "--meetup-time", "14:00",
            "--backup-name", "Golden Square",
            "--backup-lat", "51.5114",
            "--backup-lon", "-0.1372",
            "--out", str(out),
        ]
    )
    assert missing.returncode == 2
    assert "required" in missing.stderr.lower() or "--meetup-name" in missing.stderr

    blank = _run(
        _args(
            db,
            out,
            name="Outing Blank Field",
            meetup_name="   ",
            code="BLNK-7788",
        )
    )
    assert blank.returncode == 2
    assert "error:" in blank.stderr
    assert "meetup name must not be empty" in blank.stderr

    same = _run(
        _args(
            db,
            out,
            name="Outing Same Spot",
            backup_lat=51.5152,
            backup_lon=-0.1322,
            code="SAME-7788",
        )
    )
    assert same.returncode == 2
    assert "backup spot must differ" in same.stderr

    con = store.connect(db)
    try:
        counts = (
            con.execute("SELECT COUNT(*) FROM rooms").fetchone()[0],
            con.execute("SELECT COUNT(*) FROM spots").fetchone()[0],
            con.execute("SELECT COUNT(*) FROM members").fetchone()[0],
        )
    finally:
        con.close()
    assert counts == (0, 0, 0)
    assert not out.exists()
