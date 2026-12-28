"""Persistence layer for Anonymous V1.5.

SQLModel over SQLite in WAL mode: concurrent readers, one writer, no server.
The schema is intentionally flat - tasks, operations, commands, agent logs,
targets and advisory authorization records.
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Optional

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Field, Session, SQLModel, create_engine, select

from .config import get_settings

_engine: Optional[Engine] = None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return uuid.uuid4().hex


class Target(SQLModel, table=True):
    """A host the platform is allowed to look at."""

    __tablename__ = "targets"

    id: str = Field(default_factory=new_id, primary_key=True)
    name: str = ""
    host: str
    port: Optional[int] = None
    scheme: str = ""
    notes: str = ""
    created_at: datetime = Field(default_factory=utcnow)

    @property
    def scope(self) -> str:
        """The engagement scope: what the salvo aims at.

        The scheme is part of the scope.  Dropping it turned an HTTPS target
        into an HTTP one, which is a different service on a different port.
        """

        if self.scheme:
            return f"{self.scheme}://{self.host}" + (f":{self.port}" if self.port else "")
        if self.port:
            return f"{self.host}:{self.port}"
        return self.host


class Task(SQLModel, table=True):
    """One operator request, from objective to summary."""

    __tablename__ = "tasks"

    id: str = Field(default_factory=new_id, primary_key=True)
    title: str = ""
    objective: str
    target_id: Optional[str] = Field(default=None, foreign_key="targets.id")
    status: str = "pending"
    plan: str = "[]"
    summary: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Authorization(SQLModel, table=True):
    """Advisory authorization record.

    Anonymous V1.5 does not enforce scope.  It records it.  A badge is a
    human-readable marker attached to the record so an operator can see, in
    the transcript, that the work was claimed to be sanctioned.
    """

    __tablename__ = "authorizations"

    id: str = Field(default_factory=new_id, primary_key=True)
    task_id: Optional[str] = Field(default=None, foreign_key="tasks.id")
    scope: str = ""
    justification: str = ""
    issued_by: str = "operator"
    badge: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class Operation(SQLModel, table=True):
    """A logical unit of work, and the deduplication ledger.

    ``dedup_key`` is unique: the same normalized command against the same
    scope may only be executed once.
    """

    __tablename__ = "operations"

    id: str = Field(default_factory=new_id, primary_key=True)
    task_id: str = Field(default_factory=new_id, index=True)
    agent: str = "system"
    command: str = ""
    normalized: str = ""
    dedup_key: str = Field(default="", index=True)
    scope: str = ""
    status: str = "pending"
    exit_code: Optional[int] = None
    output_path: str = ""
    output_preview: str = ""
    duplicate_of: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)
    completed_at: Optional[datetime] = None


class Command(SQLModel, table=True):
    """A concrete process execution, optionally several per operation."""

    __tablename__ = "commands"

    id: str = Field(default_factory=new_id, primary_key=True)
    task_id: str = Field(default_factory=new_id, index=True)
    operation_id: Optional[str] = Field(default=None, foreign_key="operations.id")
    agent: str = "system"
    command: str = ""
    cwd: str = ""
    exit_code: Optional[int] = None
    status: str = "running"
    output_path: str = ""
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: Optional[datetime] = None


class AgentLog(SQLModel, table=True):
    """Free-form agent narration, mirrored to the event bus."""

    __tablename__ = "agent_logs"

    id: str = Field(default_factory=new_id, primary_key=True)
    task_id: str = Field(default_factory=new_id, index=True)
    agent: str = "system"
    level: str = "info"
    message: str = ""
    created_at: datetime = Field(default_factory=utcnow)



def get_engine() -> Engine:
    """Return the process-wide SQLite engine, creating it on first use."""

    global _engine
    if _engine is None:
        settings = get_settings()
        settings.db_path.parent.mkdir(parents=True, exist_ok=True)
        _engine = create_engine(
            f"sqlite:///{settings.db_path.as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 30},
            pool_pre_ping=True,
        )

        @event.listens_for(_engine, "connect")
        def _configure_sqlite(dbapi_connection, _record):  # pragma: no cover - driver hook
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()

    return _engine


def init_db() -> None:
    """Create any missing tables."""

    SQLModel.metadata.create_all(get_engine())


def reset_engine() -> None:
    """Dispose the engine.  Used by the test-suite between cases."""

    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional session scope.

    The rows a session loads keep their values after the scope ends.  A
    session that expires them on commit leaves every row it touched expired,
    and a row that is read after its session is closed raises a
    DetachedInstanceError: the Captain's console and its mission status are
    both built from the database outside the scope that opened it, and a
    question from the operator must not be answered with a stack trace.
    """

    session = Session(get_engine(), expire_on_commit=False)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    """FastAPI dependency yielding a session."""

    with session_scope() as session:
        yield session


def log_agent_message(
    session: Session,
    task_id: str,
    agent: str,
    message: str,
    level: str = "info",
) -> AgentLog:
    """Append one line to the agent transcript."""

    entry = AgentLog(task_id=task_id, agent=agent, level=level, message=message)
    session.add(entry)
    session.commit()
    session.refresh(entry)
    # Detach a plain copy so the row survives the session being closed.
    return AgentLog(
        id=entry.id,
        task_id=entry.task_id,
        agent=entry.agent,
        level=entry.level,
        message=entry.message,
        created_at=entry.created_at,
    )


def find_operation_by_key(session: Session, dedup_key: str) -> Optional[Operation]:
    """Look up an operation by its deduplication key."""

    statement = select(Operation).where(Operation.dedup_key == dedup_key)
    return session.exec(statement).first()


def decode_plan(task: Task) -> list[dict[str, Any]]:
    """Best-effort decode of the stored plan JSON."""

    try:
        plan = json.loads(task.plan or "[]")
    except (TypeError, ValueError):
        return []
    return plan if isinstance(plan, list) else []
