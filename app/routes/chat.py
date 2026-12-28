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
from ..scope import split_target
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


class AskRequest(BaseModel):
    """A question for the Captain about a mission."""

    message: str = Field(min_length=1)


def _resolve_target(session, target_id: str | None, target_text: str | None) -> tuple[Target | None, bool]:
    """Return the target for an engagement and whether it still needs saving.

    The operator may type a bare host, a host and a port, or a whole URL.
    The URL form used to be split on the first colon, so ``https://example.com``
    became the host ``https`` with no port - and a mission aimed at that host
    fired a thousand commands at a name that does not resolve.  Every one of
    them came back with curl's exit code 28, which read as a broken platform
    rather than a broken parser.
    """

    if target_id:
        return session.get(Target, target_id), False
    if target_text:
        host, port, scheme = split_target(target_text)
        if not host:
            # The operator named no usable host.  The mission still runs: the
            # salvo sweeps the platform's own loopback surface.
            return None, False
        return Target(host=host, port=port, scheme=scheme), True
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
        get_captain().say(
            task_id,
            f"The engagement failed: {exc}",
            phase="failed",
            persist=True,
        )
        with session_scope() as session:
            task = session.get(Task, task_id)
            if task is not None:
                task.status = "failed"
                task.summary = f"Engagement failed: {exc}"
                task.updated_at = utcnow()


@router.post("/ask")
async def ask_captain_console(payload: AskRequest) -> dict[str, Any]:
    """Ask the Captain a question when no mission is running.

    The chat box is open for the whole engagement, including before the
    first one and after the last.  This is the answer for that time: it is
    grounded in the platform's own state - the tool corpus, the mission
    mode, the recent missions and the files on the desk - and it is always
    available, whether or not the model is.
    """

    return await get_captain().answer_console(payload.message)


@router.get("/tasks/{task_id}/status")
async def mission_status(task_id: str) -> dict[str, Any]:
    """Report the mission step by step, in plain language.

    This never calls the model, so it answers in milliseconds at any point in
    the engagement - including while every specialist is busy.
    """

    state = get_captain().status(task_id)
    if state.get("missing"):
        raise HTTPException(status_code=404, detail="task not found")
    return state


@router.post("/tasks/{task_id}/ask")
async def ask_captain(task_id: str, payload: AskRequest) -> dict[str, Any]:
    """Ask the Captain a question while the mission is running.

    The answer is grounded in the Captain's own mission state: what each step
    is doing, what it returned, and what has been recorded.  If the model is
    busy the Captain still answers, from that state alone.
    """

    with session_scope() as session:
        if session.get(Task, task_id) is None:
            raise HTTPException(status_code=404, detail="task not found")

    return await get_captain().answer(task_id, payload.message)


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
    get_captain().say(
        task_id,
        f"Mission cancelled at the operator's request; {cancelled} running "
        "command(s) were stopped.",
        phase="cancel",
        persist=True,
    )
    return {"cancelled": task_id, "commands_stopped": cancelled}
