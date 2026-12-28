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
from pathlib import Path
from typing import Any, AsyncIterator, Iterable, Optional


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


def _clock(event: Event) -> str:
    return time.strftime("%H:%M:%S", time.localtime(event.ts))


def _console_line(event: Event) -> str:
    """Format one event as a line for the terminal on the VM screen."""

    agent = (event.agent or "").upper()
    data = event.data or {}
    kind = event.type

    if kind == "command.output":
        return str(data.get("line", ""))
    if kind == "command.start":
        return f"\n[{_clock(event)}] {agent or 'EXEC'} $ {data.get('command', '')}"
    if kind == "command.end":
        return (
            f"[{_clock(event)}] {agent or 'EXEC'} exit={data.get('exit_code')} "
            f"status={data.get('status', '')} ({data.get('duration', '?')}s)"
        )
    if kind == "captain.say":
        return f"[{_clock(event)}] CAPTAIN> {data.get('text', '')}"
    if kind == "agent.start":
        return f"[{_clock(event)}] {agent} :: started {data.get('objective', '')}"
    if kind == "agent.finish":
        return f"[{_clock(event)}] {agent} :: {str(data.get('summary', ''))[:400]}"
    if kind == "agent.finding":
        return f"[{_clock(event)}] {agent} !! [{data.get('severity', 'info')}] {data.get('note', '')}"
    if kind in {"agent.error", "agent.narrate", "agent.fallback", "agent.repair"}:
        text = data.get("text") or data.get("error") or data.get("command", "")
        return f"[{_clock(event)}] {agent} :: {text}"
    if kind == "task.created":
        return f"[{_clock(event)}] CAPTAIN :: engagement {data.get('task_id', '')} scope={data.get('scope', '')}"
    if kind in {"salvo.queue", "salvo.progress", "task.complete", "task.failed"}:
        return f"[{_clock(event)}] {kind.upper()} :: {json.dumps(data, default=str)[:400]}"
    return ""


class EventBus:
    """Fan-out bus with a bounded replay buffer."""

    def __init__(self, history: int = 5000, log_path: Path | None = None) -> None:
        self._history: deque[Event] = deque(maxlen=history)
        self._subscribers: set[asyncio.Queue[Event]] = set()
        self._seq = 0
        self._lock = asyncio.Lock()
        #: The same stream as plain text, for the terminal on the VM screen.
        self._log_path = Path(log_path) if log_path else None
        self._log_handle: Any = None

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
        self._write_console(event)
        return event

    # -- console mirror -------------------------------------------------

    def _write_console(self, event: Event) -> None:
        """Append one plain-text line for the terminal on the VM screen.

        The VM's xterm tails this file, so an operator watching the screen
        sees the same commands the console shows.  Output lines are written
        verbatim; everything else is tagged with the agent and the time.
        """

        if self._log_path is None:
            return
        line = _console_line(event)
        if not line:
            return
        try:
            if self._log_handle is None:
                self._log_path.parent.mkdir(parents=True, exist_ok=True)
                self._log_handle = self._log_path.open(
                    "a", encoding="utf-8", errors="replace"
                )
            self._log_handle.write(line + "\n")
            self._log_handle.flush()
        except OSError:  # pragma: no cover - the console is not the record
            self._log_handle = None

    def close(self) -> None:
        """Release the console mirror, if one is open."""

        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except OSError:  # pragma: no cover - closed already
                pass
            self._log_handle = None

    # -- subscription ---------------------------------------------------

    def subscribe(self, maxsize: int = 50000) -> asyncio.Queue[Event]:
        """Register a new subscriber queue.

        A thousand commands on eight lanes can emit output faster than a
        websocket drains; a small queue drops lines silently.  The buffer is
        sized so a mission's whole transcript fits before the client reads it.
        """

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

    def replay(self, cursor: int = 0, limit: int = 50000) -> list[Event]:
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

        settings = get_settings()
        _bus = EventBus(history=settings.event_history, log_path=settings.event_log)
    return _bus


def reset_bus() -> None:
    """Drop the bus.  Used by the test-suite."""

    global _bus
    if _bus is not None:
        _bus.close()
    _bus = None
