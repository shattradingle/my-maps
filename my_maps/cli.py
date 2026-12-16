"""Command line for my own map: run it, look at it, add a spot, import a walk.

    python -m my_maps.cli serve [--port 8840]
    python -m my_maps.cli state
    python -m my_maps.cli spots
    python -m my_maps.cli spot 51.5888 -0.0740 "the bench" --note "shade, quiet"
    python -m my_maps.cli visited 3
    python -m my_maps.cli import-gpx ~/Downloads/history.gpx
    python -m my_maps.cli import-zero-loc
    python -m my_maps.cli tiles
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import db, pins, server, tiles, walks


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="my_maps")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("serve", help="run the app")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8840)

    sub.add_parser("state", help="what is in the map")
    sub.add_parser("spots", help="list my spots")
    sub.add_parser("tiles", help="check the basemap archive")
    sub.add_parser("import-zero-loc", help="pull phone GPS from zero_loc")

    s = sub.add_parser("spot", help="drop a spot")
    s.add_argument("lat", type=float)
    s.add_argument("lon", type=float)
    s.add_argument("name", nargs="?", default="")
    s.add_argument("--note", default="")

    v = sub.add_parser("visited", help="mark a spot visited")
    v.add_argument("id", type=int)

    g = sub.add_parser("import-gpx", help="track points from a GPX file")
    g.add_argument("path")

    args = ap.parse_args(argv)
    con = db.connect()

    if args.cmd == "serve":
        server.serve(args.host, args.port)
    elif args.cmd == "state":
        pin_list = pins.pins()
        fresh = sum(1 for p in pin_list if p["fresh"])
        print(f"pins     {len(pin_list)}  ({fresh} fresh, {len(pin_list) - fresh} stale)")
        print(f"people   {len({p['person'] for p in pin_list})}")
        print(f"spots    {len(db.spots(con))}")
        print(f"walks    {len(db.walk_points(con))}")
        print(f"tiles    {tiles.path()} ({tiles.ready() and 'serving' or 'not up'})")
    elif args.cmd == "spots":
        for row in db.spots(con):
            print(f"{row['id']:>3}  {row['lat']:.5f},{row['lon']:.5f}  "
                  f"{row['name'] or '(no name)'}  {row['note']}")
    elif args.cmd == "spot":
        row = db.add_spot(con, args.lat, args.lon, args.name, args.note)
        print(f"spot {row['id']} at {row['lat']:.5f},{row['lon']:.5f}")
    elif args.cmd == "visited":
        print(db.mark_visited(con, args.id))
    elif args.cmd == "import-gpx":
        n = walks.import_gpx(con, Path(args.path).expanduser())
        print(f"added {n} points")
    elif args.cmd == "import-zero-loc":
        print(f"added {walks.import_zero_loc(con)} points")
    elif args.cmd == "tiles":
        print(f"archive {tiles.path()} exists={tiles.path().exists()} "
              f"server={tiles.ensure_running()}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
