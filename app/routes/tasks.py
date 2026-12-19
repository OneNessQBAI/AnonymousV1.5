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
