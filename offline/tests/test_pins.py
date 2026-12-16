"""Pin reader tests against the fictional fixture store."""
from my_maps import config, pins
from tests.conftest import NOW


def test_only_placed_items_become_pins(pin_store):
    got = pins.pins(now=NOW)
    assert {p["person"] for p in got} == {"alder", "birch", "cedar"}


def test_no_coordinate_means_no_pin(pin_store):
    assert "p5" not in {p["id"] for p in pins.pins(now=NOW)}


def test_confidence_decides_sure_or_guess(pin_store):
    by_id = {p["id"]: p for p in pins.pins(now=NOW)}
    assert by_id["p1"]["sure"] is True
    assert by_id["p3"]["sure"] is False


def test_sure_only_drops_the_guesses(pin_store):
    sure = {p["id"] for p in pins.pins(sure_only=True, now=NOW)}
    assert sure == {"p1", "p2", "p4"}


def test_days_cut_by_post_date(pin_store):
    recent = {p["id"] for p in pins.pins(days=30, now=NOW)}
    assert "p4" not in recent
    assert {"p1", "p2", "p3"} <= recent


def test_freshness_follows_the_configured_window(pin_store):
    by_id = {p["id"]: p for p in pins.pins(now=NOW)}
    assert by_id["p1"]["fresh"] is True
    assert by_id["p4"]["fresh"] is False


def test_missing_store_is_an_empty_map_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PIN_STORE", tmp_path / "nope.db")
    assert pins.pins(now=NOW) == []


def test_heat_cells_add_up_to_the_pins(pin_store):
    pin_list = pins.pins(now=NOW)
    cells = pins.heat(pin_list, cell_m=250)
    assert sum(c["count"] for c in cells) == len(pin_list)
    assert sum(c["people"] for c in cells) >= len({p["person"] for p in pin_list})


def test_heat_separates_fresh_from_stale(pin_store):
    cells = pins.heat(pins.pins(now=NOW))
    assert sum(c["fresh"] for c in cells) == 3
    assert sum(c["stale"] for c in cells) == 1


def test_people_roll_up_to_one_row_each(pin_store):
    rows = pins.people(pins.pins(now=NOW))
    assert len(rows) == 3
    assert {r["person"] for r in rows} == {"alder", "birch", "cedar"}
    assert next(r for r in rows if r["person"] == "alder")["pins"] == 2


def test_read_only_store_has_no_social_links_or_thumbnails(pin_store):
    for p in pins.pins(now=NOW):
        assert "url" not in p and "thumb" not in p
