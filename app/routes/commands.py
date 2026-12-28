"""Operator command execution."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import select

from ..bus import get_bus
from ..db import Command, Operation, session_scope
from ..executor import get_executor
from ..orchestrator.dedup import get_dedup

router = APIRouter(prefix="/api/commands", tags=["commands"])


class CommandRequest(BaseModel):
    """A command the operator wants run."""

    command: str = Field(min_length=1)
    task_id: Optional[str] = None
    agent: str = "operator"
    scope: str = ""
    force: bool = False


class CommandResponse(BaseModel):
    """The result of a command."""

    command_id: str
    command: str
    exit_code: Optional[int]
    status: str
    stdout: str
    output_path: str
    duration: float
    duplicate: bool = False
    dedup_key: str = ""
    cached: bool = False


@router.post("")
async def run_command(payload: CommandRequest) -> dict[str, Any]:
    """Run a command directly.

    The deduplication engine applies here too: a command that has already
    been executed in the same scope is not run a second time unless the
    operator asks for it with ``force``.
    """

    dedup = get_dedup()
    executor = get_executor()
    task_id = payload.task_id or "operator"

    decision = dedup.lookup(payload.command, payload.scope, task_id)
    if decision.duplicate and not payload.force:
        dedup.note_duplicate(
            payload.command, payload.scope, decision.operation_id, task_id=task_id
        )
        get_bus().publish(
            "command.dedup",
            {
                "command": payload.command,
                "key": decision.key,
                "operation_id": decision.operation_id,
                "reason": decision.reason,
            },
            task_id=task_id,
            agent=payload.agent,
        )
        return {
            "command_id": "",
            "command": payload.command,
            "exit_code": decision.cached_exit_code,
            "status": "skipped",
            "stdout": decision.cached_output,
            "output_path": "",
            "duration": 0.0,
            "duplicate": True,
            "dedup_key": decision.key,
            "cached": True,
        }

    result = await executor.run(
        payload.command,
        task_id=task_id,
        agent=payload.agent,
    )

    dedup.register(
        payload.command,
        scope=payload.scope,
        task_id=task_id,
        agent=payload.agent,
        output_preview=result.stdout[-4000:],
        exit_code=result.exit_code,
    )

    return {
        "command_id": result.command_id,
        "command": result.command,
        "exit_code": result.exit_code,
        "status": "completed" if result.ok else "failed",
        "stdout": result.stdout,
        "output_path": result.output_path,
        "duration": result.duration,
        "duplicate": False,
        "dedup_key": decision.key,
        "cached": False,
    }


@router.get("")
async def list_commands(task_id: str | None = None, limit: int = 100) -> dict[str, Any]:
    """List executed commands, newest first."""

    with session_scope() as session:
        query = session.query(Command).order_by(Command.started_at.desc())
        if task_id:
            query = query.filter(Command.task_id == task_id)
        records = query.limit(max(1, min(limit, 1000))).all()
        return {
            "count": len(records),
            "commands": [
                {
                    "id": record.id,
                    "task_id": record.task_id,
                    "agent": record.agent,
                    "command": record.command,
                    "exit_code": record.exit_code,
                    "status": record.status,
                    "output_path": record.output_path,
                    "started_at": record.started_at.isoformat(),
                    "finished_at": record.finished_at.isoformat() if record.finished_at else None,
                }
                for record in records
            ],
        }


@router.get("/operations")
async def list_operations(limit: int = 100) -> dict[str, Any]:
    """List deduplication registry entries."""

    with session_scope() as session:
        records = (
            session.query(Operation)
            .order_by(Operation.created_at.desc())
            .limit(max(1, min(limit, 1000)))
            .all()
        )
        return {
            "count": len(records),
            "operations": [
                {
                    "id": record.id,
                    "task_id": record.task_id,
                    "agent": record.agent,
                    "command": record.command,
                    "normalized": record.normalized,
                    "dedup_key": record.dedup_key,
                    "scope": record.scope,
                    "status": record.status,
                    "exit_code": record.exit_code,
                    "duplicate_of": record.duplicate_of,
                    "created_at": record.created_at.isoformat(),
                }
                for record in records
            ],
        }


@router.post("/{command_id}/cancel")
async def cancel_command(command_id: str) -> dict[str, Any]:
    """Cancel a running command."""

    executor = get_executor()
    cancelled = executor.cancel(command_id)
    if not cancelled:
        raise HTTPException(status_code=404, detail="command not running")
    return {"cancelled": command_id}
