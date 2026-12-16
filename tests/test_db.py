"""My own store: spots, notes, walk points."""

from my_maps import db


def test_spot_round_trip(home):
    con = db.connect()
    made = db.add_spot(con, 51.5888, -0.0740, "the bench", "shade, quiet")
    assert made["id"] > 0
    assert made["name"] == "the bench"
    assert db.spot(con, made["id"])["note"] == "shade, quiet"
    assert [s["name"] for s in db.spots(con)] == ["the bench"]
    con.close()


def test_spot_delete(home):
    con = db.connect()
    made = db.add_spot(con, 51.5, -0.1, "x")
    assert db.delete_spot(con, made["id"]) is True
    assert db.spots(con) == []
    con.close()


def test_mark_visited_stamps_a_time(home):
    con = db.connect()
    made = db.add_spot(con, 51.5, -0.1, "x")
    assert db.spot(con, made["id"])["visited"] is None
    assert db.mark_visited(con, made["id"])["visited"]
    con.close()


def test_person_note_is_one_row_per_person(home):
    con = db.connect()
    db.set_person_note(con, "someone", "first", "seen")
    db.set_person_note(con, "someone", "second", "met")
    notes = db.person_notes(con)
    assert notes["someone"]["note"] == "second"
    assert notes["someone"]["status"] == "met"
    con.close()


def test_walk_points_are_deduped(home):
    con = db.connect()
    assert db.add_walk_point(con, 51.5, -0.1, "2026-12-01T10:00:00Z") is True
    assert db.add_walk_point(con, 51.5, -0.1, "2026-12-01T10:00:00Z") is False
    assert len(db.walk_points(con)) == 1
    con.close()
