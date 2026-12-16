"""Read-only privacy-safe usage report tests."""

from __future__ import annotations

import json
import sqlite3
import stat
from datetime import UTC, datetime

import pytest

from my_maps import (
    friends_cli,
    friends_db,
    friends_social,
    friends_trips,
    friends_usage,
)


def _epoch(day: int, hour: int = 9, minute: int = 0) -> int:
    return int(datetime(2026, 12, day, hour, minute, tzinfo=UTC).timestamp())


DAY1 = _epoch(1)
DAY2 = _epoch(2, 10)
DAY2_SPOT = _epoch(2, 11)
DAY2_TRIP = _epoch(2, 12, 30)


def _fixture(tmp_path):
    """One room: A joins day 1 and contributes day 2 (repeat); B joins day 2 only (new)."""
    path = tmp_path / "friends.db"
    con = friends_db.connect(path)
    try:
        room, code = friends_db.create_room(con, "SECRET ROOM NAME", "ABCD-1234", now=DAY1)
        alice, alice_token = friends_db.join_room(
            con, code, "Alice Secret", now=DAY1, device_id="device-secret-a"
        )
        bob, bob_token = friends_db.join_room(
            con, code, "Bob Secret", now=DAY2, device_id="device-secret-b"
        )
        friends_social.create_spot(
            con,
            alice,
            "Secret Spot",
            note="Secret note",
            lat=51.5,
            lon=-0.13,
            now=DAY2_SPOT,
        )
        trip = friends_trips.TripInput.from_body(
            {
                "dest_name": "Secret Destination",
                "dest_lat": 51.51,
                "dest_lon": -0.12,
                "mode": "foot",
                "eta_minutes": 10,
            },
            now=DAY2_TRIP,
        )
        friends_trips.set_trip(con, bob, trip, now=DAY2_TRIP)
        # Private fields that must never be selected into the report.
        con.execute(
            "UPDATE members SET status_text = ?, place_name = ? WHERE id = ?",
            ("Secret status", "Secret Place", alice.id),
        )
        con.commit()
        hashes = [
            row[0]
            for row in con.execute(
                "SELECT invite_code_hash FROM rooms WHERE id = ?", (room.id,)
            ).fetchall()
        ] + [
            row[0]
            for row in con.execute(
                "SELECT token_hash FROM members WHERE room_id = ?", (room.id,)
            ).fetchall()
        ]
    finally:
        con.close()
    secrets = [
        "SECRET ROOM NAME",
        "Alice Secret",
        "Bob Secret",
        "Secret Spot",
        "Secret note",
        "Secret Destination",
        "Secret status",
        "Secret Place",
        "device-secret-a",
        "device-secret-b",
        code,
        alice_token,
        bob_token,
        *hashes,
    ]
    return path, room, code, alice, bob, secrets


def test_usage_report_counts_repeat_vs_new_members_and_dates(tmp_path):
    path, room, *_ = _fixture(tmp_path)

    report = friends_usage.build_report(path)

    assert report["read_only"] is True
    assert report["sqlite_mode"] == "ro"
    assert report["database"] == "friends.db"
    assert len(report["rooms"]) == 1
    row = report["rooms"][0]
    assert row["room_id"] == room.id
    assert row["unique_members"] == 2
    assert row["active_members"] == 2
    assert row["left_members"] == 0
    assert row["joins"] == 2
    assert row["joins_by_date"] == {"2026-12-01": 1, "2026-12-02": 1}
    assert row["activity_by_date"] == {"2026-12-01": 1, "2026-12-02": 2}
    assert row["repeat_members"] == 1
    assert row["single_day_members"] == 1
    assert row["no_activity_members"] == 0
    assert row["repeat_visits"] == 1
    assert row["member_days"] == 3
    assert row["spot_additions"] == 1
    assert row["active_spots"] == 1
    assert row["deleted_spots"] == 0
    assert row["spots_by_date"] == {"2026-12-02": 1}
    assert row["directions_events"] == 1
    assert row["directions_by_date"] == {"2026-12-02": 1}
    assert row["last_activity"] == "2026-12-02T12:30:00Z"
    assert row["last_activity_date"] == "2026-12-02"

    summary = report["summary"]
    assert summary["rooms"] == 1
    assert summary["unique_members"] == 2
    assert summary["joins"] == 2
    assert summary["repeat_members"] == 1
    assert summary["single_day_members"] == 1
    assert summary["repeat_visits"] == 1
    assert summary["repeat_members_pct"] == 50.0
    assert summary["spot_additions"] == 1
    assert summary["directions_events"] == 1

    text = friends_usage.render_report(report)
    assert "SQLite mode=ro" in text
    assert "unique members: 2" in text
    assert "repeat members (2+ active dates): 1 (50.00% of dated members)" in text
    assert "joins by first date: 2 [2026-12-01: 1, 2026-12-02: 1]" in text
    assert "directions events: 1 [2026-12-02: 1]" in text
    assert "spots added: 1 (active 1, deleted 0) [2026-12-02: 1]" in text


def test_usage_report_redacts_tokens_codes_names_notes_and_places(tmp_path):
    path, _room, _code, _alice, _bob, secrets = _fixture(tmp_path)

    text = friends_usage.run_report(path)
    json_text = friends_usage.run_report(path, as_json=True)
    parsed = json.loads(json_text)
    assert parsed["read_only"] is True
    for secret in secrets:
        assert secret not in text
        assert secret not in json_text


