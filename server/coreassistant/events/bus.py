"""In-process event bus for live delivery of run events to WebSocket sessions.

Durability comes from the ``run_events`` table (clients catch up by ``seq``); the bus
only pushes already-persisted events to connected subscribers. When the worker
process appears (stage 4), publication moves to Postgres LISTEN/NOTIFY.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator

RESYNC = {"type": "_resync"}  # internal marker: subscriber must catch up from run_events


class EventBus:
    def __init__(self, queue_size: int = 1000) -> None:
        self._subscribers: set[asyncio.Queue] = set()
        self._queue_size = queue_size

    def publish(self, event: dict) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                # Slow consumer: drop its backlog and tell it to re-read from the DB by seq.
                while not q.empty():
                    q.get_nowait()
                q.put_nowait(RESYNC)

    @contextlib.asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue]:
        q: asyncio.Queue = asyncio.Queue(self._queue_size)
        self._subscribers.add(q)
        try:
            yield q
        finally:
            self._subscribers.discard(q)
