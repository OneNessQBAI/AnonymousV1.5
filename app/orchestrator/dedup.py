"""Deduplication engine.

Two agents that independently reach for the same tool against the same
target should not run that tool twice.  The engine normalizes a command to
a canonical form, hashes it, and keeps a registry of every operation that
has been executed.  A hit returns the cached result instead of re-running
the command.

The registry is *scoped*: the same command against two different targets is
two different operations.  Retries are allowed, but the retry must mutate
the command - a byte-identical retry is a duplicate by definition.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import shlex
import threading
from dataclasses import dataclass, field
from typing import Any, Optional

from ..db import Operation, session_scope, utcnow
from ..executor import VOLATILE_VALUE_FLAGS

# Timestamps, PIDs and ephemeral ports show up in generated commands and
# would defeat naive hashing.
VOLATILE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b\d{10,13}\b"), "<TS>"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}\b"), "<TS>"),
    (re.compile(r"\bpid[= ]\d+\b", re.IGNORECASE), "pid=<PID>"),
)

# Flag clusters such as "-ssv" are order-insensitive.  Mixed-case clusters
# are left alone: "-sV" (nmap service detection) is not the same as "-Vs".
SHORT_CLUSTER_RE = re.compile(r"^-[a-z]{2,}$")


def _collapse_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def _strip_quotes(text: str) -> str:
    return text.replace('"', "").replace("'", "")


def normalize_command(command: str) -> str:
    """Return the canonical form of a command.

    The canonical form collapses whitespace, sorts order-insensitive flag
    clusters, and replaces volatile arguments (output paths, timestamps)
    with placeholders so two runs of the same idea hash the same.
    """

    text = _collapse_whitespace(_strip_quotes(command))
    if not text:
        return ""

    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split(" ")

    canonical: list[str] = []
    skip_next = False
    for index, token in enumerate(tokens):
        if skip_next:
            skip_next = False
            continue

        # Volatile flags: drop the flag and its value entirely.
        if token in VOLATILE_VALUE_FLAGS:
            if index + 1 < len(tokens) and not tokens[index + 1].startswith("-"):
                skip_next = True
            canonical.append(f"{token}<VALUE>")
            continue

        # Short flag clusters are order-insensitive: "-sSv" == "-vSs".
        if SHORT_CLUSTER_RE.match(token) and len(token) > 2:
            canonical.append("-" + "".join(sorted(token[1:])))
            continue

        canonical.append(token)

    result = " ".join(canonical)
    for pattern, replacement in VOLATILE_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def dedup_key(command: str, scope: str = "", task_id: str = "") -> str:
    """Return the registry key for a command within a mission and scope.

    Deduplication is per mission.  The same command in a later engagement
    against the same host is a new observation, not a cached one, because the
    target may have changed between missions.
    """

    normalized = normalize_command(command)
    payload = f"{task_id}\x1f{scope}\x1f{normalized}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass
class DedupDecision:
    """The verdict of a deduplication lookup."""

    key: str
    normalized: str
    duplicate: bool
    operation_id: str = ""
    cached_output: str = ""
    cached_exit_code: Optional[int] = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "normalized": self.normalized,
            "duplicate": self.duplicate,
            "operation_id": self.operation_id,
            "cached_exit_code": self.cached_exit_code,
            "reason": self.reason,
        }


@dataclass
class DedupEngine:
    """Registry of executed operations plus per-target locks."""

    _locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    _local_registry: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Keys claimed by a command that is running right now.  Two lanes that
    #: ask for the same command at the same moment must not both run it.
    _inflight: set[str] = field(default_factory=set)
    #: The registry is consulted from several worker threads at once, so the
    #: in-memory maps are guarded rather than trusted.
    _guard: threading.Lock = field(default_factory=threading.Lock)

    # -- registry -------------------------------------------------------

    def lookup(self, command: str, scope: str = "", task_id: str = "") -> DedupDecision:
        """Look a command up in the registry without executing it."""

        with self._guard:
            return self._lookup_locked(command, scope, task_id)

    def claim(self, command: str, scope: str = "", task_id: str = "") -> DedupDecision:
        """Reserve a command for execution, or report it as a duplicate.

        ``lookup`` answers "has this been done?".  ``claim`` answers "may I
        do it now?" and, when the answer is yes, holds the claim until the
        operation is registered.  The first claim wins; a second lane that
        asks for the same command while the first is still running is told
        it is a duplicate instead of firing the command a second time.
        """

        with self._guard:
            decision = self._lookup_locked(command, scope, task_id)
            if decision.duplicate:
                return decision
            self._inflight.add(decision.key)
            return decision

    def release(self, command: str, scope: str = "", task_id: str = "") -> None:
        """Give a claim back without recording an observation."""

        with self._guard:
            self._inflight.discard(dedup_key(command, scope, task_id))

    def _lookup_locked(self, command: str, scope: str, task_id: str) -> DedupDecision:
        """The verdict for a command.  The caller holds the guard."""

        normalized = normalize_command(command)
        key = dedup_key(command, scope, task_id)

        cached = self._local_registry.get(key)
        if cached is not None:
            return DedupDecision(
                key=key,
                normalized=normalized,
                duplicate=True,
                operation_id=cached.get("operation_id", ""),
                cached_output=cached.get("output_preview", ""),
                cached_exit_code=cached.get("exit_code"),
                reason="duplicate of an earlier operation in this mission",
            )

        if key in self._inflight:
            return DedupDecision(
                key=key,
                normalized=normalized,
                duplicate=True,
                operation_id="",
                reason="a command with this key is already running in this mission",
            )

        try:
            with session_scope() as session:
                operation = (
                    session.query(Operation)
                    .filter(Operation.dedup_key == key)
                    .first()
                )
                if operation is not None:
                    return DedupDecision(
                        key=key,
                        normalized=normalized,
                        duplicate=True,
                        operation_id=operation.id,
                        cached_output=operation.output_preview or "",
                        cached_exit_code=operation.exit_code,
                        reason=f"duplicate of operation {operation.id}",
                    )
        except Exception:  # pragma: no cover - registry is best effort
            pass

        return DedupDecision(key=key, normalized=normalized, duplicate=False)

    def register(
        self,
        command: str,
        *,
        scope: str = "",
        task_id: str = "",
        agent: str = "system",
        operation_id: str = "",
        output_preview: str = "",
        exit_code: int | None = None,
    ) -> Operation:
        """Record an executed operation in the registry."""

        normalized = normalize_command(command)
        key = dedup_key(command, scope, task_id)

        with session_scope() as session:
            operation = Operation(
                id=operation_id or None,
                task_id=task_id,
                agent=agent,
                command=command,
                normalized=normalized,
                dedup_key=key,
                scope=scope,
                status="completed" if exit_code == 0 else "failed",
                exit_code=exit_code,
                output_preview=output_preview[:4096],
                completed_at=utcnow(),
            )
            session.add(operation)
            session.commit()
            session.refresh(operation)
            # Copy the values out while the session is still open: after the
            # session closes the instance is detached and its attributes are
            # no longer readable.
            record = Operation(
                id=operation.id,
                task_id=operation.task_id,
                agent=operation.agent,
                command=operation.command,
                normalized=operation.normalized,
                dedup_key=operation.dedup_key,
                scope=operation.scope,
                status=operation.status,
                exit_code=operation.exit_code,
                output_preview=operation.output_preview,
                created_at=operation.created_at,
                completed_at=operation.completed_at,
            )

        with self._guard:
            # The operation is recorded, so the claim is spent: the key now
            # lives in the registry rather than in the in-flight set.
            self._inflight.discard(key)
            self._local_registry[key] = {
                "operation_id": record.id,
                "output_preview": record.output_preview,
                "exit_code": record.exit_code,
            }
        return record

    def note_duplicate(
        self,
        command: str,
        scope: str,
        original_operation_id: str,
        task_id: str = "",
    ) -> Operation:
        """Record that a command was skipped because it was a duplicate."""

        normalized = normalize_command(command)
        key = dedup_key(command, scope, task_id)
        with session_scope() as session:
            operation = Operation(
                task_id=task_id,
                command=command,
                normalized=normalized,
                dedup_key=f"{key}:dup",
                scope=scope,
                status="skipped",
                # A duplicate of a command that is still running has no
                # original operation to point at yet.
                duplicate_of=original_operation_id or None,
                output_preview="skipped: duplicate operation",
                completed_at=utcnow(),
            )
            session.add(operation)
            session.commit()
            session.refresh(operation)
            # Copy the values out while the session is still open.
            return Operation(
                id=operation.id,
                task_id=operation.task_id,
                agent=operation.agent,
                command=operation.command,
                normalized=operation.normalized,
                dedup_key=operation.dedup_key,
                scope=operation.scope,
                status=operation.status,
                exit_code=operation.exit_code,
                output_preview=operation.output_preview,
                duplicate_of=operation.duplicate_of,
                created_at=operation.created_at,
                completed_at=operation.completed_at,
            )

    # -- locking --------------------------------------------------------

    def lock_for(self, scope: str) -> asyncio.Lock:
        """Return the lock guarding a target (host:port)."""

        key = scope or "global"
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def is_mutation(self, original: str, candidate: str) -> bool:
        """True when ``candidate`` differs materially from ``original``.

        A retry must mutate the command.  Changing only a volatile value
        (an output path, a timestamp) is not a material change.
        """

        return normalize_command(original) != normalize_command(candidate)

    def reset(self) -> None:
        """Clear the in-memory registry and locks."""

        with self._guard:
            self._local_registry.clear()
            self._inflight.clear()
        self._locks.clear()


_dedup: DedupEngine | None = None


def get_dedup() -> DedupEngine:
    """Return the process-wide deduplication engine."""

    global _dedup
    if _dedup is None:
        _dedup = DedupEngine()
    return _dedup


def reset_dedup() -> None:
    """Drop the engine.  Used by the test-suite."""

    global _dedup
    _dedup = None
