"""The pins reader: what it lets through, what it refuses to invent."""

from my_maps import pins


def test_only_placed_items_become_pins(insta_store):
    got = pins.pins()
    assert {p["person"] for p in got} == {"fresh_person", "guess_person", "old_person"}


def test_no_coordinate_means_no_pin(insta_store):
    assert "nowhere" not in {p["person"] for p in pins.pins()}


def test_confidence_decides_sure_or_guess(insta_store):
    by_person = {p["person"]: p for p in pins.pins()}
    assert by_person["fresh_person"]["sure"] is True
    assert by_person["guess_person"]["sure"] is False


def test_sure_only_drops_the_guesses(insta_store):
    sure = {p["person"] for p in pins.pins(sure_only=True)}
    assert sure == {"fresh_person", "old_person"}


def test_days_cut_by_post_date(insta_store):
    recent = {p["person"] for p in pins.pins(days=30)}
    assert "old_person" not in recent
    assert "fresh_person" in recent


def test_freshness_follows_the_configured_window(insta_store):
    by_person = {p["person"]: p for p in pins.pins()}
    assert by_person["fresh_person"]["fresh"] is True
    assert by_person["old_person"]["fresh"] is False


def test_missing_store_is_an_empty_map_not_a_crash(tmp_path, monkeypatch):
    from my_maps import config

    monkeypatch.setattr(config, "INSTA_STORE", tmp_path / "nope.db")
    assert pins.pins() == []


def test_heat_cells_add_up_to_the_pins(insta_store):
    pin_list = pins.pins()
    cells = pins.heat(pin_list, cell_m=250)
    assert sum(c["count"] for c in cells) == len(pin_list)
    assert sum(c["people"] for c in cells) >= len({p["person"] for p in pin_list})


def test_heat_separates_fresh_from_stale(insta_store):
    cells = pins.heat(pins.pins())
    assert sum(c["fresh"] for c in cells) == 2
    assert sum(c["stale"] for c in cells) == 1


def test_people_roll_up_to_one_row_each(insta_store):
    rows = pins.people(pins.pins())
    assert len(rows) == 3
    assert {r["person"] for r in rows} == {"fresh_person", "guess_person", "old_person"}
