"""Per-key sliding-window limits and who a request is really coming from.

Split from the server so the ladder logic is a pure function of time and keys;
nothing here touches a socket.
"""

from __future__ import annotations

import threading
import time
from collections import deque

__all__ = ["MAX_KEYS", "RateLimiter", "client_key"]

#: a botnet of tokens would otherwise grow _hits without bound
MAX_KEYS = 2048
#: the Tailscale funnel terminates on the box, so every peer looks local
LOCAL_PEERS = frozenset({"127.0.0.1", "::1"})


class RateLimiter:
    """A sliding window per key: cheap, in-memory, and per-process only."""

    def __init__(self, limit: int, window_s: float) -> None:
        self.limit = limit
        self.window_s = window_s
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            if key not in self._hits and len(self._hits) >= MAX_KEYS:
                self._evict(now)
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self.window_s:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True

    def _evict(self, now: float) -> None:
        """Drop windows that have expired, then the coldest key if still full."""
        cutoff = now - self.window_s
        for key in [
            name for name, hits in self._hits.items() if not hits or hits[-1] <= cutoff
        ]:
            del self._hits[key]
        while len(self._hits) >= MAX_KEYS:
            self._hits.pop(next(iter(self._hits)))

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


def client_key(peer: str, headers) -> str:
    """The real caller behind the local proxy, never a header a stranger set."""
    if peer not in LOCAL_PEERS:
        return peer
    forwarded = headers.get("X-Forwarded-For") or ""
    # rightmost hop is the one the local proxy appended; earlier ones are client
    hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
    if hops:
        return hops[-1]
    return (headers.get("X-Real-Ip") or "").strip() or peer
