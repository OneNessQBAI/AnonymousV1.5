"""Task inspection."""

from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from sqlmodel import Session, select

from ..db import AgentLog, Command, Operation, Task, Target, session_scope

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


def serialize_task(session: Session, task: Task) -> dict[str, Any]:
    """Serialize a task with its plan, logs and operations."""

    plan: Any = []
    try:
        plan = json.loads(task.plan or "[]")
    except (TypeError, ValueError):
        plan = []

    target = session.get(Target, task.target_id) if task.target_id else None

    logs = (
        session.query(AgentLog)
        .filter(AgentLog.task_id == task.id)
        .order_by(AgentLog.created_at.asc())
        .all()
    )
    commands = (
        session.query(Command)
        .filter(Command.task_id == task.id)
        .order_by(Command.started_at.asc())
        .all()
    )
    operations = (
        session.query(Operation)
        .filter(Operation.task_id == task.id)
        .order_by(Operation.created_at.asc())
        .all()
    )

    return {
        "id": task.id,
        "title": task.title,
        "objective": task.objective,
        "status": task.status,
        "summary": task.summary,
        "plan": plan,
        "target": {
            "id": target.id,
            "host": target.host,
            "port": target.port,
            "scope": target.scope,
        }
        if target is not None
        else None,
        "logs": [
            {
                "id": log.id,
                "agent": log.agent,
                "level": log.level,
                "message": log.message,
                "created_at": log.created_at.isoformat(),
            }
            for log in logs
        ],
        "commands": [
            {
                "id": command.id,
                "agent": command.agent,
                "command": command.command,
                "exit_code": command.exit_code,
                "status": command.status,
                "output_path": command.output_path,
                "started_at": command.started_at.isoformat(),
            }
            for command in commands
        ],
        "operations": [
            {
                "id": operation.id,
                "agent": operation.agent,
                "command": operation.command,
                "normalized": operation.normalized,
                "status": operation.status,
                "exit_code": operation.exit_code,
                "duplicate_of": operation.duplicate_of,
            }
            for operation in operations
        ],
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
    }


@router.get("")
async def list_tasks(limit: int = 50) -> dict[str, Any]:
    """List tasks, newest first."""

    with session_scope() as session:
        tasks = (
            session.exec(select(Task).order_by(Task.created_at.desc()).limit(max(1, min(limit, 500))))
            .all()
        )
        return {
            "count": len(tasks),
            "tasks": [
                {
                    "id": task.id,
                    "title": task.title,
                    "objective": task.objective,
                    "status": task.status,
                    "created_at": task.created_at.isoformat(),
                }
                for task in tasks
            ],
        }


@router.get("/{task_id}")
async def get_task(task_id: str) -> dict[str, Any]:
    """Fetch one task in full."""

    with session_scope() as session:
        task = session.get(Task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        return serialize_task(session, task)


@router.get("/{task_id}/transcript")
async def task_transcript(
    task_id: str, limit: int = 500, offset: int = 0, max_chars: int = 4000
) -> dict[str, Any]:
    """Every command and every response of a mission, in order.

    The live console gets this on the event stream.  This endpoint is for a
    page that reloaded, or for an operator who wants the record without a
    socket: each command is returned with the tail of its recorded output.
    """

    limit = max(1, min(limit, 2000))
    offset = max(0, offset)
    max_chars = max(200, min(max_chars, 20000))

    with session_scope() as session:
        task = session.get(Task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        total = (
            session.query(Command).filter(Command.task_id == task_id).count()
        )
        records = (
            session.query(Command)
            .filter(Command.task_id == task_id)
            .order_by(Command.started_at.asc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        items = []
        for record in records:
            output = ""
            if record.output_path:
                try:
                    with open(record.output_path, "r", encoding="utf-8", errors="replace") as handle:
                        output = handle.read()[-max_chars:]
                except OSError:
                    output = "(output file is not readable)"
            items.append(
                {
                    "id": record.id,
                    "agent": record.agent,
                    "command": record.command,
                    "exit_code": record.exit_code,
                    "status": record.status,
                    "output_path": record.output_path,
                    "output": output,
                    "started_at": record.started_at.isoformat(),
                    "finished_at": record.finished_at.isoformat()
                    if record.finished_at
                    else None,
                }
            )

    return {
        "task_id": task_id,
        "total": total,
        "count": len(items),
        "offset": offset,
        "limit": limit,
        "commands": items,
    }


@router.get("/{task_id}/logs")
async def task_logs(task_id: str) -> dict[str, Any]:
    """Fetch only the agent transcript for a task."""

    with session_scope() as session:
        task = session.get(Task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        logs = (
            session.query(AgentLog)
            .filter(AgentLog.task_id == task_id)
            .order_by(AgentLog.created_at.asc())
            .all()
        )
        return {
            "task_id": task_id,
            "count": len(logs),
            "logs": [
                {
                    "agent": log.agent,
                    "level": log.level,
                    "message": log.message,
                    "created_at": log.created_at.isoformat(),
                }
                for log in logs
            ],
        }
