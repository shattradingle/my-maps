"""Join and leave routes: the two moments a phone appears or disappears.

Split from friends_server so the route table stays short; both routes take a
token or an invite code and never read the personal map.
"""

from __future__ import annotations

from . import friends_db as store
from . import friends_events as events
from .friends_model import normalise_code

__all__ = ["h_join", "h_leave"]


def h_join(handler, _member, body: dict, _query: dict):
    try:
        with handler.lock:
            member, token = store.join_room(
                handler.con,
                body.get("invite_code"),
                body.get("name"),
                body.get("emoji"),
                body.get("color"),
                device_id=body.get("device_id"),
            )
            room_name = store.room_name(handler.con, member.room_id)
    except store.BadInvite as exc:
        return handler._error(403, str(exc))
    events.BUS.publish(member.room_id, "join", member.id)
    # member_token is the name v2 clients already read; token/invite_code are
    # additive aliases so a reclaiming install keeps exactly the same shape
    return handler._json(
        {
            "ok": True,
            "member_id": member.id,
            "member_token": token,
            "token": token,
            "invite_code": normalise_code(body.get("invite_code") or ""),
            "room_id": member.room_id,
            "room_name": room_name,
        }
    )


def h_leave(handler, member, _body, _query):
    with handler.lock:
        store.leave_room(handler.con, member)
    # a state event makes the remaining phones drop the dot at once, not in 20s
    events.BUS.publish(member.room_id, "state", member.id)
    return handler._json({"ok": True})
