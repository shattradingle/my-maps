"""Live room events: an in-process fan-out bus and the SSE route that reads it.

One bus per process. Writers never block on a slow phone: a queue that fills up
drops its oldest notice, because a late map refresh is better than a late ping.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from typing import Any

from . import friends_model as model

__all__ = [
    "BUS",
    "MAX_SUBS_PER_MEMBER",
    "MAX_SUBS_PER_ROOM",
    "RoomBusFull",
    "RoomEventBus",
    "h_stream",
]

#: a bigger room still gets a bounded fan-out; 64 covers phones plus tablets
MAX_SUBS_PER_ROOM = 64
#: one leaked token must not be able to starve the whole room's feed
MAX_SUBS_PER_MEMBER = 3
QUEUE_SIZE = 32
#: an idle SSE connection gets a comment line well before any proxy times out
KEEPALIVE_S = 20.0
#: a dead phone's TCP window must not pin a thread for fifteen minutes
WRITE_TIMEOUT_S = 10.0
SSE_HEADERS = (
    ("Content-Type", "text/event-stream; charset=utf-8"),
    ("Cache-Control", "no-cache"),
    ("Connection", "keep-alive"),
    ("X-Accel-Buffering", "no"),
    ("Access-Control-Allow-Origin", "*"),
)


class RoomBusFull(Exception):
    """This room already has as many live streams as it can carry."""


def _offer(box: queue.Queue, event: dict | None) -> None:
    """Enqueue without ever blocking the writer."""
    try:
        box.put_nowait(event)
    except queue.Full:
        try:
            box.get_nowait()  # slow client misses old news, never new news
        except queue.Empty:
            return
        try:
            box.put_nowait(event)
        except queue.Full:
            return


class RoomEventBus:
    """Per-room sets of subscriber queues, guarded by one lock."""

    def __init__(
        self,
        max_subs: int = MAX_SUBS_PER_ROOM,
        max_per_member: int = MAX_SUBS_PER_MEMBER,
    ) -> None:
        self.max_subs = max_subs
        self.max_per_member = max_per_member
        self._rooms: dict[str, list[queue.Queue]] = {}
        self._owner: dict[queue.Queue, tuple[str, str | None]] = {}
        self._per_key: dict[tuple[str, str], int] = {}
        self._lock = threading.Lock()

    def subscribe(self, room_id: str, key: str | None = None) -> queue.Queue:
        with self._lock:
            boxes = self._rooms.setdefault(room_id, [])
            if len(boxes) >= self.max_subs:
                raise RoomBusFull("too many live streams in this room")
            if key is not None and self._per_key.get((room_id, key), 0) >= (
                self.max_per_member
            ):
                raise RoomBusFull("too many live streams for this member")
            box: queue.Queue = queue.Queue(maxsize=QUEUE_SIZE)
            boxes.append(box)
            self._owner[box] = (room_id, key)
            if key is not None:
                self._per_key[(room_id, key)] = self._per_key.get((room_id, key), 0) + 1
            return box

    def unsubscribe(self, room_id: str, box: queue.Queue) -> None:
        with self._lock:
            self._drop(room_id, box)

    def _drop(self, room_id: str, box: queue.Queue) -> None:
        """Caller holds the lock; keeps the per-member tallies consistent."""
        owner = self._owner.pop(box, None)
        if owner is not None and owner[1] is not None:
            counts = self._per_key
            key = (room_id, owner[1])
            remaining = counts.get(key, 0) - 1
            if remaining > 0:
                counts[key] = remaining
            else:
                counts.pop(key, None)
        boxes = self._rooms.get(room_id)
        if not boxes:
            return
        try:
            boxes.remove(box)
        except ValueError:
            return
        if not boxes:
            self._rooms.pop(room_id, None)

    def close(self) -> None:
        """Wake every pump with a sentinel so a shutdown is not a 20s stall."""
        with self._lock:
            boxes = [box for group in self._rooms.values() for box in group]
            self._rooms.clear()
            self._owner.clear()
            self._per_key.clear()
        for box in boxes:
            _offer(box, None)

    def publish(self, room_id: str, kind: str, actor_id: str | None = None) -> None:
        event = {"kind": kind, "actor_id": actor_id, "ts": int(time.time())}
        with self._lock:
            boxes = tuple(self._rooms.get(room_id, ()))
        for box in boxes:
            _offer(box, event)

    def subscriber_count(self, room_id: str) -> int:
        with self._lock:
            return len(self._rooms.get(room_id, ()))


#: process-wide: every handler and every writer publishes to the same bus
BUS = RoomEventBus()


def _emit_text(handler: Any, text: str) -> bool:
    try:
        handler.wfile.write(text.encode())
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
        return False
    return True


def _emit(handler: Any, event: str, payload: dict) -> bool:
    return _emit_text(handler, f"event: {event}\ndata: {json.dumps(payload)}\n\n")


def _pump(handler: Any, box: queue.Queue, once: bool) -> None:
    """Forward events until the client goes away, the server stops, or `once`."""
    while True:
        try:
            event = box.get(timeout=KEEPALIVE_S)
        except queue.Empty:
            if not _emit_text(handler, ": keepalive\n\n"):
                return
            if once:
                return
            continue
        if event is None:  # RoomEventBus.close(): the server is going down
            return
        if not _emit(handler, "update", event) or once:
            return


def h_stream(handler: Any, member: model.Member, _body: dict, query: dict) -> None:
    """GET /f/stream: hello, then one `update` per room mutation."""
    room_id = member.room_id
    try:
        box = BUS.subscribe(room_id, member.id)
    except RoomBusFull:
        return handler._error(429, "too many live streams in this room")
    once = (query.get("once") or [""])[0] == "1"
    try:
        # bounded, not None: an idle feed only waits in box.get(), so this
        # timeout can only ever fire on a write to a dead socket
        handler.request.settimeout(WRITE_TIMEOUT_S)
        handler.send_response(200)
        for name, value in SSE_HEADERS:
            handler.send_header(name, value)
        handler.end_headers()
        handler._headers_sent = True
        # HEAD probes must get headers back at once, not an open stream
        if handler.command == "HEAD":
            return None
        if _emit(handler, "hello", {"ok": True, "room_id": room_id}):
            _pump(handler, box, once)
        return None
    finally:
        BUS.unsubscribe(room_id, box)
