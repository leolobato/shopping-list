import asyncio
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager


class EventsHub:
    """In-process fan-out of household `seq` changes to SSE subscribers (single uvicorn worker)."""

    def __init__(self) -> None:
        self._queues: dict[str, set[asyncio.Queue[int]]] = defaultdict(set)
        # Open subscriptions per user (SSE connection cap).
        self._per_user: dict[str, int] = defaultdict(int)

    def publish(self, household_id: str, seq: int) -> None:
        for queue in list(self._queues.get(household_id, ())):
            # Only the latest seq matters: drop the stale value if the subscriber is slow.
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(seq)

    @contextmanager
    def subscribe(self, household_id: str, *, user_id: str | None = None) -> Iterator[asyncio.Queue[int]]:
        queue: asyncio.Queue[int] = asyncio.Queue(maxsize=16)
        self._queues[household_id].add(queue)
        if user_id is not None:
            self._per_user[user_id] += 1
        try:
            yield queue
        finally:
            subscribers = self._queues.get(household_id)
            if subscribers is not None:
                subscribers.discard(queue)
                if not subscribers:
                    del self._queues[household_id]
            if user_id is not None:
                self._per_user[user_id] -= 1
                if self._per_user[user_id] <= 0:
                    del self._per_user[user_id]

    def connections(self, user_id: str) -> int:
        """Open subscriptions of `user_id` (live SSE streams)."""
        return self._per_user.get(user_id, 0)

    def subscriber_count(self, household_id: str) -> int:
        return len(self._queues.get(household_id, ()))
