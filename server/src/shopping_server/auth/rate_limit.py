import ipaddress
import math
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import datetime, timedelta


def ip_key(ip: str | None) -> str | None:
    """Rate-limit key for a client address: IPv4 as is, IPv6 by its /64 (one host usually owns a whole /64)."""
    if not ip:
        return None
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.IPv6Network((addr, 64), strict=False))
    return str(addr)


class RateLimiter:
    """Sliding-window counter kept in process memory (single uvicorn worker)."""

    def __init__(self, limit: int, window: timedelta, clock: Callable[[], datetime]) -> None:
        self._limit = limit
        self._window = window
        self._clock = clock
        self._hits: dict[str, deque[datetime]] = defaultdict(deque)

    def _prune(self, key: str, now: datetime) -> deque[datetime]:
        hits = self._hits[key]
        while hits and hits[0] <= now - self._window:
            hits.popleft()
        if not hits:
            del self._hits[key]
            return deque()
        return hits

    def allowed(self, key: str) -> bool:
        return len(self._prune(key, self._clock())) < self._limit

    def hit(self, key: str) -> None:
        now = self._clock()
        self._prune(key, now)
        self._hits[key].append(now)

    def release(self, key: str) -> None:
        """Takes back the most recent hit (the action it counted did not happen, e.g. an email failed to send)."""
        hits = self._hits.get(key)
        if hits:
            hits.pop()
            if not hits:
                del self._hits[key]

    def retry_after(self, key: str) -> int:
        """Whole seconds until `key` may be hit again; 0 when it is allowed now."""
        now = self._clock()
        hits = self._prune(key, now)
        if len(hits) < self._limit:
            return 0
        blocking = hits[len(hits) - self._limit]
        return max(1, math.ceil((blocking + self._window - now).total_seconds()))

    def try_hit(self, key: str) -> bool:
        """Counts a hit and returns True when under the limit; False (nothing counted) when over it."""
        if not self.allowed(key):
            return False
        self.hit(key)
        return True

    def purge(self) -> int:
        """Drops keys whose hits are all outside the window (run periodically); returns how many were dropped."""
        now = self._clock()
        stale = [key for key, hits in self._hits.items() if not hits or hits[-1] <= now - self._window]
        for key in stale:
            del self._hits[key]
        return len(stale)

    def __len__(self) -> int:
        return len(self._hits)
