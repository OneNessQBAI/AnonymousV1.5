"""In-process publish/subscribe bus with replayable cursors.

Every state change in the platform is published as an event.  The web
socket hands each client a cursor; a client that reconnects with its last
cursor receives everything it missed before the live stream resumes.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Iterable


@dataclass
class Event:
    """A single point on the timeline."""

    seq: int
    type: str
    data: dict[str, Any] = field(default_factory=dict)
    task_id: Optional[str] = None
    agent: Optional[str] = None
    ts: float = field(default_factory=time.time)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "type": self.type,
            "data": self.data,
            "task_id": self.task_id,
            "agent": self.agent,
            "ts": self.ts,
            "created_at": self.created_at,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), default=str)


class EventBus:
    """Fan-out bus with a bounded replay buffer."""

    def __init__(self, history: int = 5000) -> None:
        self._history: deque[Event] = deque(maxlen=history)
        self._subscribers: set[asyncio.Queue[Event]] = set()
        self._seq = 0
        self._lock = asyncio.Lock()

    # -- publishing -----------------------------------------------------

    def publish(self, event_type: str, data: dict[str, Any] | None = None, **kwargs: Any) -> Event:
        """Publish an event to every current subscriber.

        Safe to call from synchronous code (the executor's reader thread)
        because queue insertion never blocks.
        """

        self._seq += 1
        event = Event(
            seq=self._seq,
            type=event_type,
            data=data or {},
            task_id=kwargs.get("task_id"),
            agent=kwargs.get("agent"),
        )
        self._history.append(event)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:  # pragma: no cover - slow consumer
                pass
        return event

    # -- subscription ---------------------------------------------------

    def subscribe(self, maxsize: int = 1000) -> asyncio.Queue[Event]:
        """Register a new subscriber queue."""

        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=maxsize)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event]) -> None:
        """Deregister a subscriber queue."""

        self._subscribers.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    # -- replay ---------------------------------------------------------

    @property
    def cursor(self) -> int:
        """The highest sequence number issued so far."""

        return self._seq

    def replay(self, cursor: int = 0, limit: int = 2000) -> list[Event]:
        """Return every buffered event newer than ``cursor``."""

        return [event for event in self._history if event.seq > cursor][:limit]

    def history(self, limit: int = 200) -> list[Event]:
        """Return the most recent events, newest last."""

        if limit <= 0:
            return []
        return list(self._history)[-limit:]

    def filter(self, task_id: Optional[str] = None, types: Iterable[str] | None = None) -> list[Event]:
        """Return buffered events matching a task and/or an event-type set."""

        wanted = set(types) if types else None
        out: list[Event] = []
        for event in self._history:
            if task_id and event.task_id != task_id:
                continue
            if wanted and event.type not in wanted:
                continue
            out.append(event)
        return out

    async def stream(self, cursor: int = 0) -> AsyncIterator[Event]:
        """Yield replayed events, then live events, until cancelled."""

        queue = self.subscribe()
        try:
            for event in self.replay(cursor):
                yield event
            while True:
                yield await queue.get()
        finally:
            self.unsubscribe(queue)


_bus: EventBus | None = None


def get_bus() -> EventBus:
    """Return the process-wide bus."""

    global _bus
    if _bus is None:
        from .config import get_settings

        _bus = EventBus(history=get_settings().event_history)
    return _bus


def reset_bus() -> None:
    """Drop the bus.  Used by the test-suite."""

    global _bus
    _bus = None
