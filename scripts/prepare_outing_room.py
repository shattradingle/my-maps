#!/usr/bin/env python3
"""Prepare one private browser outing room with a meetup and backup spot.

Creates a dedicated room in the isolated friends database, drops the two
outing spots, and saves the invite link + draft message under a private 0600
file. It never sends the invite. The generated invite code stays out of the
repo and docs.

    python3 scripts/prepare_outing_room.py \
      --name "Outing 1 - Soho Square" \
      --meetup-name "Soho Square" --meetup-lat 51.5152 --meetup-lon -0.1322 \
      --meetup-time "14:00" \
      --backup-name "Golden Square" --backup-lat 51.5114 --backup-lon -0.1372

Outputs default to ~/.local/share/my-maps/outing/room.json (0600) and sibling
invite_draft.txt (0600). Nothing is written to public repo files or docs.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from my_maps import friends_db as store
from my_maps import friends_model as model

DEFAULT_BASE_URL = "https://localhost:10000"
DEFAULT_OUT = Path(os.environ.get("MYMAPS_HOME", Path.home() / ".local/share/my-maps")) / "outing" / "room.json"
ROOM_NAME_MAX = 64
TIME_MAX = 40
SPOT_NAME_MAX = model.NAME_MAX


def _clean(value: object, limit: int, label: str) -> str:
    cleaned = " ".join(str(value or "").split())
    if not cleaned:
        raise ValueError(f"{label} must not be empty")
    if len(cleaned) > limit:
        raise ValueError(f"{label} must be at most {limit} characters")
    return cleaned


def _clean_base_url(value: str | None) -> str:
    base = str(value or DEFAULT_BASE_URL).strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("base URL must be an http(s) URL")
    return base


def _validated(args: argparse.Namespace) -> dict:
    room_name = _clean(args.name, ROOM_NAME_MAX, "room name")
    meetup_name = _clean(args.meetup_name, SPOT_NAME_MAX, "meetup name")
    backup_name = _clean(args.backup_name, SPOT_NAME_MAX, "backup name")
    meetup_time = _clean(args.meetup_time, TIME_MAX, "meetup time")
    extra_note = " ".join(str(args.meetup_note or "").split())
    meetup_note = f"Meet {meetup_time}. Backup: {backup_name}."
    if extra_note:
        meetup_note = f"{meetup_note} {extra_note}"
    meetup_note = _clean(meetup_note, model.NOTE_MAX, "meetup note")
    backup_note = _clean(
        args.backup_note or f"Backup spot if {meetup_name} is crowded",
        model.NOTE_MAX,
        "backup note",
    )
    meetup_lat, meetup_lon = model.clean_point(args.meetup_lat, args.meetup_lon)
    backup_lat, backup_lon = model.clean_point(args.backup_lat, args.backup_lon)
    if (meetup_lat, meetup_lon) == (backup_lat, backup_lon):
        raise ValueError("backup spot must differ from the meetup spot")
    code = str(args.code).strip().upper() if args.code else None
    if code is not None and len(model.normalise_code(code)) < 6:
        raise ValueError("invite code must have at least six characters")
    return {
        "room_name": room_name,
        "code": code,
        "meetup_name": meetup_name,
        "meetup_lat": meetup_lat,
        "meetup_lon": meetup_lon,
        "meetup_time": meetup_time,
        "meetup_note": meetup_note,
        "backup_name": backup_name,
        "backup_lat": backup_lat,
        "backup_lon": backup_lon,
        "backup_note": backup_note,
        "base_url": _clean_base_url(args.base_url),
    }


def _reject_duplicates(
    con: sqlite3.Connection, room_name: str, code: str | None
) -> None:
    row = con.execute(
        "SELECT id FROM rooms WHERE lower(name) = lower(?)", (room_name,)
    ).fetchone()
    if row is not None:
        raise ValueError(f"room name already exists: {room_name}")
    if code is not None:
        wanted = model.digest(model.normalise_code(code))
        row = con.execute(
            "SELECT name FROM rooms WHERE invite_code_hash = ?", (wanted,)
        ).fetchone()
        if row is not None:
            raise ValueError(f"invite code already in use by room: {row['name']}")


def _spot_payload(spot: dict) -> dict:
    return {
        "id": spot["id"],
        "name": spot["name"],
        "note": spot["note"],
        "category": spot["category"],
        "lat": spot["lat"],
        "lon": spot["lon"],
        "created_at": spot["created_at"],
    }


def _draft_message(result: dict) -> str:
    return (
        "Draft invite (not sent):\n"
        f'Join "{result["room_name"]}" on the map: {result["join_url"]}\n'
        f'Meetup: {result["meetup"]["name"]} at {result["meetup_time"]}. '
        f'Backup: {result["backup"]["name"]}.\n'
        "Open the link, join, and tap Directions to the meetup pin. "
        "No app install needed."
    )


def _write_private(path: Path, text: str) -> None:
    path = Path(path)
    parent = path.parent
    if not parent.exists():
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)


def prepare(args: argparse.Namespace) -> tuple[dict, str]:
    vals = _validated(args)
    con = store.connect(args.db)
    created_room = None
    try:
        _reject_duplicates(con, vals["room_name"], vals["code"])
        try:
            room, invite_code = store.create_room(
                con, vals["room_name"], vals["code"]
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("invite code already in use") from exc
        created_room = room
        # Spots need an owning member id, but the outgoing host will join via
        # the browser link later; no extra member row is added here.
        owner = model.Member(
            id=f"outing-host-{room.id[:8]}",
            room_id=room.id,
            name="Host",
            emoji="📍",
            color="#38BDF8",
        )
        meetup = store.create_spot(
            con,
            owner,
            vals["meetup_name"],
            note=vals["meetup_note"],
            category="meetup",
            lat=vals["meetup_lat"],
            lon=vals["meetup_lon"],
        )
        backup = store.create_spot(
            con,
            owner,
            vals["backup_name"],
            note=vals["backup_note"],
            category="backup",
            lat=vals["backup_lat"],
            lon=vals["backup_lon"],
        )
        result = {
            "room_id": room.id,
            "room_name": room.name,
            "invite_code": invite_code,
            "join_url": (
                f"{vals['base_url']}/?code={quote(invite_code, safe='')}"
            ),
            "base_url": vals["base_url"],
            "meetup": _spot_payload(meetup),
            "backup": _spot_payload(backup),
            "meetup_time": vals["meetup_time"],
            "prepared_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        draft = _draft_message(result)
        out = Path(args.out)
        draft_out = (
            Path(args.draft_out)
            if args.draft_out
            else out.with_name("invite_draft.txt")
        )
        _write_private(out, json.dumps(result, indent=2) + "\n")
        _write_private(draft_out, draft + "\n")
        return result, draft
    except Exception:
        if created_room is not None:
            con.execute(
                "DELETE FROM spots WHERE room_id = ?", (created_room.id,)
            )
            con.execute("DELETE FROM rooms WHERE id = ?", (created_room.id,))
            con.commit()
        raise
    finally:
        con.close()


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Prepare a private browser outing room + invite draft"
    )
    ap.add_argument("--db", default=None, help="friends DB path")
    ap.add_argument("--name", required=True, help="dedicated room name")
    ap.add_argument("--code", default=None, help="optional invite code")
    ap.add_argument("--meetup-name", required=True)
    ap.add_argument("--meetup-lat", type=float, required=True)
    ap.add_argument("--meetup-lon", type=float, required=True)
    ap.add_argument("--meetup-time", required=True)
    ap.add_argument("--meetup-note", default="")
    ap.add_argument("--backup-name", required=True)
    ap.add_argument("--backup-lat", type=float, required=True)
    ap.add_argument("--backup-lon", type=float, required=True)
    ap.add_argument("--backup-note", default="")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL)
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--draft-out", default=None)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result, draft = prepare(args)
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"room        {result['room_name']}")
    print(f"room id     {result['room_id']}")
    print(f"join link   {result['join_url']}")
    print()
    print(draft)
    print()
    out = Path(args.out)
    draft_out = (
        Path(args.draft_out)
        if args.draft_out
        else out.with_name("invite_draft.txt")
    )
    print(f"saved       {out} (0600)")
    print(f"draft       {draft_out} (0600)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
