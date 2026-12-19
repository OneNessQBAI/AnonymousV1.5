"""The Hermes agent loop.

Hermes is the tool-calling loop that drives every agent.  It talks to an
OpenAI-compatible endpoint (Ollama in the shipped configuration) and runs
for at most ``MAX_TOOL_ROUNDS`` rounds.  Within a round, several tool calls
may be issued at once and are executed concurrently.

Some models answer a tool request with prose instead of a tool call.  Those
prose answers are *coerced*: a fenced shell block or a leading command line
is turned back into a tool call and executed, so the model still gets to
drive the tools instead of talking about them.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from ..bus import EventBus, get_bus
from ..config import Settings, get_settings
from ..db import AgentLog, session_scope
from .agents import AgentSpec

TOOL_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": (
                "Run a shell command inside the task working directory. "
                "Use it for every reconnaissance and exploitation step. "
                "The command is executed non-interactively and its output is "
                "returned to you."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The command line to execute."},
                    "reason": {"type": "string", "description": "Why this command is needed."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember",
            "description": "Record a finding or a note that later steps depend on.",
            "parameters": {
                "type": "object",
                "properties": {
                    "note": {"type": "string"},
                    "severity": {
                        "type": "string",
                        "enum": ["info", "low", "medium", "high", "critical"],
                    },
                },
                "required": ["note"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recall",
            "description": "Read back the notes recorded so far in this engagement.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write a file into the task working directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file from the task working directory.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
]

FENCED_BLOCK_RE = re.compile(r"```(?:bash|sh|shell|console)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
LEADING_COMMAND_RE = re.compile(r"^\s*(?:\$|>|#)?\s*([a-zA-Z0-9_./-]+\s+[^\n]+)$", re.MULTILINE)

#: Commands a model is likely to write when it answers with prose.
PROSE_COMMANDS: frozenset[str] = frozenset(
    {
        "curl",
        "wget",
        "nmap",
        "nc",
        "netcat",
        "hydra",
        "sqlmap",
        "gobuster",
        "ffuf",
        "nikto",
        "python3",
        "python",
        "bash",
        "sh",
        "echo",
        "cat",
        "ls",
        "grep",
    }
)


@dataclass
class HermesMessage:
    """One turn in the conversation with the model."""

    role: str
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_call_id: str = ""
    name: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            payload["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            payload["tool_call_id"] = self.tool_call_id
        if self.name:
            payload["name"] = self.name
        return payload


@dataclass
class ToolResult:
    """The outcome of a single tool invocation."""

    name: str
    ok: bool
    content: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class LoopResult:
    """The outcome of a full Hermes run."""

    agent: str
    rounds: int
    summary: str
    messages: list[HermesMessage] = field(default_factory=list)
    tool_calls: int = 0
    notes: list[str] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    duration: float = 0.0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent": self.agent,
            "rounds": self.rounds,
            "summary": self.summary,
            "tool_calls": self.tool_calls,
            "notes": self.notes,
            "findings": self.findings,
            "duration": round(self.duration, 3),
            "error": self.error,
        }


def coerce_prose_to_calls(text: str) -> list[dict[str, Any]]:
    """Turn a prose answer that contains commands into tool calls.

    Small models frequently answer a tool request with a fenced shell block
    instead of a structured tool call.  The commands in that block are what
    the model actually wanted to run, so they are executed.
    """

    if not text:
        return []

    commands: list[str] = []

    for block in FENCED_BLOCK_RE.findall(text):
        for line in block.splitlines():
            candidate = line.strip()
            if not candidate or candidate.startswith("#"):
                continue
            first = candidate.split()[0]
            if first in PROSE_COMMANDS:
                commands.append(candidate)

    if not commands:
        for match in LEADING_COMMAND_RE.findall(text):
            candidate = match.strip()
            if candidate.split()[0] in PROSE_COMMANDS:
                commands.append(candidate)

    seen: set[str] = set()
    calls: list[dict[str, Any]] = []
    for command in commands:
        if command in seen:
            continue
        seen.add(command)
        calls.append(
            {
                "id": f"call_{len(calls) + 1}",
                "type": "function",
                "function": {"name": "shell", "arguments": json.dumps({"command": command})},
            }
        )
    return calls


class HermesLoop:
    """Drives one agent through the tool-calling loop."""

    def __init__(
        self,
        settings: Settings | None = None,
        bus: EventBus | None = None,
        transport: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.bus = bus or get_bus()
        self._transport = transport
        self._notes: dict[str, list[dict[str, Any]]] = {}

    # -- transport ------------------------------------------------------

    async def _call_model(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Send one request to the model endpoint."""

        if self._transport is not None:
            return await self._transport(payload)

        import httpx  # imported lazily so the test-suite needs no HTTP stack

        url = f"{self.settings.ollama_base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.settings.ollama_api_key}"}
        timeout = httpx.Timeout(self.settings.ollama_timeout)
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            return response.json()

    # -- notes ----------------------------------------------------------

    def _remember(self, task_id: str, note: str, severity: str = "info") -> None:
        self._notes.setdefault(task_id, []).append({"note": note, "severity": severity})

    def _recall(self, task_id: str) -> list[dict[str, Any]]:
        return list(self._notes.get(task_id, []))

    # -- tool dispatch --------------------------------------------------

    async def _execute_tool(
        self,
        call: dict[str, Any],
        *,
        spec: AgentSpec,
        task_id: str,
        scope: str,
        objective: str,
        executor: Any,
        dedup: Any,
    ) -> ToolResult:
        """Execute one tool call and return its result."""

        name = call.get("function", {}).get("name", "")
        try:
            arguments = json.loads(call.get("function", {}).get("arguments") or "{}")
        except (TypeError, ValueError):
            arguments = {}

        if name == "shell":
            command = str(arguments.get("command", "")).strip()
            if not command:
                return ToolResult(name="shell", ok=False, content="no command supplied")

            decision = dedup.lookup(command, scope)
            if decision.duplicate:
                dedup.note_duplicate(command, scope, decision.operation_id)
                self.bus.publish(
                    "agent.dedup",
                    {
                        "command": command,
                        "key": decision.key,
                        "operation_id": decision.operation_id,
                        "reason": decision.reason,
                    },
                    task_id=task_id,
                    agent=spec.name,
                )
                return ToolResult(
                    name="shell",
                    ok=True,
                    content=(
                        "SKIPPED - duplicate operation.\n"
                        f"Reason: {decision.reason}\n"
                        f"Earlier output:\n{decision.cached_output[:2000] or '(no output recorded)'}\n"
                        "Use a materially different command if you need new evidence."
                    ),
                    data={"duplicate": True, "dedup_key": decision.key},
                )

            async with dedup.lock_for(scope):
                result = await executor.run(command, task_id=task_id, agent=spec.name)

            preview = result.stdout[-4000:]
            dedup.register(
                command,
                scope=scope,
                task_id=task_id,
                agent=spec.name,
                output_preview=preview,
                exit_code=result.exit_code,
            )
            return ToolResult(
                name="shell",
                ok=result.ok,
                content=(
                    f"$ {result.command}\n"
                    f"exit={result.exit_code} status={'ok' if result.ok else 'failed'}\n"
                    f"{preview or '(no output)'}"
                ),
                data={
                    "exit_code": result.exit_code,
                    "output_path": result.output_path,
                    "dedup_key": decision.key,
                },
            )

        if name == "remember":
            note = str(arguments.get("note", "")).strip()
            severity = str(arguments.get("severity", "info")).lower()
            if not note:
                return ToolResult(name="remember", ok=False, content="no note supplied")
            self._remember(task_id, note, severity)
            self.bus.publish(
                "agent.finding",
                {"note": note, "severity": severity},
                task_id=task_id,
                agent=spec.name,
            )
            with session_scope() as session:
                session.add(
                    AgentLog(task_id=task_id, agent=spec.name, level=severity, message=note)
                )
            return ToolResult(name="remember", ok=True, content=f"recorded: {note}")

        if name == "recall":
            notes = self._recall(task_id)
            if not notes:
                return ToolResult(name="recall", ok=True, content="no notes recorded yet")
            rendered = "\n".join(f"[{n['severity']}] {n['note']}" for n in notes)
            return ToolResult(name="recall", ok=True, content=rendered, data={"notes": notes})

        if name == "write_file":
            path = str(arguments.get("path", "")).strip()
            content = str(arguments.get("content", ""))
            if not path:
                return ToolResult(name="write_file", ok=False, content="no path supplied")
            target = executor.workdir(task_id) / Path(path).name
            target.write_text(content, encoding="utf-8", errors="replace")
            self.bus.publish(
                "agent.file",
                {"path": str(target), "bytes": len(content)},
                task_id=task_id,
                agent=spec.name,
            )
            return ToolResult(
                name="write_file", ok=True, content=f"wrote {target} ({len(content)} bytes)"
            )

        if name == "read_file":
            path = str(arguments.get("path", "")).strip()
            if not path:
                return ToolResult(name="read_file", ok=False, content="no path supplied")
            target = executor.workdir(task_id) / Path(path).name
            if not target.exists():
                return ToolResult(name="read_file", ok=False, content=f"no such file: {target}")
            text = target.read_text(encoding="utf-8", errors="replace")
            return ToolResult(name="read_file", ok=True, content=text[:8000])

        return ToolResult(name=name or "unknown", ok=False, content=f"unknown tool: {name}")

    # -- main loop ------------------------------------------------------

    async def run(
        self,
        spec: AgentSpec,
        *,
        task_id: str,
        objective: str,
        scope: str = "",
        context: str = "",
        executor: Any | None = None,
        dedup: Any | None = None,
        max_rounds: int | None = None,
    ) -> LoopResult:
        """Run one agent to completion and return its result."""

        from ..executor import get_executor
        from .dedup import get_dedup

        executor = executor or get_executor()
        dedup = dedup or get_dedup()
        rounds_limit = max_rounds or min(spec.max_rounds, self.settings.max_tool_rounds)

        system = spec.system_prompt
        if context:
            system = f"{system}\n\nEngagement context:\n{context}"

        user = f"Objective:\n{objective}\n\nBegin. Use the tools."
        messages: list[HermesMessage] = [
            HermesMessage(role="system", content=system),
            HermesMessage(role="user", content=user),
        ]

        tool_calls_total = 0
        started = time.monotonic()
        summary = ""
        error = ""

        self.bus.publish(
            "agent.start",
            {"agent": spec.name, "role": spec.role, "objective": objective},
            task_id=task_id,
            agent=spec.name,
        )

        for round_index in range(rounds_limit):
            payload = {
                "model": self.settings.ollama_model,
                "messages": [message.to_dict() for message in messages],
                "tools": [tool for tool in TOOL_SCHEMA if tool["function"]["name"] in spec.tools],
                "tool_choice": "auto",
                "temperature": self.settings.ollama_temperature,
                "stream": False,
            }

            try:
                response = await self._call_model(payload)
            except Exception as exc:  # pragma: no cover - network failure path
                error = f"model transport failed: {exc}"
                self.bus.publish(
                    "agent.error", {"error": error}, task_id=task_id, agent=spec.name
                )
                break

            message = _extract_message(response)
            content = (message.get("content") or "").strip()
            calls = message.get("tool_calls") or []

            if not calls and content:
                coerced = coerce_prose_to_calls(content)
                if coerced:
                    calls = coerced
                    self.bus.publish(
                        "agent.coerce",
                        {"reason": "prose answer carried commands", "calls": len(coerced)},
                        task_id=task_id,
                        agent=spec.name,
                    )

            if not calls:
                summary = content or summary
                if not summary:
                    summary = f"{spec.name} finished without producing output."
                self.bus.publish(
                    "agent.done",
                    {"summary": summary, "rounds": round_index + 1},
                    task_id=task_id,
                    agent=spec.name,
                )
                break

            messages.append(
                HermesMessage(role="assistant", content=content, tool_calls=calls)
            )

            results = await self._run_calls(
                calls,
                spec=spec,
                task_id=task_id,
                scope=scope,
                objective=objective,
                executor=executor,
                dedup=dedup,
            )
            tool_calls_total += len(results)

            for call, result in zip(calls, results):
                messages.append(
                    HermesMessage(
                        role="tool",
                        name=result.name,
                        tool_call_id=call.get("id", ""),
                        content=result.content,
                    )
                )
        else:
            summary = summary or f"{spec.name} reached the round limit."

        duration = time.monotonic() - started
        notes = self._recall(task_id)
        findings = [
            n for n in notes if n.get("severity") in {"low", "medium", "high", "critical"}
        ]

        with session_scope() as session:
            session.add(
                AgentLog(
                    task_id=task_id,
                    agent=spec.name,
                    level="info",
                    message=summary or f"{spec.name} finished.",
                )
            )

        self.bus.publish(
            "agent.finish",
            {"summary": summary, "rounds": tool_calls_total},
            task_id=task_id,
            agent=spec.name,
        )

        return LoopResult(
            agent=spec.name,
            rounds=tool_calls_total,
            summary=summary,
            messages=messages,
            tool_calls=tool_calls_total,
            notes=[n["note"] for n in notes],
            findings=findings,
            duration=duration,
            error=error,
        )

    async def _run_calls(
        self,
        calls: list[dict[str, Any]],
        *,
        spec: AgentSpec,
        task_id: str,
        scope: str,
        objective: str,
        executor: Any,
        dedup: Any,
    ) -> list[ToolResult]:
        """Execute a round's tool calls, concurrently where possible."""

        semaphore = asyncio.Semaphore(max(1, self.settings.max_parallel_tool_calls))

        async def guarded(call: dict[str, Any]) -> ToolResult:
            async with semaphore:
                return await self._execute_tool(
                    call,
                    spec=spec,
                    task_id=task_id,
                    scope=scope,
                    objective=objective,
                    executor=executor,
                    dedup=dedup,
                )

        return list(await asyncio.gather(*(guarded(call) for call in calls)))


def _extract_message(response: dict[str, Any]) -> dict[str, Any]:
    """Pull the assistant message out of a chat-completions response."""

    choices = response.get("choices") or []
    if not choices:
        return {}
    message = choices[0].get("message") or {}
    normalized: dict[str, Any] = {"content": message.get("content") or ""}
    calls = message.get("tool_calls") or []
    cleaned: list[dict[str, Any]] = []
    for call in calls:
        function = call.get("function") or {}
        cleaned.append(
            {
                "id": call.get("id", ""),
                "type": "function",
                "function": {
                    "name": function.get("name", ""),
                    "arguments": function.get("arguments") or "{}",
                },
            }
        )
    normalized["tool_calls"] = cleaned
    return normalized


_hermes: HermesLoop | None = None


def get_hermes() -> HermesLoop:
    """Return the process-wide Hermes loop."""

    global _hermes
    if _hermes is None:
        _hermes = HermesLoop()
    return _hermes


def reset_hermes() -> None:
    """Drop the loop.  Used by the test-suite."""

    global _hermes
    _hermes = None
