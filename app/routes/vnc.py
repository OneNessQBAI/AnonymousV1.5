"""The VM screen.

The container runs an X server with x11vnc on it.  noVNC is served as static
files and speaks RFB over a websocket; this module is the bridge between that
websocket and the VNC server, so the operator's browser reaches the VM screen
through the platform's own port instead of a second published one.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..config import get_settings

router = APIRouter(tags=["vm"])


async def _vnc_reachable(host: str, port: int, timeout: float = 0.5) -> bool:
    """True when the VNC server accepts a connection."""

    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=timeout
        )
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return True


@router.get("/api/vnc")
async def vnc_status() -> dict[str, Any]:
    """Report whether the VM screen is available."""

    settings = get_settings()
    web_dir = Path(settings.vnc_web_dir)
    available = bool(settings.vnc_enabled and web_dir.exists())
    server = await _vnc_reachable(settings.vnc_host, settings.vnc_port) if settings.vnc_enabled else False
    return {
        "enabled": settings.vnc_enabled,
        "available": available,
        "server": server,
        "url": "/vnc/vnc.html",
        "proxy": "/api/vnc/ws",
        "host": settings.vnc_host,
        "port": settings.vnc_port,
        "web_dir": str(web_dir),
        "reason": ""
        if available and server
        else (
            "VNC is disabled"
            if not settings.vnc_enabled
            else "noVNC files are not installed"
            if not available
            else "the VNC server is not answering"
        ),
    }


@router.websocket("/api/vnc/ws")
async def vnc_proxy(websocket: WebSocket) -> None:
    """Proxy the noVNC websocket to the container's VNC server."""

    settings = get_settings()
    if not settings.vnc_enabled:
        await websocket.close(code=1011)
        return

    await websocket.accept()
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(settings.vnc_host, settings.vnc_port), timeout=2.0
        )
    except (OSError, asyncio.TimeoutError):
        with contextlib.suppress(Exception):
            await websocket.close(code=1011)
        return

    async def browser_to_vnc() -> None:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                return
            payload = message.get("bytes")
            if payload is None:
                text = message.get("text")
                payload = text.encode("utf-8") if text else b""
            if payload:
                writer.write(payload)
                await writer.drain()

    async def vnc_to_browser() -> None:
        while True:
            data = await reader.read(65536)
            if not data:
                return
            await websocket.send_bytes(data)

    tasks = [
        asyncio.create_task(browser_to_vnc()),
        asyncio.create_task(vnc_to_browser()),
    ]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.gather(*pending)
        for task in done:
            with contextlib.suppress(Exception):
                task.result()
    except WebSocketDisconnect:
        pass
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        with contextlib.suppress(Exception):
            await websocket.close()
