"""One-command fictional-map demo: seed Alderwick, print a summary, render fog."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import config, db, fog, pins, synthetic


def build_summary(home: Path | None = None, *, fog_out: Path | None = None) -> dict:
    home = synthetic.ensure_demo_data(home)
    pin_list = pins.pins()
    con = db.connect()
    spot_list = db.all_spots(con)
    walks = db.walk_points(con)
    con.close()
    bbox = synthetic.bbox_for_pins(pin_list, walks)
    fog_bytes = fog.png(walks, bbox, w=512, h=512)
    target = Path(fog_out) if fog_out else home / "fog.png"
    target.write_bytes(fog_bytes)
    return {
        "data_dir": str(home),
        "town": "Alderwick (fictional)",
        "counts": {
            "pins": len(pin_list),
            "fresh_pins": sum(1 for p in pin_list if p["fresh"]),
            "sure_pins": sum(1 for p in pin_list if p["sure"]),
            "spots": len(spot_list),
            "walk_points": len(walks),
        },
        "pins": [
            {
                "person": p["person"],
                "place": p["place"],
                "lat": p["lat"],
                "lon": p["lon"],
                "fresh": p["fresh"],
                "sure": p["sure"],
            }
            for p in pin_list
        ],
        "spots": [{"name": s["name"], "lat": s["lat"], "lon": s["lon"]} for s in spot_list],
        "bbox": list(bbox),
        "fog_png": str(target),
        "fog_bytes": len(fog_bytes),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=config.HOME)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--serve", action="store_true", help="serve the local map UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8840)
    args = parser.parse_args(argv)

    if args.serve:
        from . import server

        return server.serve(args.host, args.port, data_dir=args.data_dir)

    summary = build_summary(args.data_dir)
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0
    print("my-maps fictional demo — all people/places/coordinates are invented")
    print(f"  data dir : {summary['data_dir']}")
    print(
        "  counts   : "
        f"{summary['counts']['pins']} pins "
        f"({summary['counts']['fresh_pins']} fresh, {summary['counts']['sure_pins']} sure), "
        f"{summary['counts']['spots']} spots, "
        f"{summary['counts']['walk_points']} walk points"
    )
    for p in summary["pins"]:
        tag = "fresh" if p["fresh"] else "stale"
        certainty = "sure" if p["sure"] else "guess"
        print(f"  pin      : {p['person']} @ {p['place']} ({tag}, {certainty})")
    for s in summary["spots"]:
        print(f"  spot     : {s['name']}")
    print(f"  fog png  : {summary['fog_png']} ({summary['fog_bytes']} bytes)")
    print("  serve UI : python -m my_maps.demo --serve  (http://127.0.0.1:8840)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
