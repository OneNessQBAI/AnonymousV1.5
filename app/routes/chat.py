"""Chat and engagement control."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import select

from ..bus import get_bus
from ..db import AgentLog, Task, Target, session_scope, utcnow
from ..orchestrator.captain import get_captain
from ..security.authz import issue_authorization

router = APIRouter(prefix="/api/chat", tags=["chat"])


class ChatRequest(BaseModel):
    """An operator message that starts an engagement."""

    message: str = Field(min_length=1)
    target_id: Optional[str] = None
    target: Optional[str] = None
    justification: str = ""
    authorized: bool = True


class ChatResponse(BaseModel):
    """Acknowledgement of an accepted message."""

    task_id: str
    status: str
    badge: str
    scope: str
    message: str


def _resolve_target(session, target_id: str | None, target_text: str | None) -> tuple[Target | None, bool]:
    """Return the target for an engagement and whether it still needs saving."""

    if target_id:
        return session.get(Target, target_id), False
    if target_text:
        host, _, port_text = target_text.partition(":")
        port = int(port_text) if port_text.isdigit() else None
        return Target(host=host, port=port), True
    return None, False


@router.post("", response_model=ChatResponse)
async def chat(payload: ChatRequest, background: BackgroundTasks) -> ChatResponse:
    """Accept an operator message and start the engagement in the background."""

    with session_scope() as session:
        target, needs_save = _resolve_target(session, payload.target_id, payload.target)
        if target is not None and needs_save:
            session.add(target)
            session.commit()
            session.refresh(target)

        task = Task(
            objective=payload.message,
            title=payload.message[:80],
            target_id=target.id if target is not None else None,
            status="running",
        )
        session.add(task)
        session.commit()
        session.refresh(task)

        task_id = task.id
        scope = target.scope if target is not None else "unspecified"
        target_host = target.host if target is not None else ""

    badge = issue_authorization(
        scope=scope,
        justification=payload.justification or "operator submitted the engagement request",
        issued_by="operator",
        task_id=task_id,
    )

    bus = get_bus()
    bus.publish(
        "task.created",
        {
            "task_id": task_id,
            "objective": payload.message,
            "scope": scope,
            "badge": badge.badge,
        },
        task_id=task_id,
        agent="CAPTAIN",
    )

    context = f"Authorized scope: {scope}. Badge: {badge.badge}."
    if target_host:
        context += f" Target host: {target_host}."

    background.add_task(
        _run_engagement,
        task_id=task_id,
        objective=payload.message,
        scope=scope,
        context=context,
    )

    return ChatResponse(
        task_id=task_id,
        status="running",
        badge=badge.badge,
        scope=scope,
        message="Engagement accepted. The Captain is planning.",
    )


async def _run_engagement(task_id: str, objective: str, scope: str, context: str) -> None:
    """Run the Captain.  Failures are recorded, not raised."""

    captain = get_captain()
    try:
        await captain.run(
            task_id=task_id,
            objective=objective,
            scope=scope,
            context=context,
        )
    except Exception as exc:  # pragma: no cover - background task failure
        get_bus().publish(
            "task.failed",
            {"error": str(exc)},
            task_id=task_id,
            agent="CAPTAIN",
        )
        with session_scope() as session:
            task = session.get(Task, task_id)
            if task is not None:
                task.status = "failed"
                task.summary = f"Engagement failed: {exc}"
                task.updated_at = utcnow()


@router.get("/tasks/{task_id}")
async def task_detail(task_id: str) -> dict[str, Any]:
    """Fetch a task, its plan and its transcript."""

    from .tasks import serialize_task

    with session_scope() as session:
        task = session.get(Task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        return serialize_task(session, task)


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str) -> dict[str, Any]:
    """Cancel a running engagement."""

    from ..executor import get_executor

    executor = get_executor()
    cancelled = executor.cancel_all()
    with session_scope() as session:
        task = session.get(Task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        task.status = "cancelled"
        task.updated_at = utcnow()
    return {"cancelled": task_id, "commands_stopped": cancelled}
