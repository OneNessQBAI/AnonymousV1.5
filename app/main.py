"""Anonymous V1.5 application entrypoint.

Builds the FastAPI application, mounts the API, serves the PWA when it has
been built, and exposes the live event socket.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .bus import get_bus
from .config import get_settings
from .db import init_db
from .routes import chat, commands, events, files, health, targets, tasks, vnc, vm

logger = logging.getLogger("anon15")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Prepare the database and announce the service."""

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    init_db()
    settings.work_root.mkdir(parents=True, exist_ok=True)
    logger.info("%s %s ready", settings.app_name, settings.version)
    get_bus().publish("service.start", {"version": settings.version})
    yield
    get_bus().publish("service.stop", {})


def create_app() -> FastAPI:
    """Build the application object."""

    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        description=(
            "Autonomous offensive-security agent platform: a Captain plans, "
            "five specialists execute, and every command is recorded."
        ),
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(chat.router)
    app.include_router(commands.router)
    app.include_router(targets.router)
    app.include_router(tasks.router)
    app.include_router(files.router)
    app.include_router(files.desk_router)
    app.include_router(events.router)
    app.include_router(vnc.router)
    app.include_router(vm.router)

    _mount_web(app, settings)

    @app.get("/api", tags=["system"])
    async def api_root() -> dict[str, Any]:
        return {
            "name": settings.app_name,
            "version": settings.version,
            "docs": "/docs",
            "events": "/api/events",
            "status": "/api/status",
        }

    return app


def _mount_web(app: FastAPI, settings) -> None:
    """Serve the built PWA and the VM screen when they exist."""

    dist = Path(settings.web_dist)
    if not dist.exists():
        logger.info("web bundle not built at %s; serving API only", dist)
        return

    # The VM screen is noVNC's own static bundle.  It is mounted before the
    # SPA catch-all so its files are served rather than answered with the
    # application shell.
    vnc_dir = Path(settings.vnc_web_dir)
    if settings.vnc_enabled and vnc_dir.exists():
        app.mount("/vnc", StaticFiles(directory=vnc_dir), name="vnc")
        logger.info("vm screen served from %s", vnc_dir)
    elif settings.vnc_enabled:
        logger.info("noVNC not found at %s; the VM screen will report unavailable", vnc_dir)

    assets = dist / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    icons = dist / "icons"
    if icons.exists():
        app.mount("/icons", StaticFiles(directory=icons), name="icons")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str) -> Any:
        candidate = dist / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        index = dist / "index.html"
        if index.exists():
            return FileResponse(index)
        return JSONResponse({"error": "not found", "path": full_path}, status_code=404)


app = create_app()


if __name__ == "__main__":  # pragma: no cover - manual run
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )
