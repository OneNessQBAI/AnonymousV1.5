"""The Hermes agent loop.

Hermes is the tool-calling loop that drives every agent.  It talks to an
OpenAI-compatible endpoint (Ollama in the shipped configuration) and runs
for at most ``MAX_TOOL_ROUNDS`` rounds.  Within a round, several tool calls
may be issued at once and are executed concurrently.

Some models answer a tool request with prose instead of a tool call.  Those
prose answers are *coerced*: a fenced shell block, a leading command line or a
command the answer quotes is turned back into a tool call and executed, so the
model still gets to drive the tools instead of talking about them.

A round is seeded with a trailing assistant turn (``TOOL_SEED``).  Left to
itself the shipped 0.6B model spends the whole token budget reasoning out loud
and only sometimes reaches a call: a seeded round answers in about three
seconds where an unseeded one takes ten to fourteen, and it names the command
it wants, which the coercion above then runs.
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

#: A command the answer *names* instead of calling: ``with the command "ls -la"``
#: or a command in backticks.  The shipped small model answers a tool request
#: this way, so the quoted command is what it actually wanted to run.
QUOTED_COMMAND_RE = re.compile(
    r"`([a-zA-Z0-9_./-]+(?: [^`\n]*)?)`"
    r"|[\"']([a-zA-Z0-9_./-]+ [^\"'\n]+)[\"']"
)

#: The trailing assistant turn every tool round starts from.  A small model
#: continues this text instead of reasoning first, which is what makes a round
#: three seconds instead of fourteen.
TOOL_SEED = "Run:\n"

#: How many identical rounds a specialist may spend before it is stopped.
LOOP_REPEAT_LIMIT = 3

#: How many consecutive rounds may re-ask for work that is already done.  One
#: repeat gets the duplicate warning and the chance to change tack; two in a
#: row ends the step.
DUPLICATE_ROUND_LIMIT = 2

#: The Qwen3 soft switch.  Without it the model narrates its own reasoning at
#: some twenty tokens a second, which is the difference between a four second
#: answer and a four minute one.
NO_THINK = "\n\n/no_think"

THINK_BLOCK_RE = re.compile(
    r"<think(?:ing)?>.*?(?:</think(?:ing)?>|$)", re.DOTALL | re.IGNORECASE
)
DONE_THINKING_RE = re.compile(
    r"^.*?\.\.\.done thinking\.\s*", re.DOTALL | re.IGNORECASE
)
#: A tag the model left half-finished, e.g. a closing ``</think`` with no ``>``.
STRAY_THINK_RE = re.compile(r"</?think(?:ing)?[^>\s]*>?", re.IGNORECASE)


def strip_thinking(text: str) -> str:
    """Remove any reasoning block a model leaked into its answer."""

    cleaned = THINK_BLOCK_RE.sub(" ", text or "")
    cleaned = DONE_THINKING_RE.sub("", cleaned)
    return STRAY_THINK_RE.sub(" ", cleaned).strip()


#: Openings that mean the model is still thinking out loud, not reporting.
MONOLOGUE_PREFIXES: tuple[str, ...] = (
    "okay",
    "ok,",
    "let me",
    "let's",
    "first,",
    "first ",
    "i need",
    "i should",
    "the user",
    "sure,",
    "alright",
)


def looks_like_report(text: str) -> bool:
    """True when a model answer reads as a finding rather than a monologue."""

    clean = (text or "").strip()
    if not clean or len(clean) > 600:
        return False
    return not clean.lower().startswith(MONOLOGUE_PREFIXES)


def _evidence_line(result: ToolResult) -> str:
    """One compact line describing what a shell call established."""

    command = str(result.data.get("command", "")).strip()
    exit_code = result.data.get("exit_code")
    lines = [line.strip() for line in result.content.splitlines() if line.strip()]
    body = " ".join(lines[2:])[:140] if len(lines) > 2 else ""
    return f"{command} -> exit {exit_code}" + (f": {body}" if body else "")


def _reuse_line(result: ToolResult) -> str:
    """One line citing an observation that was already made in the mission."""

    command = str(result.data.get("command", "")).strip()
    body = ""
    for line in (part.strip() for part in result.content.splitlines()):
        if not line or line.startswith(
            ("SKIPPED", "Reason:", "Earlier output:", "Use a materially")
        ):
            continue
        body = line[:140]
        break
    return f"reused: {command}" + (f" -> {body}" if body else "")


def _build_summary(agent: str, conclusion: str, evidence: list[str], calls: int) -> str:
    """Compose the step report from what was observed, not from prose."""

    parts: list[str] = []
    if looks_like_report(conclusion):
        parts.append(conclusion.strip()[:500])
    if evidence:
        parts.append("Evidence: " + "; ".join(evidence[-6:]))
    if not parts:
        if calls:
            parts.append(
                f"{agent} ran {calls} tool call(s) without a written conclusion."
            )
        else:
            parts.append(f"{agent} did not run any command.")
    return "\n\n".join(parts)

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


#: The port list a scan falls back to when it asks for ports without naming
#: any.  The shipped fixture listens on 9000; the rest is a normal web host,
#: and 22 keeps a service banner in the evidence.
DEFAULT_PORTS = "22,80,443,8000,8080,8443,9000"

#: nmap's ``-s`` takes a scan-type letter.  A bare ``-s`` is a usage error, so
#: it is repaired into a version scan, which is the evidence the step wanted.
NMAP_SCAN_LETTERS = frozenset("STUAMNWXFYIZLOb")

#: A port specification is digits, commas and ranges - nothing else.
PORT_SPEC_RE = re.compile(r"^[0-9,\-]+$")

#: Placeholders a model copies out of an example instead of filling in.
PLACEHOLDER_RE = re.compile(r"<(?:host|target|ip|url)>", re.IGNORECASE)

#: A tool name the model wrote as a shell command, and the command it meant.
#: ``read_file -f /etc/passwd`` is a model mistake, not a finding.
TOOL_NAME_ALIASES: dict[str, str] = {
    "read_file": "cat",
    "readfile": "cat",
    "cat_file": "cat",
    "list_files": "ls",
    "list_dir": "ls",
}

#: Programs that only show the shell works.  They are still run - the model
#: may need the answer - but they are not evidence about the target.
TRIVIAL_PROGRAMS: frozenset[str] = frozenset(
    {"pwd", "id", "whoami", "date", "uname", "hostname", "env"}
)


def is_trivial_command(command: str) -> bool:
    """True when a command says nothing about the target."""

    tokens = (command or "").split()
    if not tokens:
        return False
    if tokens[0] in TRIVIAL_PROGRAMS:
        return True
    if tokens[0] == "ls":
        return not any(
            not token.startswith("-") and token not in {".", ".."}
            for token in tokens[1:]
        )
    return False


def _scope_parts(scope: str) -> tuple[str, str]:
    """Return ``(host, url)`` implied by an engagement scope."""

    value = (scope or "").strip().rstrip("/")
    if not value:
        return "", ""
    url = value if "://" in value else f"http://{value}"
    host = url.split("://", 1)[1].split("/", 1)[0].split(":")[0]
    return host, url


#: Command shapes that work against a web host, in the order the nmap repair
#: puts its flags, so a copied example and a repaired command are the same
#: string - and therefore the same dedup key.
GENERIC_COMMANDS: tuple[str, ...] = (
    "nmap -sV -Pn -n --version-light -p {ports} {host}",
    "curl -sS -i {url}/",
    "curl -sS -i -X POST {url}/login -d 'username=admin&password=admin'",
    "ls -la",
)


def command_examples(scope: str = "", hints: tuple[str, ...] = ()) -> list[str]:
    """Concrete, runnable command lines for a small model to copy.

    A 0.6B model follows an example far more reliably than it follows a rule,
    so the examples are built from the real target: the model cannot copy a
    placeholder verbatim if there is no placeholder.  A specialist's own
    hints come first, because five steps that copy one command are five
    duplicates of the same work.
    """

    host, url = _scope_parts(scope)
    host = host or "<target-host>"
    url = url or "http://<target-host>:<port>"
    templates = hints or GENERIC_COMMANDS
    return [
        template.format(host=host, url=url, ports=DEFAULT_PORTS)
        for template in templates
    ]


def _repair_nmap(tokens: list[str]) -> list[str]:
    """Give a truncated nmap invocation the flags it is missing."""

    fixed: list[str] = [tokens[0]]
    index = 1
    while index < len(tokens):
        token = tokens[index]
        following = tokens[index + 1] if index + 1 < len(tokens) else ""
        if token == "-s":
            if following and following[0] in NMAP_SCAN_LETTERS:
                fixed.append(f"-s{following}")
                index += 2
                continue
            fixed.append("-sV")
            index += 1
            continue
        if token in {"-p", "--ports"}:
            if following and PORT_SPEC_RE.match(following):
                fixed.extend([token, following])
                index += 2
            else:
                fixed.extend([token, DEFAULT_PORTS])
                index += 1
            continue
        fixed.append(token)
        index += 1

    # Canonical order: scan flags, -Pn, -n, --version-light, -p, target.  A
    # repaired command and an example command are then the same string, and
    # therefore the same dedup key.
    scan_end = 1
    while scan_end < len(fixed) and fixed[scan_end].startswith("-s"):
        scan_end += 1
    canonical: list[str] = []
    if not any(option.startswith("-P") for option in fixed):
        canonical.append("-Pn")
    if "-n" not in fixed:
        # Reverse DNS on a container network stalls for a minute.
        canonical.append("-n")
    if any(option.startswith("-sV") for option in fixed) and not any(
        option.startswith("--version") for option in fixed
    ):
        # Full version detection probes for over a minute against a Python
        # http.server; --version-light names the service in a tenth of that.
        canonical.append("--version-light")
    fixed[scan_end:scan_end] = canonical
    return fixed


def repair_command(command: str, target: str = "") -> str:
    """Turn the command shapes a small model writes into runnable commands.

    The shipped 0.6B model writes a tool name as a shell command
    (``read_file -f /etc/passwd``) and truncates nmap flags
    (``nmap -s -p 127.0.0.1``).  Both are model mistakes rather than findings,
    and both are repairable from the command text alone, so the round still
    produces evidence instead of a usage dump.  A valid command is returned
    unchanged.
    """

    text = (command or "").strip()
    if not text:
        return text

    text = re.sub(r"^[$>#]\s+", "", text)
    host, url = _scope_parts(target)
    if host and PLACEHOLDER_RE.search(text):
        # The model copied an example placeholder; fill in the real target.
        replacement = url if text.split()[0] in {"curl", "wget"} else host
        text = PLACEHOLDER_RE.sub(replacement, text)

    tokens = text.split()
    if not tokens:
        return text

    alias = TOOL_NAME_ALIASES.get(tokens[0])
    if alias:
        rest = [token for token in tokens[1:] if token not in {"-f", "--file"}]
        tokens = [alias, *rest]
        text = " ".join(tokens)
        return text

    if tokens[0] != "nmap":
        return text
    return " ".join(_repair_nmap(tokens))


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

    if not commands:
        # Last resort: the model described the call and quoted the command.
        for backticked, quoted in QUOTED_COMMAND_RE.findall(text):
            candidate = (backticked or quoted).strip()
            if candidate and candidate.split()[0] in PROSE_COMMANDS:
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

    def notes(self, task_id: str) -> list[dict[str, Any]]:
        """Return the notes recorded for a task.

        The Captain reads these back when the operator asks what was found,
        so they are part of the conversation surface, not a private detail.
        """

        return self._recall(task_id)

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

            repaired = repair_command(command, target=scope)
            if repaired != command:
                self.bus.publish(
                    "agent.repair",
                    {
                        "command": command,
                        "repaired": repaired,
                        "reason": "command shape was not runnable",
                    },
                    task_id=task_id,
                    agent=spec.name,
                )
                command = repaired

            trivial = is_trivial_command(command)
            decision = dedup.lookup(command, scope, task_id)
            if decision.duplicate:
                dedup.note_duplicate(
                    command, scope, decision.operation_id, task_id=task_id
                )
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
                    data={
                        "duplicate": True,
                        "dedup_key": decision.key,
                        "command": command,
                    },
                )

            async with dedup.lock_for(scope):
                result = await executor.run(
                    command,
                    task_id=task_id,
                    agent=spec.name,
                    timeout=self.settings.agent_command_timeout,
                )

            full_output = result.stdout
            preview = full_output[-4000:]
            # The model sees only the tail that fits its context.  A 0.6B model
            # that is handed 40 kB of nmap output stops being a model and
            # becomes a summariser, one token at a time.
            visible = full_output[-max(200, self.settings.tool_output_chars) :]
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
                    f"{visible or '(no output)'}"
                ),
                data={
                    "command": result.command,
                    "exit_code": result.exit_code,
                    "output_path": result.output_path,
                    "dedup_key": decision.key,
                    "trivial": trivial,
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
        if self.settings.disable_thinking:
            system = f"{system}{NO_THINK}"

        user = (
            f"Objective:\n{objective}\n\n"
            "Begin. Use the tools. Be brief: one tool call at a time, then "
            "report what you saw.\n"
            "Exact command shapes that work against this target:\n"
            + "\n".join(
                f"  {line}"
                for line in command_examples(scope, hints=spec.command_hints)
            )
        )
        messages: list[HermesMessage] = [
            HermesMessage(role="system", content=system),
            HermesMessage(role="user", content=user),
        ]

        tool_calls_total = 0
        signatures: dict[str, int] = {}
        evidence: list[str] = []
        attempted: list[str] = []
        useful = 0
        nudges = 0
        duplicate_rounds = 0
        conclusion = ""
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
                # The trailing assistant turn is the seed described above.  It
                # is a prompt shape, not part of the conversation: the answer
                # the model returns is what the history keeps.
                "messages": [message.to_dict() for message in messages]
                + [{"role": "assistant", "content": TOOL_SEED}],
                "tools": [tool for tool in TOOL_SCHEMA if tool["function"]["name"] in spec.tools],
                "tool_choice": "auto",
                "temperature": self.settings.ollama_temperature,
                "max_tokens": self.settings.model_max_tokens,
                "keep_alive": self.settings.model_keep_alive,
                "options": {"num_ctx": self.settings.model_num_ctx},
                "stream": False,
            }
            if self.settings.disable_thinking:
                # Ollama understands this for the Qwen3 family; the
                # OpenAI-compatible schema ignores unknown keys everywhere else.
                payload["think"] = False

            fallback_calls: list[dict[str, Any]] = []
            try:
                # A turn is bounded.  The shipped 0.6B model runs on whatever
                # CPU the container was given, and a long decode can cost half
                # a minute; the specialist's playbook commands are already
                # exact for this target, so a slow turn degrades to the next
                # playbook command instead of stalling the mission.  The model
                # still drives every turn it answers inside the budget.
                response = await asyncio.wait_for(
                    self._call_model(payload),
                    timeout=max(2.0, float(self.settings.model_turn_timeout)),
                )
            except asyncio.TimeoutError:
                pending_hints = [
                    hint
                    for hint in command_examples(scope, hints=spec.command_hints)
                    if hint not in attempted
                ]
                if not pending_hints:
                    conclusion = (
                        f"{spec.name} finished its playbook and the model did not "
                        "answer inside the turn budget."
                    )
                    self.bus.publish(
                        "agent.narrate",
                        {"text": conclusion, "reason": "model turn budget spent"},
                        task_id=task_id,
                        agent=spec.name,
                    )
                    break
                fallback_calls = [
                    {
                        "id": f"fallback_{round_index + 1}",
                        "type": "function",
                        "function": {
                            "name": "shell",
                            "arguments": json.dumps(
                                {
                                    "command": pending_hints[0],
                                    "reason": "playbook fallback: the model turn exceeded its budget",
                                }
                            ),
                        },
                    }
                ]
                self.bus.publish(
                    "agent.fallback",
                    {
                        "command": pending_hints[0],
                        "reason": "the model turn exceeded its budget",
                    },
                    task_id=task_id,
                    agent=spec.name,
                )
                response = {}
            except Exception as exc:  # pragma: no cover - network failure path
                error = f"model transport failed: {exc}"
                self.bus.publish(
                    "agent.error", {"error": error}, task_id=task_id, agent=spec.name
                )
                break

            message = _extract_message(response)
            content = strip_thinking(message.get("content") or "")
            calls = message.get("tool_calls") or []
            if fallback_calls:
                calls = fallback_calls
                content = ""

            if not calls and content:
                # The answer continues TOOL_SEED, so the seed is part of the
                # text the coercion reads.
                coerced = coerce_prose_to_calls(TOOL_SEED + content)
                if coerced:
                    calls = coerced
                    self.bus.publish(
                        "agent.coerce",
                        {"reason": "prose answer carried commands", "calls": len(coerced)},
                        task_id=task_id,
                        agent=spec.name,
                    )

            if not calls:
                if not tool_calls_total and nudges < 2:
                    # The model answered with prose before doing anything.  A
                    # small model does this constantly; one nudge turns it back
                    # into a tool call instead of ending the step with nothing.
                    nudges += 1
                    messages.append(
                        HermesMessage(
                            role="user",
                            content=(
                                "Do not explain. Call the shell tool with the next "
                                "command now."
                            ),
                        )
                    )
                    continue

                conclusion = content
                self.bus.publish(
                    "agent.done",
                    {"summary": content, "rounds": round_index + 1},
                    task_id=task_id,
                    agent=spec.name,
                )
                break

            messages.append(
                HermesMessage(role="assistant", content=content, tool_calls=calls)
            )

            for call in calls:
                function = call.get("function") or {}
                try:
                    arguments = json.loads(function.get("arguments") or "{}")
                except (TypeError, ValueError):
                    arguments = {}
                self.bus.publish(
                    "agent.tool",
                    {
                        "tool": function.get("name", ""),
                        "command": str(arguments.get("command", "")),
                        "reason": str(arguments.get("reason", "")),
                        "round": round_index + 1,
                    },
                    task_id=task_id,
                    agent=spec.name,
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
                if result.name != "shell":
                    continue
                if result.data.get("command"):
                    attempted.append(str(result.data["command"]))
                if result.data.get("trivial"):
                    # A directory listing is not evidence about the target, so
                    # it never reaches the summary.
                    continue
                if result.data.get("duplicate"):
                    # The observation was already made in this mission.  It is
                    # still evidence the step can rely on, so it is cited as
                    # reused instead of being thrown away with the round.
                    evidence.append(_reuse_line(result))
                    continue
                evidence.append(_evidence_line(result))
                if result.ok:
                    useful += 1

            if fallback_calls:
                remaining_hints = [
                    hint
                    for hint in command_examples(scope, hints=spec.command_hints)
                    if hint not in attempted
                ]
                if not remaining_hints:
                    # The playbook is spent and the evidence is the report.
                    # Asking the model for prose now would only add a turn.
                    break

            # A round whose every call was already on the board taught the
            # specialist nothing.  With evidence on the board the step ends
            # here: another model call is the most expensive thing in the
            # loop, and the model has just shown it cannot add to what it has.
            # With nothing on the board the round is a slow starter and gets
            # one more chance with the list of commands already used.
            if results and all(result.data.get("duplicate") for result in results):
                duplicate_rounds += 1
                if duplicate_rounds >= DUPLICATE_ROUND_LIMIT or useful:
                    conclusion = (
                        f"{spec.name} repeated a command it had already run and was "
                        "stopped early; the evidence it gathered is on the board."
                        if useful
                        else f"{spec.name} asked for work that is already on the board and "
                        "was stopped early so the mission could move on."
                    )
                    self.bus.publish(
                        "agent.narrate",
                        {"text": conclusion, "reason": "duplicate round"},
                        task_id=task_id,
                        agent=spec.name,
                    )
                    break
                messages.append(
                    HermesMessage(
                        role="user",
                        content=(
                            "Every command in that round was already run. "
                            + (
                                f"Already used: {', '.join(dict.fromkeys(attempted))}. "
                                if attempted
                                else ""
                            )
                            + "Run one command that is not on that list."
                        ),
                    )
                )
            else:
                duplicate_rounds = 0

            # A small model will happily repeat one call until the round limit.
            # Three identical rounds is enough evidence that it is looping.
            signature = json.dumps(
                sorted(
                    (
                        (call.get("function") or {}).get("name", ""),
                        (call.get("function") or {}).get("arguments", ""),
                    )
                    for call in calls
                ),
                default=str,
            )
            repeats = signatures.get(signature, 0) + 1
            signatures[signature] = repeats
            if repeats >= LOOP_REPEAT_LIMIT:
                conclusion = (
                    f"{spec.name} repeated the same tool call {repeats} times and "
                    "was stopped early to keep the mission moving."
                )
                self.bus.publish(
                    "agent.narrate",
                    {"text": conclusion, "reason": "repeated call"},
                    task_id=task_id,
                    agent=spec.name,
                )
                break
        else:
            conclusion = conclusion or f"{spec.name} reached the round limit."

        duration = time.monotonic() - started
        summary = _build_summary(spec.name, conclusion, evidence, tool_calls_total)
        if error and not evidence:
            summary = f"{spec.name} could not run: {error}"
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