def test_usage_report_aggregates_rooms_and_lists_private_output(tmp_path):
    path, room_one, _code_one, *_rest = _fixture(tmp_path)
    con = friends_db.connect(path)
    try:
        room_two, code_two = friends_db.create_room(con, "SECOND SECRET", "WXYZ-9876", now=DAY2)
        member, _token = friends_db.join_room(
            con, code_two, "Cara Secret", now=DAY2, device_id="device-secret-c"
        )
        friends_social.create_spot(
            con, member, "Cara Spot", note="Cara note", lat=51.52, lon=-0.11, now=DAY2_SPOT
        )
    finally:
        con.close()

    report = friends_usage.build_report(path)
    assert report["summary"]["rooms"] == 2
    assert report["summary"]["unique_members"] == 3
    assert report["summary"]["repeat_members"] == 1
    assert report["summary"]["single_day_members"] == 2
    assert report["summary"]["joins_by_date"] == {"2026-12-01": 1, "2026-12-02": 2}
    assert report["summary"]["spot_additions"] == 2
    by_id = {row["room_id"]: row for row in report["rooms"]}
    assert by_id[room_one.id]["unique_members"] == 2
    assert by_id[room_two.id]["unique_members"] == 1
    assert by_id[room_two.id]["repeat_members"] == 0
    for secret in ("SECOND SECRET", "Cara Secret", "Cara Spot", "Cara note", "WXYZ-9876"):
        assert secret not in json.dumps(report)
        assert secret not in friends_usage.render_report(report)

    out = tmp_path / "private" / "usage_2026-12-15.txt"
    text = friends_usage.run_report(path, out=out)
    assert out.read_text() == text
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_usage_report_is_read_only_and_rejects_writes(tmp_path):
    path, *_ = _fixture(tmp_path)
    before_bytes = path.read_bytes()
    before_mode = stat.S_IMODE(path.stat().st_mode)
    before_files = sorted(p.name for p in path.parent.iterdir())

    friends_usage.build_report(path)

    after_files = sorted(p.name for p in path.parent.iterdir())
    assert after_files == before_files
    assert path.read_bytes() == before_bytes
    assert stat.S_IMODE(path.stat().st_mode) == before_mode

    con = friends_usage.open_readonly(path)
    try:
        assert con.execute("PRAGMA query_only").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            con.execute("CREATE TABLE should_not_exist (id INTEGER)")
        assert con.execute(
            "SELECT name FROM sqlite_master WHERE name = 'should_not_exist'"
        ).fetchone() is None
    finally:
        con.close()
    assert path.read_bytes() == before_bytes


def test_usage_report_missing_db_errors_without_creating_it(tmp_path, capsys):
    missing = tmp_path / "does-not-exist" / "friends.db"

    rc = friends_usage.main(["--db", str(missing)])
    captured = capsys.readouterr()
    assert rc == 2
    assert "database not found" in captured.err
    assert not missing.exists()
    assert not missing.parent.exists()

    with pytest.raises(friends_usage.UsageError, match="database not found"):
        friends_usage.build_report(missing)
    assert not missing.exists()

    rc = friends_cli.main(["usage-report", "--db", str(missing)])
    captured = capsys.readouterr()
    assert rc == 2
    assert "database not found" in captured.err
    assert not missing.exists()


def test_usage_report_cli_json_and_friends_cli_subcommand(tmp_path, capsys):
    path, room, *_ = _fixture(tmp_path)

    rc = friends_usage.main(["--db", str(path), "--json"])
    out = capsys.readouterr().out
    assert rc == 0
    parsed = json.loads(out)
    assert parsed["rooms"][0]["room_id"] == room.id
    assert parsed["rooms"][0]["repeat_members"] == 1

    rc = friends_cli.main(["usage-report", "--db", str(path), "--json"])
    out = capsys.readouterr().out
    assert rc == 0
    assert json.loads(out)["summary"]["unique_members"] == 2


def test_usage_report_default_db_path_uses_friends_model_path(tmp_path, monkeypatch):
    path, room, *_ = _fixture(tmp_path)
    monkeypatch.setenv("MYMAPS_FRIENDS_DB", str(path))
    report = friends_usage.build_report()
    assert report["rooms"][0]["room_id"] == room.id
    assert report["database"] == path.name


def test_usage_report_left_member_is_counted_but_has_no_activity_history(tmp_path):
    path, room, code, *_rest = _fixture(tmp_path)
    con = friends_db.connect(path)
    try:
        dave, _token = friends_db.join_room(
            con, code, "Dave Secret", now=DAY1, device_id="device-secret-d"
        )
        friends_db.leave_room(con, dave, now=DAY1)
    finally:
        con.close()

    row = friends_usage.build_report(path)["rooms"][0]
    assert row["room_id"] == room.id
    assert row["unique_members"] == 3
    assert row["active_members"] == 2
    assert row["left_members"] == 1
    # Leaving deletes raw fixes/trips and leaves updated_at+left_at on day 1.
    assert row["joins_by_date"]["2026-12-01"] == 2
    assert row["repeat_members"] == 1
    assert row["single_day_members"] == 2


def test_usage_report_corrupt_db_is_a_clear_error(tmp_path, capsys):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not sqlite at all")
    rc = friends_usage.main(["--db", str(bad)])
    captured = capsys.readouterr()
    assert rc == 2
    assert "error" in captured.err
    assert bad.read_bytes() == b"not sqlite at all"
