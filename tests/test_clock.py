"""Stored times are UTC. The box spends half the year on BST."""

from my_maps import clock


def test_offset_stamp_is_the_same_instant_as_its_utc_equivalent():
    assert clock.epoch("2026-07-01T12:00:00+01:00") == clock.epoch(
        "2026-07-01T11:00:00Z"
    )


def test_naive_stamp_is_read_as_utc_not_local_time():
    assert clock.epoch("2026-07-01T11:00:00") == clock.epoch("2026-07-01T11:00:00Z")


def test_fractional_seconds_survive():
    assert clock.epoch("2026-07-01T11:00:00.500Z") == clock.epoch(
        "2026-07-01T11:00:00Z"
    ) + 0.5


def test_junk_is_none_not_an_exception():
    assert clock.epoch("") is None
    assert clock.epoch(" yesterday ") is None
    assert clock.epoch(None) is None
