"""Command line for friend rooms: run the server, make a room, list rooms.

python -m my_maps.friends_cli serve --host 127.0.0.1 --port 8845
python -m my_maps.friends_cli create-room --name "the mandem"
python -m my_maps.friends_cli list-rooms
python -m my_maps.friends_cli usage-report --db ./friends.db
"""

from __future__ import annotations

import argparse
import sys
from urllib.parse import urlencode

from . import friends_db, friends_server

JOIN_SCHEME = "groupmap://join"


def join_uri(room_name: str, code: str) -> str:
    """The phone shows "invite for <room>", so carry the human name."""
    return f"{JOIN_SCHEME}?{urlencode({'room': room_name, 'code': code})}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="my_maps.friends")
    sub = ap.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="run the friends server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8845)

    room = sub.add_parser("create-room", help="make a room and print its code")
    room.add_argument("--name", required=True)
    room.add_argument("--code", default=None)

    sub.add_parser("list-rooms", help="rooms in the friend database")

    usage = sub.add_parser(
        "usage-report",
        help="read-only aggregate room usage report (no tokens/codes/names/notes)",
    )
    usage.add_argument("--db", default=None, help="friend-room SQLite database path")
    usage.add_argument("--json", action="store_true", help="emit JSON report")
    usage.add_argument("--out", default=None, help="write private 0600 report file")

    args = ap.parse_args(argv)
    if args.cmd == "serve":
        friends_server.serve(args.host, args.port)
        return 0
    if args.cmd == "usage-report":
        from . import friends_usage

        return friends_usage.main(
            [
                *(["--db", args.db] if args.db is not None else []),
                *(["--json"] if args.json else []),
                *(["--out", args.out] if args.out is not None else []),
            ]
        )

    con = friends_db.connect()
    try:
        if args.cmd == "create-room":
            created, code = friends_db.create_room(con, args.name, args.code)
            print(f"room        {created.name}")
            print(f"room id     {created.id}")
            print(f"invite code {code}")
            print(f"join link   {join_uri(created.name, code)}")
        else:
            rooms = friends_db.list_rooms(con)
            if not rooms:
                print("no rooms yet: create-room --name ...")
            for row in rooms:
                print(
                    f"{row['id']}  {row['name']}  "
                    f"{row['member_count']} members  code {row['invite_code_hint']}"
                )
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
