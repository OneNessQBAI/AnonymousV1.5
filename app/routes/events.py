"""The live event stream.

A client connects with the last sequence number it saw.  Everything it
missed is replayed before the live feed continues, so a reconnect never
loses a line of the transcript.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from ..bus import get_bus

router = APIRouter(tags=["events"])


@router.websocket("/api/events")
async def events(websocket: WebSocket, cursor: int = Query(default=0)) -> None:
    """Stream platform events over a websocket."""

    await websocket.accept()
    bus = get_bus()
    queue = bus.subscribe()

    try:
        for event in bus.replay(cursor):
            await websocket.send_text(event.to_json())

        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=30.0)
            except asyncio.TimeoutError:
                await websocket.send_text('{"type":"heartbeat"}')
                continue
            await websocket.send_text(event.to_json())
    except WebSocketDisconnect:
        pass
    except Exception:  # pragma: no cover - transport failure
        pass
    finally:
        bus.unsubscribe(queue)


@router.get("/api/events/recent")
async def recent_events(task_id: str | None = None, limit: int = 200) -> dict[str, Any]:
    """Fetch buffered events without opening a socket."""

    bus = get_bus()
    events = bus.filter(task_id=task_id)
    if limit > 0:
        events = events[-limit:]
    return {
        "cursor": bus.cursor,
        "count": len(events),
        "events": [event.to_dict() for event in events],
    }
