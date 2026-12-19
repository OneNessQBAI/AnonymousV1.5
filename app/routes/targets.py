"""Target registry."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import select

from ..db import Target, session_scope
from ..security.authz import issue_authorization

router = APIRouter(prefix="/api/targets", tags=["targets"])


class TargetCreate(BaseModel):
    """Payload for registering a target."""

    host: str = Field(min_length=1)
    port: Optional[int] = None
    scheme: str = ""
    name: str = ""
    notes: str = ""
    justification: str = ""


def _serialize(target: Target) -> dict[str, Any]:
    return {
        "id": target.id,
        "host": target.host,
        "port": target.port,
        "scheme": target.scheme,
        "name": target.name,
        "notes": target.notes,
        "scope": target.scope,
        "created_at": target.created_at.isoformat(),
    }


@router.get("")
async def list_targets() -> dict[str, Any]:
    """List every registered target."""

    with session_scope() as session:
        targets = session.exec(select(Target).order_by(Target.created_at.desc())).all()
        return {"count": len(targets), "targets": [_serialize(t) for t in targets]}


@router.post("")
async def create_target(payload: TargetCreate) -> dict[str, Any]:
    """Register a target and record the authorization for it."""

    with session_scope() as session:
        target = Target(
            host=payload.host.strip(),
            port=payload.port,
            scheme=payload.scheme.strip(),
            name=payload.name.strip(),
            notes=payload.notes.strip(),
        )
        session.add(target)
        session.commit()
        session.refresh(target)
        serialized = _serialize(target)

    badge = issue_authorization(
        scope=serialized["scope"],
        justification=payload.justification or "operator registered this target",
        issued_by="operator",
    )
    return {"target": serialized, "authorization": badge.to_dict()}


@router.get("/{target_id}")
async def get_target(target_id: str) -> dict[str, Any]:
    """Fetch one target."""

    with session_scope() as session:
        target = session.get(Target, target_id)
        if target is None:
            raise HTTPException(status_code=404, detail="target not found")
        return _serialize(target)


@router.delete("/{target_id}")
async def delete_target(target_id: str) -> dict[str, Any]:
    """Remove a target from the registry."""

    with session_scope() as session:
        target = session.get(Target, target_id)
        if target is None:
            raise HTTPException(status_code=404, detail="target not found")
        session.delete(target)
    return {"deleted": target_id}
