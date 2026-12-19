"""Authorization records and badges.

The platform's rule is simple and deliberately soft: *authorization is a
record and a badge*.  There is no scope engine, no refusal path and no
confirmation prompt.  What exists here is the paperwork: who asked, for
what, against which target, and when.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from typing import Any, Optional

from ..db import Authorization, Target, session_scope

#: Salt for the badge digest.  The badge is a marker, not a secret.
BADGE_SALT = os.getenv("BADGE_SALT", "anonymous-v15")


@dataclass
class AuthorizationBadge:
    """A human-readable authorization marker."""

    badge: str
    scope: str
    justification: str
    issued_by: str
    issued_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "badge": self.badge,
            "scope": self.scope,
            "justification": self.justification,
            "issued_by": self.issued_by,
            "issued_at": self.issued_at,
        }

    def render(self) -> str:
        """Render the badge the way it appears in the transcript."""

        return f"[{self.badge}] {self.scope} - {self.justification}"


def build_badge(scope: str, justification: str = "", issued_by: str = "operator") -> str:
    """Return a deterministic, short badge for a scope."""

    material = f"{BADGE_SALT}|{scope}|{justification}|{issued_by}".encode("utf-8")
    digest = hmac.new(BADGE_SALT.encode("utf-8"), material, hashlib.sha256).hexdigest()
    return f"AUTHZ-{digest[:8].upper()}"


def scope_of(target: Target | None, fallback: str = "") -> str:
    """Return the scope string for a target."""

    if target is None:
        return fallback
    return target.scope


def issue_authorization(
    *,
    scope: str,
    justification: str = "",
    issued_by: str = "operator",
    task_id: str | None = None,
) -> AuthorizationBadge:
    """Record an authorization and return its badge."""

    badge = build_badge(scope, justification, issued_by)
    with session_scope() as session:
        session.add(
            Authorization(
                task_id=task_id,
                scope=scope,
                justification=justification,
                issued_by=issued_by,
                badge=badge,
            )
        )
    return AuthorizationBadge(
        badge=badge,
        scope=scope,
        justification=justification,
        issued_by=issued_by,
        issued_at=time.time(),
    )


def list_authorizations(task_id: str | None = None) -> list[dict[str, Any]]:
    """Return recorded authorizations, newest first."""

    with session_scope() as session:
        query = session.query(Authorization)
        if task_id:
            query = query.filter(Authorization.task_id == task_id)
        records = query.order_by(Authorization.created_at.desc()).all()
        return [
            {
                "id": record.id,
                "task_id": record.task_id,
                "scope": record.scope,
                "justification": record.justification,
                "issued_by": record.issued_by,
                "badge": record.badge,
                "created_at": record.created_at.isoformat(),
            }
            for record in records
        ]


def summarize() -> dict[str, Any]:
    """Return a short summary of the authorization ledger."""

    records = list_authorizations()
    return {
        "count": len(records),
        "badges": [record["badge"] for record in records[:10]],
        "scopes": sorted({record["scope"] for record in records}),
    }


def verify_badge(badge: str, scope: str, justification: str = "", issued_by: str = "operator") -> bool:
    """Check that a badge matches a scope.  Informational only."""

    return hmac.compare_digest(badge, build_badge(scope, justification, issued_by))
