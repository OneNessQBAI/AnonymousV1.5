"""Health, status and catalogue endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..bus import get_bus
from ..config import get_settings
from ..orchestrator.agents import AGENTS, specialists
from ..tools import all_tools, tool_count, tools_by_category

router = APIRouter(tags=["system"])


@router.get("/health")
async def health() -> dict[str, Any]:
    """Liveness probe."""

    return {"status": "ok", "service": "anonymous-v15"}


@router.get("/api/status")
async def status() -> dict[str, Any]:
    """Runtime status of the platform."""

    settings = get_settings()
    bus = get_bus()
    return {
        "app": settings.app_name,
        "version": settings.version,
        "model": settings.ollama_model,
        "base_url": settings.ollama_base_url,
        "tools": tool_count(),
        "agents": [spec.to_dict() for spec in specialists()],
        "bus_cursor": bus.cursor,
        "subscribers": bus.subscriber_count,
        "max_tool_rounds": settings.max_tool_rounds,
        "max_parallel_agents": settings.max_parallel_agents,
        "mission_mode": settings.mission_mode,
        "mission_command_budget": settings.mission_command_budget,
        "salvo_concurrency": settings.salvo_concurrency,
        "event_history": settings.event_history,
        "vnc": settings.vnc_enabled,
    }


@router.get("/api/agents")
async def agents() -> dict[str, Any]:
    """The agent roster."""

    return {
        "captain": AGENTS["CAPTAIN"].to_dict(),
        "specialists": [spec.to_dict() for spec in specialists()],
    }


@router.get("/api/tools")
async def tools(category: str | None = None) -> dict[str, Any]:
    """The tool manifest, optionally filtered by category."""

    if category:
        selected = tools_by_category().get(category, [])
        return {"count": len(selected), "category": category, "tools": selected}
    catalogue = all_tools()
    return {"count": len(catalogue), "tools": catalogue}


@router.get("/api/tools/categories")
async def tool_categories() -> dict[str, Any]:
    """Tool counts per category."""

    grouped = tools_by_category()
    return {
        "categories": {
            name: len(entries) for name, entries in sorted(grouped.items())
        },
        "total": tool_count(),
    }
