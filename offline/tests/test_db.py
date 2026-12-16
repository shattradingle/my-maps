"""Local spot/walk store tests using fictional coordinates."""
from my_maps import db


def test_spot_round_trip(home):
    con = db.connect()
    made = db.add_spot(con, 0.030, 0.030, "Alderwick bench", "shade, quiet")
    assert made["id"] > 0
    assert made["name"] == "Alderwick bench"
    assert db.spot(con, made["id"])["note"] == "shade, quiet"
    assert [s["name"] for s in db.spots(con)] == ["Alderwick bench"]
    con.close()


def test_spot_delete(home):
    con = db.connect()
    made = db.add_spot(con, 0.031, 0.031, "x")
    assert db.delete_spot(con, made["id"]) is True
    assert db.spots(con) == []
    con.close()


def test_mark_visited_stamps_a_time(home):
    con = db.connect()
    made = db.add_spot(con, 0.032, 0.032, "x")
    assert db.spot(con, made["id"])["visited"] is None
    assert db.mark_visited(con, made["id"])["visited"]
    con.close()


def test_person_note_is_one_row_per_person(home):
    con = db.connect()
    db.set_person_note(con, "alder", "first", "seen")
    db.set_person_note(con, "alder", "second", "met")
    notes = db.person_notes(con)
    assert notes["alder"]["note"] == "second"
    assert notes["alder"]["status"] == "met"
    con.close()


def test_walk_points_are_deduped(home):
    con = db.connect()
    assert db.add_walk_point(con, 0.040, 0.040, "2027-01-01T10:00:00Z") is True
    assert db.add_walk_point(con, 0.040, 0.040, "2027-01-01T10:00:00Z") is False
    assert len(db.walk_points(con)) == 1
    con.close()


def test_pushed_spot_round_trip_and_soft_delete(home):
    con = db.connect()
    db.upsert_pushed_spot(
        con,
        {"id": "s1", "name": "phone spot", "note": "from phone", "lat": 0.04, "lon": 0.04,
         "created": "2027-01-01T10:00:00Z"},
    )
    assert [s["name"] for s in db.all_spots(con)] == ["phone spot"]
    db.delete_pushed_spot(con, "s1")
    assert db.all_spots(con) == []
    con.close()


def test_pushed_spot_rejects_bad_coordinates(home):
    con = db.connect()
    try:
        db.upsert_pushed_spot(con, {"id": "bad", "lat": 999, "lon": 0})
        assert False, "expected ValueError"
    except ValueError:
        pass
    con.close()
