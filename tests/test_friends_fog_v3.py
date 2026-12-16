"""Fog of war v3: stationary drift, moving cross, ghost history, cell cap."""

import pytest

from my_maps import friends_db as store
from my_maps import friends_fog
from my_maps import friends_model as model
from my_maps import friends_social as social


@pytest.fixture()
def con(tmp_path):
    connection = store.connect(tmp_path / "friends.db")
    yield connection
    connection.close()


@pytest.fixture()
def room(con):
    return store.create_room(con, "the mandem", "ABCD-1234")


def ping(con, member, lat, lon, now=None, **fields):
    fix = model.PingInput.from_body({"lat": lat, "lon": lon, **fields})
    return store.record_ping(con, member, fix, now=now)


def fog_cells(con, member_id):
    return con.execute(
        "SELECT COUNT(*) FROM fog_cells WHERE member_id = ?", (member_id,)
    ).fetchone()[0]


# ---- fog drift guard and history ----------------------------------------


def test_stationary_fix_unlocks_one_cell_and_moving_unlocks_a_cross(con, room):
    created, code = room
    still, _ = store.join_room(con, code, "still")
    ping(con, still, 51.5000, -0.1000, speed_mps=0.4, accuracy_m=10, now=1000)
    board = social.room_state(con, created.id, still.id, now=1000)["fog"]
    assert board["total_my_cells"] == 1
    ping(con, still, 51.5003, -0.1000, speed_mps=1.4, accuracy_m=10, now=1100)
    assert (
        social.room_state(con, created.id, still.id, now=1100)["fog"]["total_my_cells"]
        == 5
    )
    asleep, _ = store.join_room(con, code, "asleep")
    ping(con, asleep, 51.5000, -0.2000, speed_mps=1.4, accuracy_m=10,
         motion="still", now=1000)
    assert fog_cells(con, asleep.id) == 1
    drifting, _ = store.join_room(con, code, "drifting")
    ping(con, drifting, 51.5000, -0.3000, accuracy_m=10, now=1000)
    ping(con, drifting, 51.5002, -0.3000, accuracy_m=10, now=1100)  # ~22m: same spot, drifted
    assert fog_cells(con, drifting.id) <= 2


def test_ghost_fog_history_stays_in_the_group_totals(con, room):
    created, code = room
    walker, _ = store.join_room(con, code, "a")
    mate, _ = store.join_room(con, code, "b")
    ping(con, walker, 51.5000, -0.1000, speed_mps=1.4, accuracy_m=10, now=1000)
    ping(con, mate, 51.5300, -0.1000, speed_mps=20, accuracy_m=10, now=1000)
    store.update_profile(con, walker, ghost_mode=True)
    fog = social.room_state(con, created.id, mate.id, now=1000)["fog"]
    assert fog["total_group_cells"] == 5 and fog["london_pct"] > 0
    assert walker.id in {row["member_id"] for row in fog["leaderboard"]}
    assert len(fog["group_cells"]) == 5


def test_fog_cell_cap_keeps_home_and_college():
    assert friends_fog.FOG_CELL_LIMIT == 20_000
