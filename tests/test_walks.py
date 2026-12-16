"""Walk points, phone-pushed walks, and the segmented GeoJSON the map draws."""

import json

from my_maps import db, fog, walks


def _push(con, walk_id, points, day="2026-12-01T10:00:00Z"):
    db.upsert_pushed_walk(
        con,
        {"id": walk_id, "day": day, "points": json.dumps(points), "updated_at": 1},
    )
    con.commit()


def test_points_are_decoded_from_pairs_and_objects():
    assert db.decode_points("[[51.5, -0.1], [51.6, -0.2]]") == (
        (51.5, -0.1),
        (51.6, -0.2),
    )
    assert db.decode_points('[{"lat": 51.5, "lon": -0.1}]') == ((51.5, -0.1),)
    assert db.decode_points("[[nope, -0.1], [200, 0], [51.5]]") == ()
    assert db.decode_points("not json") == ()
    assert db.decode_points(None) == ()


def test_walk_points_and_fog_include_pushed_walks(home):
    con = db.connect()
    db.add_walk_point(con, 51.50, -0.10, "2026-12-01T10:00:00Z")
    _push(con, "w1", [[51.51, -0.11], [51.52, -0.12]])
    pts = db.walk_points(con)
    assert len(pts) == 3
    assert {(p["lat"], p["lon"]) for p in pts} >= {(51.51, -0.11), (51.52, -0.12)}
    fog_pts = fog.walk_points(con)
    assert len(fog_pts) == 3
    con.close()


def test_a_walk_pushed_as_a_list_is_still_readable(home):
    con = db.connect()
    db.upsert_pushed_walk(
        con,
        {"id": "w1", "day": "", "points": [[51.5, -0.1], [51.6, -0.2]],
         "updated_at": 1},
    )
    con.commit()
    assert len(db.walk_points(con)) == 2
    con.close()


def test_deleted_pushed_walk_does_not_feed_the_fog(home):
    con = db.connect()
    _push(con, "w1", [[51.5, -0.1], [51.6, -0.2]])
    db.upsert_pushed_walk(
        con,
        {"id": "w1", "day": "", "points": "[]", "updated_at": 2, "deleted": True},
    )
    con.commit()
    assert db.walk_points(con) == []
    con.close()


def test_geojson_breaks_on_a_time_gap():
    points = [
        {"lat": 51.5, "lon": -0.1, "ts": "2026-12-01T10:00:00Z"},
        {"lat": 51.5001, "lon": -0.1, "ts": "2026-12-01T10:00:30Z"},
        {"lat": 51.5002, "lon": -0.1, "ts": "2026-12-01T10:20:00Z"},
        {"lat": 51.5003, "lon": -0.1, "ts": "2026-12-01T10:20:30Z"},
    ]
    features = walks.geojson(points)["features"]
    assert [len(f["geometry"]["coordinates"]) for f in features] == [2, 2]


def test_geojson_breaks_on_a_distance_jump():
    points = [
        {"lat": 51.500, "lon": -0.10, "ts": "2026-12-01T10:00:00Z"},
        {"lat": 51.501, "lon": -0.10, "ts": "2026-12-01T10:01:00Z"},
        {"lat": 51.600, "lon": -0.10, "ts": "2026-12-01T10:02:00Z"},
        {"lat": 51.601, "lon": -0.10, "ts": "2026-12-01T10:03:00Z"},
    ]
    assert len(walks.geojson(points)["features"]) == 2


def test_each_pushed_walk_is_its_own_line(home):
    con = db.connect()
    _push(con, "w1", [[51.5, -0.1], [51.6, -0.2]])
    _push(con, "w2", [[51.7, -0.3], [51.8, -0.4]])
    pushed = db.pushed_walks(con)
    features = walks.geojson([], pushed)["features"]
    assert [f["properties"]["id"] for f in features] == ["w1", "w2"]
    assert features[0]["geometry"]["coordinates"] == [[-0.1, 51.5], [-0.2, 51.6]]
    con.close()
