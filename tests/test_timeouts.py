"""Regression tests for the timeout hardening.

Every scan used to fail.  The platform's per-command budget was shorter than
the deadlines *inside* the tools, so nmap was terminated mid-sweep and the
SIGTERM was reported as if the tool itself had failed.  These tests pin the
relationships that keep a slow scan alive:

* the outer budget must outlast the slowest deadline nested inside it;
* silence is not death, so a silent scanner gets its own explicit allowance
  instead of being killed by the total budget;
* a probe must state a window long enough for a slow-but-alive service, and
  curl's own deadline (exit code 28) must not be mistaken for a failure.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from app.config import get_settings
from app.executor import CommandResult
from app.orchestrator.salvo import (
    PROBE_CONNECT_TIMEOUT,
    PROBE_MAX_TIME,
    SalvoCommand,
    SalvoRunner,
    build_salvo,
    probe,
)

#: The slowest deadline any tool in the salvo sets for itself.
SLOWEST_TOOL_DEADLINE = 120

#: The shortest window a curl in the salvo may be given.  Below this a
#: service that is merely slow answers with curl's timeout code and the
#: mission records a failure that never happened.
MINIMUM_CURL_WINDOW = 12


class RecordingExecutor:
    """Records the deadlines the runner hands to the executor."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def run(self, command, *, task_id, agent="operator", timeout=None, **kwargs):
        self.calls.append({"command": command, "timeout": timeout, **kwargs})
        return CommandResult(
            command=command,
            exit_code=0,
            stdout="",
            output_path="",
            duration=0.01,
            cwd=".",
            command_id="fake",
        )

    def workdir(self, task_id: str) -> Path:
        return Path(".")


class TestProbeDeadlines:
    """A probe says how long it will wait, and waits long enough."""

    def test_the_default_windows_are_generous(self):
        assert PROBE_MAX_TIME >= 15
        assert PROBE_CONNECT_TIMEOUT >= 8

    def test_the_probe_states_both_deadlines(self):
        command = probe("http://10.0.0.5/")
        assert f"--max-time {PROBE_MAX_TIME}" in command
        assert f"--connect-timeout {PROBE_CONNECT_TIMEOUT}" in command

    def test_a_probe_can_widen_its_window(self):
        command = probe("http://10.0.0.5/", max_time=45, connect_timeout=20)
        assert "--max-time 45" in command
        assert "--connect-timeout 20" in command


class TestSalvoDeadlines:
    """The tools' own deadlines have to fit inside the platform's budget."""

    @staticmethod
    def _salvo() -> list[SalvoCommand]:
        return build_salvo("10.0.0.5:80", 400)

    def test_every_curl_states_a_deadline(self):
        curls = [c for c in self._salvo() if "curl" in c.command]
        assert curls
        for command in curls:
            assert "--max-time" in command.command

    def test_no_curl_window_is_tight(self):
        windows = [
            int(value)
            for command in self._salvo()
            for value in re.findall(r"--max-time (\d+)", command.command)
        ]
        assert windows
        assert min(windows) >= MINIMUM_CURL_WINDOW

    def test_every_nmap_states_a_host_deadline(self):
        scans = [c for c in self._salvo() if "nmap" in c.command]
        assert scans
        for command in scans:
            assert "--host-timeout" in command.command

    def test_the_budget_outlasts_the_slowest_tool(self):
        settings = get_settings()
        deadlines = [
            int(value)
            for command in self._salvo()
            for value in re.findall(r"--host-timeout (\d+)s", command.command)
        ]
        assert deadlines
        assert max(deadlines) <= SLOWEST_TOOL_DEADLINE
        assert settings.salvo_command_timeout > max(deadlines)

    def test_the_shipped_default_outlasts_the_slowest_tool(self, monkeypatch):
        monkeypatch.delenv("SALVO_COMMAND_TIMEOUT", raising=False)
        from app.config import reload_settings

        settings = reload_settings()
        assert settings.salvo_command_timeout > SLOWEST_TOOL_DEADLINE


class TestIdleAllowance:
    """A quiet scanner is working, not wedged."""

    def test_the_salvo_keeps_a_separate_idle_allowance(self):
        settings = get_settings()
        assert 0 < settings.salvo_idle_timeout < settings.salvo_command_timeout

    def test_the_executor_keeps_a_separate_idle_allowance(self):
        settings = get_settings()
        assert 0 < settings.command_idle_timeout < settings.command_timeout

    def test_the_runner_hands_both_deadlines_to_the_executor(self):
        settings = get_settings()
        executor = RecordingExecutor()
        commands = [SalvoCommand("VULN", "recon", "nmap 10.0.0.5", "scan")]

        async def scenario():
            return await SalvoRunner().run(
                commands,
                task_id="task-deadlines",
                scope="10.0.0.5",
                executor=executor,
            )

        asyncio.run(scenario())
        assert executor.calls[0]["timeout"] == settings.salvo_command_timeout
        assert executor.calls[0]["idle_timeout"] == settings.salvo_idle_timeout
