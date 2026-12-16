"""Read-only, privacy-safe usage report for friend rooms.

The report counts what already exists in the friend-room SQLite file (rooms,
members, spots, trip/direction rows and activity timestamps). It never creates
a database, never writes to one and never selects tokens, invite codes, member
names, device ids, notes or place names.

Join dates and repeat-use are inferred from the earliest/latest existing
timestamps because the schema has no join-history table and this tool must not
add tracking. A member row is one unique member/device row; a rejoin with the
same device reuses that row.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import friends_model as model

__all__ = [
    "UsageError",
    "build_report",
    "connection",
    "main",
    "open_readonly",
    "render_report",
    "write_report",
]

REPORT_HEADER = "Friend room usage report (read-only; SQLite mode=ro)"
PRIVACY_NOTE = (
    "privacy: aggregate counts only; no tokens, invite codes, names, notes, "
    "places or device ids are included"
)


class UsageError(RuntimeError):
    """A clear, non-writing error for the report CLI."""


def open_readonly(db_path: str | Path) -> sqlite3.Connection:
    """Open an existing friend DB in SQLite ``mode=ro`` and enable query-only."""
    target = Path(db_path).expanduser()
    if not target.exists():
        raise UsageError(f"database not found: {target}")
    resolved = target.resolve()
    # mode=ro never opens a writable handle. When there is no live WAL content
    # to merge, immutable=1 also stops SQLite creating read-only sidecar files
    # in the database directory; a seeded/live WAL still needs mode=ro so its
    # newest rows are included.
    wal = resolved.with_name(resolved.name + "-wal")
    has_wal = wal.exists() and wal.stat().st_size > 0
    uri = f"{resolved.as_uri()}?mode=ro" + ("" if has_wal else "&immutable=1")
    con = sqlite3.connect(uri, uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    con.execute("PRAGMA busy_timeout = 10000")
    return con


# Short alias used by callers that prefer a context-manager-like name.
connection = open_readonly


def _tables(con: sqlite3.Connection) -> set[str]:
    rows = con.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {str(row[0]) for row in rows}


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in con.execute(f'PRAGMA table_info("{table}")')}


def _ts(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = int(value)
    return number if number >= 0 else None


def _date(value: int | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, tz=UTC).strftime("%Y-%m-%d")


def _iso(value: int | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _counter_dict(counter: Counter[str]) -> dict[str, int]:
    return {key: counter[key] for key in sorted(counter)}


def _empty_metrics(room_id: str) -> dict[str, Any]:
    return {
        "room_id": room_id,
        "unique_members": 0,
        "active_members": 0,
        "left_members": 0,
        "joins": 0,
        "joins_by_date": {},
        "activity_by_date": {},
        "repeat_members": 0,
        "single_day_members": 0,
        "no_activity_members": 0,
        "repeat_visits": 0,
        "member_days": 0,
        "spot_additions": 0,
        "active_spots": 0,
        "deleted_spots": 0,
        "spots_by_date": {},
        "directions_events": 0,
        "directions_by_date": {},
        "last_activity": None,
        "last_activity_date": None,
    }


def _room_activity(
    con: sqlite3.Connection,
    tables: set[str],
    room_id: str,
    member_ids: set[str],
) -> tuple[
    dict[str, set[str]],
    set[int],
    Counter[str],
    Counter[str],
    int,
    int,
    int,
    int,
]:
    """Return member dates, all activity epochs, spot dates, direction dates, counts."""
    member_dates: dict[str, set[str]] = defaultdict(set)
    all_epochs: set[int] = set()
    spot_dates: Counter[str] = Counter()
    direction_dates: Counter[str] = Counter()
    spot_additions = active_spots = deleted_spots = directions_events = 0

    def add_member(member_id: Any, value: Any) -> None:
        mid = str(member_id) if member_id is not None else ""
        epoch = _ts(value)
        if epoch is None:
            return
        all_epochs.add(epoch)
        day = _date(epoch)
        if day is not None and mid in member_ids:
            member_dates[mid].add(day)

    # Members: timestamps only; names/device ids/tokens are never selected.
    cols = _columns(con, "members")
    select = ["id"]
    for col in ("updated_at", "left_at", "arrived_at"):
        if col in cols:
            select.append(col)
    for row in con.execute(
        f"SELECT {', '.join(select)} FROM members WHERE room_id = ?", (room_id,)
    ).fetchall():
        mid = row["id"]
        for key in select[1:]:
            add_member(mid, row[key])

    # pings: raw fixes already pruned to the retention window.
    if "pings" in tables:
        for row in con.execute(
            "SELECT member_id, ts FROM pings WHERE room_id = ?", (room_id,)
        ).fetchall():
            add_member(row["member_id"], row["ts"])

    # spots: additions and their timestamps; names/notes are never selected.
    if "spots" in tables:
        for row in con.execute(
            "SELECT member_id, created_at, deleted FROM spots WHERE room_id = ?",
            (room_id,),
        ).fetchall():
            spot_additions += 1
            if int(row["deleted"] or 0):
                deleted_spots += 1
            else:
                active_spots += 1
            add_member(row["member_id"], row["created_at"])
            epoch = _ts(row["created_at"])
            if epoch is not None:
                day = _date(epoch)
                if day is not None:
                    spot_dates[day] += 1

    # spot_likes links to room spots; count as activity for the liker.
    if "spot_likes" in tables and "spots" in tables:
        for row in con.execute(
            "SELECT sl.member_id, sl.created_at FROM spot_likes sl"
            " JOIN spots s ON s.id = sl.spot_id WHERE s.room_id = ?",
            (room_id,),
        ).fetchall():
            add_member(row["member_id"], row["created_at"])

    # bumps: sender activity; recipient is passive and not counted.
    if "bumps" in tables:
        for row in con.execute(
            "SELECT from_id, created_at FROM bumps WHERE room_id = ?", (room_id,)
        ).fetchall():
            add_member(row["from_id"], row["created_at"])

    # check-ins, place events, geofences and place states.
    for table, member_col, ts_cols in (
        ("checkins", "member_id", ("ts",)),
        ("place_events", "member_id", ("ts",)),
        ("places_geo", "created_by", ("created_at",)),
        ("member_place_state", "member_id", ("entered_at", "updated_at")),
        ("fog_cells", "member_id", ("first_seen",)),
    ):
        if table not in tables:
            continue
        cols = _columns(con, table)
        if member_col not in cols:
            continue
        ts_cols = tuple(col for col in ts_cols if col in cols)
        if not ts_cols:
            continue
        fields = ", ".join((member_col, *ts_cols))
        for row in con.execute(
            f"SELECT {fields} FROM {table} WHERE room_id = ?", (room_id,)
        ).fetchall():
            for col in ts_cols:
                add_member(row[member_col], row[col])

    # linkups: participants are JSON member ids; both endpoints are activity.
    if "linkups" in tables:
        cols = _columns(con, "linkups")
        ts_cols = tuple(col for col in ("started_at", "last_seen_at") if col in cols)
        if ts_cols:
            for row in con.execute(
                f"SELECT member_ids, {', '.join(ts_cols)} FROM linkups WHERE room_id = ?",
                (room_id,),
            ).fetchall():
                try:
                    ids = json.loads(row["member_ids"] or "[]")
                except (TypeError, ValueError):
                    ids = []
                for mid in ids if isinstance(ids, list) else []:
                    for col in ts_cols:
                        add_member(mid, row[col])

    # trips are the recorded directions/ETA events; routes themselves are not
    # persisted separately, so this is the existing-row directions signal.
    if "trips" in tables:
        for row in con.execute(
            "SELECT member_id, started_at, updated_at FROM trips WHERE room_id = ?",
            (room_id,),
        ).fetchall():
            directions_events += 1
            started = _ts(row["started_at"])
            updated = _ts(row["updated_at"])
            event_epoch = started if started is not None else updated
            if event_epoch is not None:
                all_epochs.add(event_epoch)
                day = _date(event_epoch)
                if day is not None:
                    direction_dates[day] += 1
            add_member(row["member_id"], started)
            add_member(row["member_id"], updated)

    # Reviews have no member id (author is a display name); keep only their
    # timestamps for room-level last activity, never the text/author.
    if "place_reviews" in tables:
        for row in con.execute(
            "SELECT created_at FROM place_reviews WHERE room_id = ?", (room_id,)
        ).fetchall():
            epoch = _ts(row["created_at"])
            if epoch is not None:
                all_epochs.add(epoch)

    return (
        member_dates,
        all_epochs,
        spot_dates,
        direction_dates,
        spot_additions,
        active_spots,
        deleted_spots,
        directions_events,
    )


def _room_report(con: sqlite3.Connection, tables: set[str], room_id: str) -> dict[str, Any]:
    cols = _columns(con, "members")
    select = ["id"]
    for col in ("updated_at", "left_at", "arrived_at"):
        if col in cols:
            select.append(col)
    member_rows = con.execute(
        f"SELECT {', '.join(select)} FROM members WHERE room_id = ?", (room_id,)
    ).fetchall()
    member_ids = {str(row["id"]) for row in member_rows}
    if "left_at" in cols:
        active_members = sum(1 for row in member_rows if not row["left_at"])
    else:
        active_members = len(member_rows)
    left_members = len(member_rows) - active_members

    (
        member_dates,
        all_epochs,
        spot_dates,
        direction_dates,
        spot_additions,
        active_spots,
        deleted_spots,
        directions_events,
    ) = _room_activity(con, tables, room_id, member_ids)

    # Members with no surviving timestamp are still counted as unique; they
    # simply have no dated join/activity bucket.
    dated_members = {mid: dates for mid, dates in member_dates.items() if dates}
    joins_by_date: Counter[str] = Counter()
    activity_by_date: Counter[str] = Counter()
    repeat_members = single_day_members = 0
    repeat_visits = 0
    member_days = 0
    for mid in sorted(member_ids):
        dates = dated_members.get(mid, set())
        if not dates:
            continue
        member_days += len(dates)
        joins_by_date[min(dates)] += 1
        for day in dates:
            activity_by_date[day] += 1
        if len(dates) >= 2:
            repeat_members += 1
            repeat_visits += len(dates) - 1
        else:
            single_day_members += 1

    last_epoch = max(all_epochs) if all_epochs else None
    report = _empty_metrics(room_id)
    report.update(
        {
            "unique_members": len(member_ids),
            "active_members": active_members,
            "left_members": left_members,
            "joins": sum(joins_by_date.values()),
            "joins_by_date": _counter_dict(joins_by_date),
            "activity_by_date": _counter_dict(activity_by_date),
            "repeat_members": repeat_members,
            "single_day_members": single_day_members,
            "no_activity_members": len(member_ids) - len(dated_members),
            "repeat_visits": repeat_visits,
            "member_days": member_days,
            "spot_additions": spot_additions,
            "active_spots": active_spots,
            "deleted_spots": deleted_spots,
            "spots_by_date": _counter_dict(spot_dates),
            "directions_events": directions_events,
            "directions_by_date": _counter_dict(direction_dates),
            "last_activity": _iso(last_epoch),
            "last_activity_date": _date(last_epoch),
        }
    )
    return report


def build_report(db_path: str | Path | None = None) -> dict[str, Any]:
    """Build the complete aggregate report without modifying the database."""
    target = Path(db_path).expanduser() if db_path else model.db_path()
    con = open_readonly(target)
    try:
        tables = _tables(con)
        if not {"rooms", "members"} <= tables:
            raise UsageError(
                f"not a friend-room database (missing rooms/members): {target}"
            )
        room_rows = con.execute(
            "SELECT id FROM rooms ORDER BY created_at, id"
        ).fetchall()
        rooms = [_room_report(con, tables, str(row["id"])) for row in room_rows]

        joins_by_date: Counter[str] = Counter()
        activity_by_date: Counter[str] = Counter()
        spots_by_date: Counter[str] = Counter()
        directions_by_date: Counter[str] = Counter()
        last_epochs: list[str] = []
        for room in rooms:
            joins_by_date.update(room["joins_by_date"])
            activity_by_date.update(room["activity_by_date"])
            spots_by_date.update(room["spots_by_date"])
            directions_by_date.update(room["directions_by_date"])
            if room["last_activity"]:
                last_epochs.append(room["last_activity"])

        unique_members = sum(room["unique_members"] for room in rooms)
        repeat_members = sum(room["repeat_members"] for room in rooms)
        dated_members = sum(room["joins"] for room in rooms)
        repeat_pct = (
            round(100.0 * repeat_members / dated_members, 2)
            if dated_members
            else None
        )
        return {
            "generated_at": _iso(int(datetime.now(tz=UTC).timestamp())),
            "database": target.name,
            "read_only": True,
            "sqlite_mode": "ro",
            "privacy": PRIVACY_NOTE,
            "rooms": rooms,
            "summary": {
                "rooms": len(rooms),
                "unique_members": unique_members,
                "active_members": sum(room["active_members"] for room in rooms),
                "left_members": sum(room["left_members"] for room in rooms),
                "joins": sum(room["joins"] for room in rooms),
                "joins_by_date": _counter_dict(joins_by_date),
                "activity_by_date": _counter_dict(activity_by_date),
                "repeat_members": repeat_members,
                "single_day_members": sum(
                    room["single_day_members"] for room in rooms
                ),
                "no_activity_members": sum(
                    room["no_activity_members"] for room in rooms
                ),
                "repeat_visits": sum(room["repeat_visits"] for room in rooms),
                "member_days": sum(room["member_days"] for room in rooms),
                "repeat_members_pct": repeat_pct,
                "spot_additions": sum(room["spot_additions"] for room in rooms),
                "active_spots": sum(room["active_spots"] for room in rooms),
                "deleted_spots": sum(room["deleted_spots"] for room in rooms),
                "spots_by_date": _counter_dict(spots_by_date),
                "directions_events": sum(
                    room["directions_events"] for room in rooms
                ),
                "directions_by_date": _counter_dict(directions_by_date),
                "last_activity": max(last_epochs) if last_epochs else None,
            },
        }
    finally:
        con.close()


def _fmt_dates(counter: dict[str, int]) -> str:
    if not counter:
        return "none"
    return ", ".join(f"{day}: {counter[day]}" for day in sorted(counter))


def render_report(report: dict[str, Any]) -> str:
    """Render the human-readable text report from a report dict."""
    lines = [
        REPORT_HEADER,
        f"generated: {report['generated_at']}",
        f"database: {report.get('database', 'friends.db')} (SQLite mode=ro)",
        report["privacy"],
        "",
        "Per room:",
    ]
    for room in report["rooms"]:
        lines.extend(
            [
                f"- room {room['room_id']}:",
                (f"  members: {room['unique_members']} unique "
                f"({room['active_members']} active, {room['left_members']} left)"),
                (f"  joins by first date: {room['joins']} "
                f"[{_fmt_dates(room['joins_by_date'])}]"),
                f"  activity by date: {_fmt_dates(room['activity_by_date'])}",
                (f"  repeat use: repeat_members={room['repeat_members']} "
                f"(active 2+ dates), single_day_members={room['single_day_members']}, "
                f"repeat_visits={room['repeat_visits']}, member_days={room['member_days']}"),
                (f"  spots added: {room['spot_additions']} "
                f"(active {room['active_spots']}, deleted {room['deleted_spots']}) "
                f"[{_fmt_dates(room['spots_by_date'])}]"),
                (f"  directions events: {room['directions_events']} "
                f"[{_fmt_dates(room['directions_by_date'])}]"),
                f"  last activity: {room['last_activity'] or 'none'}",
            ]
        )
    summary = report["summary"]
    pct = (
        "n/a"
        if summary["repeat_members_pct"] is None
        else f"{summary['repeat_members_pct']:.2f}%"
    )
    lines.extend(
        [
            "",
            "Anonymous repeat-use summary:",
            f"  rooms: {summary['rooms']}",
            (f"  unique members: {summary['unique_members']} "
            f"(active {summary['active_members']}, left {summary['left_members']})"),
            (f"  joins by first date: {summary['joins']} "
            f"[{_fmt_dates(summary['joins_by_date'])}]"),
            f"  activity by date: {_fmt_dates(summary['activity_by_date'])}",
            (f"  repeat members (2+ active dates): {summary['repeat_members']} "
            f"({pct} of dated members)"),
            (f"  single-day members: {summary['single_day_members']}, "
            f"no-activity members: {summary['no_activity_members']}"),
            (f"  repeat visits (extra active days beyond first): {summary['repeat_visits']}; "
            f"member-days: {summary['member_days']}"),
            (f"  spot additions: {summary['spot_additions']} "
            f"(active {summary['active_spots']}, deleted {summary['deleted_spots']}) "
            f"[{_fmt_dates(summary['spots_by_date'])}]"),
            (f"  directions events: {summary['directions_events']} "
            f"[{_fmt_dates(summary['directions_by_date'])}]"),
            f"  last activity: {summary['last_activity'] or 'none'}",
            "",
            ("Note: joins/repeat use are inferred from existing timestamps; "
            "there is no join-history table and no new tracking is written."),
        ]
    )
    return "\n".join(lines) + "\n"


def _json_report(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_report(text: str, out_path: str | Path) -> Path:
    """Atomically write a private (0600) report file; parent must exist/create."""
    target = Path(out_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(target)
    return target


def run_report(
    db_path: str | Path | None = None,
    *,
    out: str | Path | None = None,
    as_json: bool = False,
) -> str:
    """Build/render (and optionally save) one report; return its text."""
    report = build_report(db_path)
    text = _json_report(report) if as_json else render_report(report)
    if out is not None:
        write_report(text, out)
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=None, help="friend-room SQLite database path")
    parser.add_argument("--json", action="store_true", help="emit JSON report")
    parser.add_argument("--out", default=None, help="write private 0600 report file")
    args = parser.parse_args(argv)
    try:
        text = run_report(args.db, out=args.out, as_json=args.json)
    except (UsageError, OSError, sqlite3.Error) as exc:
        print(f"friends_usage: error: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
