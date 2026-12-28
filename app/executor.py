"""Command executor.

Runs operator and agent commands as child processes with:

* a per-task working directory (``WORK_ROOT/<task_id>``);
* merged stdout/stderr streamed line by line to the event bus;
* persistence of the full transcript next to the command log;
* cooperative cancellation;
* non-interactive flags injected so nothing ever waits for a prompt.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .bus import EventBus, get_bus
from .config import Settings, get_settings
from .db import Command, Operation, session_scope, utcnow

# Tools that block on a confirmation prompt.  Anonymous V1.5 injects the
# documented non-interactive switch so a run never stalls on a TTY.
NON_INTERACTIVE_FLAGS: dict[str, tuple[str, ...]] = {
    "nmap": ("-Pn",),
    "nikto": ("-nointeractive",),
    "sqlmap": ("--batch", "--flush-session"),
    "hydra": ("-f",),
    "medusa": ("-F",),
    "msfconsole": ("-q",),
    "msfvenom": ("--batch",),
    "wpscan": ("--no-banner",),
    "gobuster": ("--no-error",),
    "ffuf": ("-noninteractive",),
    "feroxbuster": ("--no-banner",),
    "nuclei": ("-silent",),
    "httpx": ("-silent",),
    "katana": ("-silent",),
    "subfinder": ("-silent",),
    "dnsx": ("-silent",),
    "naabu": ("-silent",),
    "john": ("--verbosity=1",),
    "hashcat": ("--force",),
    "bettercap": ("--silent",),
    "responder": ("-A",),
    "whatweb": ("--no-color",),
    "wafw00f": ("-a",),
    "testssl.sh": ("--quiet",),
    "sslscan": ("--no-colour",),
    "enum4linux": ("-A",),
    "crackmapexec": ("--no-bloody-group",),
    "vol": ("-q",),
    "floss": ("--no-color",),
    "binwalk": ("--run-as=root",),
}

# Flags that accept a path/filename argument.  Their values are volatile and
# are stripped when a command is normalized for deduplication.
#
# ``-p`` is deliberately absent.  In the security tools it means the thing
# being tested - the port list in nmap, the parameters in sqlmap, the word
# list in hydra - and stripping it collapsed five distinct port-set scans
# onto one deduplication key, so the registry reported them as the same
# operation and the mission lost four fifths of its coverage.
VOLATILE_VALUE_FLAGS: frozenset[str] = frozenset(
    {
        "-o",
        "--output",
        "--outfile",
        "--out-file",
        "--log",
        "--logfile",
        "--log-file",
        "-l",
        "--list",
        "--dump",
        "--wordlist",
        "-w",
        "--session",
        "--state",
        "--file",
        "-f",
        "--data-dir",
        "--history-file",
        "--config",
        "-c",
        "--password",
        "--passwords",
        "-U",
        "--usernames",
        "--user",
        "-t",
        "--targets",
        "--target",
    }
)


def _session_kwargs() -> dict[str, Any]:
    """Start the child in its own process group where the platform allows it.

    A process group lets the executor terminate a command and everything it
    spawned, instead of leaving orphaned scanners behind.
    """

    if os.name == "posix":
        return {"start_new_session": True}
    return {"creationflags": getattr(__import__("subprocess"), "CREATE_NEW_PROCESS_GROUP", 0)}


#: Exit code 28 is curl's "operation timeout" and 124 is ``timeout``'s.  They
#: are not failures of the tool: the request was made and the target simply
#: did not answer inside the window.  The Captain counts them as "slow", not
#: as "broken", because a mission against a wedged service is still a mission
#: that gathered evidence from everything else.
TIMEOUT_EXIT_CODES: frozenset[int] = frozenset({28, 124})


@dataclass
class CommandResult:
    """The outcome of one executed command."""

    command: str
    exit_code: int | None
    stdout: str
    output_path: str
    duration: float
    timed_out: bool = False
    cancelled: bool = False
    cwd: str = ""
    command_id: str = ""
    #: True when the tool reported its own timeout (curl 28, timeout 124)
    #: rather than being killed by the platform.
    slow: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.cancelled

    @property
    def status(self) -> str:
        """The status the console and the counters agree on."""

        if self.cancelled:
            return "cancelled"
        if self.timed_out:
            return "timeout"
        if self.slow:
            return "slow"
        return "completed" if self.exit_code == 0 else "failed"


@dataclass
class Executor:
    """Runs commands and streams their output."""

    bus: EventBus = field(default_factory=get_bus)
    settings: Settings = field(default_factory=get_settings)
    _running: dict[str, asyncio.subprocess.Process] = field(default_factory=dict)
    #: Which task each running command belongs to, so a stop can halt one
    #: mission without touching the others.
    _tasks: dict[str, str] = field(default_factory=dict)
    _cancelled: set[str] = field(default_factory=set)

    # -- helpers --------------------------------------------------------

    def workdir(self, task_id: str) -> Path:
        """Return (and create) the working directory for a task."""

        path = Path(self.settings.work_root) / task_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _base_binary(command: str) -> str:
        """Return the base name of the tool a command invokes."""

        try:
            tokens = shlex.split(command)
        except ValueError:
            tokens = command.split()
        if not tokens:
            return ""
        binary = Path(tokens[0]).name
        return binary[:-3] if binary.endswith(".exe") else binary

    def inject_non_interactive(self, command: str) -> str:
        """Add the tool's documented non-interactive switches when absent."""

        binary = self._base_binary(command)
        flags = NON_INTERACTIVE_FLAGS.get(binary)
        if not flags:
            return command
        lowered = command.lower()
        additions = [flag for flag in flags if flag.lower() not in lowered]
        if not additions:
            return command
        return f"{command} {' '.join(additions)}"

    # -- execution ------------------------------------------------------

    async def run(
        self,
        command: str,
        *,
        task_id: str,
        agent: str = "operator",
        operation_id: str | None = None,
        cwd: str | Path | None = None,
        timeout: int | None = None,
        idle_timeout: int | None = None,
        env: dict[str, str] | None = None,
    ) -> CommandResult:
        """Execute ``command`` and stream its output to the bus.

        Two budgets bound a command, and they are different things:

        * ``timeout`` is the **total** wall-clock budget for the command;
        * ``idle_timeout`` is how long the command may stay *silent* before
          it is assumed wedged.

        They used to be one number, which killed every long scan.  A command
        like ``nmap --host-timeout 120s`` says nothing at all for a minute
        while it scans; the platform killed it at twenty seconds of silence
        and reported a SIGTERM (-15) as if the tool had failed.  Now the
        total budget is what stops a command, and the idle allowance only
        catches a process that has genuinely stopped talking.
        """

        settings = self.settings
        workdir = Path(cwd) if cwd else self.workdir(task_id)
        workdir.mkdir(parents=True, exist_ok=True)

        effective = self.inject_non_interactive(command)
        command_id = os.urandom(8).hex()
        log_name = f"{time.strftime('%Y%m%d-%H%M%S')}-{command_id}.log"
        output_path = workdir / log_name

        child_env = dict(os.environ)
        child_env.setdefault("TERM", "dumb")
        child_env["ANON15_TASK_ID"] = task_id
        if env:
            child_env.update(env)

        self.bus.publish(
            "command.start",
            {
                "command": effective,
                "cwd": str(workdir),
                "command_id": command_id,
                "agent": agent,
            },
            task_id=task_id,
            agent=agent,
        )

        started = time.monotonic()
        stdout_chunks: list[str] = []
        timed_out = False
        cancelled = False
        exit_code: int | None = None

        try:
            process = await asyncio.create_subprocess_shell(
                effective,
                cwd=str(workdir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=child_env,
                **(_session_kwargs()),
            )
        except (OSError, ValueError) as exc:
            message = f"failed to start: {exc}"
            stdout_chunks.append(message)
            output_path.write_text(message + "\n", encoding="utf-8", errors="replace")
            self._record_command(
                task_id=task_id,
                operation_id=operation_id,
                agent=agent,
                command=effective,
                cwd=str(workdir),
                exit_code=127,
                status="failed",
                output_path=str(output_path),
            )
            self.bus.publish(
                "command.end",
                {"command": effective, "exit_code": 127, "error": message, "command_id": command_id},
                task_id=task_id,
                agent=agent,
            )
            return CommandResult(
                command=effective,
                exit_code=127,
                stdout=message,
                output_path=str(output_path),
                duration=time.monotonic() - started,
                cwd=str(workdir),
                command_id=command_id,
            )

        self._running[command_id] = process
        self._tasks[command_id] = task_id
        self._cancelled.discard(command_id)

        # The total budget bounds the command; the idle allowance bounds the
        # silence.  A command that keeps talking is bounded by the total, and
        # a command that goes quiet is bounded by the idle allowance.
        total_budget = float(settings.command_timeout if timeout is None else timeout)
        idle_budget = float(
            settings.command_idle_timeout if idle_timeout is None else idle_timeout
        )
        deadline = time.monotonic() + total_budget

        try:
            with output_path.open("w", encoding="utf-8", errors="replace") as handle:
                assert process.stdout is not None
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    try:
                        line = await asyncio.wait_for(
                            process.stdout.readline(),
                            timeout=min(idle_budget, remaining),
                        )
                    except asyncio.TimeoutError:
                        # Either the command outran its total budget or it
                        # fell silent for longer than the idle allowance.
                        timed_out = True
                        break
                    if not line:
                        break
                    text = line.decode("utf-8", errors="replace").rstrip("\r\n")
                    handle.write(text + "\n")
                    handle.flush()
                    stdout_chunks.append(text)
                    self.bus.publish(
                        "command.output",
                        {"line": text, "command_id": command_id, "command": effective},
                        task_id=task_id,
                        agent=agent,
                    )
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            # A command cancelled from the outside - by the operator's STOP
            # OP, for instance - was terminated on purpose.  Reporting it as
            # a failure would blame the target for the operator's decision.
            externally_cancelled = command_id in self._cancelled
            if externally_cancelled:
                cancelled = True
            if timed_out or cancelled:
                self._terminate_group(process)
                try:
                    await asyncio.wait_for(process.wait(), timeout=5)
                except asyncio.TimeoutError:  # pragma: no cover - stubborn child
                    self._kill_group(process)
            else:
                exit_code = await process.wait()
            self._running.pop(command_id, None)
            self._tasks.pop(command_id, None)
            self._cancelled.discard(command_id)

        if exit_code is None:
            exit_code = process.returncode if process.returncode is not None else -1

        duration = time.monotonic() - started
        stdout = "\n".join(stdout_chunks)
        slow = exit_code in TIMEOUT_EXIT_CODES
        status = "completed"
        if timed_out:
            status = "timeout"
        elif cancelled:
            status = "cancelled"
        elif slow:
            # The tool ran and reported its own timeout: the request was made
            # and the target did not answer in time.  That is not a failure
            # of the engagement and is not reported as one.
            status = "slow"
        elif exit_code != 0:
            status = "failed"

        self._record_command(
            task_id=task_id,
            operation_id=operation_id,
            agent=agent,
            command=effective,
            cwd=str(workdir),
            exit_code=exit_code,
            status=status,
            output_path=str(output_path),
        )

        self.bus.publish(
            "command.end",
            {
                "command": effective,
                "exit_code": exit_code,
                "duration": round(duration, 3),
                "status": status,
                "output_path": str(output_path),
                "command_id": command_id,
            },
            task_id=task_id,
            agent=agent,
        )

        return CommandResult(
            command=effective,
            exit_code=exit_code,
            stdout=stdout,
            output_path=str(output_path),
            duration=duration,
            timed_out=timed_out,
            cancelled=cancelled,
            cwd=str(workdir),
            command_id=command_id,
            slow=slow,
        )

    def cancel(self, command_id: str) -> bool:
        """Request cancellation of a running command."""

        process = self._running.get(command_id)
        if process is None:
            return False
        self._cancelled.add(command_id)
        self._terminate_group(process)
        return True

    def cancel_all(self) -> int:
        """Cancel every running command.  Returns how many were signalled."""

        count = 0
        for command_id, process in list(self._running.items()):
            self._cancelled.add(command_id)
            self._terminate_group(process)
            count += 1
        return count

    def cancel_task(self, task_id: str) -> int:
        """Cancel the commands belonging to one task.

        A stop is aimed at a mission, not at the platform: the commands of
        every other engagement keep running untouched.
        """

        count = 0
        for command_id, process in list(self._running.items()):
            if self._tasks.get(command_id) != task_id:
                continue
            self._cancelled.add(command_id)
            self._terminate_group(process)
            count += 1
        return count

    # -- process groups -------------------------------------------------

    @staticmethod
    def _terminate_group(process: asyncio.subprocess.Process) -> None:
        """Ask a command and its children to stop."""

        try:
            if os.name == "posix":
                os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            else:
                process.terminate()
        except (ProcessLookupError, PermissionError, OSError):  # pragma: no cover
            try:
                process.terminate()
            except (ProcessLookupError, OSError):
                pass

    @staticmethod
    def _kill_group(process: asyncio.subprocess.Process) -> None:
        """Force a command and its children to stop."""

        try:
            if os.name == "posix":
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            else:
                process.kill()
        except (ProcessLookupError, PermissionError, OSError):  # pragma: no cover
            try:
                process.kill()
            except (ProcessLookupError, OSError):
                pass

    # -- persistence ----------------------------------------------------

    @staticmethod
    def _record_command(
        *,
        task_id: str,
        operation_id: str | None,
        agent: str,
        command: str,
        cwd: str,
        exit_code: int | None,
        status: str,
        output_path: str,
    ) -> None:
        with session_scope() as session:
            session.add(
                Command(
                    task_id=task_id,
                    operation_id=operation_id,
                    agent=agent,
                    command=command,
                    cwd=cwd,
                    exit_code=exit_code,
                    status=status,
                    output_path=output_path,
                    finished_at=utcnow(),
                )
            )
            if operation_id:
                operation = session.get(Operation, operation_id)
                if operation is not None:
                    operation.status = status
                    operation.exit_code = exit_code
                    operation.output_path = output_path
                    operation.completed_at = utcnow()


_executor: Executor | None = None


def get_executor() -> Executor:
    """Return the process-wide executor."""

    global _executor
    if _executor is None:
        _executor = Executor()
    return _executor


def reset_executor() -> None:
    """Drop the executor.  Used by the test-suite."""

    global _executor
    _executor = None
